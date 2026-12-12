from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agents.checkpoint import close_checkpointer, init_checkpointer
from app.agents.graph import build_graph
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.observability import flush_tracing
from app.core.trace import TraceIdMiddleware
from app.routers.approvals import router as approvals_router
from app.routers.chat import router as chat_router
from app.routers.metrics import router as metrics_router
from app.routers.orders import router as orders_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时初始化 Checkpointer 并编译图；数据库不可用时降级为无状态。"""
    configure_logging()
    app.state.graph = build_graph(checkpointer=await init_checkpointer())
    try:
        yield
    finally:
        # 先上报缓冲的追踪数据，再关闭数据库连接；未启用 Langfuse 时为空操作
        flush_tracing()
        await close_checkpointer()


app = FastAPI(title="CrossBorder AI Agent", lifespan=lifespan)
app.add_middleware(TraceIdMiddleware)
register_exception_handlers(app)
app.include_router(orders_router)
app.include_router(chat_router)
app.include_router(approvals_router)
app.include_router(metrics_router)


@app.get("/api/health")
def health():
    return {"ok": True}
