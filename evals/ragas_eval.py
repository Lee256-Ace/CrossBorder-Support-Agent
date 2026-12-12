"""RAG 生成质量评估：Ragas Context Recall + Faithfulness。

为什么需要这一层：``evals/agent_eval`` 只按片段 ID 判断「召回到了没有」，
但不回答两个生成侧问题：

1. **context_recall**：实际检索到的片段是否覆盖了 ground truth 的关键事实
   （用 ``expected_docs`` 文本作为参考，而不是仅看 ID 命中）；
2. **faithfulness**：最终回答是否只基于检索片段、没有编造。

数据来源复用 ``evals/agent_cases.json`` 中带 ``expected_docs`` 的用例；
回答与检索片段直接驱动生产节点 ``app.agents.rag_agent.rag_agent_node`` 取得，
保证评估的是真实链路，而非另写一套检索。

用法::

    python -m evals.ragas_eval
    python -m evals.ragas_eval --limit 3
    python -m evals.ragas_eval --only shopify-zh-troubleshooting --metric faithfulness
    python -m evals.ragas_eval --workers 4 --progress
    python -m evals.ragas_eval --json

``ragas`` 属于 eval 依赖组（``uv sync --group eval``），本模块对其惰性导入，
未安装时不影响主项目与 pytest。当前固定 ragas 0.4.4：该版本的 ``evaluate``
入口与 ``ragas.metrics`` 旧指标路径配套可用（0.4.x 的 collections 新指标
暂不被 ``evaluate`` 接受，升级前需先验证接入方式）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from langchain_core.messages import AIMessage, HumanMessage

from app.agents.rag_agent import rag_agent_node
from app.agents.state import build_initial_state
from app.core.config import settings
from app.core.llm import get_llm
from app.rag.store import get_collection
from app.services.orders import resolve_order
from evals.agent_cases import DEFAULT_CASES, AgentCase, load_cases

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Ragas 判分用的 LLM 单独配置更长超时：判分 prompt 较长（faithfulness 需
# 多轮抽取 + 逐条验证），生产 15s 易触发 DashScope 超时。仅评估使用，
# 不影响 get_llm() 的生产配置。
_EVAL_TIMEOUT_SECONDS = 120.0
_EVAL_MAX_RETRIES = 3


@dataclass(frozen=True)
class RagasRow:
    """单条用例的 RAG 原始产物，供组装 Ragas Dataset。"""

    case_id: str
    question: str
    answer: str
    contexts: tuple[str, ...]
    ground_truth: str
    retrieved_ids: tuple[str, ...]
    missing_reference: tuple[str, ...]
    error: str | None = None

    def to_dataset_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "contexts": list(self.contexts),
            "ground_truth": self.ground_truth,
        }


def nanmean(values: Sequence[float | None]) -> tuple[float | None, int]:
    """忽略 NaN / None 求均值，返回 (均值, 有效样本数)。"""
    valid: list[float] = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, float) and math.isnan(value):
            continue
        valid.append(float(value))
    if not valid:
        return None, 0
    return round(sum(valid) / len(valid), 4), len(valid)


def join_reference(
    expected_ids: Sequence[str], id_to_text: dict[str, str]
) -> tuple[str, list[str]]:
    """把 expected_docs 的文本按标注顺序拼成 ground truth。

    返回 (拼接文本, 缺失的 id 列表)。缺失片段不参与判分，避免因标注过期
    拉低指标；缺失数量会在汇总里报告。
    """
    texts: list[str] = []
    missing: list[str] = []
    for doc_id in expected_ids:
        text = (id_to_text.get(doc_id) or "").strip()
        if text:
            texts.append(text)
        else:
            missing.append(doc_id)
    return "\n".join(texts), missing


def extract_answer(messages: Sequence[Any]) -> str:
    """取 RAG 节点返回的最后一条 AI 消息文本。"""
    for message in reversed(messages or []):
        if isinstance(message, AIMessage):
            content = message.content
            if isinstance(content, str):
                return content.strip()
    return ""


def build_row(
    case: AgentCase,
    *,
    answer: str,
    contexts: Sequence[str],
    retrieved_ids: Sequence[str],
    reference_text: str,
    missing_reference: Sequence[str],
    error: str | None = None,
) -> RagasRow:
    """纯函数：把用例与 RAG 产物组装成评估行，不访问网络。"""
    return RagasRow(
        case_id=case.case_id,
        question=case.message,
        answer=answer,
        contexts=tuple(contexts),
        ground_truth=reference_text,
        retrieved_ids=tuple(retrieved_ids),
        missing_reference=tuple(missing_reference),
        error=error,
    )


def _fetch_reference_texts(expected_ids: Sequence[str]) -> dict[str, str]:
    """从 Chroma 取 expected_docs 的文本，返回 {id: text}。"""
    if not expected_ids:
        return {}
    collection = get_collection()
    result = collection.get(ids=list(expected_ids), include=["documents"])
    ids = result.get("ids") or []
    documents = result.get("documents") or []
    return {
        str(doc_id): (text or "")
        for doc_id, text in zip(ids, documents)
        if doc_id is not None
    }


async def _run_rag(case: AgentCase) -> RagasRow:
    """驱动生产 RAG 节点，取得真实回答与检索片段。"""
    try:
        order = await resolve_order(case.order_id, platform=case.platform)
    except Exception as exc:
        return build_row(case, answer="", contexts=(), retrieved_ids=(), reference_text="", missing_reference=(), error=f"resolve_order: {type(exc).__name__}: {exc}")

    if order is None:
        return build_row(case, answer="", contexts=(), retrieved_ids=(), reference_text="", missing_reference=(), error="订单未找到")

    state = build_initial_state(
        platform=case.platform,
        order_id=case.order_id,
        unified_order=order,
        buyer_email_suffix=case.buyer_email_suffix,
        is_verified=True,
        messages=[HumanMessage(content=case.message)],
    )
    state["language"] = case.language

    id_to_text = _fetch_reference_texts(case.expected_docs)
    reference_text, missing = join_reference(case.expected_docs, id_to_text)

    try:
        result = await rag_agent_node(state)
    except Exception as exc:
        return build_row(
            case, answer="", contexts=(), retrieved_ids=(),
            reference_text=reference_text, missing_reference=missing,
            error=f"rag_agent_node: {type(exc).__name__}: {exc}",
        )

    documents = result.get("retrieved_docs") or []
    contexts = [str(doc.get("text", "")).strip() for doc in documents if doc.get("text")]
    retrieved_ids = [str(doc.get("id")) for doc in documents if doc.get("id")]
    answer = extract_answer(result.get("messages") or [])

    return build_row(
        case, answer=answer, contexts=contexts, retrieved_ids=retrieved_ids,
        reference_text=reference_text, missing_reference=missing,
    )


async def collect_rows(
    cases: Sequence[AgentCase],
    *,
    progress: Callable[[int, int, RagasRow], None] | None = None,
) -> list[RagasRow]:
    """顺序跑全部用例，避免并发触发 LLM 限流。"""
    rows: list[RagasRow] = []
    total = len(cases)
    for index, case in enumerate(cases, start=1):
        row = await _run_rag(case)
        rows.append(row)
        if progress is not None:
            progress(index, total, row)
    return rows


def _build_eval_llm():
    """构造评估专用 LLM（更长超时）；惰性导入避免无配置时崩溃。"""
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        api_key=settings.LLM_API_KEY,
        base_url=settings.LLM_BASE_URL,
        model=settings.LLM_MODEL,
        temperature=0,
        timeout=_EVAL_TIMEOUT_SECONDS,
        max_retries=_EVAL_MAX_RETRIES,
    )


def _load_metric_instances(names: Sequence[str]):
    """按名称加载 ragas 指标实例（惰性导入）。"""
    from ragas.metrics import context_recall, faithfulness

    available = {"faithfulness": faithfulness, "context_recall": context_recall}
    unknown = [name for name in names if name not in available]
    if unknown:
        raise ValueError(f"未知指标: {', '.join(unknown)}；可选: {', '.join(available)}")
    return [available[name] for name in names]


def run_ragas(
    rows: Sequence[RagasRow],
    metric_names: Sequence[str],
    *,
    show_progress: bool = True,
    max_workers: int = 1,
):
    """组装 Dataset 并调用 ragas.evaluate，返回 EvaluationResult。"""
    from datasets import Dataset
    from ragas import evaluate
    from ragas.llms import LangchainLLMWrapper
    from ragas.run_config import RunConfig

    metrics = _load_metric_instances(metric_names)
    wrapper = LangchainLLMWrapper(_build_eval_llm())
    dataset = Dataset.from_dict(
        {
            "question": [row.question for row in rows],
            "answer": [row.answer for row in rows],
            "contexts": [list(row.contexts) for row in rows],
            "ground_truth": [row.ground_truth for row in rows],
        }
    )
    # 默认 max_workers=1 串行判分，避免 DashScope 限流/超时；批量评估可用
    # --workers 提高到 3-4 提速。timeout/max_wait 保持 300/90s：faithfulness
    # 单条含多轮 LLM 调用，模型偶发慢响应时给足重试窗口，超时样本记 NaN
    # 不参与均值。
    run_config = RunConfig(
        max_workers=max_workers,
        timeout=300,
        max_wait=90,
        max_retries=_EVAL_MAX_RETRIES,
    )
    return evaluate(
        dataset,
        metrics=metrics,
        llm=wrapper,
        run_config=run_config,
        raise_exceptions=False,
        show_progress=show_progress,
    )


def summarize(
    rows: Sequence[RagasRow],
    result: Any,
    metric_names: Sequence[str],
) -> dict[str, Any]:
    """把 ragas 结果转成可序列化的汇总，含每条样本分数与缺失统计。"""
    per_metric: dict[str, dict[str, Any]] = {}
    for name in metric_names:
        scores = list(result[name])  # ragas 返回每条样本的分数列表
        mean, valid = nanmean(scores)
        per_metric[name] = {
            "mean": mean,
            "valid_samples": valid,
            "total_samples": len(scores),
            "scores": [None if s is None or (isinstance(s, float) and math.isnan(s)) else round(float(s), 4) for s in scores],
        }

    errors = [row.case_id for row in rows if row.error]
    missing = sorted({doc for row in rows for doc in row.missing_reference})

    return {
        "cases": len(rows),
        "metrics": per_metric,
        "errors": errors,
        "missing_reference_ids": missing,
        "results": [
            {
                "id": row.case_id,
                "question": row.question,
                "answer": row.answer,
                "contexts": list(row.contexts),
                "ground_truth": row.ground_truth,
                "retrieved_ids": list(row.retrieved_ids),
                "missing_reference": list(row.missing_reference),
                "error": row.error,
            }
            for row in rows
        ],
    }


def _print_report(summary: dict[str, Any], metric_names: Sequence[str]) -> None:
    print(f"用例: {summary['cases']} | 错误: {len(summary['errors'])}")
    print()
    for name in metric_names:
        metric = summary["metrics"][name]
        mean = "-" if metric["mean"] is None else f"{metric['mean']:.3f}"
        print(f"{name:<16} {mean:>8}  (有效 {metric['valid_samples']}/{metric['total_samples']})")
    if summary["missing_reference_ids"]:
        print(f"缺失参考片段: {', '.join(summary['missing_reference_ids'])}")
    if summary["errors"]:
        print(f"执行错误: {', '.join(summary['errors'])}")


def _preflight(cases: Sequence[AgentCase]) -> None:
    try:
        get_llm()
    except RuntimeError as exc:
        raise RuntimeError(f"LLM 未配置，无法运行 Ragas 评估: {exc}") from exc

    try:
        count = get_collection().count()
    except Exception as exc:
        raise RuntimeError(f"Chroma 不可用: {exc}") from exc
    if count == 0:
        raise RuntimeError("说明书集合为空，请先执行 python -m app.rag.ingestion")

    if not any(case.expected_docs for case in cases):
        raise RuntimeError("没有带 expected_docs 的用例，无法计算 Ragas 指标")


async def _run(
    cases: Sequence[AgentCase],
    metric_names: Sequence[str],
    *,
    progress: Callable[[int, int, RagasRow], None] | None = None,
    max_workers: int = 1,
) -> dict[str, Any]:
    _preflight(cases)
    rows = await collect_rows(cases, progress=progress)
    # 过滤执行错误的行：它们没有 answer/contexts，会让 ragas 判分无意义。
    scorable = [row for row in rows if not row.error and row.ground_truth]
    if not scorable:
        raise RuntimeError("没有可判分的用例（全部执行错误或无参考文本）")
    result = run_ragas(
        scorable,
        metric_names,
        show_progress=bool(progress),
        max_workers=max_workers,
    )
    return summarize(scorable, result, metric_names)


def main(argv: list[str] | None = None) -> int:
    # ragas 0.4.x 会对旧指标路径打弃用警告；当前版本下旧路径是唯一可用入口
    # （collections 新指标暂不被 evaluate 接受）。警告的 module 是调用方模块，
    # 故按 category 过滤，避免进度输出被淹没。仅作用于本脚本进程。
    warnings.filterwarnings("ignore", category=DeprecationWarning)

    parser = argparse.ArgumentParser(description="RAG 生成质量评估（Ragas）")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="用例 JSON 路径")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条，0 表示全部")
    parser.add_argument("--only", default="", help="逗号分隔的用例 id，仅跑指定用例")
    parser.add_argument(
        "--metric",
        default="faithfulness,context_recall",
        help="逗号分隔的指标名，可选 faithfulness / context_recall",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    parser.add_argument("--progress", action="store_true", help="每完成一条即向 stderr 打印进度")
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="判分并发数，默认 1（串行，最稳）；批量跑可用 3-4 提速",
    )
    args = parser.parse_args(argv)

    if not 1 <= args.workers <= 8:
        parser.error("--workers 取值范围为 1-8")

    metric_names = [name.strip() for name in args.metric.split(",") if name.strip()]

    cases = load_cases(args.cases)
    # Ragas 只评估带 expected_docs 的用例（需要 ground truth）
    cases = [case for case in cases if case.expected_docs]

    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        missing = wanted - {case.case_id for case in cases}
        if missing:
            parser.error(f"未知用例 id（或该用例无 expected_docs）: {', '.join(sorted(missing))}")
        cases = [case for case in cases if case.case_id in wanted]
    if args.limit > 0:
        cases = cases[: args.limit]
    if not cases:
        parser.error("没有可执行的用例")

    def _progress(index: int, total: int, row: RagasRow) -> None:
        status = "错误" if row.error else "ok"
        print(
            f"[{index}/{total}] {row.case_id} 片段={len(row.contexts)} "
            f"参考缺失={len(row.missing_reference)} {status}",
            file=sys.stderr,
            flush=True,
        )

    try:
        summary = asyncio.run(
            _run(
                cases,
                metric_names,
                progress=_progress if args.progress else None,
                max_workers=args.workers,
            )
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_report(summary, metric_names)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
