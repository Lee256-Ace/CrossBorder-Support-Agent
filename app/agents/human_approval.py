"""Human-in-the-loop 审批节点。

图在 ``human_approval`` 节点前用静态断点挂起，此时状态快照已包含
草稿、风险分与审批原因；人工工作台通过
``POST /api/approvals/{thread_id}/resume`` 注入 ``approval_decision``
并恢复执行，本节点负责把人工结论写回对话。
"""

from typing import Any

from langchain_core.messages import AIMessage

from app.agents.state import AgentState

_REJECT_REPLY = "您的请求已转交人工审批，客服专员会尽快处理。"
_APPROVED_NO_DRAFT = "人工客服已确认您的请求，我们会尽快继续处理。"


def _last_ai_text(state: AgentState) -> str:
    for message in reversed(state.get("messages", [])):
        if isinstance(message, AIMessage) and isinstance(message.content, str):
            if message.content.strip():
                return message.content
    return ""


def human_approval_node(state: AgentState) -> dict[str, Any]:
    """根据人工决定收口：批准则发送（可用人工修改稿），拒绝则转人工跟进。"""
    decision = state.get("approval_decision") or {}
    approved = bool(decision.get("approved"))
    edited_reply = str(decision.get("edited_reply") or "").strip()

    if approved:
        updates: dict[str, Any] = {
            "approval_status": "approved",
            "approval_required": False,
            "critique": None,
        }
        if edited_reply:
            # 人工修改稿优先于任何自动草稿
            updates["messages"] = [AIMessage(content=edited_reply)]
        elif not _last_ai_text(state):
            updates["messages"] = [AIMessage(content=_APPROVED_NO_DRAFT)]
        return updates

    return {
        "approval_status": "rejected",
        "approval_required": False,
        "messages": [AIMessage(content=_REJECT_REPLY)],
    }
