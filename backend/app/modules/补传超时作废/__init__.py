"""补传超时作废（题 08 · replay-timeout-void）。

铁律 —— 一张补传窗的作废回执只能有一个当家落账：

1. 扫描器当家：后台扫描线程发现 ``到期戳ms <=  now`` 的开窗，用
   ``UPDATE 补传轨 SET 态='废' ... WHERE 窗号=? AND 态='开'`` 原子认领，
   同一事务内落唯一一条 ``作废回执``（回执号前缀固定 ``废回``）。
2. 到期戳当家：续冲闸在续冲入口命中到期戳时，走同一个 ``作废窗`` 认领；
   认领成功即提交废回并拒绝续冲（对外红），扫描器随后扫到的只是已废窗。

两个当家靠条件更新的 rowcount + ``作废回执.窗号 UNIQUE`` 决胜：
对撞败方只读到赢家那一条回执，绝不许「回执行 + 轨戳并行双写」各落一条。

失败闭合：
- 窗已废但没有有效回执（回执空 / 半写残卷）→ 续冲一律红，错码
  ``作废回执空``（半写残卷另标 ``半截废回``），绝不假绿；
- 拉起恢复把可佐证的半截回执就地补齐为唯一有效回执，不可信残卷保持隔离；
- 邻窗回执按 ``窗号`` 精确绑定，核废回只查本窗，禁止串窗；
- 扫描时钟只用服务端 ``time.time()`` 毫秒 / 单调计时，与页面倒计时像素、
  动画帧号没有任何关系；80ms 短超时阈值写在料袋 ``袋头.json`` 里可断言。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

from app.modules.边缓栈 import (
    废回前缀,
    新号,
    现在,
    现在毫秒,
    ISO毫秒,
    边缓异常,
    默认补传超时毫秒,
)

# —— 错码（对外 detail / 测试断言共用）——
错码_超时作废 = "补传超时作废"
错码_回执空 = "作废回执空"
错码_半截 = "半截废回"
错码_串窗 = "回执串窗"

扫描间隔毫秒默认 = 20
仓库根 = Path(__file__).resolve().parents[4]


class 作废拒绝(边缓异常):
    """续冲撞上超时作废：对外必须红，并携本窗唯一废回号。"""

    def __init__(
        self,
        消息: str,
        *,
        错码: str = 错码_超时作废,
        回执号: str = "",
        窗号: str = "",
    ):
        super().__init__(消息)
        self.错码 = 错码
        self.回执号 = 回执号
        self.窗号 = 窗号


# ---------------------------------------------------------------------------
# schema 迁移（新库的 DDL 在 边缓栈.初始化；这里给旧库补列 + 空桩翻态）
# ---------------------------------------------------------------------------

def _补列(c: sqlite3.Connection, 表: str, 列: str, 定义: str) -> None:
    已有 = {r["name"] for r in c.execute(f"PRAGMA table_info({表})").fetchall()}
    if 列 not in 已有:
        c.execute(f"ALTER TABLE {表} ADD COLUMN {列} {定义}")


def 初始化(c: sqlite3.Connection) -> None:
    c.executescript(
        """
