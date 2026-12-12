"""仿真对话入口：HTTP 请求 → LangGraph 图 → 最终回复 / 待审批。

图实例在应用启动时构建（见 ``app.main`` 的 lifespan）；若 Checkpointer 可用，
同一 ``conversation_id`` 的请求共享对话历史，买家无需重复提供核验信息。
Checkpointer 不可用时自动降级为无状态模块级图，单轮行为不变。

P5 起，命中人工审批条件的回复会挂起在 ``human_approval`` 节点前：
本接口返回 ``status=pending_approval`` 并落一条审批工单，
由 ``POST /api/approvals/{thread_id}/resume`` 恢复。
"""

import logging
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import build_graph
from app.agents.state import Intent, build_initial_state
from app.core.database import get_db
from app.core.metrics import metrics
from app.core.observability import build_trace_config
from app.schemas.unified import Platform
from app.services.alerts import notify_pending_approval
from app.services.approvals import upsert_pending

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["Chat"])

# 无 checkpointer（未启动 lifespan / 降级）时的兜底图，保证单轮可用
_stateless_graph = build_graph()

_PENDING_REPLY = "您的请求已转人工审核，请稍候，客服专员会尽快处理。"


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
    # completed：已直接回复；pending_approval：已挂起等待人工审批
    status: str = "completed"
    approval_id: int | None = None
    approval_reason: str | None = None


def _last_ai_text(messages: list[AnyMessage]) -> str:
    """取最后一条有文本的 AI 消息，跳过只带 tool_calls 的空消息。"""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and isinstance(message.content, str):
            if message.content.strip():
                return message.content
    return ""


def _build_input(
    snapshot: Any, request: ChatRequest
) -> dict:
    """有历史时只送增量字段，避免覆盖 Checkpoint 中已有的会话上下文。"""
    if snapshot is not None and snapshot.values:
        payload: dict = {
            "messages": [HumanMessage(content=request.message)],
            "platform": request.platform,
            "order_id": request.order_id,
            # 每轮重新加载订单与核验，但保留历史与已核验的邮箱后缀
            "is_verified": False,
            "unified_order": None,
            # 审批与护栏状态按轮次重置，避免上一轮的批准放行本轮高危请求
            "guardrail_attempts": 0,
            "critique": None,
            "approval_required": False,
            "approval_reason": None,
            "approval_kind": None,
            "approval_decision": None,
            "approval_status": None,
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


def _is_pending(snapshot: Any) -> bool:
    """会话是否正挂起在人工审批节点前。"""
    return bool(snapshot is not None and "human_approval" in tuple(snapshot.next or ()))


def _intent_value(intent: Any) -> str | None:
    """把 Intent 枚举转成指标用的字符串键。"""
    if intent is None:
        return None
    return str(getattr(intent, "value", intent))


def _guardrail_passed(values: dict) -> bool:
    """判断本轮回复是否通过护栏。

    审批原因为 ``guardrail`` 表示连续未通过；``risk`` 只说明需要人工确认，
    回复本身已通过合规审查。
    """
    critique = str(values.get("critique") or "").strip()
    return not critique and values.get("approval_kind") != "guardrail"


async def _pending_response(
    db: AsyncSession,
    *,
    conversation_id: str,
    values: dict,
) -> ChatResponse:
    """落审批工单并推送告警；数据库故障不阻塞挂起结果的返回。"""
    approval_id: int | None = None
    reason = values.get("approval_reason")
    draft = _last_ai_text(values.get("messages", []))

    try:
        record = await upsert_pending(
            db,
            thread_id=conversation_id,
            order_id=values.get("order_id"),
            platform=str(values.get("platform") or ""),
            intent=str(values.get("intent") or "") or None,
            risk_score=float(values.get("risk_score") or 0.0),
            reason=reason or "命中人工审批条件",
            draft_reply=draft,
        )
        approval_id = record.id
        await notify_pending_approval(
            {
                "thread_id": conversation_id,
                "approval_id": record.id,
                "order_id": record.order_id,
                "platform": record.platform,
                "intent": record.intent,
                "risk_score": record.risk_score,
                "reason": record.reason,
                "draft_reply": record.draft_reply,
            }
        )
    except Exception:
        logger.warning("审批工单落库失败: thread_id=%s", conversation_id, exc_info=True)

    return ChatResponse(
        reply=_PENDING_REPLY,
        conversation_id=conversation_id,
        order_id=values.get("order_id"),
        intent=values.get("intent"),
        is_verified=bool(values.get("is_verified")),
        status="pending_approval",
        approval_id=approval_id,
        approval_reason=reason,
    )


@router.post("", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
) -> ChatResponse:
    conversation_id = request.conversation_id or uuid4().hex
    # 未配置 Langfuse 时 build_trace_config 返回空 dict，合并后行为不变
    config = {
        "configurable": {"thread_id": conversation_id},
        **build_trace_config(
            name="chat",
            trace_id=getattr(http_request.state, "trace_id", None),
            session_id=conversation_id,
            metadata={
                "platform": str(request.platform),
                "order_id": request.order_id,
            },
            tags=["chat"],
        ),
    }
    graph = getattr(http_request.app.state, "graph", None) or _stateless_graph
    has_checkpointer = getattr(graph, "checkpointer", None) is not None

    started = perf_counter()
    outcome = "error"
    final_intent: str | None = None
    guardrail_passed: bool | None = None

    try:
        snapshot = await graph.aget_state(config) if has_checkpointer else None

        # 已有挂起工单时不再执行新一轮，避免重复写操作与重复工单
        if _is_pending(snapshot):
            values = dict(snapshot.values)
            outcome = "pending_approval"
            final_intent = _intent_value(values.get("intent"))
            guardrail_passed = _guardrail_passed(values)
            return await _pending_response(
                db, conversation_id=conversation_id, values=values
            )

        payload = _build_input(snapshot, request)
        result = await graph.ainvoke(payload, config=config)

        if has_checkpointer:
            snapshot = await graph.aget_state(config)
            if _is_pending(snapshot):
                values = dict(snapshot.values)
                outcome = "pending_approval"
                final_intent = _intent_value(values.get("intent"))
                guardrail_passed = _guardrail_passed(values)
                return await _pending_response(
                    db, conversation_id=conversation_id, values=values
                )

        is_verified = bool(result.get("is_verified"))
        outcome = "completed"
        final_intent = _intent_value(result.get("intent")) if is_verified else None
        # 未核验的请求在 Router 前就结束，没有进入护栏，不计入合规率
        guardrail_passed = _guardrail_passed(result) if is_verified else None

        return ChatResponse(
            reply=_last_ai_text(result["messages"]),
            conversation_id=conversation_id,
            order_id=result.get("order_id"),
            # 未通过入口加载 / 核验时 Router 并未运行，不应返回默认的 other
            intent=result.get("intent") if is_verified else None,
            is_verified=is_verified,
        )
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
    finally:
        metrics.record_request(
            duration_ms=(perf_counter() - started) * 1000,
            status=outcome,
            intent=final_intent,
            guardrail_passed=guardrail_passed,
        )
