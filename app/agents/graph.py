"""LangGraph 图装配入口。

P3 第五步拓扑：

    START → router ─┬→ order_agent（真实节点）─┐
                    ├→ rag_agent（占位）      ─┤
                    ├→ human_review（占位）   ─┤→ END
                    └→ fallback（占位）       ─┘

Router 使用 app.agents.router；order_agent 已接入真实工具调用链路，
其余分支仍为占位节点，待后续阶段替换。
"""

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from app.agents.order_agent import order_agent_node
from app.agents.router import router_node
from app.agents.state import AgentState, Intent

# 风险分达到该阈值直接转人工审批（P5 接入真正的 HITL 挂起）
RISK_THRESHOLD = 0.7

_ROUTE_NODES = ("order_agent", "rag_agent", "human_review", "fallback")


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


def build_graph():
    """组装并编译带 Router 条件边的状态图。"""
    builder = StateGraph(AgentState)

    builder.add_node("router", router_node)
    builder.add_node("order_agent", order_agent_node)
    builder.add_node("rag_agent", rag_agent_stub)
    builder.add_node("human_review", human_review_stub)
    builder.add_node("fallback", fallback_stub)

    builder.add_edge(START, "router")
    builder.add_conditional_edges(
        "router",
        route_after_router,
        {name: name for name in _ROUTE_NODES},
    )
    for name in _ROUTE_NODES:
        builder.add_edge(name, END)

    return builder.compile()
