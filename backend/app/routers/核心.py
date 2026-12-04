from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.db import 连接
from app.modules import 边缓栈, 补传超时作废

api = APIRouter()


class 灌入体(BaseModel):
    条数: int = Field(default=3, ge=1, le=16)
    环号: str = "环-节甲"


class 水位体(BaseModel):
    环号: str = "环-节甲"
    到序: int | None = None


class 溢策体(BaseModel):
    策略: str
    环号: str = "环-节甲"


class 窗体(BaseModel):
    环号: str = "环-节甲"
    窗号: str = ""
    超时毫秒: int | None = Field(default=None, ge=1, le=86_400_000)


class 续冲体(BaseModel):
    窗号: str = ""
    环号: str = "环-节甲"


class 料袋体(BaseModel):
    袋名: str


def _run(fn, *a, **k):
    c = 连接()
    try:
        return fn(c, *a, **k)
    except 边缓栈.边缓异常 as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        c.close()


@api.get("/api/情览")
def 情览():
    return _run(边缓栈.情览)


@api.post("/api/清场归零")
def 清场归零():
    return _run(边缓栈.清场归零)


@api.post("/api/灌一撮帧")
def 灌一撮帧(body: 灌入体):
    return _run(边缓栈.灌一撮帧, body.条数, body.环号)


@api.post("/api/钉确认水位")
def 钉确认水位(body: 水位体):
    return _run(边缓栈.钉确认水位, body.环号, body.到序)


@api.post("/api/改溢策")
def 改溢策(body: 溢策体):
    return _run(边缓栈.改溢策, body.策略, body.环号)


@api.post("/api/压满溢弃")
def 压满溢弃(body: 窗体):
    return _run(边缓栈.压满溢弃, body.环号)


@api.post("/api/开补传窗")
def 开补传窗(body: 窗体):
    return _run(边缓栈.开补传窗, body.环号, body.超时毫秒)


@api.post("/api/续冲旧窗")
def 续冲旧窗(body: 续冲体):
    # 续冲入口与新开窗入口拆开：必须显式带旧窗号，闸内失败闭合。
    return _run(补传超时作废.续冲窗, body.窗号, body.环号)


@api.post("/api/冲补一截")
def 冲补一截(body: 窗体):
    return _run(边缓栈.冲补一截, body.窗号, body.环号)


@api.post("/api/超时扫描一轮")
def 超时扫描一轮():
    return _run(补传超时作废.扫一轮)


@api.get("/api/核废回")
def 核废回(窗号: str = ""):
    if not 窗号:
        return _run(补传超时作废.全窗核对)
    return _run(补传超时作废.核废回, 窗号)


@api.post("/api/拉起废回")
def 拉起废回():
    return _run(补传超时作废.拉起恢复)


@api.post("/api/导入料袋")
def 导入料袋(body: 料袋体):
    return _run(补传超时作废.导入料袋, body.袋名)


@api.post("/api/半截清缓")
def 半截清缓(body: 窗体):
    return _run(边缓栈.半截清缓, body.环号)


@api.get("/api/缓核对")
def 缓核对():
    return _run(边缓栈.缓核对)


@api.get("/api/列表/{name}")
def 列表(name: str):
    return _run(边缓栈.列表, name)
