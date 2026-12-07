"""Amazon 平台适配器（Mock）。

模拟 SP-API 的返回结构，重点体现两点业务约束：
1. FBA(AFN) / FBM(MFN) 的履约差异必须映射到统一模型；
2. 「写操作物理剥离」——能力清单中只有只读查询与开票，
   改地址 / 取消订单 / 退款等写操作根本不存在，从底层杜绝 AI 越权。
"""

from decimal import Decimal
from typing import Any

from app.adapters.base import AdapterError, BasePlatformAdapter, Capability
from app.adapters.factory import register_adapter
from app.schemas.unified import (
    FulfillmentType,
    OrderStatus,
    Platform,
    ShipmentEvent,
    TaxMode,
    UnifiedOrder,
)

# 模拟 SP-API 原始返回（保留平台原生字段名，以体现适配器的转换价值）
_RAW_ORDERS: dict[str, dict] = {
    "AMZ-1001": {
        "AmazonOrderId": "AMZ-1001",
        "OrderStatus": "Shipped",           # SP-API 状态值
        "OrderTotal": {"Amount": "129.90", "CurrencyCode": "USD"},
        "FulfillmentChannel": "AFN",        # AFN=FBA, MFN=FBM
        "TaxMode": "DDP",
        "OrderItems": [{"SellerSKU": "SKU-CM200", "Title": "智能咖啡机"}],
        "CustomerEmailSuffix": "1234",
        "ShipmentEvents": [
            # 显式偏移表达本地业务时间：深圳上午 9 点揽收
            {"event": "PickedUp", "city": "Shenzhen", "at": "2026-11-10T09:00:00+08:00"},
            # 洛杉矶本地凌晨 3:20（PST，UTC-8）清关
            {"event": "CustomsHold", "city": "Los Angeles", "at": "2026-11-14T03:20:00-08:00"},
        ],
    },
    # 低于审批阈值的未发货订单，用于验证「退货无需审批」边界
    "AMZ-1002": {
        "AmazonOrderId": "AMZ-1002",
        "OrderStatus": "Unshipped",
        "OrderTotal": {"Amount": "45.00", "CurrencyCode": "USD"},
        "FulfillmentChannel": "MFN",
        "TaxMode": "DDP",
        "OrderItems": [{"SellerSKU": "SKU-FAN-01", "Title": "落地风扇"}],
        "CustomerEmailSuffix": "5678",
        "ShipmentEvents": [],
    },
    # 已完成的高金额订单，用于验证「已签收 + 需审批」组合
    "AMZ-1003": {
        "AmazonOrderId": "AMZ-1003",
        "OrderStatus": "Delivered",
        "OrderTotal": {"Amount": "260.00", "CurrencyCode": "USD"},
        "FulfillmentChannel": "AFN",
        "TaxMode": "DDP",
        "OrderItems": [{"SellerSKU": "SKU-VAC-01", "Title": "无线吸尘器"}],
        "CustomerEmailSuffix": "4321",
        "ShipmentEvents": [
            {"event": "PickedUp", "city": "Shenzhen", "at": "2026-11-12T09:00:00+08:00"},
            {"event": "Delivered", "city": "Singapore", "at": "2026-11-20T15:30:00+08:00"},
        ],
    },
}

_STATUS_MAP: dict[str, OrderStatus] = {
    "Pending": OrderStatus.PENDING,
    "Unshipped": OrderStatus.UNFULFILLED,
    "Shipped": OrderStatus.SHIPPED,
    "Delivered": OrderStatus.DELIVERED,
    "Canceled": OrderStatus.CANCELLED,
}


class AmazonMockAdapter(BasePlatformAdapter):
    """Amazon 适配器：只读查询 + 开票，无任何写操作。"""

    platform = Platform.AMAZON

    def list_capabilities(self) -> set[Capability]:
        # 刻意不包含任何写操作能力
        return {Capability.TRACK_SHIPMENT, Capability.GENERATE_VAT_INVOICE}

    async def fetch_order(self, order_id: str) -> UnifiedOrder | None:
        raw = _RAW_ORDERS.get(order_id)
        if raw is None:
            return None
        return self._to_unified(raw)

    async def send_message(self, order_id: str, content: str) -> str:
        if order_id not in _RAW_ORDERS:
            raise AdapterError(f"Amazon 订单不存在: {order_id}")
        # 真实场景下 Amazon 站内信禁止外部链接与联系方式，此处由护栏层负责拦截
        return f"amz-msg-{order_id}"

    async def generate_vat_invoice(
        self, order_id: str, idempotency_key: str
    ) -> dict[str, Any]:
        """生成 VAT 发票（Mock）。

        真实实现应调用 Amazon 发票服务；当前返回确定性发票号，
        用于验证「只读 + 开票」能力隔离与幂等键透传链路。
        """
        if order_id not in _RAW_ORDERS:
            raise AdapterError(f"Amazon 订单不存在: {order_id}")
        return {
            "ok": True,
            "simulated": True,
            "operation": "generate_vat_invoice",
            "order_id": order_id,
            "invoice_no": f"VAT-{order_id}-{idempotency_key[-8:]}",
            "idempotency_key": idempotency_key,
        }

    @staticmethod
    def _to_unified(raw: dict) -> UnifiedOrder:
        status = _STATUS_MAP.get(raw["OrderStatus"])
        if status is None:
            raise AdapterError(f"未映射的 Amazon 订单状态: {raw['OrderStatus']}")

        total = raw["OrderTotal"]
        items = raw.get("OrderItems", [])
        events = [
            ShipmentEvent(
                status=e["event"],
                location=e.get("city"),
                occurred_at=e.get("at"),
                is_customs="Customs" in e["event"],
            )
            for e in raw.get("ShipmentEvents", [])
        ]

        return UnifiedOrder(
            order_id=raw["AmazonOrderId"],
            platform=Platform.AMAZON,
            status=status,
            paid_amount=Decimal(total["Amount"]),
            currency=total["CurrencyCode"],
            items_summary="、".join(f"{i['Title']} * 1" for i in items),
            sku=items[0]["SellerSKU"] if items else None,
            fulfillment_type=(
                FulfillmentType.FBA if raw["FulfillmentChannel"] == "AFN" else FulfillmentType.FBM
            ),
            tax_mode=TaxMode(raw["TaxMode"].lower()) if raw.get("TaxMode") else None,
            shipment_events=events,
            is_cod=False,
            customer_email_suffix=raw.get("CustomerEmailSuffix"),
        )


register_adapter(Platform.AMAZON, AmazonMockAdapter)
