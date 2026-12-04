"""Response Synthesizer 节点测试。

覆盖：语种一致透传、跨语种改写、LLM 失败降级、空回复降级、
无草稿不产出，以及图把业务分支接到 Synthesizer 的接线。
全部不访问真实模型。
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.agents.synthesizer as synthesizer_module
from app.agents import graph as graph_module
from app.agents import router as router_module
from app.agents.router import RouterDecision
from app.agents.state import Intent, build_initial_state
from app.agents.synthesizer import response_synthesizer_node
from app.schemas.unified import Platform


class FakeLLM:
    """只实现 Synthesizer 用到的 ainvoke。"""

    def __init__(self, reply: str):
        self._reply = reply

    async def ainvoke(self, messages):
        return AIMessage(content=self._reply)


def _state(*, language: str, draft: str):
    state = build_initial_state(
        platform=Platform.SHOPIFY,
        order_id="SHP-9021",
        messages=[HumanMessage(content="hello")],
    )
    state["language"] = language
    state["messages"] = [*state["messages"], AIMessage(content=draft)]
    return state


async def test_same_language_passes_through_without_llm(monkeypatch):
    """草稿语种与买家语种一致时直接透传，不创建 LLM 客户端。"""

    def forbidden_get_llm():
        raise AssertionError("语种一致时不应调用 LLM")

    monkeypatch.setattr(synthesizer_module, "get_llm", forbidden_get_llm)

    update = await response_synthesizer_node(
        _state(language="zh", draft="收货地址已更新。")
    )

    assert update == {}


async def test_mismatched_language_is_rewritten(monkeypatch):
    """草稿语种与买家语种不一致时产出改写后的最终回复。"""
    fake = FakeLLM("Your shipping address has been updated.")
    monkeypatch.setattr(synthesizer_module, "get_llm", lambda: fake)

    update = await response_synthesizer_node(
        _state(language="en", draft="收货地址已更新。")
    )

    assert len(update["messages"]) == 1
    assert update["messages"][0].content == "Your shipping address has been updated."


async def test_llm_failure_keeps_draft(monkeypatch):
    """改写失败时不能抛错打断主链路，保持零消息更新以沿用草稿。"""

    def broken_get_llm():
        raise RuntimeError("LLM 不可用")

    monkeypatch.setattr(synthesizer_module, "get_llm", broken_get_llm)

    update = await response_synthesizer_node(
        _state(language="en", draft="收货地址已更新。")
    )

    assert update == {}


async def test_empty_rewrite_keeps_draft(monkeypatch):
    """模型返回空白时视为无有效改写，沿用草稿。"""
    monkeypatch.setattr(synthesizer_module, "get_llm", lambda: FakeLLM("   "))

    update = await response_synthesizer_node(
        _state(language="en", draft="收货地址已更新。")
    )

    assert update == {}


async def test_no_draft_produces_nothing():
    """上游没有任何 AI 文本时不应凭空生成消息。"""
    state = build_initial_state(
        platform=Platform.SHOPIFY,
        order_id="SHP-9021",
        messages=[HumanMessage(content="hello")],
    )
    state["language"] = "en"

    assert await response_synthesizer_node(state) == {}


async def test_graph_routes_business_branches_through_synthesizer(monkeypatch):
    """图应把 Order 分支的草稿交给 Synthesizer 产出最终回复。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="en", intent=Intent.LOGISTICS, risk_score=0.0
        )

    def stub_verify(state):
        return {"is_verified": True}

    def stub_order_agent(state):
        return {"messages": [AIMessage(content="您的包裹正在清关。")]}

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(graph_module, "verify_identity_node", stub_verify)
    monkeypatch.setattr(graph_module, "order_agent_node", stub_order_agent)
    monkeypatch.setattr(
        synthesizer_module, "get_llm", lambda: FakeLLM("Your parcel is in customs.")
    )

    initial = build_initial_state(
        platform=Platform.SHOPIFY,
        order_id="SHP-9021",
        buyer_email_suffix="alex",
        messages=[HumanMessage(content="Where is my parcel?")],
    )
    result = await graph_module.build_graph().ainvoke(initial)

    assert result["messages"][-1].content == "Your parcel is in customs."
