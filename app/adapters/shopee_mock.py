"""Shopee / TikTok 平台适配器（Mock）。

东南亚社交电商的典型特征：
1. 大量订单为货到付款（COD），拒收风险高；
2. 买家消息常见多语种混合（英 / 马 / 泰 / 中夹杂）；
3. 平台只允许卖家查询与回复，不允许 AI 直接改单退款。
"""

from decimal import Decimal

from app.adapters.base import AdapterError, BasePlatformAdapter, Capability
from app.adapters.factory import register_adapter
from app.schemas.unified import OrderStatus, Platform, ShipmentEvent, UnifiedOrder

# 模拟 Shopee Open Platform 原始返回
_RAW_ORDERS: dict[str, dict] = {
    "SPE-77301": {
        "order_sn": "SPE-77301",
        "order_status": "READY_TO_SHIP",
        "currency": "MYR",
        "total_amount": 159.0,          # 注意：平台返回的是 float
        "cod": True,
        "item_list": [
            {"item_sku": "SKU-RICE-02", "item_name": "智能电饭煲", "model_quantity_purchased": 1}
        ],
        "buyer_username": "aisyah_92",
        # 东南亚平台常用手机号做身份核验，统一模型复用邮箱后缀字段
        "buyer_phone": "+601234568892",
        "message": "Boleh COD? Kalau rosak saya nak refund",
        "logistics": [
            {"status": "LOGISTICS_PICKUP_DONE", "city": "Kuala Lumpur", "update_time": "2026-11-20T08:30:00+08:00"}
        ],
    },
    # 已发货的低金额订单，用于验证「无需审批」与物流查询组合
    "SPE-77302": {
        "order_sn": "SPE-77302",
        "order_status": "SHIPPED",
        "currency": "MYR",
        "total_amount": 45.0,
        "cod": False,
        "item_list": [
            {"item_sku": "SKU-KETTLE-01", "item_name": "恒温电热水壶", "model_quantity_purchased": 1}
        ],
        "buyer_username": "hafiz_88",
        "buyer_phone": "+601234566677",
        "message": "Bila pesanan saya akan sampai?",
        "logistics": [
            {"status": "LOGISTICS_PICKUP_DONE", "city": "Penang", "update_time": "2026-11-21T09:10:00+08:00"}
        ],
    },
}

_STATUS_MAP: dict[str, OrderStatus] = {
    "UNPAID": OrderStatus.PENDING,
    "READY_TO_SHIP": OrderStatus.UNFULFILLED,
    "SHIPPED": OrderStatus.SHIPPED,
    "TO_CONFIRM_RECEIVE": OrderStatus.DELIVERED,
    "COMPLETED": OrderStatus.DELIVERED,
    "CANCELLED": OrderStatus.CANCELLED,
}


class ShopeeMockAdapter(BasePlatformAdapter):
    """Shopee / TikTok 适配器：只读查询，COD 标记透传。"""

    platform = Platform.SHOPEE

    def list_capabilities(self) -> set[Capability]:
        return {Capability.TRACK_SHIPMENT}

    async def fetch_order(self, order_id: str) -> UnifiedOrder | None:
        raw = _RAW_ORDERS.get(order_id)
        if raw is None:
            return None
        return self._to_unified(raw)

    async def send_message(self, order_id: str, content: str) -> str:
        if order_id not in _RAW_ORDERS:
            raise AdapterError(f"Shopee 订单不存在: {order_id}")
        return f"spe-msg-{order_id}"

    @staticmethod
    def _to_unified(raw: dict) -> UnifiedOrder:
        status = _STATUS_MAP.get(raw["order_status"])
        if status is None:
            raise AdapterError(f"未映射的 Shopee 订单状态: {raw['order_status']}")

        items = raw.get("item_list", [])
        events = [
            ShipmentEvent(
                status=e.get("status", "in_transit"),
                location=e.get("city"),
                occurred_at=e.get("update_time"),
            )
            for e in raw.get("logistics", [])
        ]

        return UnifiedOrder(
            order_id=raw["order_sn"],
            platform=Platform.SHOPEE,
            status=status,
            # 平台返回 float，转 Decimal 时走 str 以避免二进制浮点误差
            paid_amount=Decimal(str(raw["total_amount"])),
            currency=raw["currency"],
            items_summary="、".join(
                f"{i['item_name']} * {i['model_quantity_purchased']}" for i in items
            ),
            sku=items[0]["item_sku"] if items else None,
            is_cod=bool(raw.get("cod", False)),
            shipment_events=events,
            customer_email_suffix=(
                str(raw["buyer_phone"])[-4:] if raw.get("buyer_phone") else None
            ),
        )


register_adapter(Platform.SHOPEE, ShopeeMockAdapter)
