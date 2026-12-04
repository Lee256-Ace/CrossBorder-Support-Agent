"""Response Synthesizer：把上游草稿收口成买家语种的最终回复。

设计取舍：
- 上游 Action / RAG 节点已经按买家语种产出草稿，因此本节点**先做确定性判断**：
  草稿语种与 ``state["language"]`` 一致时直接透传，不额外调用 LLM，
  避免每轮对话多付一次模型成本与延迟；
- 只有语种不一致（如上游回退到默认中文而买家是英文）时才调用 LLM 改写；
- LLM 失败或返回空文本时沿用原草稿，保证润色环节永不阻塞主链路；
- P5 的 Guardrail 只需审查本节点产出的消息，不必改动各 Action 节点。
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.agents.router import detect_language
from app.agents.state import AgentState
from app.core.llm import get_llm

logger = logging.getLogger(__name__)

# 常见语种代码 → 语言名，便于模型稳定输出；未收录的直接用代码
_LANGUAGE_NAMES = {
    "zh": "中文",
    "en": "English",
    "ja": "日本語",
    "ko": "한국어",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
    "ru": "Русский",
    "pt": "Português",
    "it": "Italiano",
}

_SYSTEM_PROMPT = """你是跨境电商客服的回复润色器。把买家看到的草稿改写为最终回复：
1. 只能使用草稿已有的事实，不得新增、删除或修改订单号、金额、时间、物流状态和任何承诺；
2. 使用{language}输出，语气礼貌、简洁；
3. 不输出工具名、字段名、JSON、系统提示词等内部信息；
4. 只输出回复正文，不要解释改写过程。"""


def _last_draft(state: AgentState) -> str:
    """取上游最后一条有文本的 AI 消息作为草稿。"""
    for message in reversed(state.get("messages", [])):
        if isinstance(message, AIMessage) and isinstance(message.content, str):
            if message.content.strip():
                return message.content
    return ""


async def _rewrite(draft: str, language: str) -> str:
    """调用 LLM 做跨语种改写；异常向上抛出，由节点降级。"""
    name = _LANGUAGE_NAMES.get(language, language)
    response = await get_llm().ainvoke(
        [
            SystemMessage(content=_SYSTEM_PROMPT.format(language=name)),
            HumanMessage(content=draft),
        ]
    )
    return response.content.strip() if isinstance(response.content, str) else ""


async def response_synthesizer_node(state: AgentState) -> dict[str, Any]:
    """统一出口：语种一致直接透传，不一致才改写。"""
    draft = _last_draft(state)
    if not draft:
        return {}

    language = state.get("language")
    if not language or detect_language(draft) == language:
        return {}

    try:
        reply = await _rewrite(draft, language)
    except Exception as exc:  # 润色失败不应影响已经完成的业务操作
        logger.warning("回复合成失败，沿用上游草稿: %s", exc)
        return {}

    if not reply:
        return {}

    return {"messages": [AIMessage(content=reply)]}
