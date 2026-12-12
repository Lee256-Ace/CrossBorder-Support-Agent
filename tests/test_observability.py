"""Langfuse 追踪接入测试。

覆盖三件事：未配置 Key 时整体降级为 no-op、启用后元数据注入正确、
自定义 trace_id 的规范化规则。
"""

import httpx
import pytest

import app.core.observability as observability
from app.core.config import settings
from app.main import app as fastapi_app


@pytest.fixture(autouse=True)
def _reset_observability(monkeypatch):
    """每个用例都从未启用状态开始，避免缓存客户端污染。"""
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "")
    observability._get_client.cache_clear()
    yield
    observability._get_client.cache_clear()


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def test_disabled_without_keys_returns_empty_config():
    """缺任一 Key 时不构造配置，调用方合并空 dict 行为不变。"""
    assert observability.langfuse_enabled() is False
    assert observability.build_trace_config(name="chat", trace_id="0" * 32) == {}


def test_partial_keys_still_disabled(monkeypatch):
    """只配 Public Key 不足以启用，避免拿着半套凭据去请求远端。"""
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    assert observability.langfuse_enabled() is False


def test_normalize_trace_id():
    """32 位十六进制可直接复用；带连字符 UUID 去掉连字符；其余交回 SDK 生成。"""
    raw = "0123456789abcdef0123456789abcdef"
    assert observability.normalize_trace_id(raw) == raw
    assert observability.normalize_trace_id(raw.upper()) == raw
    assert observability.normalize_trace_id("01234567-89ab-cdef-0123-456789abcdef") == raw
    assert observability.normalize_trace_id("order-12345") is None
    assert observability.normalize_trace_id("") is None
    assert observability.normalize_trace_id(None) is None


def test_build_trace_config_injects_metadata(monkeypatch):
    """启用后回调与业务元数据一并注入，空值字段被剔除。"""
    sentinel = object()
    monkeypatch.setattr(observability, "_create_handler", lambda trace_id: sentinel)

    config = observability.build_trace_config(
        name="chat",
        trace_id="0" * 32,
        session_id="conv-1",
        metadata={"platform": "shopify", "order_id": None},
        tags=["chat"],
    )

    assert config["callbacks"] == [sentinel]
    assert config["metadata"] == {
        "platform": "shopify",
        "langfuse_trace_name": "chat",
        "langfuse_session_id": "conv-1",
        "langfuse_tags": ["chat"],
    }


def test_flush_is_noop_when_disabled():
    """未启用时 flush 不抛错，服务退出路径不受影响。"""
    observability.flush_tracing()


async def test_chat_still_works_with_tracing_disabled(client: httpx.AsyncClient):
    """关闭态下对话接口行为与接入前一致，且图配置里不出现 callbacks。"""
    captured: dict = {}

    # TestClient 未触发 lifespan，app.state 里通常没有 graph，需按缺失处理
    real_graph = getattr(fastapi_app.state, "graph", None)

    class _GraphSpy:
        checkpointer = None

        async def aget_state(self, config):
            return None

        async def ainvoke(self, payload, config=None):
            captured.update(config or {})
            from langchain_core.messages import AIMessage

            return {
                "messages": [AIMessage(content="收到")],
                "is_verified": False,
                "order_id": payload.get("order_id"),
            }

    fastapi_app.state.graph = _GraphSpy()
    try:
        response = await client.post(
            "/api/chat",
            json={
                "platform": "shopify",
                "order_id": "SHP-9021",
                "message": "hi",
            },
        )
    finally:
        if real_graph is None:
            del fastapi_app.state.graph
        else:
            fastapi_app.state.graph = real_graph

    assert response.status_code == 200
    assert "callbacks" not in captured
    assert captured["configurable"]["thread_id"]
