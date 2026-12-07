"""LangGraph 图装配入口。

P5 拓扑：

    START → load_order ─┬→ verify_identity ─┬→ router ─┬→ order_agent ─┐
                        │                   │           ├→ rag_agent   ─┤→ response_synthesizer
                        │                   │           └→ fallback    ─┘        ↓
                        │                   │                                guardrail
                        │                   │                    ┌────────────┼────────────┐
                        │                   │                    ↓            ↓            ↓
                        │                   │             response_synthesizer  human_approval  END
                        │                   │              （Self-Correction）（HITL 挂起）
                        └→ END（加载失败）  └→ END（核验失败）

- guardrail 位于所有对外回复之后，规则 + Policy LLM 双重审查；
- 未通过且未超过重试上限时写 ``critique``，回边到 Synthesizer 重写；
- 超过上限、风险分过高、大额退款或理赔关键词触发 ``human_approval``；
- 有 Checkpointer 时在 ``human_approval`` 前静态挂起，等待人工恢复。
"""

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agents.entry import load_order_node, verify_identity_node
from app.agents.human_approval import human_approval_node
from app.agents.order_agent import order_agent_node
from app.agents.rag_agent import rag_agent_node
from app.agents.router import router_node
from app.agents.state import AgentState, Intent
from app.agents.synthesizer import response_synthesizer_node
from app.guardrails.node import guardrail_node, route_after_guardrail

_ROUTE_NODES = ("order_agent", "rag_agent", "fallback")

# 业务分支统一经 Synthesizer → Guardrail 收口
_SYNTHESIZED_NODES = ("order_agent", "rag_agent", "fallback")


def route_after_load(state: AgentState) -> str:
    """订单加载成功才进入身份核验，否则短路到 END。"""
    return "verify_identity" if state.get("unified_order") else "abort"


def route_after_verify(state: AgentState) -> str:
    """身份核验通过才进入 Router，否则短路到 END。"""
    return "proceed" if state.get("is_verified") else "abort"


def route_after_router(state: AgentState) -> str:
    """按意图分流；高风险判断在护栏之后统一进行，确保先有可审查的草稿。"""
    intent = state.get("intent", Intent.OTHER)
    if intent == Intent.TROUBLESHOOTING:
        return "rag_agent"
    if intent in {Intent.LOGISTICS, Intent.ADDRESS_CHANGE, Intent.RETURN}:
        return "order_agent"
    return "fallback"


def fallback_stub(state: AgentState) -> dict[str, Any]:
    """占位：意图不明确时的兜底回复。"""
    from langchain_core.messages import AIMessage

    return {"messages": [AIMessage(content="[占位] 兜底节点：请补充更多信息。")]}


def build_graph(checkpointer: Any | None = None):
    """组装并编译状态图；传入 checkpointer 时启用多轮持久化与 HITL 挂起。"""
    builder = StateGraph(AgentState)

    builder.add_node("load_order", load_order_node)
    builder.add_node("verify_identity", verify_identity_node)
    builder.add_node("router", router_node)
    builder.add_node("order_agent", order_agent_node)
    builder.add_node("rag_agent", rag_agent_node)
    builder.add_node("fallback", fallback_stub)
    builder.add_node("response_synthesizer", response_synthesizer_node)
    builder.add_node("guardrail", guardrail_node)
    builder.add_node("human_approval", human_approval_node)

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

    builder.add_edge("response_synthesizer", "guardrail")
    builder.add_conditional_edges(
        "guardrail",
        route_after_guardrail,
        {
            "retry": "response_synthesizer",
            "human_approval": "human_approval",
            "end": END,
        },
    )
    builder.add_edge("human_approval", END)

    # 静态断点需要 Checkpointer 才能持久化并恢复；无状态模式直接执行节点
    interrupt = ["human_approval"] if checkpointer is not None else None
    return builder.compile(checkpointer=checkpointer, interrupt_before=interrupt)
