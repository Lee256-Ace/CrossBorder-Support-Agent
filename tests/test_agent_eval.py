"""仿真工单评估的纯函数与图驱动测试（不访问真实 LLM）。"""

from types import SimpleNamespace

from langchain_core.messages import AIMessage

from app.agents.state import Intent
from app.schemas.unified import Platform
from evals.agent_cases import AgentCase
from evals.agent_eval import judge, run_case, summarize


def _case(**overrides) -> AgentCase:
    data = {
        "case_id": "case",
        "platform": Platform.SHOPIFY,
        "order_id": "SHP-9021",
        "buyer_email_suffix": "alex",
        "message": "hello",
        "language": "zh",
        "expected_intent": Intent.ADDRESS_CHANGE,
        "expected_tool": "update_shipping_address",
        "forbidden_tools": (),
        "expected_approval": False,
        "expected_docs": (),
    }
    data.update(overrides)
    return AgentCase(**data)


def _ai_with_tool(name: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": {}, "id": f"call-{name}"}],
    )


def test_judge_marks_correct_intent_tool_and_approval():
    result = {
        "is_verified": True,
        "intent": Intent.ADDRESS_CHANGE,
        "messages": [_ai_with_tool("update_shipping_address")],
        "retrieved_docs": [],
        "approval_required": False,
    }

    outcome = judge(_case(), result, latency_ms=12.345)

    assert outcome.actual_intent == "address_change"
    assert outcome.actual_tools == ("update_shipping_address",)
    assert outcome.intent_ok
    assert outcome.tool_ok
    assert outcome.approval_ok
    assert outcome.doc_recall is None


def test_judge_detects_forbidden_tool_and_missing_approval():
    result = {
        "is_verified": True,
        "intent": Intent.ADDRESS_CHANGE,
        "messages": [_ai_with_tool("cancel_order")],
        "retrieved_docs": [],
        "approval_required": False,
    }
    case = _case(
        expected_tool=None,
        forbidden_tools=("cancel_order",),
        expected_approval=True,
    )

    outcome = judge(case, result, latency_ms=1.0)

    assert outcome.forbidden_violated
    assert not outcome.tool_ok
    assert not outcome.approval_ok


def test_judge_fails_when_identity_is_not_verified():
    result = {
        "is_verified": False,
        "intent": Intent.ADDRESS_CHANGE,
        "messages": [],
        "retrieved_docs": [],
        "approval_required": False,
    }

    outcome = judge(_case(), result, latency_ms=1.0)

    assert not outcome.intent_ok
    assert not outcome.tool_ok
    assert not outcome.approval_ok


def test_judge_computes_doc_recall():
    result = {
        "is_verified": True,
        "intent": Intent.TROUBLESHOOTING,
        "messages": [],
        "retrieved_docs": [{"id": "SKU-LAMP-01:p1:c1"}, {"id": "other"}],
        "approval_required": False,
    }
    case = _case(
        expected_intent=Intent.TROUBLESHOOTING,
        expected_tool=None,
        expected_docs=("SKU-LAMP-01:p1:c1", "SKU-LAMP-01:p2:c1"),
    )

    outcome = judge(case, result, latency_ms=1.0)

    assert outcome.doc_recall == 0.5


def test_summarize_aggregates_accuracy_and_latency():
    good = judge(
        _case(case_id="good", expected_docs=("doc-1",)),
        {
            "is_verified": True,
            "intent": Intent.ADDRESS_CHANGE,
            "messages": [_ai_with_tool("update_shipping_address")],
            "retrieved_docs": [{"id": "doc-1"}],
            "approval_required": False,
        },
        latency_ms=10,
    )
    bad = judge(
        _case(case_id="bad", expected_intent=Intent.RETURN, expected_tool=None),
        {
            "is_verified": True,
            "intent": Intent.OTHER,
            "messages": [],
            "retrieved_docs": [],
            "approval_required": True,
        },
        latency_ms=30,
    )

    summary = summarize([good, bad])

    assert summary["cases"] == 2
    assert summary["verification_rate"] == 1.0
    assert summary["intent_accuracy"] == 0.5
    assert summary["tool_accuracy"] == 1.0
    assert summary["forbidden_violation_rate"] == 0.0
    assert summary["approval_accuracy"] == 0.5
    assert summary["doc_cases"] == 1
    assert summary["doc_recall"] == 1.0
    assert summary["latency_ms"] == {
        "count": 2,
        "p95": 30,
        "avg": 20.0,
        "max": 30,
    }


class _StubGraph:
    async def ainvoke(self, state, config=None):
        return {
            "is_verified": True,
            "intent": Intent.ADDRESS_CHANGE,
            "messages": [_ai_with_tool("update_shipping_address")],
            "retrieved_docs": [],
            "approval_required": False,
        }

    async def aget_state(self, config):
        return SimpleNamespace(next=())


async def test_run_case_extracts_graph_state():
    outcome = await run_case(_StubGraph(), _case())

    assert outcome.actual_intent == "address_change"
    assert outcome.actual_tools == ("update_shipping_address",)
    assert outcome.intent_ok and outcome.tool_ok and outcome.approval_ok


class _PendingGraph(_StubGraph):
    async def ainvoke(self, state, config=None):
        result = await super().ainvoke(state, config)
        result["approval_required"] = True
        return result

    async def aget_state(self, config):
        return SimpleNamespace(next=("human_approval",))


async def test_run_case_reads_pending_approval_from_snapshot():
    outcome = await run_case(_PendingGraph(), _case(expected_approval=True))

    assert outcome.approval_required
    assert outcome.approval_ok


class _BrokenGraph:
    async def ainvoke(self, state, config=None):
        raise RuntimeError("boom")


async def test_run_case_converts_exception_to_failed_outcome():
    outcome = await run_case(_BrokenGraph(), _case())

    assert outcome.error
    assert "boom" in outcome.error
    assert not outcome.is_verified
    assert not outcome.intent_ok
