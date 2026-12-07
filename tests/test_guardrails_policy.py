"""护栏节点与人工审批判定测试。"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.guardrails.node as guardrail_node_module
from app.agents.state import Intent, build_initial_state
from app.guardrails.policy import PolicyReview


def _state(draft: str | None = None, **overrides):
    state = build_initial_state(
        platform=overrides.pop("platform", "shopify"),
        order_id=overrides.pop("order_id", "SHP-9021"),
    )
    if draft is not None:
        state["messages"] = [AIMessage(content=draft)]
    state.update(overrides)
    return state


async def test_rule_violation_writes_critique_and_counts_attempt():
    state = _state("请通过 PayPal 付款，邮箱 buyer@example.com")

    update = await guardrail_node_module.guardrail_node(state)

    assert "PayPal" in update["critique"]
    assert update["guardrail_attempts"] == 1
    assert update.get("approval_required") is not True


async def test_policy_rejection_writes_critique(monkeypatch):
    async def reject(draft: str, state_values: dict) -> PolicyReview:
        return PolicyReview(passed=False, critique="Amazon FBA 破损应引导官方客服")

    monkeypatch.setattr(guardrail_node_module, "review_policy", reject)

    update = await guardrail_node_module.guardrail_node(_state("我们会直接补发一件。"))

    assert "官方客服" in update["critique"]


async def test_policy_failure_fails_open(monkeypatch):
    async def broken(draft: str, state_values: dict):
        raise RuntimeError("LLM 不可用")

    monkeypatch.setattr(guardrail_node_module, "review_policy", broken)

    update = await guardrail_node_module.guardrail_node(_state("您的包裹正在清关中。"))

    assert update["critique"] is None
    assert update["approval_required"] is False


async def test_max_attempts_escalates_to_approval():
    state = _state("加微信 abc 领返现", guardrail_attempts=1)

    update = await guardrail_node_module.guardrail_node(state)

    assert update["guardrail_attempts"] == 2
    assert update["approval_required"] is True
    assert update["approval_kind"] == "guardrail"


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"risk_score": 0.8}, "风险分"),
        (
            {"intent": Intent.RETURN, "unified_order": {"paid_amount": 159.0}},
            "退款金额",
        ),
    ],
)
async def test_needs_human_approval_by_risk_and_amount(overrides, expected):
    state = _state(**overrides)

    required, reason = guardrail_node_module.needs_human_approval(state)

    assert required is True
    assert expected in (reason or "")


async def test_needs_human_approval_by_keyword():
    state = _state()
    state["messages"] = [HumanMessage(content="我要发起 A-to-Z 索赔")]

    required, reason = guardrail_node_module.needs_human_approval(state)

    assert required is True
    assert "关键词" in (reason or "")


def test_normal_reply_does_not_need_approval():
    state = _state(risk_score=0.1)

    required, reason = guardrail_node_module.needs_human_approval(state)

    assert required is False
    assert reason is None
