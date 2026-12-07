"""图入口节点：订单加载与身份核验。

入口节点负责把外部请求（platform + order_id）转换成图内可信状态，
后续 Router / Order Agent 不再依赖调用方直接塞入订单快照。
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage

from app.adapters.base import AdapterError
from app.agents.state import AgentState
from app.services.orders import resolve_order

logger = logging.getLogger(__name__)


async def load_order_node(state: AgentState) -> dict[str, Any]:
    """按 platform + order_id 拉取订单。

    失败时返回提示消息并把 ``unified_order`` 置空，
    由条件边直接短路到 END，避免带着空订单进入 Router / Order Agent。
    """
    platform = state.get("platform")
    order_id = state.get("order_id")

    if platform is None or not order_id:
        return {
            "unified_order": None,
            "messages": [AIMessage(content="请提供订单号和平台信息后再试。")],
        }

    try:
        # 与 /api/orders 共用解析顺序：适配器优先，本地数据库兜底
        order = await resolve_order(order_id, platform=platform)
    except AdapterError as exc:
        logger.warning("加载订单 %s 失败: %s", order_id, exc)
        return {
            "unified_order": None,
            "messages": [AIMessage(content="订单查询失败，请稍后重试或转人工。")],
        }

    if order is None:
        return {
            "unified_order": None,
            "messages": [
                AIMessage(content=f"未找到订单 {order_id}，请核对订单号后重试。")
            ],
        }

    return {
        "order_id": order.order_id,
        "unified_order": order.model_dump(mode="json"),
    }


def verify_identity_node(state: AgentState) -> dict[str, Any]:
    """比对买家提供的邮箱后缀与订单快照中的后缀。

    - 订单缺少可核验信息、买家未提供、或比对失败 → 不通过并短路；
    - 通过则写入 ``is_verified=True``，Order Agent 才会绑定写操作工具。
    """
    order = state.get("unified_order") or {}
    expected = str(order.get("customer_email_suffix") or "").strip().lower()
    provided = str(state.get("buyer_email_suffix") or "").strip().lower()

    if not expected or not provided or provided != expected:
        return {
            "is_verified": False,
            "messages": [
                AIMessage(
                    content="身份核验未通过。请提供下单邮箱后 4 位或原收货邮编后再试。"
                )
            ],
        }

    return {"is_verified": True}
