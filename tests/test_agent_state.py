"""AgentState 契约测试。

对应 docs/DEVELOPMENT_PLAN.md P3 第一步：状态字段与合并规则必须先固定，
后续 Router / Order / RAG 节点都依赖这套契约。
"""

import json
from decimal import Decimal
from typing import get_args, get_type_hints

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph.message import add_messages

from app.agents.state import AgentState, Intent, build_initial_state
from app.schemas.unified import OrderStatus, Platform, UnifiedOrder


def _messages_reducer():
    """从类型注解中取出 messages 通道的 reducer。"""
    hints = get_type_hints(AgentState, include_extras=True)
    _, reducer = get_args(hints["messages"])
    return reducer


def test_messages_channel_uses_add_messages_reducer():
    """messages 必须使用 add_messages，否则节点返回消息会覆盖历史。"""
    hints = get_type_hints(AgentState, include_extras=True)
    _, reducer = get_args(hints["messages"])

    assert reducer is add_messages


def test_add_messages_accumulates_history():
    """两个节点先后写入消息，历史应按顺序累积。"""
    merged = _messages_reducer()(
        [HumanMessage(content="我的包裹到哪了？", id="m1")],
        [AIMessage(content="正在查询物流轨迹。", id="m2")],
    )

    assert [m.id for m in merged] == ["m1", "m2"]


def test_build_initial_state_defaults():
    """入口状态应补齐默认值，且字符串平台会转换为枚举。"""
    state = build_initial_state(platform="shopify")

    assert state["platform"] == Platform.SHOPIFY
    assert state["order_id"] is None
    assert state["buyer_email_suffix"] is None
    assert state["is_verified"] is False
    assert state["messages"] == []
    assert state["unified_order"] is None
    assert state["language"] is None
    assert state["intent"] == Intent.OTHER
    assert state["risk_score"] == 0.0
    assert state["retrieved_docs"] == []
    assert state["critique"] is None


def test_build_initial_state_serializes_order_to_json_dict():
    """统一订单必须落成 JSON 字典，保证 Checkpointer 可序列化。"""
    order = UnifiedOrder(
        order_id="SHP-9021",
        platform=Platform.SHOPIFY,
        status=OrderStatus.UNFULFILLED,
        paid_amount=Decimal("89.90"),
        currency="USD",
        items_summary="便携咖啡机",
    )

    state = build_initial_state(platform=Platform.SHOPIFY, unified_order=order)
    snapshot = state["unified_order"]

    assert isinstance(snapshot, dict)
    assert snapshot["order_id"] == "SHP-9021"
    # MoneyOut 序列化为 number，便于前端与轨迹日志直接消费
    assert snapshot["paid_amount"] == 89.9
    # 不抛异常即表示快照可被 JSON 序列化
    json.dumps(snapshot, ensure_ascii=False)


def test_build_initial_state_carries_entry_identifiers():
    """入口状态应保留待加载订单号与买家核验信息。"""
    state = build_initial_state(
        platform=Platform.SHOPIFY,
        order_id="SHP-9021",
        buyer_email_suffix="alex",
    )

    assert state["order_id"] == "SHP-9021"
    assert state["buyer_email_suffix"] == "alex"


def test_order_id_is_derived_from_unified_order():
    """调用方已传订单快照时，不必重复传 order_id。"""
    order = UnifiedOrder(
        order_id="SHP-9021",
        platform=Platform.SHOPIFY,
        status=OrderStatus.UNFULFILLED,
        paid_amount=Decimal("89.50"),
        currency="USD",
        items_summary="护眼台灯 * 1",
    )

    state = build_initial_state(platform=Platform.SHOPIFY, unified_order=order)

    assert state["order_id"] == "SHP-9021"


def test_build_initial_state_rejects_unknown_platform():
    """平台值来自外部回调，非法值必须在入口被拒绝。"""
    with pytest.raises(ValueError):
        build_initial_state(platform="temu")
