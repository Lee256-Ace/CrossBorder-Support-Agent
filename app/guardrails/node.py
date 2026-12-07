"""护栏节点与人工审批判定。

``guardrail_node`` 位于 Response Synthesizer 之后，是所有对外回复的唯一出口：

1. 规则层扫描草稿，命中即写 ``critique``；
2. 规则通过后交给 Policy LLM 审查，不通过同样写 ``critique``；
3. 未通过且未超过重试上限 → 条件边回到 Synthesizer 重写；
4. 超过上限或命中人工审批条件 → 转 ``human_approval`` 挂起。
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.agents.state import AgentState, Intent
from app.core.config import settings
from app.guardrails.policy import review_policy
from app.guardrails.rules import format_critique, scan

logger = logging.getLogger(__name__)

# 转人工的升级冲突 / 理赔关键词
_APPROVAL_KEYWORDS = (
    "a-to-z",
    "a to z",
    "atoz",
    "索赔",
    "理赔",
    "破损赔偿",
    "破损理赔",
    "damaged item",
    "broken item",
    "起诉",
    "律师",
    "chargeback",
)


def last_ai_text(state: AgentState) -> str:
    """取最近一条有文本的 AI 消息作为待审查草稿。"""
    for message in reversed(state.get("messages", [])):
        if isinstance(message, AIMessage) and isinstance(message.content, str):
            if message.content.strip():
                return message.content
    return ""


def _last_customer_text(state: AgentState) -> str:
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage) and isinstance(message.content, str):
            return message.content.lower()
    return ""


def needs_human_approval(state: AgentState) -> tuple[bool, str | None]:
    """按风险分 / 退款金额 / 理赔关键词判断是否需要人工审批。"""
    risk_score = float(state.get("risk_score") or 0.0)
    if risk_score >= settings.HUMAN_APPROVAL_RISK_THRESHOLD:
        return True, f"客诉风险分 {risk_score:.2f} 达到阈值，需人工确认回复"

    order = state.get("unified_order") or {}
    amount = float(order.get("paid_amount") or 0.0)
    if (
        state.get("intent") == Intent.RETURN
        and amount > settings.HUMAN_APPROVAL_AMOUNT_THRESHOLD
    ):
        return True, f"退款金额 {amount:.2f} 超过阈值，需人工审批"

    text = _last_customer_text(state)
    for keyword in _APPROVAL_KEYWORDS:
        if keyword in text:
            return True, f"买家消息命中高风险关键词「{keyword}」，需人工介入"

    return False, None


async def guardrail_node(state: AgentState) -> dict[str, Any]:
    """规则 + Policy LLM 双重审查，并给出重试 / 转人工决策。"""
    draft = last_ai_text(state)
    if not draft:
        return {"critique": None}

    violations = scan(draft)
    critique = format_critique(violations) if violations else ""

    if not critique:
        try:
            review = await review_policy(draft, state)
        except Exception as exc:  # LLM 故障时 fail-open，规则层已通过
            logger.warning("Policy LLM 审查失败，按规则结果放行: %s", exc)
            review = None
        if review is not None and not review.passed:
            critique = review.critique or "Policy LLM 判定回复不符合平台售后权责"

    attempts = int(state.get("guardrail_attempts") or 0)

    if critique:
        attempts += 1
        updates: dict[str, Any] = {
            "critique": critique,
            "guardrail_attempts": attempts,
        }
        if attempts >= settings.GUARDRAIL_MAX_ATTEMPTS:
            updates.update(
                {
                    "approval_required": True,
                    "approval_kind": "guardrail",
                    "approval_reason": f"回复连续 {attempts} 次未通过合规审查：{critique}",
                }
            )
        return updates

    required, reason = needs_human_approval(state)
    return {
        "critique": None,
        "guardrail_attempts": attempts,
        "approval_required": required,
        "approval_reason": reason,
        "approval_kind": "risk" if required else None,
    }


def route_after_guardrail(state: AgentState) -> str:
    """条件边：重写 / 转人工 / 结束。"""
    if state.get("critique"):
        attempts = int(state.get("guardrail_attempts") or 0)
        if attempts >= settings.GUARDRAIL_MAX_ATTEMPTS:
            return "human_approval"
        return "retry"

    if state.get("approval_required") and state.get("approval_status") != "approved":
        return "human_approval"

    return "end"
