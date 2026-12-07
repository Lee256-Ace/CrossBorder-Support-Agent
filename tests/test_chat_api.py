"""POST /api/chat 接口测试（ASGI 进程内 HTTP）。

不访问真实 LLM：Router 用假分类，Order 节点用假模型替换。
"""

import httpx
import pytest
from langchain_core.messages import AIMessage

import app.agents.order_agent as order_agent_module
from app.agents import router as router_module
from app.agents.router import RouterDecision
from app.agents.state import Intent
from app.main import app as fastapi_app


class FakeToolCallingLLM:
    """只实现 Order 节点用到的 bind_tools / ainvoke。"""

    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)
        self.bound_tool_names: list[str] = []

    def bind_tools(self, tools):
        self.bound_tool_names = [tool.name for tool in tools]
        return self

    async def ainvoke(self, messages):
        return self._responses.pop(0)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _payload(**overrides):
    data = {
        "platform": "shopify",
        "order_id": "SHP-9021",
        "message": "我想修改收货地址",
        "buyer_email_suffix": "alex",
    }
    data.update(overrides)
    return data


async def test_chat_success_returns_reply_and_metadata(client, monkeypatch):
    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.ADDRESS_CHANGE, risk_score=0.0
        )

    fake_llm = FakeToolCallingLLM([AIMessage(content="收货地址已更新。")])
    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake_llm)

    response = await client.post("/api/chat", json=_payload())

    assert response.status_code == 200
    body = response.json()
    assert body.pop("conversation_id")  # 未传则由服务端生成
    assert body == {
        "reply": "收货地址已更新。",
        "order_id": "SHP-9021",
        "intent": "address_change",
        "is_verified": True,
        "status": "completed",
        "approval_id": None,
        "approval_reason": None,
    }
    assert "update_shipping_address" in fake_llm.bound_tool_names


async def test_chat_rejects_wrong_identity(client, monkeypatch):
    async def forbidden_classify(text: str):
        raise AssertionError("核验失败时不应进入 Router")

    monkeypatch.setattr(router_module, "_classify_with_llm", forbidden_classify)

    response = await client.post(
        "/api/chat", json=_payload(buyer_email_suffix="wrong")
    )

    assert response.status_code == 200
    body = response.json()
    assert body["is_verified"] is False
    assert body["intent"] is None
    assert "身份核验未通过" in body["reply"]


async def test_chat_unknown_order_returns_message(client):
    response = await client.post("/api/chat", json=_payload(order_id="NOT-EXIST"))

    assert response.status_code == 200
    body = response.json()
    assert body["is_verified"] is False
    assert body["intent"] is None
    assert "未找到订单" in body["reply"]


async def test_chat_amazon_never_binds_write_tools(client, monkeypatch):
    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.ADDRESS_CHANGE, risk_score=0.0
        )

    fake_llm = FakeToolCallingLLM([AIMessage(content="Amazon 订单需联系官方客服。")])
    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake_llm)

    response = await client.post(
        "/api/chat",
        json=_payload(
            platform="amazon", order_id="AMZ-1001", buyer_email_suffix="1234"
        ),
    )

    assert response.status_code == 200
    assert set(fake_llm.bound_tool_names) == {
        "track_cross_border_shipment",
        "generate_vat_invoice",
    }


async def test_chat_returns_503_when_graph_fails(client, monkeypatch):
    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.ADDRESS_CHANGE, risk_score=0.0
        )

    def broken_get_llm():
        raise RuntimeError("LLM 不可用")

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", broken_get_llm)

    response = await client.post("/api/chat", json=_payload())

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "service_unavailable"
    assert body["message"] == "对话服务暂时不可用，请稍后重试。"
    assert body["trace_id"]
