from sqlalchemy import String, Numeric, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime
from app.models.base import Base

class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    platform: Mapped[str] = mapped_column(String(16))
    customer_email_suffix: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    paid_amount: Mapped[float] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    items_summary: Mapped[str] = mapped_column(String(255))

    # 平台适配器产出的统一字段（取值合法性由 schemas.unified 的枚举校验）
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tracking_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # fba / fbm / merchant
    fulfillment_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # ddp / ddu
    tax_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)

    # 统一存 UTC 时刻（PostgreSQL timestamptz），避免多时区场景下的歧义
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )