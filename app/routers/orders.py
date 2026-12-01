from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.core.database import get_db
from app.models.order import Order
from app.schemas.unified import UnifiedOrder

router = APIRouter(prefix="/api/orders", tags=["Orders"])

@router.get(
    "/{order_id}",
    response_model=UnifiedOrder,
    # 邮箱后缀仅用于买家身份核验，禁止对外返回
    response_model_exclude={"customer_email_suffix"},
)
async def get_order_detail(order_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.order_id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="订单不存在")
    return UnifiedOrder.model_validate(order)