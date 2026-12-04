from fastapi import FastAPI

from app.routers.chat import router as chat_router
from app.routers.orders import router as orders_router

app = FastAPI(title="CrossBorder AI Agent")
app.include_router(orders_router)
app.include_router(chat_router)


@app.get("/api/health")
def health():
    return {"ok": True}
