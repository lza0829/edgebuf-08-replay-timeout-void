# -*- coding: utf-8 -*-
"""题 08 验收二：test_新窗可绿

- 全新窗（服务端长超时）走「续冲旧窗」专用入口必须绿，落云后窗态收；
- 已收口窗再续冲必须红（不许重复假绿）；
- 旧 80ms 窗作废红之后，另开新窗仍可绿（新窗入口与旧窗续冲互不连坐）；
- 续冲入口与新开窗入口在前端拆开、分色；作废列与窗态列分色且废回号可点验；
- 扫描时钟不得用页面倒计时像素 / 动画帧。

运行：
  /workspace/.venv/bin/python -m pytest backend/tests/test_新窗可绿.py -v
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


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "数据目录", tmp_path)
    monkeypatch.setattr(dbmod, "库路径", tmp_path / "边缓.db")
    with TestClient(app) as c:
        assert c.post("/api/清场归零").status_code == 200
        yield c


def 备段(client: TestClient) -> None:
    client.post("/api/灌一撮帧", json={"条数": 3})
    client.post("/api/钉确认水位", json={"到序": 1})
    client.post("/api/灌一撮帧", json={"条数": 2})


def 等废回(client: TestClient, 窗号: str, 超时: float = 3.0) -> dict:
    t0 = time.monotonic()
    while time.monotonic() - t0 < 超时:
        k = client.get("/api/核废回", params={"窗号": 窗号}).json()
        if k["作废回执有无"]:
            return k
        time.sleep(0.02)
    raise AssertionError(f"等不到废回：{窗号}")


def test_全新窗续冲专用入口绿_收口后再冲红(client):
    备段(client)
    r = client.post("/api/开补传窗", json={"超时毫秒": 60_000})
    assert r.status_code == 200, r.text
    W = r.json()["窗号"]

    # 专用续冲入口（显式窗号）→ 绿
    rg = client.post("/api/续冲旧窗", json={"窗号": W})
    assert rg.status_code == 200, rg.text
    body = rg.json()
    assert body["窗号"] == W and body["落数"] == 4

    k = client.get("/api/核废回", params={"窗号": W}).json()
    assert k["窗态"] == "收"
    assert k["作废回执有无"] is False
    assert k["核对点"] == "通过"

    # 同窗再续冲：窗已收 → 红，绝不二次绿
    again = client.post("/api/续冲旧窗", json={"窗号": W})
    assert again.status_code == 400
    assert "窗已收" in again.json()["detail"]


def test_旧窗红之后_另开新窗才许绿(client):
    头 = json.loads((料袋根 / "replay_void_ok" / "袋头.json").read_text(encoding="utf-8"))
    assert 头["超时毫秒"] == 80

    备段(client)
    W旧 = client.post("/api/开补传窗", json={"超时毫秒": 80}).json()["窗号"]
    核旧 = 等废回(client, W旧)
    assert 核旧["废回号"].startswith("废回-")

    assert client.post("/api/续冲旧窗", json={"窗号": W旧}).status_code == 400

    # 另开新窗（独立入口、独立窗号、长超时）→ 绿
    W新 = client.post("/api/开补传窗", json={"超时毫秒": 60_000}).json()["窗号"]
    assert W新 and W新 != W旧
    rg = client.post("/api/续冲旧窗", json={"窗号": W新})
    assert rg.status_code == 200, rg.text
    assert rg.json()["落数"] == 4

    k新 = client.get("/api/核废回", params={"窗号": W新}).json()
    assert k新["窗态"] == "收" and k新["作废回执有无"] is False
    # 旧窗废回依旧可核、未被新窗顶替
    k旧 = client.get("/api/核废回", params={"窗号": W旧}).json()
    assert k旧["核对点"] == "通过" and k旧["废回号"] == 核旧["废回号"]


def test_扫描一轮接口可手动贯通且不碰正常窗(client):
    备段(client)
    W = client.post("/api/开补传窗", json={"超时毫秒": 60_000}).json()["窗号"]
    r = client.post("/api/超时扫描一轮")
    assert r.status_code == 200, r.text
    assert r.json()["作废数"] == 0
    k = client.get("/api/核废回", params={"窗号": W}).json()
    assert k["窗态"] == "开" and k["作废回执有无"] is False


def test_前端入口拆开_分色_作废列可点验_无像素时钟():
    页 = (REPO / "frontend" / "src" / "pages" / "补传轨.jsx").read_text(encoding="utf-8")
    核对页 = (REPO / "frontend" / "src" / "pages" / "缓核对.jsx").read_text(encoding="utf-8")
    css = (REPO / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")

    # 两个入口拆开：开新窗走 /api/开补传窗；行内续冲走 /api/续冲旧窗
    assert '"/api/开补传窗"' in 页
    assert '"/api/续冲旧窗"' in 页
    assert "/api/核废回" in 页
    assert "开新窗" in 页 and "续冲此窗" in 页
    # 新窗入口用珀色主钮，续冲入口用独立的续冲钮样式（分色）
    assert 'className="珀"' in 页 or "珀" in 页
    assert "续冲钮" in 页
    assert ".续冲钮" in css and ".珀" in css
    # 窗态列三色徽标与作废列废回号分色
    assert ".态徽.开" in css and ".态徽.废" in css and ".态徽.收" in css
    assert ".废回号" in css
    # 废回号同屏且可点验（点击拉核废回）
    assert "核验" in 页 and "核" in 页
    # 缓核对页展示窗级四字段
    assert "补传窗核对" in 核对页 and "作废回执有无" in 核对页
    # 扫描时钟禁止用页面倒计时像素/动画帧：补传轨页不做像素/帧倒计时驱动
    assert "requestAnimationFrame" not in 页
    assert "getBoundingClientRect" not in 页
    # 后端扫描器使用服务端毫秒时钟
    核码 = (BACKEND / "app" / "modules" / "补传超时作废" / "__init__.py").read_text(encoding="utf-8")
    assert "time.time()" in 核码
    assert "requestAnimationFrame" not in 核码
