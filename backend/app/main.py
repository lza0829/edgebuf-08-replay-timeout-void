from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import seed
from app.routers import api
from app.modules.补传超时作废 import 启动扫描器, 停止扫描器

app = FastAPI(title="边缓", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
def _启动():
    seed.初始化库()
    # 服务端超时扫描线程：时钟只取服务端毫秒，与页面倒计时无关。
    启动扫描器()


@app.on_event("shutdown")
def _停扫():
    停止扫描器()


app.include_router(api)
