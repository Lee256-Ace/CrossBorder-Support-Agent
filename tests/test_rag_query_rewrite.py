"""Query Rewrite 测试。

用假结构化 LLM 验证：正常改写、LLM 失败、空查询、原样返回与 dict 兼容。
"""

import pytest

import app.rag.query_rewrite as rewrite_module
from app.rag.query_rewrite import RewrittenQuery, rewrite_query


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


async def test_rewrite_returns_structured_query(monkeypatch):
    result = RewrittenQuery(query="咖啡机 E04 水箱缺水 复位")
    monkeypatch.setattr(rewrite_module, "get_llm", lambda: _FakeLLM(result))

    rewritten = await rewrite_query(
        "Mein Gerät blinkt rot", language="de", sku="SKU-CM200"
    )

    assert rewritten == "咖啡机 E04 水箱缺水 复位"


async def test_rewrite_returns_empty_on_llm_failure(monkeypatch):
    monkeypatch.setattr(
        rewrite_module,
        "get_llm",
        lambda: _FakeLLM(error=RuntimeError("LLM 不可用")),
    )

    assert await rewrite_query("设备报警") == ""


async def test_rewrite_skips_empty_query(monkeypatch):
    def forbidden_get_llm():
        raise AssertionError("空查询不应调用 LLM")

    monkeypatch.setattr(rewrite_module, "get_llm", forbidden_get_llm)

    assert await rewrite_query("   ") == ""


async def test_rewrite_returns_empty_when_query_is_unchanged(monkeypatch):
    result = RewrittenQuery(query="设备报警")
    monkeypatch.setattr(rewrite_module, "get_llm", lambda: _FakeLLM(result))

    assert await rewrite_query("设备报警") == ""


async def test_rewrite_accepts_dict_result(monkeypatch):
    monkeypatch.setattr(
        rewrite_module,
        "get_llm",
        lambda: _FakeLLM({"query": "E04 水箱缺水"}),
    )

    assert await rewrite_query("red light") == "E04 水箱缺水"


def test_rewritten_query_rejects_empty_string():
    with pytest.raises(ValueError):
        RewrittenQuery(query="")
