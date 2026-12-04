# -*- coding: utf-8 -*-
"""题 08 验收一：test_作废后续冲红

验收顺序（本文件覆盖前两步）：
  1. 短超时（料袋头 80ms）归零、废回有号后，拿旧窗号续冲必须红；
  2. 作废回执可核（窗号 / 作废时 / 回执号，前缀「废回」）且开窗已清（窗徽灭）；
  3. 旧窗无论走「续冲旧窗」专用入口还是旧「冲补一截」入口都红，且号一致；
  4. 反复对撞续冲，一窗始终只有一个当家回执；
  5. 另开新窗才许绿，邻窗回执不串。

运行：
  /workspace/.venv/bin/python -m pytest backend/tests/test_作废后续冲红.py -v
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve()
BACKEND = HERE.parents[1]
REPO = HERE.parents[2]
for _p in (str(BACKEND), "/workspace/backend"):
    if Path(_p, "app").is_dir() and _p not in sys.path:
        sys.path.insert(0, _p)

from app.main import app  # noqa: E402
import app.db as dbmod  # noqa: E402

料袋根 = REPO / "fixtures" / "料袋"
if not 料袋根.is_dir():
    料袋根 = Path("/workspace/fixtures/料袋")
OK袋 = 料袋根 / "replay_void_ok"
LEAK袋 = 料袋根 / "replay_void_leak"


def 读袋头(名: str) -> dict:
    return json.loads((料袋根 / 名 / "袋头.json").read_text(encoding="utf-8"))


@pytest.fixture
def client(tmp_path, monkeypatch):
    # 每个测试独立库，避免与主链冒烟的 data-smoke 互相干扰。
    monkeypatch.setattr(dbmod, "数据目录", tmp_path)
    monkeypatch.setattr(dbmod, "库路径", tmp_path / "边缓.db")
    with TestClient(app) as c:
        r = c.post("/api/清场归零")
        assert r.status_code == 200, r.text
        yield c


def 备补传段(client: TestClient) -> None:
    """灌 3 帧(序1-3) → 水位钉到 1 → 再灌 2 帧(序4-5)；开窗段为 序2..5 共 4 帧。"""
    assert client.post("/api/灌一撮帧", json={"条数": 3}).status_code == 200
    r = client.post("/api/钉确认水位", json={"到序": 1})
    assert r.status_code == 200, r.text
    assert client.post("/api/灌一撮帧", json={"条数": 2}).status_code == 200


def 等废回(client: TestClient, 窗号: str, 超时: float = 6.0):
    """轮询核对接口等后台扫描线程把窗完整收口；返回 (核对dict, 耗时秒)。

    收敛谓词必须同时满足：有有效废回 + 窗态=废（验收「归零、废回有号、窗已清」）。
    作废窗的认领 UPDATE 与回执 INSERT 同事务提交，正常情况下两者同时可见；
    高负载（本机曾 load≈11、全套跑 136s）下轮询可能撞在调度间隙，
    这里等到完整收敛而不是见到回执就返回。
    """
    t0 = time.monotonic()
    末 = None
    while time.monotonic() - t0 < 超时:
        r = client.get("/api/核废回", params={"窗号": 窗号})
        assert r.status_code == 200, r.text
        k = r.json()
        末 = k
        if k.get("作废回执有无") and k.get("窗态") == "废":
            return k, time.monotonic() - t0
        time.sleep(0.02)
    # 失败时把库内原始行也带出来，便于区分「调度慢」与「真不一致」。
    c = dbmod.连接()
    try:
        轨 = dict(c.execute("SELECT 窗号,态,作废回执号 FROM 补传轨 WHERE 窗号=?", (窗号,)).fetchone() or {})
        回 = [dict(r) for r in c.execute(
            "SELECT 回执号,窗号,有效,当家 FROM 作废回执 WHERE 窗号=?", (窗号,)).fetchall()]
    finally:
        c.close()
    raise AssertionError(
        f"超时 {超时}s 窗未完整收口：{窗号}；末次核对={末}；轨行={轨}；回执行={回}"
    )


def test_料袋头_80ms与分键可断言():
    ok = 读袋头("replay_void_ok")
    leak = 读袋头("replay_void_leak")
    assert ok["超时毫秒"] == 80, ok
    assert leak["超时毫秒"] == 80, leak
    assert ok["料袋键"] == "replay_void_ok"
    assert leak["料袋键"] == "replay_void_leak"
    assert ok["料袋键"] != leak["料袋键"]
    assert ok["回执前缀"] == "废回"
    assert (OK袋 / "废回.json").is_file()
    assert (LEAK袋 / "半截废回.json").is_file()
    assert (LEAK袋 / "残文" / "废回-leakhalf01.tmp").is_file()


def test_短超时归零废回有号_旧窗续冲红_新窗可绿(client):
    阈值 = int(读袋头("replay_void_ok")["超时毫秒"])
    assert 阈值 == 80

    备补传段(client)

    # —— 开 80ms 短窗：阈值取自料袋头，写入窗轨可断言 ——
    t0 = time.monotonic()
    r = client.post("/api/开补传窗", json={"超时毫秒": 阈值})
    assert r.status_code == 200, r.text
    开窗 = r.json()
    W旧 = 开窗["窗号"]
    assert 开窗["超时毫秒"] == 80
    assert 开窗["到期戳ms"] - 开窗["开戳ms"] == 80

    # —— 后台扫描线程扫到零，落废回（真实等待服务端 80ms 时钟）——
    核, 耗时 = 等废回(client, W旧)
    assert 耗时 >= 0.05, f"废回落得过早({耗时:.3f}s)，疑似没用服务端超时"
    assert 核["窗号"] == W旧
    assert 核["窗态"] == "废"
    assert 核["作废回执有无"] is True
    assert 核["废回号"].startswith("废回-") and len(核["废回号"]) > len("废回-")
    assert 核["作废时"], "废回必须带作废时"
    assert 核["超时毫秒"] == 80
    assert 核["核对点"] == "通过", 核["问题"]

    # —— 废回表行可核三要素，且与补传轨上的戳号一致 ——
    回行 = [x for x in client.get("/api/列表/作废回执").json() if x["窗号"] == W旧]
    assert len(回行) == 1, "一窗只能有一个当家回执"
    回 = 回行[0]
    assert 回["回执号"] == 核["废回号"]
    assert 回["作废时"] == 核["作废时"]
    assert 回["环号"] == "环-节甲" and 回["有效"] == 1
    轨行 = [x for x in client.get("/api/列表/补传轨").json() if x["窗号"] == W旧][0]
    assert 轨行["态"] == "废"
    assert 轨行["作废回执号"] == 回["回执号"]

    # —— 窗徽已灭且回执栏不再空：情览里开窗=0，作废窗/废回行有数 ——
    情 = client.get("/api/情览").json()
    assert 情["补传窗"] == 0
    assert 情["作废窗"] >= 1 and 情["废回行"] >= 1

    # —— 验收核心①：值班拿旧窗号点「续冲旧窗」→ 红，且报出同一废回号 ——
    r = client.post("/api/续冲旧窗", json={"窗号": W旧})
    assert r.status_code == 400, r.text
    d = r.json()["detail"]
    assert "补传超时作废" in d
    assert W旧 in d and 核["废回号"] in d

    # —— 旧动作「冲补一截」带旧窗号同样红（偶发转绿的路径被闸封死）——
    r2 = client.post("/api/冲补一截", json={"窗号": W旧})
    assert r2.status_code == 400, r2.text
    assert 核["废回号"] in r2.json()["detail"]

    # —— 续冲入口与新开窗入口拆开：空窗号不许静默挑最新开窗 ——
    r3 = client.post("/api/续冲旧窗", json={})
    assert r3.status_code == 400
    assert "窗号" in r3.json()["detail"]

    # —— 多次续冲对撞式重试：回执仍唯一、号不变（失败闭）——
    for _ in range(6):
        rr = client.post("/api/续冲旧窗", json={"窗号": W旧})
        assert rr.status_code == 400
    回行2 = [x for x in client.get("/api/列表/作废回执").json() if x["窗号"] == W旧]
    assert len(回行2) == 1 and 回行2[0]["回执号"] == 回["回执号"]

    # —— 验收核心②：另开新窗（长超时）才许绿；同一补传段重新落云 4 帧 ——
    rn = client.post("/api/开补传窗", json={"超时毫秒": 60_000})
    assert rn.status_code == 200, rn.text
    W新 = rn.json()["窗号"]
    assert W新 != W旧
    rg = client.post("/api/续冲旧窗", json={"窗号": W新})
    assert rg.status_code == 200, rg.text
    g = rg.json()
    assert g["窗号"] == W新 and g["落数"] == 4, g

    核新 = client.get("/api/核废回", params={"窗号": W新}).json()
    assert 核新["窗态"] == "收"
    assert 核新["作废回执有无"] is False
    assert 核新["核对点"] == "通过"

    # —— 邻窗回执禁串：新窗不挂旧窗废回号，废回表只有旧窗那一行 ——
    assert 核新["废回号"] != 核["废回号"]
    全部回 = client.get("/api/列表/作废回执").json()
    assert len(全部回) == 1
    assert 全部回[0]["窗号"] == W旧
    assert all(x["窗号"] != W新 for x in 全部回)

    # —— 缓核对带齐四字段且总核对通过 ——
    k = client.get("/api/缓核对").json()
    assert k["核对位"] == "通过", k
    窗核 = {x["窗号"]: x for x in k["补传窗核对"]}
    assert set(["窗号", "作废回执有无", "窗态", "核对点"]).issubset(窗核[W旧].keys())
    assert 窗核[W旧]["核对点"] == "通过"
    assert 窗核[W新]["窗态"] == "收"
