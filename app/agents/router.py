"""Router 的确定性骨架：语种识别 + 意图分类 + 风险打分。

当前全部用关键词规则实现，目的是先把「分类结果 → 条件边」的拓扑跑通，
测试不依赖 LLM、网络或 API Key。后续接入轻量模型时，只需替换本模块的
函数实现，``router_node`` 的输入输出契约保持不变。
"""

import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.state import AgentState, Intent
from app.core.llm import get_llm

logger = logging.getLogger(__name__)


class RouterDecision(BaseModel):
    """Router 的结构化输出契约，字段顺序与提示词保持一致。"""

    language: str = Field(
        min_length=2, max_length=5, description="ISO 639-1 语种码，如 zh / en / ja"
    )
    intent: Intent = Field(description="意图标签")
    risk_score: float = Field(ge=0.0, le=1.0, description="客诉风险分")


_SYSTEM_PROMPT = """你是跨境电商客服系统的消息路由器。阅读买家最新消息，只输出结构化结果。

intent 只能取以下五个值之一：
- logistics：物流进度、清关、包裹延误或丢失
- address_change：修改收货地址
- return：退货、退款、换货
- troubleshooting：安装、使用、清洁保养、保修、报错等产品使用咨询
- other：其他咨询

language 使用 ISO 639-1 语种码（如 zh / en / ja / ko / de）。
risk_score 取 0.0 到 1.0：出现起诉、律师、投诉、差评、曝光、chargeback
等升级冲突信号时调高。

不要编造订单信息，不要输出结构化字段以外的内容。"""

# 意图关键词：同一句命中多个时，按 _INTENT_PRIORITY 的顺序取第一个。
# 优先级把「写操作 / 售后」放在「咨询类」之前，避免「改地址」被「物流」抢走。
_INTENT_KEYWORDS: dict[Intent, tuple[str, ...]] = {
    Intent.ADDRESS_CHANGE: ("改地址", "修改地址", "收货地址", "address", "adresse"),
    Intent.RETURN: ("退货", "退款", "退换", "return", "refund", "rücksendung"),
    Intent.LOGISTICS: (
        "物流",
        "快递",
        "包裹",
        "到哪",
        "发货",
        "清关",
        "tracking",
        "shipment",
        "delivery",
        "customs",
    ),
    Intent.TROUBLESHOOTING: (
        "报错",
        "故障",
        "安装",
        "无法使用",
        "不能用",
        "保养",
        "清洁",
        "清洗",
        "除垢",
        "保修",
        "水位",
        "使用说明",
        "error",
        "not working",
        "fehler",
        "clean",
        "maintenance",
        "descale",
        "warranty",
        "guarantee",
        "water level",
        "how to use",
        "reinig",
        "pflege",
        "entkalk",
        "garantie",
        "wasserstand",
        "保証",
        "手入れ",
        "掃除",
        "penyelenggaraan",
        "cuci",
        "jaminan",
        "waranti",
        "tahap air",
    ),
}

_INTENT_PRIORITY = (
    Intent.ADDRESS_CHANGE,
    Intent.RETURN,
    Intent.LOGISTICS,
    Intent.TROUBLESHOOTING,
)

# 风险词只覆盖「升级冲突」信号。常规退货 / 退款本身不算高风险，
# 大额退款由后续金额规则 + Human-in-the-loop 判断。
_RISK_KEYWORDS: dict[str, float] = {
    "起诉": 0.8,
    "法院": 0.8,
    "律师": 0.6,
    "曝光": 0.6,
    "投诉": 0.5,
    "差评": 0.5,
    "chargeback": 0.8,
    "sue": 0.8,
    "lawyer": 0.6,
    "complaint": 0.5,
    "bad review": 0.5,
}


def detect_language(text: str) -> str:
    """按字符集识别常见语种，返回 ISO 639-1 代码。

    先判假名 / 韩文 / 汉字，再判西里尔字母与德语变音，其余默认英语。
    这是确定性兜底，接入 LLM 后可替换为更准确的语言识别。
    """
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "ja"
    if any("\uac00" <= ch <= "\ud7af" for ch in text):
        return "ko"
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return "zh"
    if any("\u0400" <= ch <= "\u04ff" for ch in text):
        return "ru"
    if any(ch in "äöüß" for ch in text.lower()):
        return "de"
    return "en"


def classify_intent(text: str) -> Intent:
    """按关键词与优先级把消息归类到五种意图之一。"""
    normalized = text.lower()
    for intent in _INTENT_PRIORITY:
        if any(keyword in normalized for keyword in _INTENT_KEYWORDS[intent]):
            return intent
    return Intent.OTHER


def score_risk(text: str) -> float:
    """累加命中的风险词权重，上限 1.0。"""
    normalized = text.lower()
    return min(
        1.0,
        sum(
            weight
            for keyword, weight in _RISK_KEYWORDS.items()
            if keyword in normalized
        ),
    )


def _last_customer_text(state: AgentState) -> str:
    """取最近一条买家消息的文本；没有买家消息时返回空串。"""
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage) and isinstance(message.content, str):
            return message.content
    return ""


def _rule_based_decision(text: str) -> RouterDecision:
    """关键词规则版分类，用作无 LLM 或调用失败时的降级路径。"""
    return RouterDecision(
        language=detect_language(text),
        intent=classify_intent(text),
        risk_score=score_risk(text),
    )


async def _classify_with_llm(text: str) -> RouterDecision:
    """调用 LLM 做结构化分类；失败时抛异常，由 router_node 降级。"""
    llm = get_llm().with_structured_output(RouterDecision)
    return await llm.ainvoke(
        [
            SystemMessage(content=_SYSTEM_PROMPT),
            HumanMessage(content=text),
        ]
    )


async def router_node(state: AgentState) -> dict[str, Any]:
    """Router 节点：优先用 LLM 输出语种 / 意图 / 风险分，失败则降级到规则。"""
    text = _last_customer_text(state)

    if not text:
        decision = _rule_based_decision(text)
    else:
        try:
            decision = await _classify_with_llm(text)
        except Exception as exc:  # LLM 超时 / 限流 / 结构化解析失败都在此降级
            logger.warning("Router LLM 分类失败，降级为关键词规则: %s", exc)
            decision = _rule_based_decision(text)

    return {
        "language": decision.language,
        "intent": decision.intent,
        "risk_score": decision.risk_score,
    }
