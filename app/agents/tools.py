"""按平台动态绑定 Agent 工具。

把适配器的 ``Capability`` 包装成 LangChain ``StructuredTool``：

- 只暴露 ``adapter.list_capabilities()`` 允许的工具。Amazon 的能力清单里
  没有改地址 / 取消订单，因此 LLM 在工具层面就拿不到写操作，从结构上杜绝越权。
- 读工具直接查询统一订单；
- 写工具的幂等键由工具层按「操作 + 订单 + 业务参数」确定性生成，
  LLM 既不传也无法篡改；自由文本（如取消原因）不参与计算。

工具统一返回 JSON 字符串，便于直接写入 ToolMessage 给 LLM 消费。
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from app.adapters.base import AdapterError, BasePlatformAdapter, Capability
from app.schemas.unified import UnifiedOrder


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _idempotency_key(operation: str, order_id: str, **params: Any) -> str:
    """生成稳定幂等键：同一操作 + 同一订单 + 同一业务参数 → 同一键。"""
    payload = json.dumps(
        {"operation": operation, "order_id": order_id, "params": params},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{operation}:{order_id}:{digest}"


def _adapter_method(
    adapter: BasePlatformAdapter, capability: Capability
) -> Callable[..., Any]:
    """按能力名取适配器方法，未实现时给出明确错误。"""
    method = getattr(adapter, capability.value, None)
    if method is None:
        raise AdapterError(
            f"{adapter.platform.value} 适配器尚未实现能力 {capability.value}"
        )
    return method


def _track_tool(adapter: BasePlatformAdapter) -> BaseTool:
    async def track_cross_border_shipment(order_id: str) -> str:
        """查询订单的跨国物流与清关轨迹。"""
        order: UnifiedOrder | None = await adapter.fetch_order(order_id)
        if order is None:
            return _json({"ok": False, "error": "order_not_found", "order_id": order_id})
        return _json(
            {
                "ok": True,
                "order_id": order.order_id,
                "status": order.status.value,
                "tracking_no": order.tracking_no,
                "fulfillment_type": (
                    order.fulfillment_type.value if order.fulfillment_type else None
                ),
                "tax_mode": order.tax_mode.value if order.tax_mode else None,
                "is_cod": order.is_cod,
                "events": [
                    event.model_dump(mode="json") for event in order.shipment_events
                ],
            }
        )

    return StructuredTool.from_function(
        coroutine=track_cross_border_shipment,
        name=Capability.TRACK_SHIPMENT.value,
        description="查询订单的跨国物流与清关轨迹（只读）。",
    )


def _update_address_tool(adapter: BasePlatformAdapter) -> BaseTool:
    async def update_shipping_address(order_id: str, new_address: str) -> str:
        """修改未发货订单的收货地址。"""
        method = _adapter_method(adapter, Capability.UPDATE_SHIPPING_ADDRESS)
        key = _idempotency_key(
            Capability.UPDATE_SHIPPING_ADDRESS.value,
            order_id,
            new_address=new_address,
        )
        result = await method(order_id, new_address, key)
        return _json(result)

    return StructuredTool.from_function(
        coroutine=update_shipping_address,
        name=Capability.UPDATE_SHIPPING_ADDRESS.value,
        description="修改未发货订单的收货地址（写操作；幂等键由系统自动生成）。",
    )


def _cancel_order_tool(adapter: BasePlatformAdapter) -> BaseTool:
    async def cancel_order(order_id: str, reason: str) -> str:
        """取消未发货订单。"""
        method = _adapter_method(adapter, Capability.CANCEL_ORDER)
        # reason 不参与键计算：取消操作的幂等身份是订单本身
        key = _idempotency_key(Capability.CANCEL_ORDER.value, order_id)
        result = await method(order_id, reason, key)
        return _json(result)

    return StructuredTool.from_function(
        coroutine=cancel_order,
        name=Capability.CANCEL_ORDER.value,
        description="取消未发货订单（写操作；幂等键由系统自动生成）。",
    )


def _evaluate_return_retention_tool(adapter: BasePlatformAdapter) -> BaseTool:
    async def evaluate_return_retention(order_id: str) -> str:
        """评估退货挽留方案。"""
        method = _adapter_method(adapter, Capability.EVALUATE_RETURN_RETENTION)
        result = await method(order_id)
        return _json(result)

    return StructuredTool.from_function(
        coroutine=evaluate_return_retention,
        name=Capability.EVALUATE_RETURN_RETENTION.value,
        description="评估退货挽留方案，返回退款额与建议优惠额（只读）。",
    )


def _issue_discount_code_tool(adapter: BasePlatformAdapter) -> BaseTool:
    async def issue_discount_code(order_id: str, percent: int) -> str:
        """为订单发放折扣码。"""
        method = _adapter_method(adapter, Capability.ISSUE_DISCOUNT_CODE)
        key = _idempotency_key(
            Capability.ISSUE_DISCOUNT_CODE.value, order_id, percent=percent
        )
        result = await method(order_id, percent, key)
        return _json(result)

    return StructuredTool.from_function(
        coroutine=issue_discount_code,
        name=Capability.ISSUE_DISCOUNT_CODE.value,
        description="为订单发放折扣码（写操作；幂等键由系统自动生成）。",
    )


def _generate_vat_invoice_tool(adapter: BasePlatformAdapter) -> BaseTool:
    async def generate_vat_invoice(order_id: str) -> str:
        """生成 VAT 发票。"""
        method = _adapter_method(adapter, Capability.GENERATE_VAT_INVOICE)
        key = _idempotency_key(Capability.GENERATE_VAT_INVOICE.value, order_id)
        result = await method(order_id, key)
        return _json(result)

    return StructuredTool.from_function(
        coroutine=generate_vat_invoice,
        name=Capability.GENERATE_VAT_INVOICE.value,
        description="生成 VAT 发票（写操作；幂等键由系统自动生成）。",
    )


_TOOL_BUILDERS: dict[Capability, Callable[[BasePlatformAdapter], BaseTool]] = {
    Capability.TRACK_SHIPMENT: _track_tool,
    Capability.UPDATE_SHIPPING_ADDRESS: _update_address_tool,
    Capability.CANCEL_ORDER: _cancel_order_tool,
    Capability.EVALUATE_RETURN_RETENTION: _evaluate_return_retention_tool,
    Capability.ISSUE_DISCOUNT_CODE: _issue_discount_code_tool,
    Capability.GENERATE_VAT_INVOICE: _generate_vat_invoice_tool,
}


def build_tools(adapter: BasePlatformAdapter) -> list[BaseTool]:
    """按平台能力清单构建工具；未授权能力不会出现在结果里。"""
    capabilities = sorted(adapter.list_capabilities(), key=lambda item: item.value)
    return [_TOOL_BUILDERS[capability](adapter) for capability in capabilities]
