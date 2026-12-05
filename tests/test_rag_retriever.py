"""RRF 融合与混合检索测试。"""

import pytest

import app.rag.retriever as retriever_module
from app.rag.retriever import _rrf_fuse, hybrid_search


def _doc(doc_id: str, **kwargs):
    return {"id": doc_id, "text": doc_id, "metadata": {}, **kwargs}


class FakeCollection:
    """最小的 Chroma Collection 替身，只实现 hybrid_search 用到的方法。"""

    def __init__(
        self,
        documents: list[dict],
        *,
        fail_dense: bool = False,
        fail_sparse: bool = False,
        dense_order: list[str] | None = None,
    ) -> None:
        self.documents = documents
        self.fail_dense = fail_dense
        self.fail_sparse = fail_sparse
        self.dense_order = dense_order or [doc["id"] for doc in documents]
        self.last_where: dict | None = None

    def count(self) -> int:
        return len(self.documents)

    def query(self, *, query_texts, n_results, where, include):
        if self.fail_dense:
            raise RuntimeError("dense down")
        self.last_where = where
        by_id = {doc["id"]: doc for doc in self.documents}
        selected = [
            by_id[doc_id] for doc_id in self.dense_order if doc_id in by_id
        ][:n_results]
        return {
            "ids": [[doc["id"] for doc in selected]],
            "documents": [[doc["text"] for doc in selected]],
            "metadatas": [[doc["metadata"] for doc in selected]],
            "distances": [[0.2 + 0.2 * index for index in range(len(selected))]],
        }

    def get(self, *, where, include):
        if self.fail_sparse:
            raise RuntimeError("sparse down")
        self.last_where = where
        selected = [
            doc
            for doc in self.documents
            if doc["metadata"].get("sku") == where.get("sku")
        ]
        return {
            "ids": [doc["id"] for doc in selected],
            "documents": [doc["text"] for doc in selected],
            "metadatas": [doc["metadata"] for doc in selected],
        }


_DOCUMENTS = [
    {
        "id": "e04",
        "text": "故障代码 E04 红灯闪烁 水箱缺水",
        "metadata": {"sku": "SKU-CM200"},
    },
    {
        "id": "descaling",
        "text": "日常维护 使用柠檬酸除垢剂 清洗",
        "metadata": {"sku": "SKU-CM200"},
    },
]


def test_rrf_rewards_documents_in_both_channels():
    fused = _rrf_fuse(
        [_doc("a", dense_score=0.9), _doc("b", dense_score=0.8)],
        [_doc("a", bm25_score=5.0), _doc("c", bm25_score=4.0)],
        top_k=3,
    )

    assert fused[0]["id"] == "a"
    assert {doc["id"] for doc in fused} == {"a", "b", "c"}
    top = fused[0]
    assert top["score"] == 1.0
    assert top["dense_score"] == 0.9
    assert top["bm25_score"] == 5.0
    assert len({doc["id"] for doc in fused}) == 3


def test_rrf_single_channel_normalizes_to_one():
    fused = _rrf_fuse([_doc("a", dense_score=0.9)], [], top_k=3)

    assert fused[0]["id"] == "a"
    assert fused[0]["score"] == 1.0


def test_rrf_tie_breaks_by_id():
    fused = _rrf_fuse(
        [_doc("a", dense_score=0.5), _doc("b", dense_score=0.5)],
        [_doc("b"), _doc("a")],
        top_k=2,
    )

    assert [doc["id"] for doc in fused] == ["a", "b"]


def test_rrf_empty_channels_return_empty():
    assert _rrf_fuse([], [], top_k=3) == []


def test_hybrid_search_prefers_exact_error_code(monkeypatch):
    fake = FakeCollection(_DOCUMENTS)
    monkeypatch.setattr(retriever_module, "get_collection", lambda client=None: fake)

    results = hybrid_search("E04", "SKU-CM200", top_k=2)

    assert results[0]["id"] == "e04"
    assert results[0]["score"] == 1.0
    assert results[0]["dense_score"] == 0.8
    assert results[0]["bm25_score"] > 0
    assert fake.last_where == {"sku": "SKU-CM200"}


def test_hybrid_search_falls_back_to_bm25_when_dense_fails(monkeypatch):
    fake = FakeCollection(_DOCUMENTS, fail_dense=True)
    monkeypatch.setattr(retriever_module, "get_collection", lambda client=None: fake)

    results = hybrid_search("E04", "SKU-CM200", top_k=2)

    assert results[0]["id"] == "e04"
    assert results[0]["score"] == 1.0
    assert "dense_score" not in results[0]


def test_hybrid_search_falls_back_to_dense_when_sparse_fails(monkeypatch):
    fake = FakeCollection(_DOCUMENTS, fail_sparse=True)
    monkeypatch.setattr(retriever_module, "get_collection", lambda client=None: fake)

    results = hybrid_search("E04", "SKU-CM200", top_k=2)

    assert results[0]["id"] == "e04"
    assert results[0]["score"] == 1.0
    assert "bm25_score" not in results[0]


def test_hybrid_search_requires_query_and_sku():
    assert hybrid_search("", "SKU-CM200") == []
    assert hybrid_search("E04", "") == []


def test_hybrid_search_empty_collection(monkeypatch):
    fake = FakeCollection([])
    monkeypatch.setattr(retriever_module, "get_collection", lambda client=None: fake)

    assert hybrid_search("E04", "SKU-CM200") == []
