#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/扫描续冲对撞.py —— 超时扫描线程 × 续冲入口 交错对撞 harness（题 08）。

对撞不变量（任一破坏即 exit 1）：
  1. 到点后扫描器与 N 个续冲线程同时抢同一窗：最终窗态必为「废」，
     作废回执恰好一行、有效、号前缀「废回-」，轨戳号 == 回执号；
  2. 所有续冲结果只能是「红」且携带同一个废回号（对撞败方不得无回执续绿）；
  3. 扫描器与续冲两个当家不得各落一条（一窗一回执）；
  4. 双环两窗并发对撞：回执严格按窗号绑定，邻窗回执禁串；
  5. 未到点的窗被续冲正常收口（绿）后，扫描器不得补作废、不得生回执。

80ms 短超时阈值从料袋头 fixtures/料袋/replay_void_ok/袋头.json 读取并断言，
脚本自身不硬编码阈值；扫描时钟只用服务端 time.time 毫秒。

用法：
  /workspace/.venv/bin/python scripts/扫描续冲对撞.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

脚本路径 = Path(__file__).resolve()
仓库根 = 脚本路径.parents[1]
后端目录 = 仓库根 / "backend"
sys.path.insert(0, str(后端目录))

# 独立临时库，必须在 import app.db 之前设置。
os.environ["数据目录"] = tempfile.mkdtemp(prefix="edgebuf-collision-")

from app.db import 连接  # noqa: E402
from app.modules import 边缓栈  # noqa: E402
from app.modules.补传超时作废 import (  # noqa: E402
    扫一轮,
    扫描到期,
    超时扫描器,
    续冲窗,
    作废拒绝,
    读袋头,
)

轮数 = int(os.environ.get("对撞轮数", "10"))
续冲工数 = int(os.environ.get("对撞工数", "8"))
报告: list[dict] = []
失败: list[str] = []


def 断言(条件: bool, 消息: str) -> None:
    if not 条件:
        失败.append(消息)
        print(f"  ✗ {消息}")
    else:
        print(f"  ✓ {消息}")


def 备场景(超时毫秒: int, 环号: str = "环-节甲") -> str:
    c = 连接()
    try:
        边缓栈.清场归零(c)  # 重置主链并清掉作废回执
        if 环号 != "环-节甲":
            c.execute("UPDATE 边节点 SET 态='在线' WHERE 节点号='节乙'")
            ts = 边缓栈.现在()
            c.execute(
                "INSERT INTO 缓环仓(环号,节点号,容量,已用,头序,尾序,建时) "
                "VALUES(?,?,8,0,0,0,?)",
                (环号, "节乙", ts),
            )
            c.execute(
                "INSERT INTO 水位钉(环号,已确认序,悬空序,钉时) VALUES(?,?,0,?)",
                (环号, 0, ts),
            )
            c.execute(
                "INSERT INTO 溢弃策(环号,策略,改时) VALUES(?, '拒新', ?)",
                (环号, ts),
            )
        边缓栈.灌一撮帧(c, 3, 环号)
        边缓栈.钉确认水位(c, 环号, 1)
        边缓栈.灌一撮帧(c, 2, 环号)
        开窗 = 边缓栈.开补传窗(c, 环号, 超时毫秒)
        c.commit()
        return 开窗["窗号"]
    finally:
        c.close()


def 查窗(窗号: str) -> dict:
    c = 连接()
    try:
        轨 = c.execute(
            "SELECT 态,作废回执号 FROM 补传轨 WHERE 窗号=?", (窗号,)
        ).fetchone()
        回 = c.execute(
            "SELECT 回执号,窗号,有效,当家 FROM 作废回执 WHERE 窗号=?", (窗号,)
        ).fetchall()
        return {
            "态": 轨["态"] if 轨 else None,
            "轨戳号": 轨["作废回执号"] if 轨 else None,
            "回执": [dict(r) for r in 回],
        }
    finally:
        c.close()


