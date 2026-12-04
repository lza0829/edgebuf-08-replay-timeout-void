# -*- coding: utf-8 -*-
"""题 08 验收三：test_半截废回禁假开

料袋 fixtures/料袋/replay_void_leak（半写袋）与 replay_void_ok（正常袋）分键。

- 半写废回（有效=0 残卷、关键字段缺失）拉起前：不得当有效回执，
  核废回核对点未过，续冲失败闭合（错码 作废回执空 / 半截废回），绝不假绿；
- 拉起恢复后：半截回执就地补齐为唯一有效「废回-…」，窗态收口（非开），
  续冲仍红且废回号不变；重复拉起幂等（一窗一行）；
- 纯「窗废 + 回执行整条缺失」直接判错码 作废回执空，恢复凭轨戳补落；
- ok/leak 两袋同库导入时分键不串，ok 袋自洽通过。

运行：
  /workspace/.venv/bin/python -m pytest backend/tests/test_半截废回禁假开.py -v
"""
from __future__ import annotations

import json
import sys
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
from app import seed  # noqa: E402
import app.db as dbmod  # noqa: E402
from app.modules import 补传超时作废 as 废回  # noqa: E402

料袋根 = REPO / "fixtures" / "料袋"
if not 料袋根.is_dir():
    料袋根 = Path("/workspace/fixtures/料袋")
LEAK袋 = 料袋根 / "replay_void_leak"
OK袋 = 料袋根 / "replay_void_ok"
LEAK_W = "窗-leak-bag-01"
LEAK_H = "废回-leakhalf01"
OK_W = "窗-ok-bag-01"
OK_H = "废回-okbag01"
MISS_W = "窗-missing-01"
MISS_H = "废回-missing01"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "数据目录", tmp_path)
    monkeypatch.setattr(dbmod, "库路径", tmp_path / "边缓.db")
    with TestClient(app) as c:
        assert c.post("/api/清场归零").status_code == 200
        yield c


def _库连接():
    return dbmod.连接()


