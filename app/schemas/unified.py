"""跨平台统一数据模型（Canonical Data Model）。

Amazon / Shopify / Shopee / TikTok 的订单、消息、物流字段结构各不相同。
适配器层（后续的 app/adapters/）负责把各平台原始数据结构转换成这里的统一模型，
使上层业务服务、LangGraph 节点与 Guardrails 只需面向一套契约编程。
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

# 金额统一用 Decimal 参与计算（避免浮点误差导致算账错误），
# 但序列化到 JSON 时输出为数字，保持 API 契约中 amount 是 number 而不是字符串。
MoneyOut = Annotated[Decimal, PlainSerializer(lambda v: float(v), return_type=float)]


class Platform(StrEnum):
    """平台标识，取值与 orders.platform 字段保持一致。"""

    AMAZON = "amazon"
    SHOPIFY = "shopify"
    SHOPEE = "shopee"
    TIKTOK = "tiktok"


class OrderStatus(StrEnum):
    """跨平台订单状态。适配器负责把各平台私有状态映射到这里。"""

    PENDING = "pending"
    PAID = "paid"
    UNFULFILLED = "unfulfilled"
    FULFILLED = "fulfilled"
    SHIPPED = "shipped"
    IN_TRANSIT = "in_transit"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


class FulfillmentType(StrEnum):
    """履约方式。Amazon 区分 FBA/FBM，独立站通常为卖家自发货。"""

    FBA = "fba"
    FBM = "fbm"
    MERCHANT = "merchant"


class TaxMode(StrEnum):
    """关税模式。DDP 为包税（卖家承担），DDU 为买家到付。"""

    DDP = "ddp"
    DDU = "ddu"


class MessageRole(StrEnum):
    """消息来源角色。"""

    CUSTOMER = "customer"
    AGENT = "agent"
    SYSTEM = "system"


class ShipmentEvent(BaseModel):
    """跨国物流 / 清关轨迹中的一个节点。"""

    status: str = Field(description="节点状态，如 picked_up / customs_hold / delivered")
    location: str | None = None
    description: str | None = None
    occurred_at: datetime | None = None
    is_customs: bool = False


class UnifiedOrder(BaseModel):
    """跨平台统一订单。

    ``model_config.from_attributes=True`` 允许直接校验 ORM 对象：
        UnifiedOrder.model_validate(order_orm)
    """

    model_config = ConfigDict(from_attributes=True)

    order_id: str
    platform: Platform
    status: OrderStatus
    paid_amount: MoneyOut
    currency: str = "USD"
    items_summary: str = ""
    is_cod: bool = False  # 货到付款标记（Shopee/TikTok 常见，拒收风险高）

    # 以下字段当前 orders 表尚未提供，先预留默认值，供后续扩表与适配器填充
    sku: str | None = None
    tracking_no: str | None = None
    fulfillment_type: FulfillmentType | None = None
    tax_mode: TaxMode | None = None
    shipment_events: list[ShipmentEvent] = Field(default_factory=list)

    # 仅用于买家身份核验，禁止直接返回给前端
    customer_email_suffix: str | None = None

    created_at: datetime | None = None


class UnifiedMessage(BaseModel):
    """跨平台统一会话消息。"""

    platform: Platform
    content: str
    order_id: str | None = None
    role: MessageRole = MessageRole.CUSTOMER
    message_id: str | None = None
    language: str | None = Field(default=None, description="ISO 639-1 语种码，如 en / de / ja")
    created_at: datetime | None = None
