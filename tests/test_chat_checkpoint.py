"""多轮会话与 Checkpointer 接线测试。

用 InMemorySaver 验证 thread_id 复用逻辑，不依赖 PostgreSQL；
真实 AsyncPostgresSaver 的建表与持久化由启动 smoke 覆盖。
"""

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

import app.agents.order_agent as order_agent_module
from app.agents import router as router_module
from app.agents.graph import build_graph
from app.agents.router import RouterDecision
from app.agents.state import Intent
from app.main import app as fastapi_app


class FakeToolCallingLLM:
    """只实现 Order 节点用到的 bind_tools / ainvoke。"""

    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        return self._responses.pop(0)


@pytest.fixture
def memory_graph():
    """把应用图换成带 InMemorySaver 的实例，测试后还原。"""
    original = getattr(fastapi_app.state, "graph", None)
    fastapi_app.state.graph = build_graph(checkpointer=InMemorySaver())
    yield fastapi_app.state.graph
    fastapi_app.state.graph = original


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_second_turn_reuses_verified_identity(client, memory_graph, monkeypatch):
    """同一 conversation_id 的第二轮无需再传邮箱后缀，历史也保留。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.LOGISTICS, risk_score=0.0
        )

    fake_llm = FakeToolCallingLLM(
        [
            AIMessage(content="您的包裹已发出。"),
            AIMessage(content="预计三天内送达。"),
        ]
    )
    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake_llm)

    first = await client.post(
        "/api/chat",
        json={
            "platform": "shopify",
            "order_id": "SHP-9021",
            "message": "我的包裹到哪了？",
            "buyer_email_suffix": "alex",
        },
    )
    assert first.status_code == 200
    assert first.json()["is_verified"] is True
    conversation_id = first.json()["conversation_id"]

    second = await client.post(
        "/api/chat",
        json={
            "platform": "shopify",
            "order_id": "SHP-9021",
            "message": "大概什么时候到？",
            "conversation_id": conversation_id,
        },
    )

    assert second.status_code == 200
    body = second.json()
    assert body["conversation_id"] == conversation_id
    assert body["is_verified"] is True
    assert body["reply"] == "预计三天内送达。"

    snapshot = await memory_graph.aget_state(
        {"configurable": {"thread_id": conversation_id}}
    )
    assert len(snapshot.values["messages"]) == 4  # 两轮：买家 + 客服各两条


async def test_different_conversations_do_not_share_state(client, memory_graph, monkeypatch):
    """不同 conversation_id 互不影响，缺少核验信息的会话不应通过核验。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.LOGISTICS, risk_score=0.0
        )

    fake_llm = FakeToolCallingLLM([AIMessage(content="包裹已发出。")])
    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake_llm)

    first = await client.post(
        "/api/chat",
        json={
            "platform": "shopify",
            "order_id": "SHP-9021",
            "message": "我的包裹到哪了？",
            "buyer_email_suffix": "alex",
        },
    )
    second = await client.post(
        "/api/chat",
        json={
            "platform": "shopify",
            "order_id": "SHP-9021",
            "message": "我的包裹到哪了？",
        },
    )

    assert first.json()["is_verified"] is True
    assert second.json()["is_verified"] is False
