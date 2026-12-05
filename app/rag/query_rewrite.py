"""Query Rewrite：把买家口语问题改写成说明书检索查询。

触发时机：
- 第一次混合检索 + 重排后没有任何片段达到阈值；
- 用 LLM 把口语化、跨语种的描述改写成中文/中英混合的说明书术语；
- 用改写后的查询再做一次混合检索 + 重排。

改写会保留型号、错误码等精确 token，并补充同义故障现象。
LLM 失败或改写结果为空时返回空串，由调用方走诚实兜底。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.llm import get_llm

logger = logging.getLogger(__name__)

MAX_QUERY_CHARS = 300


class RewrittenQuery(BaseModel):
    """改写器的结构化输出契约。"""

    query: str = Field(
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        description="改写后的说明书检索查询",
    )


_SYSTEM_PROMPT = """你是跨境电商产品说明书的检索查询改写器。把买家的口语化售后问题改写成适合检索说明书的中文/中英混合关键词查询：
1. 保留型号、错误码、零件名等精确 token；
2. 补充可能的同义术语与故障现象；
3. 不要回答问题，不要解释，不要输出多余内容；
4. 只输出改写后的查询，长度不超过 200 字。"""


async def rewrite_query(
    query: str,
    *,
    language: str | None = None,
    sku: str | None = None,
) -> str:
    """把买家问题改写成检索查询。

    Returns:
        改写后的查询；LLM 失败、结果为空或与原查询相同时返回空串。
    """
    query = (query or "").strip()
    if not query:
        return ""

    context_lines = []
    if sku:
        context_lines.append(f"商品 SKU：{sku}")
    if language:
        context_lines.append(f"买家语种：{language}")
    context = "\n".join(context_lines)

    try:
        llm = get_llm().with_structured_output(RewrittenQuery)
        result = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(
                    content=f"{context}\n\n买家问题：\n{query}".strip()
                ),
            ]
        )
    except Exception as exc:  # LLM 超时 / 限流 / 结构化解析失败
        logger.warning("Query Rewrite 失败: %s", exc)
        return ""

    if isinstance(result, dict):
        result = RewrittenQuery.model_validate(result)

    rewritten = result.query.strip()
    if not rewritten or rewritten == query:
        return ""

    logger.info("Query Rewrite: %r -> %r", query, rewritten)
    return rewritten
