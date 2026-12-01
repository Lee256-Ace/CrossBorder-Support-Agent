"""Shopify 平台适配器（Mock）。

独立站拥有较高 API 权限，因此能力清单包含改地址 / 取消订单 / 阶梯挽损算账 / 发券。
当前阶段只实现读取与发消息，写操作的具体方法将在 P3 工具层接入时补齐。
"""

from decimal import Decimal

from app.adapters.base import AdapterError, BasePlatformAdapter, Capability
from app.adapters.factory import register_adapter
from app.schemas.unified import OrderStatus, Platform, ShipmentEvent, UnifiedOrder

# 模拟 Shopify REST API 原始返回（保留平台原生字段名）
_RAW_ORDERS: dict[str, dict] = {
    "SHP-9021": {
        "id": 9021,
        "name": "#SHP-9021",
        "financial_status": "paid",        # paid / pending / refunded
        "fulfillment_status": None,        # None=未发货, fulfilled=已发货
        "cancelled_at": None,
        "currency": "USD",
        "total_price": "89.50",
        "email": "alex@example.com",
        "line_items": [{"sku": "SKU-LAMP-01", "title": "护眼台灯", "quantity": 1}],
        "shipping_address": {"city": "Seattle", "country": "US"},
        "tracking_number": None,
        "fulfillments": [],
    },
}


class ShopifyAdapter(BasePlatformAdapter):
    """Shopify 适配器：独立站全量权限（当前实现只读 + 发消息）。"""

    platform = Platform.SHOPIFY

    def list_capabilities(self) -> set[Capability]:
        return {
            Capability.TRACK_SHIPMENT,
            Capability.UPDATE_SHIPPING_ADDRESS,
            Capability.CANCEL_ORDER,
            Capability.EVALUATE_RETURN_RETENTION,
            Capability.ISSUE_DISCOUNT_CODE,
        }

    async def fetch_order(self, order_id: str) -> UnifiedOrder | None:
        raw = _RAW_ORDERS.get(order_id)
        if raw is None:
            return None
        return self._to_unified(raw)

    async def send_message(self, order_id: str, content: str) -> str:
        if order_id not in _RAW_ORDERS:
            raise AdapterError(f"Shopify 订单不存在: {order_id}")
        return f"shp-msg-{order_id}"

    @staticmethod
    def _to_unified(raw: dict) -> UnifiedOrder:
        if raw.get("cancelled_at"):
            status = OrderStatus.CANCELLED
        elif raw.get("fulfillment_status") == "fulfilled":
            status = OrderStatus.SHIPPED
        elif raw.get("financial_status") == "refunded":
            status = OrderStatus.REFUNDED
        elif raw.get("financial_status") == "paid":
            status = OrderStatus.UNFULFILLED
        else:
            status = OrderStatus.PENDING

        items = raw.get("line_items", [])
        events = [
            ShipmentEvent(
                status=f.get("status", "in_transit"),
                location=f.get("destination", {}).get("city"),
                occurred_at=f.get("created_at"),
            )
            for f in raw.get("fulfillments", [])
        ]

        return UnifiedOrder(
            order_id=raw["name"].lstrip("#"),
            platform=Platform.SHOPIFY,
            status=status,
            paid_amount=Decimal(raw["total_price"]),
            currency=raw["currency"],
            items_summary="、".join(
                f"{i['title']} * {i['quantity']}" for i in items
            ),
            sku=items[0]["sku"] if items else None,
            tracking_no=raw.get("tracking_number"),
            shipment_events=events,
            customer_email_suffix=raw["email"].split("@")[0][-4:] if raw.get("email") else None,
        )


register_adapter(Platform.SHOPIFY, ShopifyAdapter)
