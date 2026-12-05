"""LLM Reranker 测试。

用假结构化 LLM 验证：排序、0.45 阈值过滤、异常降级、越界/重复索引处理。
"""

import pytest

import app.rag.rerank as rerank_module
from app.rag.rerank import (
    RerankItem,
    RerankResult,
    rerank_documents,
)


class _FakeStructuredLLM:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error

    async def ainvoke(self, messages):
        if self.error is not None:
            raise self.error
        return self.result


class _FakeLLM:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error

    def with_structured_output(self, schema):
        return _FakeStructuredLLM(self.result, self.error)


def _docs() -> list[dict]:
    return [
        {
            "id": "doc-0",
            "text": "无关内容",
            "metadata": {"sku": "SKU-CM200"},
            "score": 0.2,
        },
        {
            "id": "doc-1",
            "text": "E04 水箱缺水 加满水复位",
            "metadata": {"sku": "SKU-CM200"},
            "score": 0.8,
        },
        {
            "id": "doc-2",
            "text": "日常除垢",
            "metadata": {"sku": "SKU-CM200"},
            "score": 0.5,
        },
    ]


async def test_rerank_sorts_and_filters_by_threshold(monkeypatch):
    result = RerankResult(
        scores=[
            RerankItem(index=0, score=0.2),
            RerankItem(index=1, score=0.9),
            RerankItem(index=2, score=0.5),
        ]
    )
    monkeypatch.setattr(rerank_module, "get_llm", lambda: _FakeLLM(result))

    documents = await rerank_documents("E04", _docs(), top_k=2, threshold=0.45)

    assert [document["id"] for document in documents] == ["doc-1", "doc-2"]
    assert documents[0]["rerank_score"] == 0.9
    assert documents[1]["rerank_score"] == 0.5


async def test_all_below_threshold_returns_empty(monkeypatch):
    result = RerankResult(
        scores=[RerankItem(index=index, score=0.1) for index in range(3)]
    )
    monkeypatch.setattr(rerank_module, "get_llm", lambda: _FakeLLM(result))

    assert await rerank_documents("E04", _docs(), threshold=0.45) == []


async def test_llm_failure_falls_back_to_hybrid_order(monkeypatch):
    monkeypatch.setattr(
        rerank_module,
        "get_llm",
        lambda: _FakeLLM(error=RuntimeError("LLM 不可用")),
    )

    documents = await rerank_documents("E04", _docs(), top_k=2, threshold=0.45)

    assert [document["id"] for document in documents] == ["doc-0", "doc-1"]
    assert "rerank_score" not in documents[0]


async def test_empty_documents_skips_llm(monkeypatch):
    def forbidden_get_llm():
        raise AssertionError("空候选不应调用 LLM")

    monkeypatch.setattr(rerank_module, "get_llm", forbidden_get_llm)

    assert await rerank_documents("E04", []) == []


async def test_invalid_and_duplicate_indices_are_safe(monkeypatch):
    result = RerankResult(
        scores=[
            RerankItem(index=99, score=1.0),
            RerankItem(index=0, score=0.6),
            RerankItem(index=0, score=0.8),
        ]
    )
    monkeypatch.setattr(rerank_module, "get_llm", lambda: _FakeLLM(result))

    documents = await rerank_documents("E04", _docs(), top_k=3, threshold=0.45)

    assert [document["id"] for document in documents] == ["doc-0"]
    assert documents[0]["rerank_score"] == 0.8


async def test_missing_scores_are_dropped(monkeypatch):
    result = RerankResult(scores=[RerankItem(index=1, score=0.7)])
    monkeypatch.setattr(rerank_module, "get_llm", lambda: _FakeLLM(result))

    documents = await rerank_documents("E04", _docs(), top_k=3, threshold=0.45)

    assert [document["id"] for document in documents] == ["doc-1"]


async def test_dict_result_is_validated(monkeypatch):
    result = {"scores": [{"index": 1, "score": 0.7}]}
    monkeypatch.setattr(rerank_module, "get_llm", lambda: _FakeLLM(result))

    documents = await rerank_documents("E04", _docs(), top_k=3, threshold=0.45)

    assert [document["id"] for document in documents] == ["doc-1"]


def test_rerank_item_rejects_out_of_range_score():
    with pytest.raises(ValueError):
        RerankItem(index=0, score=1.5)