def 对撞到点一轮(轮次号: int, 阈值ms: int, 环号: str = "环-节甲", 工数: int = 续冲工数) -> None:
    print(f"\n[轮 {轮次号}] 到点对撞 环={环号} 超时={阈值ms}ms 续冲工={工数}")
    W = 备场景(阈值ms, 环号)
    # 越过到期点，但先不扫描：制造「归零后扫描与续冲同时冲入」的交错。
    time.sleep(阈值ms / 1000.0 + 0.03)

    outcomes: list[tuple] = []
    锁 = threading.Lock()
    屏障 = threading.Barrier(工数 + 1)
    扫描结果: dict = {}

    def 续冲工(i: int) -> None:
        try:
            屏障.wait(timeout=10)
        except threading.BrokenBarrierError:
            return
        cc = 连接()
        try:
            try:
                r = 续冲窗(cc, W, 环号)
                with 锁:
                    outcomes.append(("绿", i, r.get("落数")))
            except 作废拒绝 as e:
                with 锁:
                    outcomes.append(("红", i, e.错码, e.回执号))
            except Exception as e:  # 任何意外异常都算对撞失败
                with 锁:
                    outcomes.append(("异常", i, f"{type(e).__name__}: {e}")[:160])
        finally:
            cc.close()

    def 扫描工() -> None:
        try:
            屏障.wait(timeout=10)
        except threading.BrokenBarrierError:
            return
        cc = 连接()
        try:
            落 = 扫描到期(cc)
            cc.commit()
            扫描结果["号"] = [d["回执号"] for d in 落]
        except Exception as e:
            扫描结果["错"] = f"{type(e).__name__}: {e}"
        finally:
            cc.close()

    工线程 = [threading.Thread(target=续冲工, args=(i,), name=f"续冲-{轮次号}-{i}", daemon=True) for i in range(工数)]
    扫线程 = threading.Thread(target=扫描工, name=f"扫描-{轮次号}", daemon=True)
    for t in 工线程:
        t.start()
    扫线程.start()
    for t in 工线程:
        t.join(timeout=20)
    扫线程.join(timeout=20)

    # 收尾：再扫一轮，保证任何漏网到点窗收敛。
    收尾 = 扫一轮()

    状 = 查窗(W)
    红 = [o for o in outcomes if o[0] == "红"]
    绿 = [o for o in outcomes if o[0] == "绿"]
    异 = [o for o in outcomes if o[0] == "异常"]
    号集 = {o[3] for o in 红 if len(o) > 3 and o[3]}
    唯一号 = 状["回执"][0]["回执号"] if len(状["回执"]) == 1 else None

    print(f"  结局: 窗态={状['态']} 回执数={len(状['回执'])} "
          f"红={len(红)} 绿={len(绿)} 异常={len(异)} 扫描落={扫描结果.get('号')} 收尾作废={收尾['作废数']}")
    for o in outcomes:
        print(f"    工{o[1]}: {o[0]} {o[2:] if o[0] != '红' else (o[2], o[3])}")

    断言(not 异, f"轮{轮次号} 无意外异常（{异[:1]}）")
    断言(not 绿, f"轮{轮次号} 到点对撞无续冲假绿（绿={绿}）")
    断言(len(红) == 工数, f"轮{轮次号} 全部 {工数} 个续冲均红（红={len(红)}）")
    断言(状["态"] == "废", f"轮{轮次号} 窗态收口为废（实际 {状['态']}）")
    断言(len(状["回执"]) == 1, f"轮{轮次号} 作废回执恰好一行（实际 {len(状['回执'])}）")
    if len(状["回执"]) == 1:
        r = 状["回执"][0]
        断言(r["有效"] == 1 and r["回执号"].startswith("废回-"),
              f"轮{轮次号} 唯一回执有效且前缀「废回」（{r['回执号']}）")
        断言(状["轨戳号"] == r["回执号"], f"轮{轮次号} 轨戳号与回执号一致（{状['轨戳号']} vs {r['回执号']}）")
        断言(号集 <= {r["回执号"]}, f"轮{轮次号} 所有红工携同一废回号（{号集}）")
    报告.append({"轮": 轮次号, "窗": W, "态": 状["态"], "回执": 状["回执"], "结局": outcomes})


def 早续冲绿_扫描不得补废(阈值ms: int) -> None:
    print("\n[轮 绿] 未到点续冲正常收口，扫描器不得作废")
    W = 备场景(阈值ms, "环-节甲")  # 2000ms，远大于对撞耗时
    扫描器 = 超时扫描器(间隔毫秒=5)
    扫描器.启动()
    time.sleep(0.05)  # 让扫描器先跑几轮（窗未到点）
    c = 连接()
    try:
        r = 续冲窗(c, W, "环-节甲")
    finally:
        c.close()
    扫描器.停止()
    状 = 查窗(W)
    print(f"  续冲结果: 落数={r.get('落数')}；窗态={状['态']} 回执数={len(状['回执'])} 扫描最近={扫描器.最近}")
    断言(r.get("落数", 0) >= 1, "未到点窗续冲绿且有落云")
    断言(状["态"] == "收", f"正常收口窗态为收（实际 {状['态']}）")
    断言(len(状["回执"]) == 0, "正常收口不得产生作废回执")
    断言(not 扫描器.最近["错误"], f"扫描线程无错误（{扫描器.最近['错误']}）")


