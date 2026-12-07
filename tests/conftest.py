"""全局测试配置。

默认把 Policy LLM 审查替换为「通过」，避免单测访问真实模型；
需要验证拦截逻辑的用例可在测试内再次 monkeypatch 覆盖。
"""

import pytest

import app.guardrails.node as guardrail_node_module
import app.rag.store as rag_store
from app.guardrails.policy import PolicyReview

# 在测试改写前保存带 lru_cache 的原始函数，供隔离 fixture 清理缓存。
_ORIGINAL_GET_EMBEDDING_FUNCTION = rag_store.get_embedding_function


@pytest.fixture(autouse=True)
def _offline_embeddings(monkeypatch):
    """测试一律回退到离线哈希向量。

    ``.env`` 在生产/演示环境会配置在线 embedding（如 text-embedding-v4）。
    若不隔离，所有 RAG 单测都会发起真实网络请求，既慢又不稳定。
    清空 ``EMBEDDING_MODEL`` 后，``get_embedding_function`` 与
    ``get_collection_name`` 都会回到哈希向量与默认集合。
    """
    monkeypatch.setattr(rag_store.settings, "EMBEDDING_MODEL", "")
    _ORIGINAL_GET_EMBEDDING_FUNCTION.cache_clear()
    yield
    _ORIGINAL_GET_EMBEDDING_FUNCTION.cache_clear()


@pytest.fixture(autouse=True)
def _policy_passes_by_default(monkeypatch):
    async def fake_review(draft: str, state_values: dict) -> PolicyReview:
        return PolicyReview(passed=True, critique=None)

    monkeypatch.setattr(guardrail_node_module, "review_policy", fake_review)
