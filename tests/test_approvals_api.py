"""人工审批接口测试（真实 PostgreSQL 事务 + InMemorySaver 图）。"""

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

import app.agents.graph as graph_module
from app.agents.graph import build_graph
from app.agents.state import Intent
from app.core.config import settings
from app.core.database import get_db
from app.main import app as fastapi_app


@pytest.fixture
async def db_session():
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    conn = await engine.connect()
    trans = await conn.begin()
    session = AsyncSession(
        bind=conn,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield session
    finally:
        await session.close()
        await trans.rollback()
        await conn.close()
        await engine.dispose()


@pytest.fixture
def memory_graph():
    original = getattr(fastapi_app.state, "graph", None)
    fastapi_app.state.graph = build_graph(checkpointer=InMemorySaver())
    yield fastapi_app.state.graph
    fastapi_app.state.graph = original


@pytest.fixture
async def client(db_session):
    async def override_get_db():
        yield db_session

    fastapi_app.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    fastapi_app.dependency_overrides.clear()


def _stub_graph_nodes(monkeypatch):
    def router(state):
        return {"language": "zh", "intent": Intent.RETURN, "risk_score": 0.0}

    def order_agent(state):
        return {"messages": [AIMessage(content="您的退款金额为 129.90 美元。")]}

    monkeypatch.setattr(graph_module, "router_node", router)
    monkeypatch.setattr(graph_module, "order_agent_node", order_agent)


async def _create_pending(client) -> dict:
    response = await client.post(
        "/api/chat",
        json={
            "platform": "amazon",
            "order_id": "AMZ-1001",
            "message": "我要退货退款",
            "buyer_email_suffix": "1234",
        },
    )
    assert response.status_code == 200
    return response.json()


async def test_large_refund_chat_returns_pending_approval(
    client, memory_graph, monkeypatch
):
    _stub_graph_nodes(monkeypatch)

    body = await _create_pending(client)

    assert body["status"] == "pending_approval"
    assert body["approval_id"] is not None
    assert "退款金额" in body["approval_reason"]

    pending = (await client.get("/api/approvals/pending")).json()
    item = next(record for record in pending if record["thread_id"] == body["conversation_id"])
    assert "退款" in item["draft_reply"]
    assert item["status"] == "pending"


async def test_resume_approved_sends_edited_reply_and_closes_ticket(
    client, memory_graph, monkeypatch
):
    _stub_graph_nodes(monkeypatch)
    body = await _create_pending(client)
    thread_id = body["conversation_id"]

    response = await client.post(
        f"/api/approvals/{thread_id}/resume",
        json={
            "approved": True,
            "edited_reply": "已批准退款，款项将在 3 个工作日内原路退回。",
            "reviewer": "agent-1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "approved"
    assert "已批准退款" in payload["reply"]

    pending = (await client.get("/api/approvals/pending")).json()
    assert all(record["thread_id"] != thread_id for record in pending)


async def test_resume_unknown_thread_returns_404(client, memory_graph):
    response = await client.post(
        "/api/approvals/no-such-thread/resume", json={"approved": True}
    )

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "approval_not_found"
    assert body["trace_id"]


async def test_resume_when_not_pending_returns_409(client, memory_graph, monkeypatch):
    _stub_graph_nodes(monkeypatch)
    body = await _create_pending(client)
    thread_id = body["conversation_id"]

    # 先批准一次，使图结束；再次恢复应被拒绝
    await client.post(
        f"/api/approvals/{thread_id}/resume",
        json={"approved": True, "edited_reply": "已处理。"},
    )
    response = await client.post(
        f"/api/approvals/{thread_id}/resume", json={"approved": True}
    )

    assert response.status_code == 409
    assert response.json()["code"] == "approval_not_pending"
