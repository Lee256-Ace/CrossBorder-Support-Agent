"""Agentic RAG 最小节点。

职责：
1. 从当前状态取买家问题与订单 SKU；
2. 调用 ``app.rag.retriever.hybrid_search`` 做 SKU 隔离的 Dense + BM25 + RRF 混合检索；
3. 把命中片段写入 ``state["retrieved_docs"]``，供后续护栏 / 评估使用；
4. 只依据命中片段生成回复；检索失败、无命中或 LLM 失败时诚实兜底，
   绝不编造排查步骤。

当前检索层使用 Dense + BM25 + RRF 混合检索，再由 LLM 重排；
LLM 只负责把片段组织成买家语种的回答。
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.agents.state import AgentState
from app.core.config import settings
from app.core.llm import get_llm
from app.rag.query_rewrite import rewrite_query
from app.rag.rerank import rerank_documents
from app.rag.retriever import hybrid_search
from app.rag.store import ensure_seed_data

logger = logging.getLogger(__name__)

TOP_K = 3

_NO_MATCH_REPLY = (
    "暂时没有找到与您描述的问题匹配的说明书内容。"
    "为避免误导，建议转人工客服进一步确认。"
)

_SYSTEM_PROMPT = """你是跨境电商售后排障助手。请只依据下面的【说明书片段】回答买家问题：
1. 只能使用片段中的事实，不得编造步骤、零件名称、金额或承诺；
2. 如果片段不足以回答，明确说明信息不足并建议转人工；
3. 用买家的语种回答（当前语种代码：{language}）；
4. 分步骤、简洁，先给结论再给操作步骤。"""


def _last_customer_text(state: AgentState) -> str:
    """取最近一条买家消息的文本。"""
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage) and isinstance(message.content, str):
            return message.content.strip()
    return ""


def _format_context(documents: list[dict[str, Any]]) -> str:
    """把检索片段拼成带编号的上下文，便于模型引用。"""
    blocks = [
        f"[片段{index}] {document.get('text', '').strip()}"
        for index, document in enumerate(documents, start=1)
    ]
    return "\n\n".join(blocks)


def _build_messages(
    query: str, documents: list[dict[str, Any]], language: str | None
) -> list[Any]:
    return [
        SystemMessage(content=_SYSTEM_PROMPT.format(language=language or "未知")),
        HumanMessage(
            content=(
                f"【说明书片段】\n{_format_context(documents)}\n\n"
                f"【买家问题】\n{query}"
            )
        ),
    ]


async def _answer_with_llm(
    query: str, documents: list[dict[str, Any]], language: str | None
) -> str:
    """调用 LLM 组织回答；异常向上抛出，由节点降级。"""
    response = await get_llm().ainvoke(_build_messages(query, documents, language))
    return response.content.strip() if isinstance(response.content, str) else ""


def _excerpt_reply(documents: list[dict[str, Any]]) -> str:
    """LLM 不可用时的确定性兜底：直接给命中片段，不额外加工。"""
    top = documents[0].get("text", "").strip()
    return f"已找到相关资料：\n{top}"


async def rag_agent_node(state: AgentState) -> dict[str, Any]:
    """RAG 节点入口：检索 → 写状态 → 生成回复。"""
    query = _last_customer_text(state)
    order = state.get("unified_order") or {}
    sku = str(order.get("sku") or "").strip()

    if not query or not sku:
        # 没有 SKU 就无法做型号隔离；宁可诚实兜底，也不跨型号检索。
        return {
            "retrieved_docs": [],
            "messages": [AIMessage(content=_NO_MATCH_REPLY)],
        }

    try:
        ensure_seed_data()
        candidates = hybrid_search(
            query, sku, top_k=settings.RAG_RERANK_CANDIDATES
        )
    except Exception as exc:  # Chroma 不可用 / 网络异常都不能拖垮整张图
        logger.warning("RAG 检索失败（sku=%s）: %s", sku, exc)
        return {
            "retrieved_docs": [],
            "messages": [AIMessage(content=_NO_MATCH_REPLY)],
        }

    if not candidates:
        return {
            "retrieved_docs": [],
            "messages": [AIMessage(content=_NO_MATCH_REPLY)],
        }

    try:
        documents = await rerank_documents(query, candidates, top_k=TOP_K)
    except Exception as exc:  # 重排异常时沿用混合检索顺序
        logger.warning("RAG 重排失败，沿用混合检索顺序: %s", exc)
        documents = candidates[:TOP_K]

    if not documents:
        # 第一次重排全部低于阈值：把口语问题改写成说明书术语后重试一次。
        try:
            rewritten = await rewrite_query(
                query, language=state.get("language"), sku=sku
            )
        except Exception as exc:
            logger.warning("Query Rewrite 调用失败: %s", exc)
            rewritten = ""

        if rewritten:
            try:
                rewritten_candidates = hybrid_search(
                    rewritten, sku, top_k=settings.RAG_RERANK_CANDIDATES
                )
                documents = await rerank_documents(
                    rewritten, rewritten_candidates, top_k=TOP_K
                )
            except Exception as exc:
                logger.warning("Query Rewrite 二次检索失败: %s", exc)
                documents = []

    if not documents:
        return {
            "retrieved_docs": [],
            "messages": [AIMessage(content=_NO_MATCH_REPLY)],
        }

    try:
        reply = await _answer_with_llm(query, documents, state.get("language"))
    except Exception as exc:  # 生成失败时保留检索结果，回复降级为片段摘录
        logger.warning("RAG 回答生成失败，回退到片段摘录: %s", exc)
        reply = ""

    return {
        "retrieved_docs": documents,
        "messages": [AIMessage(content=reply or _excerpt_reply(documents))],
    }
