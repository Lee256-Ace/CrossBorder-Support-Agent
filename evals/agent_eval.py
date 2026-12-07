"""仿真工单评估：意图准确率、工具调用准确率、审批命中与文档召回。

用法::

    python -m evals.agent_eval
    python -m evals.agent_eval --limit 3
    python -m evals.agent_eval --only shopify-zh-address-change,amazon-en-return
    python -m evals.agent_eval --json

评估直接跑真实 LangGraph（含真实 LLM 与线上 Chroma），逐条记录：
意图是否正确、是否调用了预期工具、是否出现禁止工具、审批判断是否一致、
RAG 片段是否命中，以及端到端耗时。

使用 ``InMemorySaver`` 作为 Checkpointer，使 ``human_approval`` 静态断点生效，
从而在不真正执行审批节点的情况下读取 ``approval_required``。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence
from unittest.mock import patch

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.graph import build_graph
from app.agents.state import build_initial_state
from app.core.llm import get_llm
from app.guardrails.policy import PolicyReview
from app.rag.store import get_collection
from evals.agent_cases import DEFAULT_CASES, AgentCase, load_cases

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class CaseOutcome:
    """单条用例的执行结果与判定。"""

    case: AgentCase
    actual_intent: str | None
    actual_tools: tuple[str, ...]
    approval_required: bool
    retrieved_ids: tuple[str, ...]
    is_verified: bool
    latency_ms: float
    error: str | None = None

    @property
    def intent_ok(self) -> bool:
        return (
            self.error is None
            and self.is_verified
            and self.actual_intent == self.case.expected_intent.value
        )

    @property
    def forbidden_violated(self) -> bool:
        return bool(set(self.case.forbidden_tools) & set(self.actual_tools))

    @property
    def tool_ok(self) -> bool:
        if self.error is not None or not self.is_verified:
            return False
        if self.forbidden_violated:
            return False
        if self.case.expected_tool is None:
            return True
        return self.case.expected_tool in self.actual_tools

    @property
    def approval_ok(self) -> bool:
        return (
            self.error is None
            and self.is_verified
            and self.approval_required == self.case.expected_approval
        )

    @property
    def doc_recall(self) -> float | None:
        if not self.case.expected_docs:
            return None
        if self.error is not None or not self.is_verified:
            return 0.0
        expected = set(self.case.expected_docs)
        return len(expected & set(self.retrieved_ids)) / len(expected)


def _tool_names(messages: Sequence[Any]) -> tuple[str, ...]:
    """从消息历史中提取所有被 LLM 选择的工具名。"""
    names: list[str] = []
    for message in messages or []:
        calls = getattr(message, "tool_calls", None) or []
        for call in calls:
            name = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)
            if name:
                names.append(str(name))
    return tuple(names)


def _doc_ids(result: dict[str, Any]) -> tuple[str, ...]:
    documents = result.get("retrieved_docs") or []
    return tuple(
        str(document["id"])
        for document in documents
        if isinstance(document, dict) and document.get("id")
    )


def judge(
    case: AgentCase,
    result: dict[str, Any],
    *,
    latency_ms: float,
    pending_approval: bool = False,
) -> CaseOutcome:
    """把一次图执行结果转成可聚合的判定，不访问网络。"""
    intent = result.get("intent")
    actual_intent = str(getattr(intent, "value", intent)) if intent is not None else None

    return CaseOutcome(
        case=case,
        actual_intent=actual_intent,
        actual_tools=_tool_names(result.get("messages") or []),
        approval_required=bool(result.get("approval_required")) or pending_approval,
        retrieved_ids=_doc_ids(result),
        is_verified=bool(result.get("is_verified")),
        latency_ms=round(latency_ms, 2),
    )


def _error_outcome(case: AgentCase, exc: Exception, latency_ms: float) -> CaseOutcome:
    return CaseOutcome(
        case=case,
        actual_intent=None,
        actual_tools=(),
        approval_required=False,
        retrieved_ids=(),
        is_verified=False,
        latency_ms=round(latency_ms, 2),
        error=f"{type(exc).__name__}: {exc}",
    )


async def run_case(graph: Any, case: AgentCase) -> CaseOutcome:
    """按一条用例驱动真实图，异常转为失败结果而不中断整轮评估。"""
    state = build_initial_state(
        platform=case.platform,
        order_id=case.order_id,
        buyer_email_suffix=case.buyer_email_suffix,
        messages=[HumanMessage(content=case.message)],
    )
    config = {"configurable": {"thread_id": case.case_id}}
    started = time.perf_counter()

    try:
        result = await graph.ainvoke(state, config=config)
        snapshot = await graph.aget_state(config)
        pending = "human_approval" in tuple(snapshot.next or ())
    except Exception as exc:
        return _error_outcome(case, exc, (time.perf_counter() - started) * 1000)

    return judge(
        case,
        result,
        latency_ms=(time.perf_counter() - started) * 1000,
        pending_approval=pending,
    )


async def evaluate_cases(
    graph: Any,
    cases: Sequence[AgentCase],
    *,
    progress: Callable[[int, int, "CaseOutcome"], None] | None = None,
) -> list[CaseOutcome]:
    """顺序执行全部用例，避免并发触发 LLM 限流。

    Args:
        progress: 可选回调，每完成一条即调用 ``(已完成数, 总数, 结果)``，
            用于长耗时评估时实时观察进度。
    """
    outcomes: list[CaseOutcome] = []
    total = len(cases)
    for index, case in enumerate(cases, start=1):
        outcome = await run_case(graph, case)
        outcomes.append(outcome)
        if progress is not None:
            progress(index, total, outcome)
    return outcomes


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def summarize(outcomes: Sequence[CaseOutcome]) -> dict[str, Any]:
    """汇总各项准确率与延迟。"""
    total = len(outcomes)
    latencies = sorted(outcome.latency_ms for outcome in outcomes if outcome.error is None)
    doc_scores = [
        outcome.doc_recall for outcome in outcomes if outcome.doc_recall is not None
    ]

    return {
        "cases": total,
        "errors": sum(1 for outcome in outcomes if outcome.error is not None),
        "verification_rate": _mean(
            [1.0 if outcome.is_verified else 0.0 for outcome in outcomes]
        ),
        "intent_accuracy": _mean(
            [1.0 if outcome.intent_ok else 0.0 for outcome in outcomes]
        ),
        "tool_accuracy": _mean(
            [1.0 if outcome.tool_ok else 0.0 for outcome in outcomes]
        ),
        "forbidden_violation_rate": _mean(
            [1.0 if outcome.forbidden_violated else 0.0 for outcome in outcomes]
        ),
        "approval_accuracy": _mean(
            [1.0 if outcome.approval_ok else 0.0 for outcome in outcomes]
        ),
        "doc_cases": len(doc_scores),
        "doc_recall": round(sum(doc_scores) / len(doc_scores), 4) if doc_scores else None,
        "latency_ms": {
            "count": len(latencies),
            "p95": (
                latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)]
                if latencies
                else 0.0
            ),
            "avg": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
            "max": latencies[-1] if latencies else 0.0,
        },
    }


def _print_report(outcomes: Sequence[CaseOutcome], summary: dict[str, Any]) -> None:
    print(f"用例: {summary['cases']} | 错误: {summary['errors']}")
    print()
    print(f"{'用例':<32}{'意图':>6}{'工具':>6}{'审批':>6}{'文档':>8}{'耗时(ms)':>10}  实际工具")
    for outcome in outcomes:
        doc = "-" if outcome.doc_recall is None else f"{outcome.doc_recall:.2f}"
        print(
            f"{outcome.case.case_id:<32}"
            f"{'✓' if outcome.intent_ok else '✗':>6}"
            f"{'✓' if outcome.tool_ok else '✗':>6}"
            f"{'✓' if outcome.approval_ok else '✗':>6}"
            f"{doc:>8}"
            f"{outcome.latency_ms:>10.0f}"
            f"  {', '.join(outcome.actual_tools) or '-'}"
        )
        if outcome.error:
            print(f"    错误: {outcome.error}")
    print()
    doc_recall = (
        "-" if summary["doc_recall"] is None else f"{summary['doc_recall']:.3f}"
    )
    print(
        "均值: "
        f"核验 {summary['verification_rate']:.3f} | "
        f"意图 {summary['intent_accuracy']:.3f} | "
        f"工具 {summary['tool_accuracy']:.3f} | "
        f"禁止工具违规 {summary['forbidden_violation_rate']:.3f} | "
        f"审批 {summary['approval_accuracy']:.3f} | "
        f"文档召回 {doc_recall} | "
        f"P95 {summary['latency_ms']['p95']:.0f}ms"
    )


def _to_json(outcomes: Sequence[CaseOutcome], summary: dict[str, Any]) -> str:
    return json.dumps(
        {
            "mode": "agent-eval",
            "summary": summary,
            "results": [
                {
                    "id": outcome.case.case_id,
                    "platform": outcome.case.platform.value,
                    "language": outcome.case.language,
                    "expected_intent": outcome.case.expected_intent.value,
                    "actual_intent": outcome.actual_intent,
                    "expected_tool": outcome.case.expected_tool,
                    "actual_tools": list(outcome.actual_tools),
                    "forbidden_tools": list(outcome.case.forbidden_tools),
                    "forbidden_violated": outcome.forbidden_violated,
                    "expected_approval": outcome.case.expected_approval,
                    "approval_required": outcome.approval_required,
                    "is_verified": outcome.is_verified,
                    "expected_docs": list(outcome.case.expected_docs),
                    "retrieved_ids": list(outcome.retrieved_ids),
                    "doc_recall": outcome.doc_recall,
                    "intent_ok": outcome.intent_ok,
                    "tool_ok": outcome.tool_ok,
                    "approval_ok": outcome.approval_ok,
                    "latency_ms": outcome.latency_ms,
                    "error": outcome.error,
                }
                for outcome in outcomes
            ],
        },
        ensure_ascii=False,
        indent=2,
    )


async def _preflight() -> None:
    """提前暴露 LLM / Chroma 配置问题，避免 20 条用例全部失败后才看到根因。"""
    try:
        get_llm()
    except RuntimeError as exc:
        raise RuntimeError(f"LLM 未配置，无法运行 Agent 评估: {exc}") from exc

    try:
        count = get_collection().count()
    except Exception as exc:
        raise RuntimeError(
            f"Chroma 不可用，请确认服务已启动（{exc}）"
        ) from exc
    if count == 0:
        raise RuntimeError(
            "说明书集合为空，请先执行 python -m app.rag.ingestion"
        )


async def _policy_pass(draft: str, state: dict) -> PolicyReview:
    """评测开关：跳过 Policy LLM，仅保留确定性规则层。"""
    return PolicyReview(passed=True, critique=None)


async def _run(
    cases: Sequence[AgentCase],
    *,
    skip_policy_llm: bool = False,
    progress: Callable[[int, int, CaseOutcome], None] | None = None,
) -> list[CaseOutcome]:
    await _preflight()
    graph = build_graph(checkpointer=InMemorySaver())

    if skip_policy_llm:
        # 只影响护栏的 Policy LLM 审查与耗时，不影响 Router / 工具调用判定。
        with patch("app.guardrails.node.review_policy", _policy_pass):
            return await evaluate_cases(graph, cases, progress=progress)

    return await evaluate_cases(graph, cases, progress=progress)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="仿真工单 Agent 评估")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="用例 JSON 路径")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条，0 表示全部")
    parser.add_argument(
        "--only", default="", help="逗号分隔的用例 id，仅跑指定用例"
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    parser.add_argument(
        "--progress",
        action="store_true",
        help="每完成一条即向 stderr 打印进度（与 --json 兼容）",
    )
    parser.add_argument(
        "--skip-policy-llm",
        action="store_true",
        help="评测时跳过 Policy LLM 审查，只影响护栏耗时，不影响工具调用准确率",
    )
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        missing = wanted - {case.case_id for case in cases}
        if missing:
            parser.error(f"未知用例 id: {', '.join(sorted(missing))}")
        cases = [case for case in cases if case.case_id in wanted]
    if args.limit > 0:
        cases = cases[: args.limit]
    if not cases:
        parser.error("没有可执行的用例")

    def _progress(index: int, total: int, outcome: CaseOutcome) -> None:
        marks = "".join(
            [
                "意图" if outcome.intent_ok else "意图✗",
                " 工具" if outcome.tool_ok else " 工具✗",
                " 审批" if outcome.approval_ok else " 审批✗",
            ]
        )
        doc = "-" if outcome.doc_recall is None else f"{outcome.doc_recall:.2f}"
        tools = ", ".join(outcome.actual_tools) or "-"
        error = f" 错误={outcome.error}" if outcome.error else ""
        print(
            f"[{index}/{total}] {outcome.case.case_id} "
            f"{marks} 文档={doc} {outcome.latency_ms:.0f}ms 工具={tools}{error}",
            file=sys.stderr,
            flush=True,
        )

    try:
        outcomes = asyncio.run(
            _run(
                cases,
                skip_policy_llm=args.skip_policy_llm,
                progress=_progress if args.progress else None,
            )
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2

    summary = summarize(outcomes)
    if args.as_json:
        print(_to_json(outcomes, summary))
    else:
        _print_report(outcomes, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
