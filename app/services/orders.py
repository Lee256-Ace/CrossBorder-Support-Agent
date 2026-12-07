"""统一订单读取入口。

为什么需要这一层：
- 订单接口（``GET /api/orders/{order_id}``）原先只查本地 ``orders`` 表；
- LangGraph 的入口节点只查平台适配器；
- 两套数据源会导致同一订单号在「接口」与「对话」里结果不一致。

本模块把读取顺序固定为：

1. 平台适配器：平台订单的事实来源，也是图入口原有的读取路径；
2. 本地 ``orders`` 表：仅在适配器无命中时兜底，兼容历史种子数据。

调用方（HTTP 路由 / 图节点）不再各自决定数据来源，从此共享同一份解析规则。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.adapters.base import AdapterError
from app.adapters.factory import UnsupportedPlatformError, get_adapter, registered_platforms
from app.core.config import settings
from app.models.order import Order
from app.schemas.unified import Platform, UnifiedOrder

logger = logging.getLogger(__name__)

# 图节点没有请求级 Session。这里用 NullPool：
# 连接不跨事件循环复用，避免 pytest 每个用例独立事件循环时出现
# "Future attached to a different loop"；仅在适配器未命中的兜底路径使用。
_fallback_engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
_fallback_session = async_sessionmaker(_fallback_engine, expire_on_commit=False)


def _candidate_platforms(platform: Platform | str | None) -> tuple[Platform, ...]:
    """显式指定平台时只查该平台；否则按固定顺序遍历所有已注册平台。"""
    if platform is not None:
        return (Platform(platform),)
    return tuple(sorted(registered_platforms(), key=lambda item: item.value))


async def _select_order(db: AsyncSession, order_id: str) -> Order | None:
    result = await db.execute(select(Order).where(Order.order_id == order_id))
    return result.scalar_one_or_none()


async def _load_from_db(
    order_id: str, db: AsyncSession | None
) -> UnifiedOrder | None:
    """数据库兜底。

    - 路由传入请求级 Session：数据库异常直接上抛，由统一错误处理返回 500；
    - 图节点未传 Session：使用 NullPool 会话，连接失败只记日志并返回 None，
      保证数据库抖动不会让整张图失败。
    """
    if db is not None:
        orm = await _select_order(db, order_id)
    else:
        try:
            async with _fallback_session() as session:
                orm = await _select_order(session, order_id)
        except SQLAlchemyError as exc:
            logger.warning("订单库兜底查询失败（%s）: %s", order_id, exc)
            return None

    if orm is None:
        return None

    # 数据不合法时让 Pydantic 校验错误上抛，不静默吞掉脏数据
    return UnifiedOrder.model_validate(orm)


async def resolve_order(
    order_id: str,
    *,
    platform: Platform | str | None = None,
    db: AsyncSession | None = None,
) -> UnifiedOrder | None:
    """按「适配器 → 本地数据库」的顺序解析订单。

    Args:
        order_id: 平台订单号。
        platform: 可选平台过滤；不传时遍历所有已注册适配器。
        db: 可选的请求级数据库会话；不传则使用内部兜底会话。

    Returns:
        统一订单；两处都未命中时返回 None。

    Raises:
        UnsupportedPlatformError: 显式指定的平台尚未注册适配器。
    """
    order_id = (order_id or "").strip()
    if not order_id:
        return None

    for candidate in _candidate_platforms(platform):
        try:
            order = await get_adapter(candidate).fetch_order(order_id)
        except UnsupportedPlatformError:
            # 显式指定了未注册平台属于调用方错误；自动遍历时跳过即可
            if platform is not None:
                raise
            continue
        except AdapterError as exc:
            logger.warning(
                "%s 适配器查询订单 %s 失败: %s", candidate.value, order_id, exc
            )
            continue
        if order is not None:
            return order

    return await _load_from_db(order_id, db)
