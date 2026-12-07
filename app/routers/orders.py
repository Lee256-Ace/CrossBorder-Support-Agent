from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.factory import UnsupportedPlatformError
from app.core.database import get_db
from app.schemas.unified import Platform, UnifiedOrder
from app.services.orders import resolve_order

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.get(
    "/{order_id}",
    response_model=UnifiedOrder,
    # 邮箱后缀仅用于买家身份核验，禁止对外返回
    response_model_exclude={"customer_email_suffix"},
)
async def get_order_detail(
    order_id: str,
    platform: Platform | None = Query(
        default=None,
        description="可选平台过滤；不传时依次查询所有已注册平台",
    ),
    db: AsyncSession = Depends(get_db),
):
    """查询订单：适配器优先，本地数据库兜底，与图入口共用同一解析规则。"""
    try:
        order = await resolve_order(order_id, platform=platform, db=db)
    except UnsupportedPlatformError:
        raise HTTPException(status_code=404, detail="该平台尚未注册适配器") from None

    if order is None:
        raise HTTPException(status_code=404, detail="订单不存在")
    return order