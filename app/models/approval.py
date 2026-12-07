"""人工审批工单模型。

高危工单（风险分超阈值 / 大额退款 / 合规护栏连续不通过）在图中被
``interrupt_before=["human_approval"]`` 挂起后，落一条待审批记录，
供人工工作台查询与处理。
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Float, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ApprovalStatus(StrEnum):
    """工单状态。"""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalRequest(Base):
    """待人工确认的工单。

    ``thread_id`` 即 LangGraph 的会话线程号；同一线程在挂起期间只保留一条
    pending 记录，重复请求走更新而不是重复插入。
    """

    __tablename__ = "approval_requests"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    order_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    intent: Mapped[str | None] = mapped_column(String(32), nullable=True)
    risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    # 触发原因与待发送草稿，供人工审核时参考
    reason: Mapped[str] = mapped_column(Text)
    draft_reply: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(
        String(16), default=ApprovalStatus.PENDING.value, index=True
    )
    decision_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
