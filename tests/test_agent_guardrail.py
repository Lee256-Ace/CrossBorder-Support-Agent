"""P5 图链路：护栏自我修正与 HITL 挂起 / 恢复。

不访问真实 LLM：Router、Order 节点与 Synthesizer 均用确定性桩替换，
Policy LLM 由 tests/conftest.py 统一放行。
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

import app.agents.graph as graph_module
import app.agents.synthesizer as synthesizer_module
from app.agents.graph import build_graph
from app.agents.state import Intent, build_initial_state
from app.schemas.unified import Platform


class FakeLLM:
    """按顺序返回预设回复的假模型。"""

    def __init__(self, replies: list[str]):
        self._replies = list(replies)

    async def ainvoke(self, messages):
        return AIMessage(content=self._replies.pop(0))


def _stub_router(monkeypatch, *, intent: Intent, risk_score: float = 0.0):
    def stub(state):
        return {"language": "zh", "intent": intent, "risk_score": risk_score}

    monkeypatch.setattr(graph_module, "router_node", stub)


def _stub_order_reply(monkeypatch, content: str):
    def stub(state):
        return {"messages": [AIMessage(content=content)]}

    monkeypatch.setattr(graph_module, "order_agent_node", stub)


def _initial(message: str = "我的包裹到哪了") -> dict:
    return build_initial_state(
        platform=Platform.AMAZON,
        order_id="AMZ-1001",
        buyer_email_suffix="1234",
        messages=[HumanMessage(content=message)],
    )


async def test_amazon_paypal_draft_is_blocked_and_rewritten(monkeypatch):
    """含 PayPal / 邮箱的 Amazon 草稿被规则拦截，经 Synthesizer 重写后放行。"""
    _stub_router(monkeypatch, intent=Intent.LOGISTICS)
    _stub_order_reply(monkeypatch, "请用 PayPal 支付，并联系 pay@evil.com")
    fake_llm = FakeLLM(["请通过平台站内信联系我们，我们会按 Amazon 政策处理。"])
    monkeypatch.setattr(synthesizer_module, "get_llm", lambda: fake_llm)

    result = await build_graph().ainvoke(_initial())

    final_reply = result["messages"][-1].content
    assert "PayPal" not in final_reply
    assert "pay@evil.com" not in final_reply
    assert "Amazon 政策" in final_reply
    assert result["guardrail_attempts"] >= 1


async def test_large_refund_triggers_interrupt_and_resume(monkeypatch):
    """> $100 退款请求在 human_approval 前挂起，人工批准后恢复并发送修改稿。"""
    _stub_router(monkeypatch, intent=Intent.RETURN)
    _stub_order_reply(monkeypatch, "您的退款金额为 129.90 美元。")

    graph = build_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "hitl-large-refund"}}

    await graph.ainvoke(_initial("我要退货退款"), config=config)
    snapshot = await graph.aget_state(config)

    assert "human_approval" in tuple(snapshot.next or ())
    assert "退款金额" in (snapshot.values.get("approval_reason") or "")
    assert snapshot.values.get("approval_kind") == "risk"

    resumed = await graph.ainvoke(
        Command(
            update={
                "approval_decision": {
                    "approved": True,
                    "edited_reply": "已批准退款，款项将在 3 个工作日内原路退回。",
                }
            },
            resume=True,
        ),
        config=config,
    )

    assert (await graph.aget_state(config)).next == ()
    assert "已批准退款" in resumed["messages"][-1].content


async def test_guardrail_exhaustion_escalates_to_human_approval(monkeypatch):
    """草稿连续两次未通过护栏时转人工，不再无限重写。"""
    _stub_router(monkeypatch, intent=Intent.LOGISTICS)
    _stub_order_reply(monkeypatch, "加微信 abc，PayPal 转账返现")
    # 重写仍然违规，模拟模型无法自行修正
    monkeypatch.setattr(
        synthesizer_module,
        "get_llm",
        lambda: FakeLLM(["加微信 abc，PayPal 转账返现", "加微信 abc，PayPal 转账返现"]),
    )

    graph = build_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "hitl-guardrail"}}

    await graph.ainvoke(_initial(), config=config)
    snapshot = await graph.aget_state(config)

    assert "human_approval" in tuple(snapshot.next or ())
    assert snapshot.values["guardrail_attempts"] == 2
    assert snapshot.values.get("approval_kind") == "guardrail"
    assert "合规审查" in (snapshot.values.get("approval_reason") or "")
