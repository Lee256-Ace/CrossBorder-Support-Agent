"""LLM 重排：用现有 chat 模型给候选片段打相关性分。

为什么不用 BGE-Reranker：
- 本地 cross-encoder 需要下载大模型，当前环境网络不可行；
- 现有 chat 模型已经支持多语言与结构化输出，可以作为在线重排替代。

行为：
- 逐条给候选打 0.0~1.0 分；
- 低于阈值（默认 0.45）的片段直接丢弃；
- LLM 调用失败时回退到混合检索顺序，避免重排故障拖垮 RAG。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.llm import get_llm

logger = logging.getLogger(__name__)

DEFAULT_TOP_K = 3
DEFAULT_THRESHOLD = 0.45


class RerankItem(BaseModel):
    """单个候选的相关性分数。"""

    index: int = Field(ge=0, description="候选编号，从 0 开始")
    score: float = Field(ge=0.0, le=1.0, description="与买家问题的相关性，0~1")


class RerankResult(BaseModel):
    """重排器的结构化输出契约。"""

    scores: list[RerankItem] = Field(default_factory=list)


_SYSTEM_PROMPT = """你是跨境电商说明书检索重排器。判断每个候选片段对回答买家问题的帮助程度，给出 0.0 到 1.0 的分数：
- 1.0：直接包含答案或关键排查步骤
- 0.5：部分相关，需要结合其他片段
- 0.0：无关，或只涉及其他问题

必须为每个候选都给出分数。只输出结构化结果，不要解释。"""


def _format_candidates(documents: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[{index}] {document.get('text', '').strip()}"
        for index, document in enumerate(documents)
    )


def _score_map(result: RerankResult, total: int) -> dict[int, float]:
    """把结构化结果转成 index -> 分数；越界与重复索引做安全处理。"""
    scores: dict[int, float] = {}
    for item in result.scores:
        if 0 <= item.index < total:
            scores[item.index] = max(scores.get(item.index, 0.0), item.score)
    return scores


async def rerank_documents(
    query: str,
    documents: list[dict[str, Any]],
    *,
    top_k: int = DEFAULT_TOP_K,
    threshold: float | None = None,
) -> list[dict[str, Any]]:
    """对候选片段做 LLM 重排。

    Args:
        query: 买家问题。
        documents: 混合检索返回的候选片段。
        top_k: 最终保留条数。
        threshold: 相关性阈值；为空时读取 ``RAG_RERANK_THRESHOLD``。

    Returns:
        按重排分数降序的片段，附带 ``rerank_score``；
        全部低于阈值时返回空列表；LLM 失败时返回原顺序的前 ``top_k`` 条。
    """
    if not documents:
        return []

    threshold = (
        settings.RAG_RERANK_THRESHOLD if threshold is None else threshold
    )

    try:
        llm = get_llm().with_structured_output(RerankResult)
        result = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(
                    content=(
                        f"买家问题：\n{query}\n\n"
                        f"候选片段：\n{_format_candidates(documents)}"
                    )
                ),
            ]
        )
    except Exception as exc:  # LLM 超时 / 限流 / 结构化解析失败
        logger.warning("LLM 重排失败，回退到混合检索顺序: %s", exc)
        return documents[:top_k]

    if isinstance(result, dict):
        result = RerankResult.model_validate(result)

    scores = _score_map(result, len(documents))
    reranked: list[dict[str, Any]] = []
    for index, document in enumerate(documents):
        score = scores.get(index)
        if score is None or score < threshold:
            continue
        enriched = dict(document)
        enriched["rerank_score"] = round(float(score), 4)
        reranked.append(enriched)

    reranked.sort(
        key=lambda document: (
            -document["rerank_score"],
            -document.get("score", 0.0),
            document["id"],
        )
    )
    return reranked[:top_k]