def main() -> int:
    头 = 读袋头(仓库根 / "fixtures" / "料袋" / "replay_void_ok")
    阈值 = int(头["超时毫秒"])
    print(f"料袋 replay_void_ok/袋头.json 料袋键={头['料袋键']} 超时毫秒={阈值}（断言 == 80）")
    assert 阈值 == 80, f"料袋头短超时应为 80ms，实际 {阈值}"
    print(f"对撞参数: 轮数={轮数} 每轮续冲工={续冲工数}（屏障齐发）\n")

    for i in range(1, 轮数 + 1):
        对撞到点一轮(i, 阈值)

    # 邻窗禁串：同一环无法并存两个开窗（业务约束），用两个环各一窗并发对撞。
    print("\n[轮 邻窗] 双环两窗并发对撞")
    ca = 连接()
    try:
        WA = 边缓栈.开补传窗(ca, "环-节甲", 阈值)["窗号"]
        ca.commit()
    finally:
        ca.close()
    cb = 连接()
    try:
        # 手工补环-节乙（备场景会清场，不能复用）
        c0 = cb
        c0.execute("UPDATE 边节点 SET 态='在线' WHERE 节点号='节乙'")
        ts = 边缓栈.现在()
        c0.execute(
            "INSERT OR REPLACE INTO 缓环仓(环号,节点号,容量,已用,头序,尾序,建时) "
            "VALUES('环-节乙','节乙',8,0,0,0,?)", (ts,))
        c0.execute(
            "INSERT OR REPLACE INTO 水位钉(环号,已确认序,悬空序,钉时) VALUES('环-节乙',0,0,?)", (ts,))
        c0.execute(
            "INSERT OR REPLACE INTO 溢弃策(环号,策略,改时) VALUES('环-节乙','拒新',?)", (ts,))
        边缓栈.灌一撮帧(c0, 3, "环-节乙")
        边缓栈.钉确认水位(c0, "环-节乙", 1)
        边缓栈.灌一撮帧(c0, 2, "环-节乙")
        WB = 边缓栈.开补传窗(c0, "环-节乙", 阈值)["窗号"]
        c0.commit()
    finally:
        cb.close()
    time.sleep(阈值 / 1000.0 + 0.03)

    屏障 = threading.Barrier(6)
    结果: dict[str, list] = {"A": [], "B": []}

    def 撞(环号: str, W: str, 键: str) -> None:
        屏障.wait(timeout=10)
        cc = 连接()
        try:
            for _ in range(3):
                try:
                    续冲窗(cc, W, 环号)
                    结果[键].append(("绿",))
                except 作废拒绝 as e:
                    结果[键].append(("红", e.回执号))
        finally:
            cc.close()

    ts = [
        threading.Thread(target=撞, args=("环-节甲", WA, "A"), daemon=True),
        threading.Thread(target=撞, args=("环-节乙", WB, "B"), daemon=True),
        threading.Thread(target=lambda: (屏障.wait(timeout=10), 扫一轮()), daemon=True),
    ]
    # 屏障 6 方：上面 3 个线程只占 3 方，补齐为 6 个等待者（3 个空等工）。
    空等 = [threading.Thread(target=lambda: 屏障.wait(timeout=10), daemon=True) for _ in range(3)]
    for t in ts + 空等:
        t.start()
    for t in ts + 空等:
        t.join(timeout=20)
    扫一轮()

    状A, 状B = 查窗(WA), 查窗(WB)
    print(f"  A({WA}): {状A}")
    print(f"  B({WB}): {状B}")
    print(f"  续冲结局 A={结果['A']} B={结果['B']}")
    断言(状A["态"] == "废" and len(状A["回执"]) == 1, "邻窗轮 A 窗作废且一回执")
    断言(状B["态"] == "废" and len(状B["回执"]) == 1, "邻窗轮 B 窗作废且一回执")
    if len(状A["回执"]) == 1 and len(状B["回执"]) == 1:
        号A, 号B = 状A["回执"][0]["回执号"], 状B["回执"][0]["回执号"]
        断言(号A != 号B, "两窗废回号不同")
        断言(all(o[0] == "红" and o[1] == 号A for o in 结果["A"]), "A 窗所有续冲只认 A 的废回号")
        断言(all(o[0] == "红" and o[1] == 号B for o in 结果["B"]), "B 窗所有续冲只认 B 的废回号")
        断言(状A["回执"][0]["窗号"] == WA and 状B["回执"][0]["窗号"] == WB, "回执窗号精确绑定，无邻窗串")

    早续冲绿_扫描不得补废(2000)

    print("\n" + "=" * 64)
    if 失败:
        print(f"对撞失败 {len(失败)} 项：")
        for m in 失败:
            print(f"  - {m}")
        return 1
    print(f"对撞全部通过：{轮数} 轮到点交错 + 双环邻窗 + 早冲绿，败方均无无回执续绿。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
