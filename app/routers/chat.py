"""仿真对话入口：HTTP 请求 → LangGraph 图 → 最终回复。

图实例在应用启动时构建（见 ``app.main`` 的 lifespan）；若 Checkpointer 可用，
同一 ``conversation_id`` 的请求共享对话历史，买家无需重复提供核验信息。
Checkpointer 不可用时自动降级为无状态模块级图，单轮行为不变。
"""

import logging
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from pydantic import BaseModel, Field

from app.agents.graph import build_graph
from app.agents.state import Intent, build_initial_state
from app.schemas.unified import Platform

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["Chat"])

# 无 checkpointer（未启动 lifespan / 降级）时的兜底图，保证单轮可用
_stateless_graph = build_graph()


class ChatRequest(BaseModel):
    platform: Platform
    order_id: str = Field(min_length=1, max_length=32)
    message: str = Field(min_length=1, max_length=2000)
    # 下单邮箱后 4 位或原邮编；缺失时核验节点会拒绝并返回提示
    buyer_email_suffix: str | None = Field(default=None, max_length=8)
    # 会话标识；不传则按单轮处理，传同一值可延续历史
    conversation_id: str | None = Field(default=None, max_length=64)


class ChatResponse(BaseModel):
    reply: str
    conversation_id: str
    order_id: str | None = None
    intent: Intent | None = None
    is_verified: bool = False


def _last_ai_text(messages: list[AnyMessage]) -> str:
    """取最后一条有文本的 AI 消息，跳过只带 tool_calls 的空消息。"""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and isinstance(message.content, str):
            if message.content.strip():
                return message.content
    return ""


async def _build_input(
    graph, config: dict, request: ChatRequest
) -> dict:
    """有历史时只送增量字段，避免覆盖 Checkpoint 中已有的会话上下文。"""
    if getattr(graph, "checkpointer", None) is not None:
        snapshot = await graph.aget_state(config)
        if snapshot.values:
            payload: dict = {
                "messages": [HumanMessage(content=request.message)],
                "platform": request.platform,
                "order_id": request.order_id,
                # 每轮重新加载订单与核验，但保留历史与已核验的邮箱后缀
                "is_verified": False,
                "unified_order": None,
            }
            if request.buyer_email_suffix is not None:
                payload["buyer_email_suffix"] = request.buyer_email_suffix
            return payload

    return build_initial_state(
        platform=request.platform,
        order_id=request.order_id,
        buyer_email_suffix=request.buyer_email_suffix,
        messages=[HumanMessage(content=request.message)],
    )


@router.post("", response_model=ChatResponse)
async def chat(request: ChatRequest, http_request: Request) -> ChatResponse:
    conversation_id = request.conversation_id or uuid4().hex
    config = {"configurable": {"thread_id": conversation_id}}
    graph = getattr(http_request.app.state, "graph", None) or _stateless_graph

    try:
        payload = await _build_input(graph, config, request)
        result = await graph.ainvoke(payload, config=config)
    except Exception:
        logger.exception(
            "对话图执行失败: platform=%s order_id=%s conversation_id=%s",
            request.platform,
            request.order_id,
            conversation_id,
        )
        raise HTTPException(
            status_code=503, detail="对话服务暂时不可用，请稍后重试。"
        ) from None

    is_verified = bool(result.get("is_verified"))
    return ChatResponse(
        reply=_last_ai_text(result["messages"]),
        conversation_id=conversation_id,
        order_id=result.get("order_id"),
        # 未通过入口加载 / 核验时 Router 并未运行，不应返回默认的 other
        intent=result.get("intent") if is_verified else None,
        is_verified=is_verified,
    )
