"""Order Action Node 测试。

用轻量假 LLM 验证：身份拦截、按平台动态绑定、工具执行回灌、
异常如实上报、工具轮次上限与图接线。全部不访问真实模型。
"""

import json
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import app.agents.order_agent as order_agent_module
from app.agents import router as router_module
from app.agents.graph import build_graph
from app.agents.order_agent import MAX_TOOL_ROUNDS, order_agent_node
from app.agents.router import RouterDecision
from app.agents.state import Intent, build_initial_state
from app.schemas.unified import OrderStatus, Platform, UnifiedOrder


class FakeToolCallingLLM:
    """只实现 Order 节点用到的 bind_tools / ainvoke 两个方法。"""

    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)
        self.bound_tool_names: list[str] = []

    def bind_tools(self, tools):
        self.bound_tool_names = [tool.name for tool in tools]
        return self

    async def ainvoke(self, messages):
        return self._responses.pop(0)


def _order(platform: Platform, order_id: str) -> UnifiedOrder:
    return UnifiedOrder(
        order_id=order_id,
        platform=platform,
        status=OrderStatus.UNFULFILLED,
        paid_amount=Decimal("89.50"),
        currency="USD",
        items_summary="护眼台灯 * 1",
    )


def _state(
    *,
    verified: bool = True,
    platform: Platform = Platform.SHOPIFY,
    order: UnifiedOrder | None = None,
    text: str = "我要修改收货地址",
):
    return build_initial_state(
        platform=platform,
        is_verified=verified,
        unified_order=order or _order(platform, "SHP-9021"),
        buyer_email_suffix="alex",
        messages=[HumanMessage(content=text)],
    )


def _tool_call(name: str, args: dict, call_id: str = "call-1") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
    )


async def test_unverified_blocks_llm_and_tools(monkeypatch):
    """身份未核验时直接拦截，连 LLM 客户端都不创建。"""

    def forbidden_get_llm():
        raise AssertionError("未核验身份时不应创建 LLM 客户端")

    monkeypatch.setattr(order_agent_module, "get_llm", forbidden_get_llm)

    update = await order_agent_node(_state(verified=False))

    assert "身份核验" in update["messages"][0].content


async def test_verified_request_executes_tool_and_returns_final_message(monkeypatch):
    """正常链路：模型发起工具调用 → 执行 → 结果回灌 → 产出最终回复。"""
    tool_call = _tool_call(
        "update_shipping_address",
        {"order_id": "SHP-9021", "new_address": "500 Market St"},
    )
    final = AIMessage(content="收货地址已更新为 500 Market St。")
    fake = FakeToolCallingLLM([tool_call, final])
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake)

    update = await order_agent_node(_state())

    assert "update_shipping_address" in fake.bound_tool_names
    tool_messages = [m for m in update["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    payload = json.loads(tool_messages[0].content)
    assert payload["ok"] is True
    assert payload["idempotency_key"].startswith("update_shipping_address:SHP-9021:")
    assert update["messages"][-1] is final


async def test_amazon_binding_excludes_order_mutation_tools(monkeypatch):
    """Amazon 绑定结果里不能出现改单类工具。"""
    fake = FakeToolCallingLLM([AIMessage(content="已为您查询物流。")])
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake)

    await order_agent_node(
        _state(
            platform=Platform.AMAZON,
            order=_order(Platform.AMAZON, "AMZ-1001"),
            text="我的包裹到哪了？",
        )
    )

    assert set(fake.bound_tool_names) == {
        "track_cross_border_shipment",
        "generate_vat_invoice",
    }


async def test_tool_error_is_reported_not_faked(monkeypatch):
    """工具异常必须回灌 ok=false，模型不能假装成功。"""
    tool_call = _tool_call(
        "update_shipping_address",
        {"order_id": "NOT-EXIST", "new_address": "x"},
        call_id="call-err",
    )
    final = AIMessage(content="操作未完成，未找到该订单。")
    fake = FakeToolCallingLLM([tool_call, final])
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake)

    update = await order_agent_node(_state())

    tool_messages = [m for m in update["messages"] if isinstance(m, ToolMessage)]
    payload = json.loads(tool_messages[0].content)
    assert payload["ok"] is False
    assert "不存在" in payload["error"]


class FailingLLM:
    """模拟模型超时 / 限流等异常。"""

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        raise TimeoutError("Request timed out")


class FlakyLLM:
    """第一轮返回工具调用，第二轮抛超时。"""

    def __init__(self, first: AIMessage):
        self._first = first
        self.calls = 0

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if self.calls == 1:
            return self._first
        raise TimeoutError("Request timed out")


async def test_llm_timeout_degrades_to_fallback(monkeypatch):
    """模型首轮就超时：返回诚实兜底，不抛出异常、不调用工具。"""
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: FailingLLM())

    update = await order_agent_node(_state())

    assert "稍后核实" in update["messages"][-1].content
    assert not any(isinstance(m, ToolMessage) for m in update["messages"])


async def test_llm_timeout_after_tool_keeps_tool_result(monkeypatch):
    """工具已执行后模型超时：保留工具结果，但只给“无法确认结果”的兜底。"""
    tool_call = _tool_call(
        "update_shipping_address",
        {"order_id": "SHP-9021", "new_address": "500 Market St"},
    )
    fake = FlakyLLM(tool_call)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake)

    update = await order_agent_node(_state())

    tool_messages = [m for m in update["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    assert json.loads(tool_messages[0].content)["ok"] is True
    assert "稍后核实" in update["messages"][-1].content
    assert fake.calls == 2


async def test_tool_loop_is_bounded_and_falls_back_to_human(monkeypatch):
    """模型反复请求工具时，达到轮次上限必须转人工。"""
    looping = _tool_call(
        "track_cross_border_shipment", {"order_id": "SHP-9021"}, call_id="call-loop"
    )
    fake = FakeToolCallingLLM([looping for _ in range(MAX_TOOL_ROUNDS)])
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake)

    update = await order_agent_node(_state(text="我的包裹到哪了？"))

    assert "人工" in update["messages"][-1].content


async def test_missing_order_is_rejected(monkeypatch):
    """没有订单上下文时不调用模型，直接要求补充订单号。"""

    def forbidden_get_llm():
        raise AssertionError("缺少订单时不应创建 LLM 客户端")

    monkeypatch.setattr(order_agent_module, "get_llm", forbidden_get_llm)

    state = build_initial_state(platform=Platform.SHOPIFY, is_verified=True)
    update = await order_agent_node(state)

    assert "订单" in update["messages"][0].content


async def test_graph_wires_real_order_agent(monkeypatch):
    """图应把改地址请求路由到真实 Order 节点并完成工具调用。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.ADDRESS_CHANGE, risk_score=0.0
        )

    final = AIMessage(content="地址修改成功。")
    fake_llm = FakeToolCallingLLM([final])
    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: fake_llm)

    result = await build_graph().ainvoke(_state())

    assert result["intent"] == Intent.ADDRESS_CHANGE
    assert "update_shipping_address" in fake_llm.bound_tool_names
    assert result["messages"][-1] is final