CREATE TABLE IF NOT EXISTS 作废回执 (
  回执号 TEXT PRIMARY KEY,
  窗号 TEXT NOT NULL UNIQUE,
  环号 TEXT NOT NULL DEFAULT '',
  作废时 TEXT NOT NULL DEFAULT '',
  作废戳ms INTEGER NOT NULL DEFAULT 0,
  超时毫秒 INTEGER NOT NULL DEFAULT 0,
  当家 TEXT NOT NULL DEFAULT '',
  袋键 TEXT NOT NULL DEFAULT '',
  有效 INTEGER NOT NULL DEFAULT 1,
  残因 TEXT NOT NULL DEFAULT '',
  记时 TEXT NOT NULL DEFAULT ''
);
"""
    )
    for 列, 定义 in (
        ("超时毫秒", "INTEGER"),
        ("开戳ms", "INTEGER"),
        ("到期戳ms", "INTEGER"),
        ("作废时", "TEXT"),
        ("作废戳ms", "INTEGER"),
        ("作废回执号", "TEXT"),
    ):
        _补列(c, "补传轨", 列, 定义)
    c.execute(
        "UPDATE 空桩 SET 态='实装', 说明=? WHERE 名='补传超时作废'",
        ("补传超时作废已实装：扫描器/到期戳单当家落废回，旧窗续冲必红",),
    )


# ---------------------------------------------------------------------------
# 回执读取
# ---------------------------------------------------------------------------

def 取有效回执(c: sqlite3.Connection, 窗号: str):
    return c.execute(
        "SELECT * FROM 作废回执 WHERE 窗号=? AND 有效=1", (窗号,)
    ).fetchone()


def 取任意回执(c: sqlite3.Connection, 窗号: str):
    return c.execute(
        "SELECT * FROM 作废回执 WHERE 窗号=?", (窗号,)
    ).fetchone()


def _废回号() -> str:
    return 新号(废回前缀)


# ---------------------------------------------------------------------------
# 单当家作废：全模块唯一的废回落账入口
# ---------------------------------------------------------------------------

def 作废窗(
    c: sqlite3.Connection,
    窗号: str,
    *,
    当家: str,
    袋键: str = "",
    超时毫秒: int | None = None,
) -> dict:
    """原子作废一张窗并落唯一回执。

    返回 ``{"回执": dict|None, "抢得": bool, "窗态": str}``。
    对撞败方（窗已被赢家置废）直接返回赢家回执，绝不另插。
    本函数不提交事务，由调用方决定 commit（扫描一轮批量提交 / 续冲闸立即提交）。
    """
    窗 = c.execute("SELECT * FROM 补传轨 WHERE 窗号=?", (窗号,)).fetchone()
    if not 窗:
        raise 边缓异常(f"无开窗：{窗号}")

    有效 = 取有效回执(c, 窗号)
    if 有效 is not None:
        return {"回执": dict(有效), "抢得": False, "窗态": "废"}

    if 窗["态"] == "收":
        # 续冲已正常收口：扫描器/到期戳都不得再作废。
        return {"回执": None, "抢得": False, "窗态": "收"}

    if 窗["态"] == "废":
        残 = 取任意回执(c, 窗号)
        if 残 is not None and 残["有效"] == 0:
            raise 作废拒绝(
                f"[{错码_半截}] 窗号={窗号} 废回半写（{残['回执号']}）未拉起恢复，"
                f"禁止假有效，续冲拒绝",
                错码=错码_半截,
                回执号=残["回执号"],
                窗号=窗号,
            )
        raise 作废拒绝(
            f"[{错码_回执空}] 窗号={窗号} 窗态已废但作废回执空，续冲失败闭合（红）",
            错码=错码_回执空,
            窗号=窗号,
        )

    # 态 == '开'：条件更新是唯一的当家认领点。
    ms = 现在毫秒()
    窗超时 = None
    if "超时毫秒" in 窗.keys():
        窗超时 = 窗["超时毫秒"]
    超时 = int(超时毫秒 if 超时毫秒 is not None else (窗超时 or 默认补传超时毫秒))
    回执号 = _废回号()
    作废时 = ISO毫秒(ms)

    认领 = c.execute(
        "UPDATE 补传轨 SET 态='废', 作废时=?, 作废戳ms=?, 作废回执号=? "
        "WHERE 窗号=? AND 态='开'",
        (作废时, ms, 回执号, 窗号),
    )
    if 认领.rowcount != 1:
        # 对撞败方：赢家已提交/在途置废。读赢家回执返回，不新增任何行。
        赢 = 取有效回执(c, 窗号)
        if 赢 is not None:
            return {"回执": dict(赢), "抢得": False, "窗态": "废"}
        现态 = c.execute("SELECT 态 FROM 补传轨 WHERE 窗号=?", (窗号,)).fetchone()
        if 现态 and 现态["态"] == "收":
            return {"回执": None, "抢得": False, "窗态": "收"}
        raise 作废拒绝(
            f"[{错码_回执空}] 窗号={窗号} 认领落败且无赢家回执，续冲失败闭合",
            错码=错码_回执空,
            窗号=窗号,
        )

    c.execute(
        "INSERT INTO 作废回执("
        "回执号,窗号,环号,作废时,作废戳ms,超时毫秒,当家,袋键,有效,残因,记时"
        ") VALUES(?,?,?,?,?,?,?,?,1,'',?)",
        (
            回执号,
            窗号,
            窗["环号"],
            作废时,
            ms,
            超时,
            当家,
            袋键,
            现在(),
        ),
    )
    回 = c.execute("SELECT * FROM 作废回执 WHERE 回执号=?", (回执号,)).fetchone()
    return {"回执": dict(回), "抢得": True, "窗态": "废"}


# ---------------------------------------------------------------------------
# 续冲闸：新窗续冲入口 / 旧窗冲补入口共用
# ---------------------------------------------------------------------------

def 续冲闸(c: sqlite3.Connection, 窗) -> None:
    """在真正落云之前裁决一张窗能不能续冲。

    放行（返回 None）：窗仍开、且未到到期戳。
    拒绝（抛 作废拒绝，HTTP 400 红）：已废/半写/回执空/已收/到点。
    到点且扫描器尚未落账时，本闸以「到期戳」当家原子落回执并立即提交，
    保证这次对外失败也核得到废回。
    """
    窗号 = 窗["窗号"]
    态 = 窗["态"]
    if 态 == "收":
        raise 边缓异常(f"窗已收：{窗号}（旧窗不可续冲，请另开新窗）")
    if 态 == "废":
        r = 核废回(c, 窗号)
        if r["作废回执有无"]:
            raise 作废拒绝(
                f"[{错码_超时作废}] 窗号={窗号} 已于 {r['作废时']} 超时作废，"
                f"废回号={r['废回号']}；旧窗续冲拒绝（红），请另开新窗",
                错码=错码_超时作废,
                回执号=r["废回号"],
                窗号=窗号,
            )
        if r["残卷数"] > 0:
            raise 作废拒绝(
                f"[{错码_半截}] 窗号={窗号} 废回半写未恢复，废回号={r['废回号'] or '?'}，"
                f"禁止假有效，续冲拒绝（红）",
                错码=错码_半截,
                回执号=r["废回号"],
                窗号=窗号,
            )
        raise 作废拒绝(
            f"[{错码_回执空}] 窗号={窗号} 窗已废但作废回执空，续冲拒绝（红）",
            错码=错码_回执空,
            窗号=窗号,
        )

    # 态 == '开'：用到期戳（服务端毫秒时钟）判定，绝不看页面倒计时。
    到期戳 = 窗["到期戳ms"] if "到期戳ms" in 窗.keys() else None
    if 到期戳 and 现在毫秒() >= int(到期戳):
        结果 = 作废窗(c, 窗号, 当家="到期戳")
        c.commit()  # 对外失败也要把这唯一废回持久化
        回 = 结果.get("回执")
        if 回 is None:
            # 并发下窗被正常续冲收口
            raise 边缓异常(f"窗已收：{窗号}（旧窗不可续冲，请另开新窗）")
        raise 作废拒绝(
            f"[{错码_超时作废}] 窗号={窗号} 到期戳归零，由续冲闸落废回 "
            f"废回号={回['回执号']}（作废时={回['作废时']}）；旧窗续冲拒绝（红）",
            错码=错码_超时作废,
            回执号=回["回执号"],
            窗号=窗号,
        )


def 续冲窗(c: sqlite3.Connection, 窗号: str = "", 环号: str = "环-节甲") -> dict:
    """续冲入口（与开新窗入口拆开的专用入口）：必须显式带旧窗号。"""
    if not 窗号 or not str(窗号).strip():
        raise 边缓异常("续冲入口须带窗号；要补传请走「开新窗」入口")
    窗号 = str(窗号).strip()
    窗 = c.execute("SELECT * FROM 补传轨 WHERE 窗号=?", (窗号,)).fetchone()
    if not 窗:
        raise 边缓异常(f"无开窗：{窗号}")
    续冲闸(c, 窗)
    # 放行：复用主链唯一的冲补实现（云落册旁听式落账，主改在补传轨/水位）。
    from app.modules import 边缓栈
    return 边缓栈.冲补一截(c, 窗号=窗号, 环号=窗["环号"])


# ---------------------------------------------------------------------------
# 超时扫描器（服务端线程 + 一轮扫描纯函数）
# ---------------------------------------------------------------------------

def 扫描到期(c: sqlite3.Connection, *, 现在戳ms: int | None = None) -> list[dict]:
    """扫一轮所有到点的开窗并作废。返回收据 dict 列表（不提交）。"""
    ms = 现在毫秒() if 现在戳ms is None else int(现在戳ms)
    到期 = c.execute(
        "SELECT * FROM 补传轨 WHERE 态='开' AND 到期戳ms IS NOT NULL "
        "AND 到期戳ms<=? ORDER BY 到期戳ms, 窗号",
        (ms,),
    ).fetchall()
    落 = []
    for 窗 in 到期:
        结果 = 作废窗(c, 窗["窗号"], 当家="扫描器")
        if 结果.get("回执") is not None:
            落.append(结果["回执"])
    return 落


def 扫一轮(c: sqlite3.Connection | None = None) -> dict:
    """HTTP/脚本可直接调用的一轮：自管连接与提交。"""
    自开 = c is None
    if c is None:
        c = _默认连接工厂()
    try:
        落 = 扫描到期(c)
        c.commit()
        return {"扫描时": ISO毫秒(), "作废数": len(落), "废回": 落}
    except Exception:
        c.rollback()
        raise
    finally:
        if 自开:
            c.close()


def _默认连接工厂() -> sqlite3.Connection:
    from app.db import 连接
    return 连接()


class 超时扫描器:
    """后台守护扫描线程。时钟只取服务端 ``time.time`` 毫秒。"""

    def __init__(
        self,
        间隔毫秒: int = 扫描间隔毫秒默认,
        连接工厂: Callable[[], sqlite3.Connection] | None = None,
    ):
        self.间隔毫秒 = max(1, int(间隔毫秒))
        self.连接工厂 = 连接工厂 or _默认连接工厂
        self._停 = threading.Event()
        self._线程: threading.Thread | None = None
        self._锁 = threading.Lock()
        self.最近 = {"轮次": 0, "作废数": 0, "错误": "", "最近扫描": ""}

    def 启动(self) -> "超时扫描器":
        if self._线程 is not None and self._线程.is_alive():
            return self
        self._停.clear()
        self._线程 = threading.Thread(
            target=self._环, name="废回超时扫描", daemon=True
        )
        self._线程.start()
        return self

    def _环(self) -> None:
        while not self._停.wait(self.间隔毫秒 / 1000.0):
            try:
                c = self.连接工厂()
                try:
                    落 = 扫描到期(c)
                    c.commit()
                finally:
                    c.close()
                with self._锁:
                    self.最近["轮次"] += 1
                    self.最近["作废数"] += len(落)
                    self.最近["最近扫描"] = ISO毫秒()
            except Exception as e:  # 扫描线程不得因单轮异常死掉
                with self._锁:
                    self.最近["错误"] = f"{type(e).__name__}: {e}"

    def 停止(self, 超时: float = 2.0) -> None:
        self._停.set()
        if self._线程 is not None:
            self._线程.join(timeout=超时)

    @property
    def 活着(self) -> bool:
        return self._线程 is not None and self._线程.is_alive()


默认扫描器 = 超时扫描器(间隔毫秒=扫描间隔毫秒默认)


def 启动扫描器() -> None:
    默认扫描器.启动()


def 停止扫描器() -> None:
    默认扫描器.停止()


# ---------------------------------------------------------------------------
# 缓核对：窗号 / 作废回执有无 / 窗态 / 核对点
# ---------------------------------------------------------------------------

def 核废回(c: sqlite3.Connection, 窗号: str) -> dict:
    # 轨态与回执行必须在同一个一致性快照里读：两条 SELECT 之间若被高负载调度
    # 插入扫描器的原子提交，会读到「轨仍开、回执已落」的混合快照（测试曾因此偶发红）。
    # 纯只读核对：连接上没有未决事务时显式开一个读事务，读完即提交释放快照。
    自有读事务 = not c.in_transaction
    if 自有读事务:
        c.execute("BEGIN")
    try:
        窗 = c.execute("SELECT * FROM 补传轨 WHERE 窗号=?", (窗号,)).fetchone()
        if not 窗:
            raise 边缓异常(f"无开窗：{窗号}")
        有效 = 取有效回执(c, 窗号)
        残数 = c.execute(
            "SELECT COUNT(*) FROM 作废回执 WHERE 窗号=? AND 有效=0", (窗号,)
        ).fetchone()[0]

        问题: list[str] = []
        核对点 = "通过"

        if 窗["态"] == "废":
            if 有效 is None:
                核对点 = "未过"
                问题.append(错码_半截 if 残数 else 错码_回执空)
            else:
                if 窗["作废回执号"] and 窗["作废回执号"] != 有效["回执号"]:
                    核对点 = "未过"
                    问题.append(错码_串窗)
                if not 有效["回执号"].startswith(f"{废回前缀}-"):
                    核对点 = "未过"
                    问题.append("回执前缀非「废回」")
                if not 有效["作废时"] or not 有效["窗号"]:
                    核对点 = "未过"
                    问题.append("回执字段缺（窗号/作废时）")
        elif 窗["态"] == "开" and 有效 is not None:
            核对点 = "未过"
            问题.append("开窗仍在却已落废回（双写不一致）")
        elif 窗["态"] == "收" and 有效 is not None:
            核对点 = "未过"
            问题.append("正常收口窗不应挂作废回执")
        if 残数:
            核对点 = "未过"
            问题.append(f"半截残卷{残数}条待拉起")

        结果 = {
            "窗号": 窗["窗号"],
            "环号": 窗["环号"],
            "窗态": 窗["态"],
            "作废回执有无": 有效 is not None,
            "废回号": (有效["回执号"] if 有效 else (窗["作废回执号"] or "")),
            "作废时": (有效["作废时"] if 有效 else (窗["作废时"] or "")),
            "超时毫秒": int(窗["超时毫秒"] or (有效["超时毫秒"] if 有效 else 0) or 0),
            "当家": 有效["当家"] if 有效 else "",
            "袋键": 有效["袋键"] if 有效 else "",
            "残卷数": 残数,
            "核对点": 核对点,
            "问题": 问题,
        }
        return 结果
    finally:
        if 自有读事务:
            c.commit()


def 全窗核对(c: sqlite3.Connection) -> list[dict]:
    行 = c.execute(
        "SELECT 窗号 FROM 补传轨 ORDER BY 开时 ASC, 窗号 ASC"
    ).fetchall()
    return [核废回(c, r["窗号"]) for r in 行]


# ---------------------------------------------------------------------------
# 料袋（fixture bag）：replay_void_ok / replay_void_leak
# ---------------------------------------------------------------------------

def 料袋根目录() -> Path:
    env = os.environ.get("料袋目录")
    if env:
        return Path(env)
    候选 = []
    try:
        from app.db import 预置目录

        候选.append(Path(预置目录) / "料袋")
    except Exception:
        pass
    候选.extend(
        [
            仓库根 / "fixtures" / "料袋",
            Path.cwd() / "fixtures" / "料袋",
            Path.cwd() / "料袋",
        ]
    )
    for p in 候选:
        if p.is_dir():
            return p
    return 候选[0]


def 解析袋目录(袋: str | Path) -> Path:
    p = Path(袋)
    if p.is_dir() and (p / "袋头.json").exists():
        return p
    if not p.is_absolute():
        for base in (料袋根目录(), 仓库根 / "fixtures" / "料袋", Path.cwd()):
            q = base / p
            if q.is_dir() and (q / "袋头.json").exists():
                return q
    raise 边缓异常(f"料袋不存在或缺少袋头.json：{袋}")


def 读袋头(袋: str | Path) -> dict:
    d = 解析袋目录(袋)
    return json.loads((d / "袋头.json").read_text(encoding="utf-8"))


def _upsert窗轨(c: sqlite3.Connection, w: dict) -> None:
    列 = [
        "窗号", "环号", "起序", "止序", "态", "开时", "超时毫秒", "开戳ms",
        "到期戳ms", "作废时", "作废戳ms", "作废回执号",
    ]
    值 = [w.get(k) for k in 列]
    占位 = ",".join("?" for _ in 列)
    更新 = ",".join(f"{k}=excluded.{k}" for k in 列 if k != "窗号")
    c.execute(
        f"INSERT INTO 补传轨({','.join(列)}) VALUES({占位}) "
        f"ON CONFLICT(窗号) DO UPDATE SET {更新}",
        值,
    )


def _upsert回执(c: sqlite3.Connection, r: dict, 袋键: str) -> str:
    号 = r["回执号"]
    列 = [
        "回执号", "窗号", "环号", "作废时", "作废戳ms", "超时毫秒",
        "当家", "袋键", "有效", "残因", "记时",
    ]
    行 = {
        "回执号": 号,
        "窗号": r["窗号"],
        "环号": r.get("环号", "环-节甲"),
        "作废时": r.get("作废时", "") or "",
        "作废戳ms": int(r.get("作废戳ms", 0) or 0),
        "超时毫秒": int(r.get("超时毫秒", 0) or 0),
        "当家": r.get("当家", ""),
        "袋键": r.get("袋键") or 袋键,
        "有效": int(r.get("有效", 1)),
        "残因": r.get("残因", "") or "",
        "记时": r.get("记时") or 现在(),
    }
    占位 = ",".join("?" for _ in 列)
    c.execute(
        f"INSERT OR REPLACE INTO 作废回执({','.join(列)}) VALUES({占位})",
        [行[k] for k in 列],
    )
    return 号


def 导入料袋(c: sqlite3.Connection, 袋: str | Path) -> dict:
    """把料袋场景灌进当前库（用于复现正常作废袋 / 半截废回袋的崩溃态）。"""
    d = 解析袋目录(袋)
    head = json.loads((d / "袋头.json").read_text(encoding="utf-8"))
    键 = head.get("料袋键") or d.name
    报告 = {"料袋键": 键, "目录": str(d), "窗号": [], "回执号": [], "残文": []}

    窗文件 = d / "窗轨.json"
    if 窗文件.exists():
        w = json.loads(窗文件.read_text(encoding="utf-8"))
        _upsert窗轨(c, w)
        报告["窗号"].append(w["窗号"])

    for rf in sorted(d.glob("*废回*.json")):
        r = json.loads(rf.read_text(encoding="utf-8"))
        报告["回执号"].append(_upsert回执(c, r, 键))

    残文目录 = d / "残文"
    if 残文目录.is_dir():
        for tf in sorted(残文目录.glob("*.tmp")):
            文本 = tf.read_text(encoding="utf-8", errors="replace")
            try:
                json.loads(文本)
                完整 = True
            except json.JSONDecodeError:
                完整 = False
            报告["残文"].append({"文件": tf.name, "半截": not 完整, "字节": len(文本.encode("utf-8"))})
    # 料袋导入是落库动作：HTTP 边界 _run 只关连接不代提交，这里必须自行提交，
    # 否则连接关闭即回滚——接口返回了报告，库里却没有窗轨/废回（活体 E2E 抓出）。
    c.commit()
    return 报告


# ---------------------------------------------------------------------------
# 拉起恢复：半写/不一致收敛（禁假有效；一窗一有效废回）
# ---------------------------------------------------------------------------

def 拉起恢复(c: sqlite3.Connection) -> dict:
    """服务拉起（或显式恢复接口）时跑一遍。

    收敛规则全部失败闭合：修不好的残卷保持 ``有效=0``，对应窗续冲仍红。
    """
    报告 = {"修复": [], "保持拒绝": [], "扫描器时钟": "服务端epoch-ms"}
    for 窗 in c.execute("SELECT * FROM 补传轨").fetchall():
        窗号 = 窗["窗号"]
        有效 = 取有效回执(c, 窗号)
        残 = 取任意回执(c, 窗号)

        if 窗["态"] == "废":
            if 有效 is not None:
                if 窗["作废回执号"] and 窗["作废回执号"] != 有效["回执号"]:
                    c.execute(
                        "UPDATE 补传轨 SET 作废回执号=?, "
                        "作废时=COALESCE(NULLIF(作废时,''),?), "
                        "作废戳ms=CASE WHEN 作废戳ms=0 THEN ? ELSE 作废戳ms END "
                        "WHERE 窗号=?",
                        (有效["回执号"], 有效["作废时"], 有效["作废戳ms"], 窗号),
                    )
                    报告["修复"].append(
                        {"窗号": 窗号, "动作": "轨戳对齐唯一有效回执", "回执号": 有效["回执号"]}
                    )
                continue

            if 残 is not None and 残["有效"] == 0:
                # 半截行：回执号前缀与窗号仍可佐证 → 就地补齐为唯一有效回执。
                号 = 残["回执号"] or 窗["作废回执号"] or _废回号()
                可修 = (
                    号.startswith(f"{废回前缀}-")
                    and 残["窗号"] == 窗号
                )
                if not 可修:
                    报告["保持拒绝"].append(
                        {"窗号": 窗号, "回执号": 残["回执号"], "因": "半截回执关键字段不可信，隔离不补"}
                    )
                    continue
                补时 = 窗["作废时"] or ISO毫秒()
                补戳 = int(窗["作废戳ms"] or 现在毫秒())
                补超时 = int(窗["超时毫秒"] or 残["超时毫秒"] or 默认补传超时毫秒)
                c.execute(
                    "UPDATE 作废回执 SET 作废时=?, 作废戳ms=?, 超时毫秒=?, "
                    "当家=CASE WHEN 当家='' THEN '拉起恢复' ELSE 当家 END, "
                    "有效=1, 残因='' WHERE 回执号=? AND 窗号=?",
                    (补时, 补戳, 补超时, 残["回执号"], 窗号),
                )
                c.execute(
                    "UPDATE 补传轨 SET 作废回执号=?, 作废时=?, 作废戳ms=? WHERE 窗号=?",
                    (残["回执号"], 补时, 补戳, 窗号),
                )
                报告["修复"].append(
                    {"窗号": 窗号, "动作": "半截废回就地补齐生效", "回执号": 残["回执号"]}
                )
                continue

            # 窗已废、轨戳有号但回执行整条缺失：凭轨戳号补落（不新造当家号）。
            号 = 窗["作废回执号"] or _废回号()
            if not 号.startswith(f"{废回前缀}-"):
                号 = _废回号()
            补时 = 窗["作废时"] or ISO毫秒()
            补戳 = int(窗["作废戳ms"] or 现在毫秒())
            c.execute(
                "INSERT INTO 作废回执("
                "回执号,窗号,环号,作废时,作废戳ms,超时毫秒,当家,袋键,有效,残因,记时"
                ") VALUES(?,?,?,?,?,?,?,?,1,'',?)",
                (
                    号, 窗号, 窗["环号"], 补时, 补戳,
                    int(窗["超时毫秒"] or 默认补传超时毫秒),
                    "拉起补落", "", 现在(),
                ),
            )
            c.execute(
                "UPDATE 补传轨 SET 作废回执号=?, 作废时=?, 作废戳ms=? WHERE 窗号=?",
                (号, 补时, 补戳, 窗号),
            )
            报告["修复"].append({"窗号": 窗号, "动作": "凭轨戳补落废回", "回执号": 号})

        elif 窗["态"] == "开" and 有效 is not None:
            # 回执行已落、窗态未翻（崩溃夹在双写之间）：以回执为据收口。
            c.execute(
                "UPDATE 补传轨 SET 态='废', 作废时=?, 作废戳ms=?, 作废回执号=? "
                "WHERE 窗号=? AND 态='开'",
                (有效["作废时"], 有效["作废戳ms"], 有效["回执号"], 窗号),
            )
            报告["修复"].append(
                {"窗号": 窗号, "动作": "凭废回收口开窗", "回执号": 有效["回执号"]}
            )
        elif 窗["态"] == "收" and 有效 is not None:
            报告["保持拒绝"].append(
                {"窗号": 窗号, "回执号": 有效["回执号"], "因": "正常收口窗挂废回，留证待查"}
            )

    c.commit()
    return 报告
