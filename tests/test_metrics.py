"""运行指标采集测试：P95、工具成功率、护栏通过率与 HTTP 快照接口。"""

import json

import httpx
import pytest
from langchain_core.messages import AIMessage

import app.agents.order_agent as order_agent_module
from app.agents import router as router_module
from app.agents.order_agent import _execute_tool
from app.agents.router import RouterDecision
from app.agents.state import Intent
from app.core.metrics import MetricsCollector, metrics
from app.main import app as fastapi_app


@pytest.fixture(autouse=True)
def _clean_metrics():
    """每个用例使用独立的指标状态，避免相互污染。"""
    metrics.reset()
    yield
    metrics.reset()


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def test_collector_computes_p95_and_rates():
    """P95 使用最近秩法，请求 / 工具 / 护栏计数独立累加。"""
    collector = MetricsCollector()

    for value in range(1, 101):
        collector.record_request(
            duration_ms=value,
            status="completed",
            intent="logistics",
            guardrail_passed=True,
        )

    snapshot = collector.snapshot()
    assert snapshot["latency_ms"] == {
        "count": 100,
        "p95": 95.0,
        "avg": 50.5,
        "max": 100.0,
    }
    assert snapshot["requests"] == {
        "total": 100,
        "completed": 100,
        "pending_approval": 0,
        "error": 0,
    }
    assert snapshot["intents"] == {"logistics": 100}
    assert snapshot["guardrail"] == {
        "total": 100,
        "passed": 100,
        "failed": 0,
        "pass_rate": 1.0,
    }

    # 错误请求不计入合规率分母（未进入护栏）
    collector.record_request(duration_ms=200, status="error")
    collector.record_tool_call("track_cross_border_shipment", ok=True)
    collector.record_tool_call("track_cross_border_shipment", ok=True)
    collector.record_tool_call("cancel_order", ok=False)

    snapshot = collector.snapshot()
    assert snapshot["requests"]["total"] == 101
    assert snapshot["requests"]["error"] == 1
    assert snapshot["guardrail"]["total"] == 100
    assert snapshot["tool_calls"]["total"] == 3
    assert snapshot["tool_calls"]["ok"] == 2
    assert snapshot["tool_calls"]["failed"] == 1
    assert snapshot["tool_calls"]["success_rate"] == 0.6667
    assert snapshot["tool_calls"]["by_tool"]["cancel_order"] == {
        "total": 1,
        "ok": 0,
        "failed": 1,
        "success_rate": 0.0,
    }


class _FakeTool:
    def __init__(self, payload: str):
        self._payload = payload

    async def ainvoke(self, args):
        return self._payload


class _RaisingTool:
    async def ainvoke(self, args):
        raise RuntimeError("adapter down")


async def test_execute_tool_records_success_and_failure():
    """工具不存在、返回 ok=false、抛异常都算失败；正常返回算成功。"""
    mapping = {
        "track_cross_border_shipment": _FakeTool(json.dumps({"ok": True})),
        "cancel_order": _FakeTool(json.dumps({"ok": False, "error": "state"})),
        "update_shipping_address": _RaisingTool(),
    }

    await _execute_tool(mapping, "track_cross_border_shipment", {})
    await _execute_tool(mapping, "cancel_order", {})
    await _execute_tool(mapping, "update_shipping_address", {})
    await _execute_tool(mapping, "missing_tool", {})

    snapshot = metrics.snapshot()
    assert snapshot["tool_calls"]["total"] == 4
    assert snapshot["tool_calls"]["ok"] == 1
    assert snapshot["tool_calls"]["failed"] == 3
    assert set(snapshot["tool_calls"]["by_tool"]) == {
        "track_cross_border_shipment",
        "cancel_order",
        "update_shipping_address",
        "missing_tool",
    }


async def test_chat_request_records_latency_intent_and_guardrail(client, monkeypatch):
    """一次成功对话应记录：1 个请求、意图、护栏通过、正数延迟。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.ADDRESS_CHANGE, risk_score=0.0
        )

    class FakeLLM:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return AIMessage(content="收货地址已更新。")

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", lambda: FakeLLM())

    response = await client.post(
        "/api/chat",
        json={
            "platform": "shopify",
            "order_id": "SHP-9021",
            "message": "我想修改收货地址",
            "buyer_email_suffix": "alex",
        },
    )
    assert response.status_code == 200

    snapshot = (await client.get("/api/metrics")).json()
    assert snapshot["requests"] == {
        "total": 1,
        "completed": 1,
        "pending_approval": 0,
        "error": 0,
    }
    assert snapshot["latency_ms"]["count"] == 1
    assert snapshot["latency_ms"]["p95"] > 0
    assert snapshot["intents"] == {"address_change": 1}
    assert snapshot["guardrail"] == {
        "total": 1,
        "passed": 1,
        "failed": 0,
        "pass_rate": 1.0,
    }


async def test_chat_error_records_error_status_without_guardrail(client, monkeypatch):
    """图执行异常时记录 error，且不把未进入护栏的请求计入合规率。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language="zh", intent=Intent.ADDRESS_CHANGE, risk_score=0.0
        )

    def broken_get_llm():
        raise RuntimeError("LLM 不可用")

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)
    monkeypatch.setattr(order_agent_module, "get_llm", broken_get_llm)

    response = await client.post(
        "/api/chat",
        json={
            "platform": "shopify",
            "order_id": "SHP-9021",
            "message": "我想修改收货地址",
            "buyer_email_suffix": "alex",
        },
    )
    assert response.status_code == 503

    snapshot = (await client.get("/api/metrics")).json()
    assert snapshot["requests"]["total"] == 1
    assert snapshot["requests"]["error"] == 1
    assert snapshot["latency_ms"]["count"] == 1
    assert snapshot["intents"] == {}
    assert snapshot["guardrail"]["total"] == 0
