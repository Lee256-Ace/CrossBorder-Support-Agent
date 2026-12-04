"""工具层契约测试。

覆盖按平台过滤、幂等键确定性生成、只读工具返回统一订单轨迹。
"""

import json

import pytest

import app.adapters  # noqa: F401  导入即触发三个平台注册
from app.adapters.base import Capability
from app.adapters.factory import get_adapter
from app.agents.tools import build_tools
from app.schemas.unified import Platform

CASES = [
    (Platform.AMAZON, "AMZ-1001"),
    (Platform.SHOPIFY, "SHP-9021"),
    (Platform.SHOPEE, "SPE-77301"),
]

WRITE_CAPABILITIES = [
    Capability.UPDATE_SHIPPING_ADDRESS,
    Capability.CANCEL_ORDER,
    Capability.ISSUE_DISCOUNT_CODE,
    Capability.GENERATE_VAT_INVOICE,
]


def _tool(platform: Platform, capability: Capability):
    tools = {tool.name: tool for tool in build_tools(get_adapter(platform))}
    return tools[capability.value]


@pytest.mark.parametrize("platform, _", CASES)
def test_tools_match_platform_capabilities(platform, _):
    """工具集合必须与适配器声明能力完全一致。"""
    adapter = get_adapter(platform)

    names = {tool.name for tool in build_tools(adapter)}

    assert names == {capability.value for capability in adapter.list_capabilities()}


def test_amazon_has_no_order_mutation_tools():
    """Amazon 写操作物理剥离：改地址 / 取消 / 发券都不存在，仅保留开票。"""
    names = {tool.name for tool in build_tools(get_adapter(Platform.AMAZON))}

    for capability in (
        Capability.UPDATE_SHIPPING_ADDRESS,
        Capability.CANCEL_ORDER,
        Capability.ISSUE_DISCOUNT_CODE,
    ):
        assert capability.value not in names
    assert Capability.GENERATE_VAT_INVOICE.value in names


@pytest.mark.parametrize("platform, order_id", CASES)
async def test_track_tool_returns_order_trajectory(platform, order_id):
    """只读工具应返回统一订单的物流轨迹，且不泄漏邮箱后缀。"""
    payload = json.loads(
        await _tool(platform, Capability.TRACK_SHIPMENT).ainvoke({"order_id": order_id})
    )

    assert payload["ok"] is True
    assert payload["order_id"] == order_id
    assert isinstance(payload["events"], list)
    assert "customer_email_suffix" not in payload


async def test_track_tool_preserves_amazon_customs_context():
    """Amazon 轨迹应透传清关节点，供后续 Order Agent 解释延误。"""
    payload = json.loads(
        await _tool(Platform.AMAZON, Capability.TRACK_SHIPMENT).ainvoke(
            {"order_id": "AMZ-1001"}
        )
    )

    assert len(payload["events"]) == 2
    assert payload["events"][1]["is_customs"] is True


async def test_track_unknown_order_returns_not_found():
    payload = json.loads(
        await _tool(Platform.SHOPEE, Capability.TRACK_SHIPMENT).ainvoke(
            {"order_id": "NOT-EXIST"}
        )
    )

    assert payload == {"ok": False, "error": "order_not_found", "order_id": "NOT-EXIST"}


@pytest.mark.parametrize("capability", WRITE_CAPABILITIES)
def test_write_tools_do_not_expose_idempotency_key(capability):
    """幂等键由工具层注入，不能出现在 LLM 可见的参数 schema 里。"""
    platform = (
        Platform.AMAZON
        if capability is Capability.GENERATE_VAT_INVOICE
        else Platform.SHOPIFY
    )

    schema = _tool(platform, capability).args_schema.model_json_schema()

    assert "idempotency_key" not in schema.get("properties", {})
    assert "idempotency_key" not in schema.get("required", [])


async def test_update_address_key_is_stable_for_same_input():
    """同一订单 + 同一新地址，重复调用必须得到同一个幂等键。"""
    tool = _tool(Platform.SHOPIFY, Capability.UPDATE_SHIPPING_ADDRESS)
    args = {"order_id": "SHP-9021", "new_address": "500 Market St"}

    first = json.loads(await tool.ainvoke(dict(args)))
    second = json.loads(await tool.ainvoke(dict(args)))

    assert first["ok"] is True
    assert first["idempotency_key"] == second["idempotency_key"]
    assert first["idempotency_key"].startswith("update_shipping_address:SHP-9021:")


async def test_update_address_key_changes_with_business_params():
    """修改目标地址是另一个业务操作，幂等键必须变化。"""
    tool = _tool(Platform.SHOPIFY, Capability.UPDATE_SHIPPING_ADDRESS)

    first = json.loads(
        await tool.ainvoke({"order_id": "SHP-9021", "new_address": "500 Market St"})
    )
    second = json.loads(
        await tool.ainvoke({"order_id": "SHP-9021", "new_address": "1 Infinite Loop"})
    )

    assert first["idempotency_key"] != second["idempotency_key"]


async def test_cancel_key_ignores_free_text_reason():
    """取消原因是说明文本，不改变操作语义，不应产生新幂等键。"""
    tool = _tool(Platform.SHOPIFY, Capability.CANCEL_ORDER)

    first = json.loads(
        await tool.ainvoke({"order_id": "SHP-9021", "reason": "买家重复下单"})
    )
    second = json.loads(
        await tool.ainvoke({"order_id": "SHP-9021", "reason": "买错了"})
    )

    assert first["ok"] is True
    assert first["idempotency_key"] == second["idempotency_key"]


async def test_discount_key_depends_on_percent():
    """折扣力度不同属于不同操作，幂等键必须区分。"""
    tool = _tool(Platform.SHOPIFY, Capability.ISSUE_DISCOUNT_CODE)

    first = json.loads(await tool.ainvoke({"order_id": "SHP-9021", "percent": 10}))
    second = json.loads(await tool.ainvoke({"order_id": "SHP-9021", "percent": 20}))

    assert first["idempotency_key"] != second["idempotency_key"]


async def test_retention_offer_is_calculated_from_paid_amount():
    payload = json.loads(
        await _tool(Platform.SHOPIFY, Capability.EVALUATE_RETURN_RETENTION).ainvoke(
            {"order_id": "SHP-9021"}
        )
    )

    assert payload["refund_amount"] == 89.5
    assert payload["retention_offer"] == 17.9


async def test_amazon_vat_invoice_is_available():
    payload = json.loads(
        await _tool(Platform.AMAZON, Capability.GENERATE_VAT_INVOICE).ainvoke(
            {"order_id": "AMZ-1001"}
        )
    )

    assert payload["ok"] is True
    assert payload["invoice_no"].startswith("VAT-AMZ-1001-")
