"""混合检索：Dense + BM25 + RRF。

流程：
1. Dense：Chroma 向量召回当前 SKU 的候选片段；
2. Sparse：取当前 SKU 的全部片段，构建 BM25 并打分；
3. RRF：按 ``doc_id`` 合并两路排名，累加 ``1 / (k + rank)``。

RRF 只依赖排名，不依赖原始分数，因此不需要把 BM25 的无界分数
强行归一化到余弦相似度的量纲。返回的 ``score`` 是归一化后的 RRF 分，
用于当前 RAG 节点的阈值判断；它不代表相关性概率。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from app.rag.bm25 import BM25Index
from app.rag.store import get_collection

logger = logging.getLogger(__name__)

RRF_K = 60
DEFAULT_TOP_K = 3
DEFAULT_CANDIDATE_K = 15


def _dense_search(
    collection: Any, query: str, sku: str, candidate_k: int
) -> list[dict[str, Any]]:
    """向量召回，返回按余弦相似度降序的候选。"""
    result = collection.query(
        query_texts=[query],
        n_results=candidate_k,
        where={"sku": sku},
        include=["documents", "metadatas", "distances"],
    )

    ids = (result.get("ids") or [[]])[0]
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]

    return [
        {
            "id": doc_id,
            "text": text or "",
            "metadata": metadata or {},
            "dense_score": round(1.0 - float(distance), 4),
        }
        for doc_id, text, metadata, distance in zip(
            ids, documents, metadatas, distances
        )
    ]


def _sparse_search(
    collection: Any, query: str, sku: str, candidate_k: int
) -> list[dict[str, Any]]:
    """BM25 召回，返回按 BM25 分数降序的候选。"""
    data = collection.get(
        where={"sku": sku},
        include=["documents", "metadatas"],
    )
    ids = data.get("ids") or []
    documents = data.get("documents") or []
    metadatas = data.get("metadatas") or []
    if not ids:
        return []

    index = BM25Index([document or "" for document in documents])
    ranked = index.search(query, top_k=candidate_k)

    return [
        {
            "id": ids[doc_index],
            "text": documents[doc_index] or "",
            "metadata": metadatas[doc_index] or {},
            "bm25_score": round(float(score), 4),
        }
        for doc_index, score in ranked
    ]


def _rrf_fuse(
    dense: list[dict[str, Any]],
    sparse: list[dict[str, Any]],
    *,
    top_k: int,
    k: int = RRF_K,
) -> list[dict[str, Any]]:
    """按 doc_id 融合两路排名，并归一化到 0~1。"""
    scores: dict[str, float] = defaultdict(float)
    by_id: dict[str, dict[str, Any]] = {}
    channels = 0

    for ranked in (dense, sparse):
        if not ranked:
            continue
        channels += 1
        for rank, document in enumerate(ranked, start=1):
            doc_id = document["id"]
            scores[doc_id] += 1.0 / (k + rank)

            existing = by_id.get(doc_id)
            if existing is None:
                by_id[doc_id] = dict(document)
            else:
                # 合并另一路才有的分数字段，例如 dense_score / bm25_score
                for key, value in document.items():
                    if key not in {"id", "text", "metadata"}:
                        existing.setdefault(key, value)

    if not scores or channels == 0:
        return []

    max_raw = channels / (k + 1)
    results: list[dict[str, Any]] = []
    for doc_id, raw_score in scores.items():
        document = dict(by_id[doc_id])
        document["rrf_score"] = round(raw_score, 6)
        document["score"] = round(raw_score / max_raw, 4)
        results.append(document)

    results.sort(
        key=lambda document: (
            -document["score"],
            -document.get("dense_score", 0.0),
            document["id"],
        )
    )
    return results[:top_k]


def hybrid_search(
    query: str,
    sku: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    candidate_k: int | None = None,
    client: Any | None = None,
) -> list[dict[str, Any]]:
    """按 SKU 隔离的混合检索。

    任一路失败时自动降级为另一路；两路都失败时返回空列表，
    由 RAG 节点走诚实兜底。
    """
    query = (query or "").strip()
    sku = (sku or "").strip()
    if not query or not sku:
        return []

    collection = get_collection(client)
    total = collection.count()
    if total == 0:
        return []

    candidate_k = candidate_k or DEFAULT_CANDIDATE_K
    candidate_k = max(1, min(candidate_k, total))

    dense: list[dict[str, Any]] = []
    try:
        dense = _dense_search(collection, query, sku, candidate_k)
    except Exception as exc:  # embedding 服务不可用时降级
        logger.warning("Dense 检索失败，降级为 BM25: %s", exc)

    sparse: list[dict[str, Any]] = []
    try:
        sparse = _sparse_search(collection, query, sku, candidate_k)
    except Exception as exc:  # Chroma get 失败时降级
        logger.warning("BM25 检索失败，降级为 Dense: %s", exc)

    return _rrf_fuse(dense, sparse, top_k=max(1, top_k))
