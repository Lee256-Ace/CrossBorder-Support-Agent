"""LangGraph 图装配入口。

P3 入口闭环拓扑：

    START → load_order ─┬→ verify_identity ─┬→ router ─┬→ order_agent（真实）─┐
                        │                   │           ├→ rag_agent（占位）  ─┤→ response_synthesizer → END
                        │                   │           ├→ human_review（占位）→ END
                        │                   │           └→ fallback（占位）   ─┘
                        └→ END（加载失败）  └→ END（核验失败）

load_order 把 platform + order_id 转换成可信的 unified_order；
verify_identity 校验买家身份；任一步失败都直接短路，不进入 Router。
业务分支统一经 response_synthesizer 收口，human_review 留给 P5 的 HITL。
"""

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from app.agents.entry import load_order_node, verify_identity_node
from app.agents.order_agent import order_agent_node
from app.agents.router import router_node
from app.agents.state import AgentState, Intent
from app.agents.synthesizer import response_synthesizer_node

# 风险分达到该阈值直接转人工审批（P5 接入真正的 HITL 挂起）
RISK_THRESHOLD = 0.7

_ROUTE_NODES = ("order_agent", "rag_agent", "human_review", "fallback")


# 业务分支统一经 Synthesizer 收口；人工审批留给 P5 的 HITL
_SYNTHESIZED_NODES = ("order_agent", "rag_agent", "fallback")


def route_after_load(state: AgentState) -> str:
    """订单加载成功才进入身份核验，否则短路到 END。"""
    return "verify_identity" if state.get("unified_order") else "abort"


def route_after_verify(state: AgentState) -> str:
    """身份核验通过才进入 Router，否则短路到 END。"""
    return "proceed" if state.get("is_verified") else "abort"


def route_after_router(state: AgentState) -> str:
    """条件边策略：高风险优先转人工，其余按意图分流。"""
    if state.get("risk_score", 0.0) >= RISK_THRESHOLD:
        return "human_review"

    intent = state.get("intent", Intent.OTHER)
    if intent == Intent.TROUBLESHOOTING:
        return "rag_agent"
    if intent in {Intent.LOGISTICS, Intent.ADDRESS_CHANGE, Intent.RETURN}:
        return "order_agent"
    return "fallback"


def rag_agent_stub(state: AgentState) -> dict[str, Any]:
    """占位：安装 / 故障类问题由 Agentic RAG 处理。"""
    return {"messages": [AIMessage(content="[占位] Agentic RAG 已接管该请求。")]}


def human_review_stub(state: AgentState) -> dict[str, Any]:
    """占位：高风险请求转人工审批。"""
    return {"messages": [AIMessage(content="[占位] 该请求已转人工审批。")]}


def fallback_stub(state: AgentState) -> dict[str, Any]:
    """占位：意图不明确时的兜底回复。"""
    return {"messages": [AIMessage(content="[占位] 兜底节点：请补充更多信息。")]}


def build_graph(checkpointer: Any | None = None):
    """组装并编译状态图；传入 checkpointer 时启用多轮状态持久化。"""
    builder = StateGraph(AgentState)

    builder.add_node("load_order", load_order_node)
    builder.add_node("verify_identity", verify_identity_node)
    builder.add_node("router", router_node)
    builder.add_node("order_agent", order_agent_node)
    builder.add_node("rag_agent", rag_agent_stub)
    builder.add_node("human_review", human_review_stub)
    builder.add_node("fallback", fallback_stub)
    builder.add_node("response_synthesizer", response_synthesizer_node)

    builder.add_edge(START, "load_order")
    builder.add_conditional_edges(
        "load_order",
        route_after_load,
        {"verify_identity": "verify_identity", "abort": END},
    )
    builder.add_conditional_edges(
        "verify_identity",
        route_after_verify,
        {"proceed": "router", "abort": END},
    )
    builder.add_conditional_edges(
        "router",
        route_after_router,
        {name: name for name in _ROUTE_NODES},
    )
    for name in _SYNTHESIZED_NODES:
        builder.add_edge(name, "response_synthesizer")
    builder.add_edge("response_synthesizer", END)
    builder.add_edge("human_review", END)

    return builder.compile(checkpointer=checkpointer)
