from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agents.checkpoint import close_checkpointer, init_checkpointer
from app.agents.graph import build_graph
from app.routers.chat import router as chat_router
from app.routers.orders import router as orders_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时初始化 Checkpointer 并编译图；数据库不可用时降级为无状态。"""
    app.state.graph = build_graph(checkpointer=await init_checkpointer())
    try:
        yield
    finally:
        await close_checkpointer()


app = FastAPI(title="CrossBorder AI Agent", lifespan=lifespan)
app.include_router(orders_router)
app.include_router(chat_router)


@app.get("/api/health")
def health():
    return {"ok": True}
