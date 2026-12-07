"""订单查询接口测试（真实 PostgreSQL + 事务回滚）。

策略：
- 每个测试创建独立引擎（NullPool），避免 pytest-asyncio 的函数级事件循环
  与模块级连接池跨 loop 复用冲突；
- 在连接上开启外层事务，测试结束统一 rollback，不污染开发库数据；
- 通过 app.dependency_overrides 把路由的 get_db 替换为测试会话，
  使路由能读到测试内未提交的数据。
"""

import httpx
import pytest
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.database import get_db
from app.main import app as fastapi_app
from app.schemas.unified import UnifiedOrder


@pytest.fixture
async def db_session():
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    conn = await engine.connect()
    trans = await conn.begin()
    session = AsyncSession(
        bind=conn,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield session
    finally:
        await session.close()
        await trans.rollback()
        await conn.close()
        await engine.dispose()


@pytest.fixture
async def client(db_session):
    async def override_get_db():
        yield db_session

    fastapi_app.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    fastapi_app.dependency_overrides.clear()


async def test_health(client):
    resp = await client.get("/api/health")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


async def test_get_seeded_order_returns_unified_order(client):
    resp = await client.get("/api/orders/ORD-1001")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["order_id"] == "ORD-1001"
    assert payload["platform"] == "amazon"
    assert payload["status"] == "delivered"
    assert payload["paid_amount"] == 99.99
    assert isinstance(payload["paid_amount"], float)  # 金额必须是 JSON number，不能是字符串
    # 时间必须是带时区偏移的 ISO 字符串（UTC），避免前端按本地时区误解析
    assert datetime.fromisoformat(payload["created_at"]).tzinfo is not None


async def test_response_fields_match_unified_order(client):
    """响应字段集合 = UnifiedOrder 全量字段 - 身份核验字段。"""
    payload = (await client.get("/api/orders/ORD-1001")).json()

    expected = set(UnifiedOrder.model_fields) - {"customer_email_suffix"}
    assert set(payload) == expected


async def test_customer_email_suffix_is_never_exposed(client):
    """身份核验材料禁止出现在响应中，即使数据库里存在。"""
    payload = (await client.get("/api/orders/ORD-1001")).json()

    assert "customer_email_suffix" not in payload


async def test_order_not_found_returns_404(client):
    resp = await client.get("/api/orders/NOT-EXIST")

    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "not_found"
    assert body["message"] == "订单不存在"
    assert body["trace_id"]
    assert resp.headers["X-Trace-ID"] == body["trace_id"]


async def test_extended_columns_are_returned(client, db_session):
    """新扩展列的读路径：写入（未提交）后接口应能读到并映射到统一字段。"""
    from decimal import Decimal

    from app.models.order import Order

    db_session.add(
        Order(
            order_id="ORD-TEST-001",
            platform="shopify",
            customer_email_suffix="5678",
            status="unfulfilled",
            paid_amount=Decimal("12.34"),
            currency="USD",
            items_summary="测试商品 * 1",
            sku="SKU-TEST-01",
            tracking_no=None,
            fulfillment_type="merchant",
            tax_mode="ddu",
        )
    )
    await db_session.flush()

    resp = await client.get("/api/orders/ORD-TEST-001")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["sku"] == "SKU-TEST-01"
    assert payload["fulfillment_type"] == "merchant"
    assert payload["tax_mode"] == "ddu"
    assert payload["paid_amount"] == 12.34
    assert "customer_email_suffix" not in payload


async def test_unknown_status_fails_validation(client, db_session):
    """数据库存在统一枚举之外的状态时，响应校验应报错而不是静默透传。"""
    from decimal import Decimal

    from app.models.order import Order

    db_session.add(
        Order(
            order_id="ORD-BAD-STATUS",
            platform="amazon",
            customer_email_suffix="0000",
            status="flying",  # 不在 OrderStatus 枚举内
            paid_amount=Decimal("1.00"),
            currency="USD",
            items_summary="异常状态订单",
        )
    )
    await db_session.flush()

    with pytest.raises(Exception):
        await client.get("/api/orders/ORD-BAD-STATUS")


async def test_adapter_order_is_resolved_before_database(client):
    """适配器是平台订单的事实来源：库里没有 SHP-9021 也应能查到。"""
    resp = await client.get("/api/orders/SHP-9021")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["order_id"] == "SHP-9021"
    assert payload["platform"] == "shopify"
    assert payload["sku"] == "SKU-LAMP-01"
    assert "customer_email_suffix" not in payload


async def test_platform_query_filters_resolution(client):
    """显式指定不匹配的平台时，不应继续跨平台兜底。"""
    resp = await client.get("/api/orders/SHP-9021", params={"platform": "amazon"})

    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_api_and_graph_share_the_same_order_snapshot(client):
    """同一订单经 HTTP 接口与图入口解析后，除身份核验字段外必须完全一致。"""
    from app.agents.entry import load_order_node
    from app.agents.state import build_initial_state
    from app.schemas.unified import Platform

    api_payload = (await client.get("/api/orders/AMZ-1001")).json()
    update = await load_order_node(
        build_initial_state(platform=Platform.AMAZON, order_id="AMZ-1001")
    )

    snapshot = update["unified_order"]
    assert api_payload == {
        key: value
        for key, value in snapshot.items()
        if key != "customer_email_suffix"
    }
