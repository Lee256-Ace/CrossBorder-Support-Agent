"""Order Action Node：身份校验 + 按平台动态绑定工具 + 工具执行。

流程：
1. ``is_verified`` 为 False 时直接要求买家核验身份，不创建 LLM 客户端，
   更不会绑定任何写操作工具；
2. 校验通过后按 ``state["platform"]`` 取适配器，``build_tools()`` 只返回
   该平台允许的能力（Amazon 天然没有改单工具）；
3. LLM 以工具调用方式选择操作，节点执行工具并把结果写回消息历史；
4. 工具轮次有上限，超限转人工，避免模型反复调用造成死循环。
"""

import json
import logging
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    SystemMessage,
    ToolMessage,
)

from app.adapters.factory import get_adapter
from app.agents.state import AgentState
from app.agents.tools import build_tools
from app.core.llm import get_llm
from app.core.metrics import metrics

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 3

_VERIFICATION_PROMPT = (
    "为保护账户安全，请先完成身份核验：提供下单邮箱后 4 位或原收货邮编。"
)

# LLM 超时 / 限流 / 接口异常时的诚实兜底：不确认成功，也不谎称失败。
_LLM_FAILURE_REPLY = "系统暂时无法确认操作结果，请稍后核实或联系人工客服。"


def _system_prompt(state: AgentState) -> str:
    order = state.get("unified_order") or {}
    return f"""你是跨境电商客服的订单操作 Agent。当前订单上下文：
- 订单号：{order.get("order_id")}
- 平台：{state.get("platform")}
- 状态：{order.get("status")}
- 商品：{order.get("items_summary")}
- 物流单号：{order.get("tracking_no")}

执行规则：
1. 只能调用已绑定的工具，不得编造订单号、物流轨迹或处理结果。
2. 写操作的幂等键由系统按「订单 + 操作 + 参数」自动生成，你不需要也不能传入。
3. 工具返回 ok=false 时必须如实告知原因，不能假装成功。
4. 用买家的语种回复（当前识别语种：{state.get("language") or "未知"}）。"""


def _tool_ok(content: str) -> bool:
    """工具返回 JSON 中 ``ok`` 显式为 false 才算失败；非 JSON 视为调用成功。"""
    try:
        payload = json.loads(content)
    except (TypeError, ValueError):
        return True
    return not (isinstance(payload, dict) and payload.get("ok") is False)


async def _execute_tool(tool_map, name: str, args: dict[str, Any]) -> str:
    """执行单个工具调用，把异常转成结构化错误回灌给模型。"""
    tool = tool_map.get(name)
    if tool is None:
        metrics.record_tool_call(name, ok=False)
        return json.dumps(
            {"ok": False, "error": "tool_not_available", "tool": name},
            ensure_ascii=False,
        )
    try:
        content = await tool.ainvoke(args)
    except Exception as exc:  # 工具层 / 适配器异常的边界
        logger.warning("订单工具 %s 执行失败: %s", name, exc)
        metrics.record_tool_call(name, ok=False)
        return json.dumps(
            {"ok": False, "error": str(exc), "tool": name},
            ensure_ascii=False,
        )

    metrics.record_tool_call(name, ok=_tool_ok(content))
    return content


async def order_agent_node(state: AgentState) -> dict[str, Any]:
    """Order Action Node 入口。"""
    if not state.get("is_verified", False):
        return {"messages": [AIMessage(content=_VERIFICATION_PROMPT)]}

    order = state.get("unified_order") or {}
    order_id = order.get("order_id")
    if not order_id:
        return {"messages": [AIMessage(content="未找到关联订单，请提供订单号后再试。")]}

    platform = state.get("platform")
    if platform is None:
        return {"messages": [AIMessage(content="缺少平台信息，无法执行订单操作。")]}

    tools = build_tools(get_adapter(platform))
    tool_map = {tool.name: tool for tool in tools}

    conversation: list[BaseMessage] = [
        SystemMessage(content=_system_prompt(state)),
        *state.get("messages", []),
    ]
    new_messages: list[BaseMessage] = []
    bound_llm = get_llm().bind_tools(tools)

    for round_index in range(MAX_TOOL_ROUNDS):
        try:
            response = await bound_llm.ainvoke(conversation)
        except Exception as exc:
            # 模型超时 / 限流 / 接口异常：保留已完成的消息与工具结果，
            # 追加诚实兜底，避免一次模型故障让整个请求 503。
            logger.warning(
                "订单 %s 第 %s 轮 LLM 调用失败，降级为兜底提示: %s",
                order_id,
                round_index + 1,
                exc,
            )
            return {
                "messages": [
                    *new_messages,
                    AIMessage(content=_LLM_FAILURE_REPLY),
                ]
            }

        conversation.append(response)
        new_messages.append(response)

        if not response.tool_calls:
            return {"messages": new_messages}

        for call in response.tool_calls:
            content = await _execute_tool(tool_map, call["name"], call["args"])
            tool_message = ToolMessage(content=content, tool_call_id=call["id"])
            conversation.append(tool_message)
            new_messages.append(tool_message)

    logger.warning("订单 %s 工具调用超过 %s 轮，转人工", order_id, MAX_TOOL_ROUNDS)
    return {
        "messages": [
            *new_messages,
            AIMessage(content="该请求需要人工协助，已转交客服专员处理。"),
        ]
    }
