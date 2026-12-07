"""适配器层契约测试。

对应 docs/DEVELOPMENT_PLAN.md P2 验收标准：
三种 mock 订单经 Factory 转换后，字段结构必须完全一致。
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import app.adapters  # noqa: F401  导入即触发三个平台的注册
from app.adapters.base import BasePlatformAdapter, Capability
from app.adapters.factory import (
    UnsupportedPlatformError,
    get_adapter,
    register_adapter,
    registered_platforms,
)
from app.schemas.unified import Platform, UnifiedOrder

# (平台, 该平台 mock 中存在的订单号)
CASES = [
    (Platform.AMAZON, "AMZ-1001"),
    (Platform.SHOPIFY, "SHP-9021"),
    (Platform.SHOPEE, "SPE-77301"),
]

# 评估数据集的订单清单：平台、订单号、状态、SKU、核验后缀
ORDER_INVENTORY = [
    (Platform.SHOPIFY, "SHP-9021", "unfulfilled", "SKU-LAMP-01", "alex"),
    (Platform.SHOPIFY, "SHP-9022", "unfulfilled", "SKU-VAC-01", "bert"),
    (Platform.SHOPIFY, "SHP-9023", "shipped", "SKU-BLEND-01", "emma"),
    (Platform.SHOPIFY, "SHP-9024", "cancelled", "SKU-KETTLE-01", "liam"),
    (Platform.AMAZON, "AMZ-1001", "shipped", "SKU-CM200", "1234"),
    (Platform.AMAZON, "AMZ-1002", "unfulfilled", "SKU-FAN-01", "5678"),
    (Platform.AMAZON, "AMZ-1003", "delivered", "SKU-VAC-01", "4321"),
    (Platform.SHOPEE, "SPE-77301", "unfulfilled", "SKU-RICE-02", "8892"),
    (Platform.SHOPEE, "SPE-77302", "shipped", "SKU-KETTLE-01", "6677"),
]


@pytest.mark.parametrize(
    "platform, order_id, expected_status, expected_sku, expected_suffix",
    ORDER_INVENTORY,
)
async def test_mock_order_inventory_is_readable(
    platform, order_id, expected_status, expected_sku, expected_suffix
):
    """评估数据集依赖的全部订单都必须可读取、可核验。

    新增订单后若映射写错（状态 / SKU / 后缀），这里会先失败，
    而不是等评估跑完才发现用例集体卡在身份核验。
    """
    order = await get_adapter(platform).fetch_order(order_id)

    assert order is not None
    assert order.status == expected_status
    assert order.sku == expected_sku
    assert order.customer_email_suffix == expected_suffix
    assert order.paid_amount > 0


def test_all_platforms_registered():
    """三个 mock 适配器应随 app.adapters 导入完成注册。"""
    assert registered_platforms() == {Platform.AMAZON, Platform.SHOPIFY, Platform.SHOPEE}


@pytest.mark.parametrize("platform, order_id", CASES)
async def test_fetch_order_returns_unified_order(platform, order_id):
    """每个平台都能把原始数据转换成统一订单。"""
    order = await get_adapter(platform).fetch_order(order_id)

    assert isinstance(order, UnifiedOrder)
    assert order.platform == platform
    assert order.order_id == order_id
    assert order.paid_amount > 0


async def test_field_structure_is_identical_across_platforms():
    """P2 验收标准：三种平台返回的字段集合完全一致。"""
    orders = [await get_adapter(p).fetch_order(oid) for p, oid in CASES]
    field_sets = [set(type(o).model_fields) for o in orders]

    assert all(fields == field_sets[0] for fields in field_sets)


def test_write_capabilities_isolated_by_platform():
    """Amazon 物理剥离写操作，Shopify 拥有写操作。"""
    amazon = get_adapter(Platform.AMAZON)
    shopify = get_adapter(Platform.SHOPIFY)
    shopee = get_adapter(Platform.SHOPEE)

    assert not amazon.supports(Capability.UPDATE_SHIPPING_ADDRESS)
    assert not amazon.supports(Capability.CANCEL_ORDER)
    assert amazon.supports(Capability.GENERATE_VAT_INVOICE)

    assert shopify.supports(Capability.UPDATE_SHIPPING_ADDRESS)
    assert shopify.supports(Capability.CANCEL_ORDER)

    assert shopee.list_capabilities() == {Capability.TRACK_SHIPMENT}


@pytest.mark.parametrize(
    "platform, order_id, expected_status, expected_fulfillment, expected_tax, expected_cod",
    [
        (Platform.AMAZON, "AMZ-1001", "shipped", "fba", "ddp", False),
        (Platform.SHOPIFY, "SHP-9021", "unfulfilled", None, None, False),
        (Platform.SHOPEE, "SPE-77301", "unfulfilled", None, None, True),
    ],
)
async def test_platform_specific_field_mapping(
    platform, order_id, expected_status, expected_fulfillment, expected_tax, expected_cod
):
    """平台原生字段到统一字段的映射（含 AFN->FBA、大写 DDP->小写 ddp）。"""
    order = await get_adapter(platform).fetch_order(order_id)

    assert order.status == expected_status
    assert order.is_cod is expected_cod
    if expected_fulfillment is not None:
        assert order.fulfillment_type == expected_fulfillment
    if expected_tax is not None:
        assert order.tax_mode == expected_tax


async def test_shipment_event_timezones_preserve_business_intent():
    """轨迹时间必须表达「本地业务时刻」，不能把本地时间误当成 UTC。

    反例：给「深圳 09:00 揽收」补 Z，会让该时刻变成深圳 17:00。
    """
    order = await get_adapter(Platform.AMAZON).fetch_order("AMZ-1001")
    pickup, customs = order.shipment_events

    # 1) 所有轨迹时间必须带时区，不得是 naive datetime
    assert pickup.occurred_at.tzinfo is not None
    assert customs.occurred_at.tzinfo is not None

    # 2) 换算回各自本地时区，应与业务叙事一致
    shenzhen_local = pickup.occurred_at.astimezone(ZoneInfo("Asia/Shanghai"))
    assert (shenzhen_local.hour, shenzhen_local.minute) == (9, 0)

    la_local = customs.occurred_at.astimezone(ZoneInfo("America/Los_Angeles"))
    assert (la_local.month, la_local.day, la_local.hour, la_local.minute) == (11, 14, 3, 20)

    # 3) 不同时区写法指向同一绝对时刻时，比较必须相等
    assert pickup.occurred_at == datetime(2026, 11, 10, 1, 0, tzinfo=timezone.utc)
    assert customs.occurred_at == datetime(2026, 11, 14, 11, 20, tzinfo=timezone.utc)

    # 4) 轨迹顺序必须正确
    assert pickup.occurred_at < customs.occurred_at


async def test_money_precision_from_float_source():
    """Shopee 原始金额是 float，转换后必须精确为 Decimal(str(v))。"""
    order = await get_adapter(Platform.SHOPEE).fetch_order("SPE-77301")

    assert str(order.paid_amount) == "159.0"


@pytest.mark.parametrize("platform, _", CASES)
async def test_fetch_unknown_order_returns_none(platform, _):
    """订单不存在时返回 None，由上层决定是否映射为 404。"""
    assert await get_adapter(platform).fetch_order("NOT-EXIST") is None


@pytest.mark.parametrize("platform, order_id", CASES)
async def test_send_message_returns_platform_message_id(platform, order_id):
    message_id = await get_adapter(platform).send_message(order_id, "hello")

    assert isinstance(message_id, str) and message_id


def test_unknown_platform_raises():
    with pytest.raises(UnsupportedPlatformError):
        get_adapter("temu")


def test_register_adapter_rejects_non_adapter_class():
    class NotAnAdapter:
        platform = Platform.TIKTOK

    with pytest.raises(TypeError):
        register_adapter(Platform.TIKTOK, NotAnAdapter)


def test_register_adapter_rejects_mismatched_platform():
    class WrongPlatform(BasePlatformAdapter):
        platform = Platform.AMAZON

        async def fetch_order(self, order_id):  # pragma: no cover
            return None

        async def send_message(self, order_id, content):  # pragma: no cover
            return "m"

        def list_capabilities(self):  # pragma: no cover
            return set()

    with pytest.raises(ValueError):
        register_adapter(Platform.TIKTOK, WrongPlatform)
