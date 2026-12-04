"""LLM 客户端配置测试。

重点验证超时与重试是显式配置的，避免 ChatOpenAI 落回 SDK 的默认长超时。
"""

import pytest

from app.core.config import settings
from app.core.llm import get_llm


@pytest.fixture(autouse=True)
def _reset_llm_cache():
    """get_llm 是 lru_cache 单例，测试前后都清空，避免污染。"""
    get_llm.cache_clear()
    yield
    get_llm.cache_clear()


def test_client_applies_explicit_timeout_and_retries(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")

    client = get_llm()

    assert client.request_timeout == settings.LLM_TIMEOUT_SECONDS
    assert client.max_retries == settings.LLM_MAX_RETRIES


def test_missing_api_key_raises_runtime_error(monkeypatch):
    """无 Key 时应给出明确错误，而不是构造一个必然失败的客户端。"""
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    with pytest.raises(RuntimeError, match="LLM_API_KEY"):
        get_llm()
