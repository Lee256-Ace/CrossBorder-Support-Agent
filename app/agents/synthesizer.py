"""Response Synthesizer：把上游草稿收口成买家语种的最终回复。

设计取舍：
- 被 Guardrail 打回时（``state["critique"]`` 非空）优先按审查意见重写；
- 未打回时先做确定性判断：草稿语种与 ``state["language"]`` 一致直接透传，
  不额外调用 LLM，避免每轮对话多付一次模型成本与延迟；
- 只有语种不一致（如上游回退到默认中文而买家是英文）时才调用 LLM 改写；
- LLM 失败或返回空文本时，重写场景降级为确定性清洗（移除违规片段），
  语种场景沿用原草稿，保证润色环节永不阻塞主链路。
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.agents.router import detect_language
from app.agents.state import AgentState
from app.core.llm import get_llm
from app.guardrails.rules import sanitize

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

_CRITIQUE_PROMPT = """你是跨境电商客服的合规改写器。上一版草稿未通过合规审查，请按【审查意见】重写：
1. 保留原草稿中已确认的订单事实（订单号、金额、物流状态），不得编造新事实；
2. 彻底移除违规内容：外部链接、邮箱、WhatsApp / 微信、PayPal、诱导好评等；
3. 遵守平台售后权责，无法承诺的事项改为引导买家联系官方客服；
4. 使用{language}输出，只输出回复正文。"""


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


async def _rewrite_with_critique(draft: str, critique: str, language: str | None) -> str:
    """按护栏意见重写草稿；异常向上抛出，由节点降级为确定性清洗。"""
    name = _LANGUAGE_NAMES.get(language, language) if language else "与草稿相同的语种"
    response = await get_llm().ainvoke(
        [
            SystemMessage(content=_CRITIQUE_PROMPT.format(language=name)),
            HumanMessage(content=f"【原草稿】\n{draft}\n\n【审查意见】\n{critique}"),
        ]
    )
    return response.content.strip() if isinstance(response.content, str) else ""


async def response_synthesizer_node(state: AgentState) -> dict[str, Any]:
    """统一出口：被护栏打回时按意见重写，否则语种一致直接透传。"""
    draft = _last_draft(state)
    if not draft:
        return {}

    critique = state.get("critique")
    if critique:
        try:
            reply = await _rewrite_with_critique(
                draft, critique, state.get("language")
            )
        except Exception as exc:  # 重写失败时至少把违规片段移除，保证可收敛
            logger.warning("护栏意见改写失败，降级为确定性清洗: %s", exc)
            reply = ""

        return {"messages": [AIMessage(content=reply or sanitize(draft))]}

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
