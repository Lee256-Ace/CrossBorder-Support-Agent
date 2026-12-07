"""Shopify 平台适配器（Mock）。

独立站拥有较高 API 权限，因此能力清单包含改地址 / 取消订单 / 阶梯挽损算账 / 发券。
当前写操作以 Mock 实现（不会真改平台数据），用于验证 P3 工具层的权限隔离与幂等键链路；
真实沙盒 API 待接入。
"""

from decimal import Decimal
from typing import Any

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
    # 高于人工审批阈值（100）的未发货订单，用于验证「允许写操作 + 需审批」组合
    "SHP-9022": {
        "id": 9022,
        "name": "#SHP-9022",
        "financial_status": "paid",
        "fulfillment_status": None,
        "cancelled_at": None,
        "currency": "USD",
        "total_price": "150.00",
        "email": "robert@example.com",
        "line_items": [{"sku": "SKU-VAC-01", "title": "无线吸尘器", "quantity": 1}],
        "shipping_address": {"city": "Berlin", "country": "DE"},
        "tracking_number": None,
        "fulfillments": [],
    },
    # 已发货订单：状态本身应阻断改地址 / 取消
    "SHP-9023": {
        "id": 9023,
        "name": "#SHP-9023",
        "financial_status": "paid",
        "fulfillment_status": "fulfilled",
        "cancelled_at": None,
        "currency": "USD",
        "total_price": "45.00",
        "email": "emma@example.com",
        "line_items": [{"sku": "SKU-BLEND-01", "title": "便携榨汁杯", "quantity": 1}],
        "shipping_address": {"city": "Kuala Lumpur", "country": "MY"},
        "tracking_number": "SHP-TRK-9023",
        "fulfillments": [
            {
                "status": "in_transit",
                "destination": {"city": "Kuala Lumpur"},
                "created_at": "2026-11-22T10:00:00+08:00",
            }
        ],
    },
    # 已取消订单：任何写操作都必须被拒绝
    "SHP-9024": {
        "id": 9024,
        "name": "#SHP-9024",
        "financial_status": "refunded",
        "fulfillment_status": None,
        "cancelled_at": "2026-11-18T04:15:00+08:00",
        "currency": "USD",
        "total_price": "220.00",
        "email": "liam@example.com",
        "line_items": [{"sku": "SKU-KETTLE-01", "title": "恒温电热水壶", "quantity": 1}],
        "shipping_address": {"city": "Sydney", "country": "AU"},
        "tracking_number": None,
        "fulfillments": [],
    },
}

# 已发货或已完结的订单不允许改地址 / 取消
_TERMINAL_STATUSES = {
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
    OrderStatus.CANCELLED,
    OrderStatus.REFUNDED,
}


class ShopifyAdapter(BasePlatformAdapter):
    """Shopify 适配器：独立站全量权限（写操作为 Mock）。"""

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

    async def update_shipping_address(
        self, order_id: str, new_address: str, idempotency_key: str
    ) -> dict[str, Any]:
        """修改收货地址（Mock）。已发货 / 已完结订单直接拒绝。"""
        order = await self.fetch_order(order_id)
        if order is None:
            raise AdapterError(f"Shopify 订单不存在: {order_id}")
        if order.status in _TERMINAL_STATUSES:
            return {
                "ok": False,
                "simulated": True,
                "operation": "update_shipping_address",
                "order_id": order_id,
                "reason": f"订单状态 {order.status.value} 不允许修改地址",
                "idempotency_key": idempotency_key,
            }
        return {
            "ok": True,
            "simulated": True,
            "operation": "update_shipping_address",
            "order_id": order_id,
            "new_address": new_address,
            "idempotency_key": idempotency_key,
        }

    async def cancel_order(
        self, order_id: str, reason: str, idempotency_key: str
    ) -> dict[str, Any]:
        """取消订单（Mock）。已发货 / 已完结订单直接拒绝。"""
        order = await self.fetch_order(order_id)
        if order is None:
            raise AdapterError(f"Shopify 订单不存在: {order_id}")
        if order.status in _TERMINAL_STATUSES:
            return {
                "ok": False,
                "simulated": True,
                "operation": "cancel_order",
                "order_id": order_id,
                "reason": f"订单状态 {order.status.value} 不允许取消",
                "idempotency_key": idempotency_key,
            }
        return {
            "ok": True,
            "simulated": True,
            "operation": "cancel_order",
            "order_id": order_id,
            "reason": reason,
            "idempotency_key": idempotency_key,
        }

    async def evaluate_return_retention(self, order_id: str) -> dict[str, Any]:
        """评估退货挽留方案（Mock，只读）：给出退款额与建议优惠额。"""
        order = await self.fetch_order(order_id)
        if order is None:
            raise AdapterError(f"Shopify 订单不存在: {order_id}")
        offer = (order.paid_amount * Decimal("0.20")).quantize(Decimal("0.01"))
        return {
            "ok": True,
            "order_id": order_id,
            "refund_amount": float(order.paid_amount),
            "retention_offer": float(offer),
            "suggestion": "offer_20_percent_discount",
        }

    async def issue_discount_code(
        self, order_id: str, percent: int, idempotency_key: str
    ) -> dict[str, Any]:
        """发放折扣码（Mock）。真实实现需调用 Shopify Discount API。"""
        if await self.fetch_order(order_id) is None:
            raise AdapterError(f"Shopify 订单不存在: {order_id}")
        return {
            "ok": True,
            "simulated": True,
            "operation": "issue_discount_code",
            "order_id": order_id,
            "code": f"SAVE{percent}-{order_id}",
            "percent": percent,
            "idempotency_key": idempotency_key,
        }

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
