"""人工审批接口。

- ``GET /api/approvals/pending``：工作台拉取待审批列表；
- ``POST /api/approvals/{thread_id}/resume``：提交批准 / 拒绝决定并恢复挂起的图。
"""

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from langchain_core.messages import AIMessage, AnyMessage
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import AppError
from app.core.observability import build_trace_config
from app.services.approvals import decide, list_pending

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/approvals", tags=["Approvals"])


class ApprovalItem(BaseModel):
    """待审批工单的对外视图。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    thread_id: str
    order_id: str | None = None
    platform: str | None = None
    intent: str | None = None
    risk_score: float
    reason: str
    draft_reply: str | None = None
    status: str
    created_at: datetime


class ApprovalDecision(BaseModel):
    """人工审批决定。``edited_reply`` 非空时优先作为最终回复。"""

    approved: bool
    edited_reply: str | None = Field(default=None, max_length=4000)
    comment: str | None = Field(default=None, max_length=1000)
    reviewer: str | None = Field(default=None, max_length=64)


class ResumeResponse(BaseModel):
    thread_id: str
    status: str
    approved: bool
    reply: str


def _last_ai_text(messages: list[AnyMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, AIMessage) and isinstance(message.content, str):
            if message.content.strip():
                return message.content
    return ""


@router.get("/pending", response_model=list[ApprovalItem])
async def get_pending_approvals(
    limit: int = 50, db: AsyncSession = Depends(get_db)
) -> list[ApprovalItem]:
    records = await list_pending(db, limit=min(limit, 200))
    return [ApprovalItem.model_validate(record) for record in records]


@router.post("/{thread_id}/resume", response_model=ResumeResponse)
async def resume_approval(
    thread_id: str,
    decision: ApprovalDecision,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ResumeResponse:
    graph = getattr(request.app.state, "graph", None)
    if graph is None or getattr(graph, "checkpointer", None) is None:
        raise AppError(
            "hitl_unavailable",
            "当前服务未启用 Checkpointer，无法恢复挂起的审批。",
            status_code=503,
        )

    config = {
        "configurable": {"thread_id": thread_id},
        **build_trace_config(
            name="approval_resume",
            trace_id=getattr(request.state, "trace_id", None),
            session_id=thread_id,
            metadata={
                "approved": decision.approved,
                "reviewer": decision.reviewer,
            },
            tags=["approval"],
        ),
    }
    snapshot = await graph.aget_state(config)
    if not snapshot.values:
        raise AppError("approval_not_found", "未找到该会话。", status_code=404)
    if "human_approval" not in tuple(snapshot.next or ()):
        raise AppError(
            "approval_not_pending", "该会话当前没有等待审批的请求。", status_code=409
        )

    payload: dict[str, Any] = {
        "approved": decision.approved,
        "edited_reply": decision.edited_reply,
        "comment": decision.comment,
    }
    try:
        result = await graph.ainvoke(
            Command(update={"approval_decision": payload}, resume=True), config=config
        )
    except Exception:
        logger.exception("恢复审批图执行失败: thread_id=%s", thread_id)
        raise AppError(
            "approval_resume_failed", "恢复图执行失败，请稍后重试。", status_code=503
        ) from None

    try:
        await decide(
            db,
            thread_id=thread_id,
            approved=decision.approved,
            comment=decision.comment,
            reviewer=decision.reviewer,
        )
    except Exception:
        # 工单状态落库失败不应影响已经完成的图恢复
        logger.warning("审批工单状态更新失败: thread_id=%s", thread_id)

    return ResumeResponse(
        thread_id=thread_id,
        status="approved" if decision.approved else "rejected",
        approved=decision.approved,
        reply=_last_ai_text(result.get("messages", [])),
    )
