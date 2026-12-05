"""Agentic RAG 节点测试。

用假 LLM 与假检索函数验证：
- 缺少 SKU / 无命中 / 低分片段时诚实兜底；
- 命中时写入 ``retrieved_docs`` 并生成回复；
- LLM 或 Chroma 失败时降级，不拖垮整张图。
"""

from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.agents.rag_agent as rag_module
from app.agents.rag_agent import rag_agent_node
from app.agents.state import build_initial_state
from app.schemas.unified import OrderStatus, Platform, UnifiedOrder


class FakeLLM:
    """只实现 RAG 节点用到的 ainvoke。"""

    def __init__(self, reply: str = "", error: Exception | None = None):
        self.reply = reply
        self.error = error

    async def ainvoke(self, messages):
        if self.error is not None:
            raise self.error
        return AIMessage(content=self.reply)


def _state(*, text: str = "咖啡机报错 E04", sku: str | None = "SKU-CM200"):
    order = UnifiedOrder(
        order_id="AMZ-1001",
        platform=Platform.AMAZON,
        status=OrderStatus.SHIPPED,
        paid_amount=Decimal("129.90"),
        currency="USD",
        items_summary="智能咖啡机 * 1",
        sku=sku,
    )
    return build_initial_state(
        platform=Platform.AMAZON,
        order_id="AMZ-1001",
        is_verified=True,
        unified_order=order,
        messages=[HumanMessage(content=text)],
    )


def _hit(doc_id: str = "cm200-e04", score: float = 0.8) -> dict:
    return {
        "id": doc_id,
        "text": "E04 红灯闪烁表示水箱缺水，请加满水后长按启动键复位。",
        "metadata": {"sku": "SKU-CM200"},
        "score": score,
    }


async def test_missing_sku_returns_honest_fallback(monkeypatch):
    """没有 SKU 时不检索、不调用 LLM。"""

    def forbidden(*args, **kwargs):
        raise AssertionError("缺少 SKU 时不应访问向量库")

    monkeypatch.setattr(rag_module, "ensure_seed_data", forbidden)
    monkeypatch.setattr(rag_module, "hybrid_search", forbidden)

    update = await rag_agent_node(_state(sku=None))

    assert update["retrieved_docs"] == []
    assert "暂时没有找到" in update["messages"][0].content


async def test_no_hits_returns_honest_fallback(monkeypatch):
    """检索为空时明确告知，不编造排查步骤。"""
    monkeypatch.setattr(rag_module, "ensure_seed_data", lambda: 0)
    monkeypatch.setattr(rag_module, "hybrid_search", lambda *args, **kwargs: [])

    update = await rag_agent_node(_state())

    assert update["retrieved_docs"] == []
    assert "暂时没有找到" in update["messages"][0].content


async def test_low_score_is_filtered(monkeypatch):
    """低于阈值的片段不进入上下文。"""
    monkeypatch.setattr(rag_module, "ensure_seed_data", lambda: 0)
    monkeypatch.setattr(
        rag_module, "hybrid_search", lambda *args, **kwargs: [_hit(score=0.01)]
    )

    update = await rag_agent_node(_state())

    assert update["retrieved_docs"] == []
    assert "暂时没有找到" in update["messages"][0].content


async def test_hit_writes_docs_and_returns_llm_reply(monkeypatch):
    """命中时写回 retrieved_docs，并采用 LLM 组织后的回复。"""
    monkeypatch.setattr(rag_module, "ensure_seed_data", lambda: 0)
    monkeypatch.setattr(
        rag_module, "hybrid_search", lambda *args, **kwargs: [_hit()]
    )
    monkeypatch.setattr(
        rag_module,
        "get_llm",
        lambda: FakeLLM("请先加满水箱，再长按启动键 3 秒复位。"),
    )

    update = await rag_agent_node(_state())

    assert [doc["id"] for doc in update["retrieved_docs"]] == ["cm200-e04"]
    assert "加满水箱" in update["messages"][0].content


async def test_llm_failure_falls_back_to_excerpt(monkeypatch):
    """LLM 失败时保留检索结果，回复降级为片段摘录。"""
    monkeypatch.setattr(rag_module, "ensure_seed_data", lambda: 0)
    monkeypatch.setattr(
        rag_module, "hybrid_search", lambda *args, **kwargs: [_hit()]
    )
    monkeypatch.setattr(
        rag_module, "get_llm", lambda: FakeLLM(error=RuntimeError("LLM 不可用"))
    )

    update = await rag_agent_node(_state())

    assert [doc["id"] for doc in update["retrieved_docs"]] == ["cm200-e04"]
    assert "已找到相关资料" in update["messages"][0].content
    assert "水箱缺水" in update["messages"][0].content


async def test_search_failure_degrades(monkeypatch):
    """Chroma 不可用时诚实兜底，不让异常冒泡。"""
    monkeypatch.setattr(rag_module, "ensure_seed_data", lambda: 0)

    def broken_search(*args, **kwargs):
        raise RuntimeError("Chroma 不可用")

    monkeypatch.setattr(rag_module, "hybrid_search", broken_search)

    update = await rag_agent_node(_state())

    assert update["retrieved_docs"] == []
    assert "暂时没有找到" in update["messages"][0].content
