"""审批工单持久化。

同一 ``thread_id`` 在挂起期间只保留一条 pending 记录：重复请求（例如前端轮询）
更新原因与草稿，而不是重复插入。
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.approval import ApprovalRequest, ApprovalStatus

logger = logging.getLogger(__name__)


async def upsert_pending(
    db: AsyncSession,
    *,
    thread_id: str,
    order_id: str | None,
    platform: str | None,
    intent: str | None,
    risk_score: float,
    reason: str,
    draft_reply: str | None,
) -> ApprovalRequest:
    """创建或更新当前线程的 pending 工单。"""
    result = await db.execute(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.thread_id == thread_id,
            ApprovalRequest.status == ApprovalStatus.PENDING.value,
        )
        .order_by(ApprovalRequest.id.desc())
    )
    record = result.scalars().first()

    if record is None:
        record = ApprovalRequest(
            thread_id=thread_id,
            order_id=order_id,
            platform=platform,
            intent=intent,
            risk_score=risk_score,
            reason=reason,
            draft_reply=draft_reply,
            status=ApprovalStatus.PENDING.value,
        )
        db.add(record)
    else:
        record.order_id = order_id
        record.platform = platform
        record.intent = intent
        record.risk_score = risk_score
        record.reason = reason
        record.draft_reply = draft_reply

    await db.commit()
    await db.refresh(record)
    return record


async def list_pending(db: AsyncSession, limit: int = 50) -> list[ApprovalRequest]:
    """按创建时间倒序返回待审批工单。"""
    result = await db.execute(
        select(ApprovalRequest)
        .where(ApprovalRequest.status == ApprovalStatus.PENDING.value)
        .order_by(ApprovalRequest.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def decide(
    db: AsyncSession,
    *,
    thread_id: str,
    approved: bool,
    comment: str | None = None,
    reviewer: str | None = None,
) -> ApprovalRequest | None:
    """记录人工决定；没有 pending 工单时返回 None（图状态仍会被恢复）。"""
    result = await db.execute(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.thread_id == thread_id,
            ApprovalRequest.status == ApprovalStatus.PENDING.value,
        )
        .order_by(ApprovalRequest.id.desc())
    )
    record = result.scalars().first()
    if record is None:
        return None

    record.status = (
        ApprovalStatus.APPROVED.value if approved else ApprovalStatus.REJECTED.value
    )
    record.decision_comment = comment
    record.reviewer = reviewer
    record.decided_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(record)
    return record
