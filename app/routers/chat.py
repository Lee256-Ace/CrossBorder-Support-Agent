"""仿真对话入口：HTTP 请求 → LangGraph 图 → 最终回复。

图实例在模块加载时编译一次；节点本身无请求级可变状态，可并发调用。
响应只返回会话结果与必要元信息，不暴露订单快照和身份核验材料。
"""

import logging

from fastapi import APIRouter, HTTPException
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from pydantic import BaseModel, Field

from app.agents.graph import build_graph
from app.agents.state import Intent, build_initial_state
from app.schemas.unified import Platform

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["Chat"])

_graph = build_graph()


class ChatRequest(BaseModel):
    platform: Platform
    order_id: str = Field(min_length=1, max_length=32)
    message: str = Field(min_length=1, max_length=2000)
    # 下单邮箱后 4 位或原邮编；缺失时核验节点会拒绝并返回提示
    buyer_email_suffix: str | None = Field(default=None, max_length=8)


class ChatResponse(BaseModel):
    reply: str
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


@router.post("", response_model=ChatResponse)
async def chat(request: ChatRequest) -> ChatResponse:
    state = build_initial_state(
        platform=request.platform,
        order_id=request.order_id,
        buyer_email_suffix=request.buyer_email_suffix,
        messages=[HumanMessage(content=request.message)],
    )

    try:
        result = await _graph.ainvoke(state)
    except Exception:
        logger.exception(
            "对话图执行失败: platform=%s order_id=%s",
            request.platform,
            request.order_id,
        )
        raise HTTPException(
            status_code=503, detail="对话服务暂时不可用，请稍后重试。"
        ) from None

    is_verified = bool(result.get("is_verified"))
    return ChatResponse(
        reply=_last_ai_text(result["messages"]),
        order_id=result.get("order_id"),
        # 未通过入口加载 / 核验时 Router 并未运行，不应返回默认的 other
        intent=result.get("intent") if is_verified else None,
        is_verified=is_verified,
    )
