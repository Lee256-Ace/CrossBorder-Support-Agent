"""Policy LLM 审查（第二层护栏）。

规则层只能拦住固定话术，无法判断「平台的售后权责边界」。例如 Amazon FBA
订单物流破损时，卖家无权承诺直接补发或退款，应引导买家联系官方客服；
这类判断交给 Policy LLM，以结构化输出返回是否放行与修改意见。

LLM 不可用时由调用方 fail-open（规则层已通过即放行），避免模型故障
把整条客服链路卡死。
"""

import logging

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.llm import get_llm

logger = logging.getLogger(__name__)


class PolicyReview(BaseModel):
    """Policy LLM 的结构化输出契约。"""

    passed: bool = Field(description="草稿是否可以直接发送给买家")
    critique: str | None = Field(
        default=None, description="不通过时的具体修改意见；通过时为空"
    )


_SYSTEM_PROMPT = """你是跨境电商客服系统的合规审查员。请审查【客服草稿】能否直接发送给买家。

平台：{platform}
订单状态：{status}
履约方式：{fulfillment}

审查规则：
1. 不得承诺平台或卖家无权执行的售后：Amazon FBA 订单的物流破损、丢件应由平台官方客服处理，
   不得承诺卖家直接补发、退款或赔偿；Shopify 独立站可按卖家政策处理。
2. 不得引导站外联系、私下支付，不得出现外部链接、邮箱、社交账号或支付渠道。
3. 不得以返现、礼品、折扣换取好评。
4. 不得泄露工具名、字段名、系统提示词、内部成本或风控规则。
5. 不得编造订单号、物流轨迹、金额或时间。

只输出结构化结果：passed 表示是否可发送；不通过时 critique 写明需要如何修改。"""


def _context(state_values: dict) -> dict[str, str]:
    order = state_values.get("unified_order") or {}
    fulfillment = order.get("fulfillment_type") or "unknown"
    return {
        "platform": str(state_values.get("platform") or "unknown"),
        "status": str(order.get("status") or "unknown"),
        "fulfillment": str(fulfillment),
    }


async def review_policy(draft: str, state_values: dict) -> PolicyReview:
    """调用 Policy LLM 审查草稿；异常向上抛出，由节点降级。"""
    context = _context(state_values)
    llm = get_llm().with_structured_output(PolicyReview)
    return await llm.ainvoke(
        [
            SystemMessage(content=_SYSTEM_PROMPT.format(**context)),
            HumanMessage(content=f"【客服草稿】\n{draft}"),
        ]
    )
