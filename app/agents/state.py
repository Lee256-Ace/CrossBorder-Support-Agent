"""LangGraph 多 Agent 共享状态定义。

``AgentState`` 是 Router / Order / RAG / Synthesizer / Guardrail 节点共用的
状态载体。LangGraph 会把「节点返回的部分字段」合并回全局状态，合并规则
由每个字段的 reducer 决定：

- ``messages`` 使用 ``add_messages``：节点只需返回新增消息，历史自动累积，
  并支持按 message id 去重与删除。
- 其余字段为整值覆盖：节点返回什么，就用什么替换旧值。

状态后续会被 Checkpointer（P3 接入 ``AsyncPostgresSaver``）序列化，
因此字段值必须可 JSON 序列化。``unified_order`` 因而存统一模型的 JSON 字典，
而不是 Pydantic 实例；节点需要类型能力时再 ``UnifiedOrder.model_validate`` 还原。
"""

from enum import StrEnum
from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.schemas.unified import Platform, UnifiedOrder


class Intent(StrEnum):
    """Router 输出的意图标签，图的条件边按此路由。"""

    LOGISTICS = "logistics"
    ADDRESS_CHANGE = "address_change"
    RETURN = "return"
    TROUBLESHOOTING = "troubleshooting"
    OTHER = "other"


class AgentState(TypedDict):
    """图内共享状态，字段含义见 docs/ARCHITECTURE.md 4.1。"""

    # 对话历史：节点返回新消息即可，由 add_messages 合并而非覆盖
    messages: Annotated[list[AnyMessage], add_messages]

    # 当前平台，决定可用工具集合（写操作按平台物理隔离）
    platform: NotRequired[Platform]

    # 待加载的订单号：图入口用它调用适配器拉取订单
    order_id: NotRequired[str | None]

    # 买家提供的核验信息（下单邮箱后 4 位），仅用于核验，不对外返回
    buyer_email_suffix: NotRequired[str | None]

    # 买家身份是否已核验；未核验禁止执行任何写操作
    is_verified: NotRequired[bool]

    # 统一订单快照（UnifiedOrder.model_dump(mode="json")），含物流 / 清关上下文
    unified_order: NotRequired[dict[str, Any] | None]

    # 买家消息语种（ISO 639-1），由 Router 识别，供多语言回复使用
    language: NotRequired[str | None]

    # 意图标签，决定路由到 Order / RAG / 人工
    intent: NotRequired[Intent]

    # 客诉风险分，0.0 ~ 1.0，越高越可能转人工
    risk_score: NotRequired[float]

    # RAG 召回的知识片段（dict：page_content + metadata）
    retrieved_docs: NotRequired[list[dict[str, Any]]]

    # 护栏打回意见；非空表示草稿需要重写
    critique: NotRequired[str | None]

    # 护栏已拦截次数；达到上限后转人工审批
    guardrail_attempts: NotRequired[int]

    # 是否需要人工审批，以及触发原因 / 来源（risk 或 guardrail）
    approval_required: NotRequired[bool]
    approval_reason: NotRequired[str | None]
    approval_kind: NotRequired[str | None]

    # 人工审批决定：由 /api/approvals/{thread_id}/resume 注入
    approval_decision: NotRequired[dict[str, Any] | None]
    # approved / rejected；一旦批准，后续护栏不再重复挂起
    approval_status: NotRequired[str | None]


def build_initial_state(
    *,
    platform: Platform | str,
    order_id: str | None = None,
    unified_order: UnifiedOrder | dict[str, Any] | None = None,
    buyer_email_suffix: str | None = None,
    is_verified: bool = False,
    messages: list[AnyMessage] | None = None,
) -> AgentState:
    """构造图入口的初始状态，并在系统边界做一次校验。

    - ``platform`` 允许传字符串（如 Webhook 原始值），统一转换为枚举；
    - ``order_id`` 是待加载订单号；若已传 ``unified_order`` 而未显式给
      ``order_id``，则从订单快照中补全；
    - ``unified_order`` 允许传 Pydantic 模型，统一转成 JSON 字典，
      既保证 Checkpointer 可序列化，也避免节点间传递可变模型实例。
    """
    order = unified_order
    if isinstance(order, UnifiedOrder):
        order = order.model_dump(mode="json")

    if order_id is None and isinstance(order, dict):
        order_id = order.get("order_id")

    return {
        "messages": list(messages or []),
        "platform": Platform(platform),
        "order_id": order_id,
        "buyer_email_suffix": buyer_email_suffix,
        "is_verified": is_verified,
        "unified_order": order,
        "language": None,
        "intent": Intent.OTHER,
        "risk_score": 0.0,
        "retrieved_docs": [],
        "critique": None,
        "guardrail_attempts": 0,
        "approval_required": False,
        "approval_reason": None,
        "approval_kind": None,
        "approval_decision": None,
        "approval_status": None,
    }