def test_半写袋头与残文_80ms分键():
    头 = json.loads((LEAK袋 / "袋头.json").read_text(encoding="utf-8"))
    assert 头["料袋键"] == "replay_void_leak"
    assert 头["超时毫秒"] == 80
    assert 头["回执前缀"] == "废回"
    残文 = (LEAK袋 / "残文" / "废回-leakhalf01.tmp").read_text(encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        json.loads(残文)  # 截断的半写残文确实不是合法 JSON
    ok头 = json.loads((OK袋 / "袋头.json").read_text(encoding="utf-8"))
    assert ok头["料袋键"] == "replay_void_ok"
    assert ok头["料袋键"] != 头["料袋键"]


def test_HTTP导入料袋_提交落库_核废回可见半截(client):
    # 回归：/api/导入料袋 走 _run（只关连接、不代提交），导入函数必须自行
    # commit；否则接口 200 返回报告，窗轨/残卷却随连接关闭回滚（活体 E2E 抓出）。
    r = client.post("/api/导入料袋", json={"袋名": "replay_void_leak"})
    assert r.status_code == 200, r.text
    assert r.json()["料袋键"] == "replay_void_leak"

    k = client.get("/api/核废回", params={"窗号": LEAK_W}).json()
    assert k["窗号"] == LEAK_W
    assert k["作废回执有无"] is False, "半截残卷不得被当作有效废回"
    assert k["核对点"] == "未过"
    assert k["废回号"] == LEAK_H, "轨戳号仍可读出，供后续拉起同号修复"

    行 = [x for x in client.get("/api/列表/作废回执").json() if x["窗号"] == LEAK_W]
    assert len(行) == 1 and 行[0]["回执号"] == LEAK_H and 行[0]["有效"] == 0


def test_半写拉起前_禁假有效_续冲红(client):
    c = _库连接()
    try:
        报 = 废回.导入料袋(c, str(LEAK袋))
        c.commit()
    finally:
        c.close()
    assert 报["料袋键"] == "replay_void_leak"
    assert LEAK_H in 报["回执号"]
    assert any(x["文件"].endswith(".tmp") and x["半截"] for x in 报["残文"])

    c = _库连接()
    try:
        残行 = c.execute("SELECT * FROM 作废回执 WHERE 回执号=?", (LEAK_H,)).fetchone()
        assert 残行 is not None and 残行["有效"] == 0
        k = 废回.核废回(c, LEAK_W)
        assert k["作废回执有无"] is False, "半截残卷不得被当作有效废回"
        assert k["核对点"] == "未过"
        assert any("半截" in p for p in k["问题"])

        # 直连续冲：必须抛失败闭合异常，而不是返回绿
        with pytest.raises(废回.作废拒绝) as ei:
            废回.续冲窗(c, LEAK_W)
        assert ei.value.错码 in (废回.错码_回执空, 废回.错码_半截)
        assert ei.value.窗号 == LEAK_W
    finally:
        c.close()

    # 对外 HTTP 同样 400 红，错码可见
    r = client.post("/api/续冲旧窗", json={"窗号": LEAK_W})
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert ("作废回执空" in detail) or ("半截废回" in detail)
    assert LEAK_H in detail or LEAK_W in detail


def test_拉起恢复后_窗态收口_续冲仍红同号_幂等(client):
    c = _库连接()
    try:
        废回.导入料袋(c, str(LEAK袋))
        c.commit()
    finally:
        c.close()

    r = client.post("/api/拉起废回")
    assert r.status_code == 200, r.text
    报 = r.json()
    assert any(x.get("窗号") == LEAK_W for x in 报["修复"]), 报

    k = client.get("/api/核废回", params={"窗号": LEAK_W}).json()
    assert k["核对点"] == "通过", k
    assert k["作废回执有无"] is True
    assert k["废回号"] == LEAK_H, "就地补齐，回执号不得换新当家"
    assert k["窗态"] == "废", "拉起后窗态必须已收口（不得仍是开）"
    assert k["作废时"], "半写缺失的作废时已补齐"
    assert k["残卷数"] == 0

    # 续冲不得假绿：仍 400，且报出同一个废回号
    rr = client.post("/api/续冲旧窗", json={"窗号": LEAK_W})
    assert rr.status_code == 400, rr.text
    d = rr.json()["detail"]
    assert "补传超时作废" in d and LEAK_H in d

    # 幂等：再拉起一次，不新增回执行
    r2 = client.post("/api/拉起废回")
    assert r2.status_code == 200
    行 = [x for x in client.get("/api/列表/作废回执").json() if x["窗号"] == LEAK_W]
    assert len(行) == 1
    assert 行[0]["回执号"] == LEAK_H and 行[0]["有效"] == 1

    # 等价「进程重启拉起」：seed.初始化库 内含拉起恢复，结论不变
    seed.初始化库()
    k2 = client.get("/api/核废回", params={"窗号": LEAK_W}).json()
    assert k2["核对点"] == "通过" and k2["废回号"] == LEAK_H and k2["窗态"] == "废"
    rr2 = client.post("/api/续冲旧窗", json={"窗号": LEAK_W})
    assert rr2.status_code == 400 and LEAK_H in rr2.json()["detail"]


def test_纯回执空_错码_作废回执空_补落(client):
    c = _库连接()
    try:
        c.execute(
            "INSERT INTO 补传轨(窗号,环号,起序,止序,态,开时,超时毫秒,开戳ms,到期戳ms,"
            "作废时,作废戳ms,作废回执号) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (MISS_W, "环-节甲", 1, 2, "废", "2026-12-04T00:00:00Z", 80,
             1796342400000, 1796342400080, "2026-12-04T00:00:00.080Z",
             1796342400080, MISS_H),
        )
        c.commit()
        with pytest.raises(废回.作废拒绝) as ei:
            废回.续冲窗(c, MISS_W)
        assert ei.value.错码 == 废回.错码_回执空
    finally:
        c.close()

    r = client.post("/api/续冲旧窗", json={"窗号": MISS_W})
    assert r.status_code == 400
    assert "作废回执空" in r.json()["detail"]

    # 拉起凭轨戳号补落唯一回执（不新造号）
    assert client.post("/api/拉起废回").status_code == 200
    k = client.get("/api/核废回", params={"窗号": MISS_W}).json()
    assert k["核对点"] == "通过" and k["作废回执有无"] is True
    assert k["废回号"] == MISS_H
    行 = [x for x in client.get("/api/列表/作废回执").json() if x["窗号"] == MISS_W]
    assert len(行) == 1 and 行[0]["回执号"] == MISS_H


def test_ok袋与leak袋同库_分键不串_ok自洽(client):
    c = _库连接()
    try:
        ro = 废回.导入料袋(c, str(OK袋))
        rl = 废回.导入料袋(c, str(LEAK袋))
        c.commit()
        assert ro["料袋键"] == "replay_void_ok"
        assert rl["料袋键"] == "replay_void_leak"

        ko = 废回.核废回(c, OK_W)
        kl = 废回.核废回(c, LEAK_W)
        assert ko["核对点"] == "通过"
        assert ko["废回号"] == OK_H and ko["窗态"] == "废" and ko["作废回执有无"]
        assert kl["作废回执有无"] is False and kl["核对点"] == "未过"

        行 = c.execute(
            "SELECT 窗号,回执号,袋键,有效 FROM 作废回执 ORDER BY 窗号"
        ).fetchall()
        assert (OK_W, OK_H, "replay_void_ok", 1) in [tuple(r) for r in 行]
        assert (LEAK_W, LEAK_H, "replay_void_leak", 0) in [tuple(r) for r in 行]
        # 邻袋/邻窗禁串：窗号与袋键绑定，不得交叉
        assert not any(r["窗号"] == OK_W and r["袋键"] == "replay_void_leak" for r in 行)
        assert not any(r["窗号"] == LEAK_W and r["袋键"] == "replay_void_ok" for r in 行)
    finally:
        c.close()

    # 缓核对把两窗字段都列出来，leak 未恢复前总核对位未过
    k = client.get("/api/缓核对").json()
    窗核 = {x["窗号"]: x for x in k["补传窗核对"]}
    assert 窗核[OK_W]["核对点"] == "通过"
    assert 窗核[LEAK_W]["核对点"] == "未过"
