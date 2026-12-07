"""离线检索评估：Recall@K / MRR@K。

用法::

    python -m evals.retrieval_eval
    python -m evals.retrieval_eval --k 3 --json
    python -m evals.retrieval_eval --live

默认离线模式：
- 使用 Chroma ``EphemeralClient``（进程内，无需启动 Chroma 服务）；
- 使用 ``HashEmbeddingFunction``（无网络、确定性，便于回归对比）；
- 从 ``data/manuals`` 解析真实 PDF 并写入临时集合。

``--live`` 模式：
- 读取 ``.env`` 中配置的 Chroma 服务与 embedding；
- 要求事先执行 ``python -m app.rag.ingestion`` 完成 PDF 入库。

评估只覆盖确定性的混合检索（Dense + BM25 + RRF），不调用 LLM 重排，
因此结果可重复，适合作为 P6 的检索基线。
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence
from unittest.mock import patch

# 先导入 app 包，触发 sqlite 兼容垫片，再导入 chromadb
from app.rag.ingestion import documents_from_pdf
from app.rag.retriever import hybrid_search
from app.rag.store import (
    HashEmbeddingFunction,
    get_chroma_client,
    get_collection,
    ingest_documents,
)

import chromadb

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = PROJECT_ROOT / "evals" / "retrieval_cases.json"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "manuals"
DEFAULT_K = 3


@dataclass(frozen=True)
class EvalCase:
    """一条评估用例：查询、SKU 与人工标注的相关片段。"""

    case_id: str
    query: str
    sku: str
    relevant_ids: tuple[str, ...]


@dataclass(frozen=True)
class CaseResult:
    """单条用例的检索结果与指标。"""

    case: EvalCase
    retrieved_ids: tuple[str, ...]
    recall: float
    reciprocal_rank: float


def load_cases(path: Path) -> list[EvalCase]:
    """读取并校验评估集。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError(f"评估集为空或格式错误: {path}")

    cases: list[EvalCase] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_cases, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 条用例不是对象")

        case_id = str(item.get("id") or f"case-{index}").strip()
        query = str(item.get("query") or "").strip()
        sku = str(item.get("sku") or "").strip()
        relevant_ids = tuple(
            str(value).strip()
            for value in item.get("relevant_ids") or []
            if str(value).strip()
        )

        if not query or not sku or not relevant_ids:
            raise ValueError(f"用例 {case_id} 缺少 query / sku / relevant_ids")
        if case_id in seen:
            raise ValueError(f"用例 id 重复: {case_id}")

        seen.add(case_id)
        cases.append(
            EvalCase(
                case_id=case_id,
                query=query,
                sku=sku,
                relevant_ids=relevant_ids,
            )
        )
    return cases


def recall_at_k(
    retrieved_ids: Sequence[str], relevant_ids: Iterable[str], k: int
) -> float:
    """Top-K 命中的相关片段数 ÷ 相关片段总数。"""
    relevant = set(relevant_ids)
    if not relevant or k <= 0:
        return 0.0
    return len(set(retrieved_ids[:k]) & relevant) / len(relevant)


def reciprocal_rank(
    retrieved_ids: Sequence[str], relevant_ids: Iterable[str], k: int
) -> float:
    """首个相关片段排名的倒数；Top-K 内未命中记 0。"""
    relevant = set(relevant_ids)
    for rank, doc_id in enumerate(retrieved_ids[:k], start=1):
        if doc_id in relevant:
            return 1.0 / rank
    return 0.0


@contextmanager
def _offline_embeddings() -> Iterator[None]:
    """强制使用哈希向量，保证离线评估不依赖网络与外部 embedding 服务。"""
    with patch(
        "app.rag.store.get_embedding_function",
        return_value=HashEmbeddingFunction(),
    ):
        yield


def _ingest_manuals(client: Any, data_dir: Path) -> set[str]:
    """解析目录下全部 PDF 并写入临时集合，返回语料片段 id 集合。"""
    if not data_dir.exists():
        raise FileNotFoundError(f"说明书目录不存在: {data_dir}")

    pdf_paths = sorted(data_dir.glob("*.pdf"))
    if not pdf_paths:
        raise FileNotFoundError(f"目录下没有 PDF: {data_dir}")

    corpus_ids: set[str] = set()
    for pdf_path in pdf_paths:
        documents = documents_from_pdf(pdf_path)
        if not documents:
            continue
        ingest_documents(documents, client=client)
        corpus_ids.update(str(document["id"]) for document in documents)

    if not corpus_ids:
        raise RuntimeError(f"未能从 {data_dir} 解析出任何片段")
    return corpus_ids


def _live_corpus_ids(client: Any) -> set[str]:
    """读取线上 Chroma 集合中的全部片段 id。"""
    data = get_collection(client).get()
    return set(data.get("ids") or [])


def _validate_relevant(cases: list[EvalCase], corpus_ids: set[str]) -> None:
    """确保评估集标注的片段确实存在，避免“永远召回不到”的假低分。"""
    referenced = {doc_id for case in cases for doc_id in case.relevant_ids}
    missing = sorted(referenced - corpus_ids)
    if missing:
        raise ValueError(f"评估集引用了不存在的片段: {', '.join(missing)}")


def evaluate_cases(
    client: Any, cases: list[EvalCase], k: int
) -> list[CaseResult]:
    """逐条执行混合检索并计算指标。"""
    results: list[CaseResult] = []
    for case in cases:
        hits = hybrid_search(case.query, case.sku, top_k=k, client=client)
        retrieved_ids = tuple(str(hit["id"]) for hit in hits)
        results.append(
            CaseResult(
                case=case,
                retrieved_ids=retrieved_ids,
                recall=recall_at_k(retrieved_ids, case.relevant_ids, k),
                reciprocal_rank=reciprocal_rank(
                    retrieved_ids, case.relevant_ids, k
                ),
            )
        )
    return results


def summarize(results: list[CaseResult], k: int) -> dict[str, Any]:
    """汇总均值指标。"""
    total = len(results)
    return {
        "k": k,
        "cases": total,
        "recall_at_k": round(
            sum(result.recall for result in results) / total, 4
        )
        if total
        else 0.0,
        "mrr_at_k": round(
            sum(result.reciprocal_rank for result in results) / total, 4
        )
        if total
        else 0.0,
    }


def _print_report(
    mode: str, corpus_size: int, results: list[CaseResult], summary: dict[str, Any]
) -> None:
    k = summary["k"]
    print(f"模式: {mode} | 语料片段: {corpus_size} | 用例: {summary['cases']} | K={k}")
    print()
    print(f"{'用例':<22}{'R@K':>8}{'MRR':>8}  Top-1")
    for result in results:
        top1 = result.retrieved_ids[0] if result.retrieved_ids else "-"
        print(
            f"{result.case.case_id:<22}"
            f"{result.recall:>8.2f}"
            f"{result.reciprocal_rank:>8.2f}  {top1}"
        )
    print()
    print(f"均值: Recall@{k}={summary['recall_at_k']:.3f}  MRR@{k}={summary['mrr_at_k']:.3f}")


def _to_json(
    mode: str, corpus_size: int, results: list[CaseResult], summary: dict[str, Any]
) -> str:
    return json.dumps(
        {
            "mode": mode,
            "corpus_size": corpus_size,
            "summary": summary,
            "results": [
                {
                    "id": result.case.case_id,
                    "query": result.case.query,
                    "sku": result.case.sku,
                    "relevant_ids": list(result.case.relevant_ids),
                    "retrieved_ids": list(result.retrieved_ids),
                    "recall_at_k": round(result.recall, 4),
                    "reciprocal_rank": round(result.reciprocal_rank, 4),
                }
                for result in results
            ],
        },
        ensure_ascii=False,
        indent=2,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线检索评估（Recall@K / MRR）")
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="Top-K，默认 3")
    parser.add_argument(
        "--cases", type=Path, default=DEFAULT_CASES, help="评估集 JSON 路径"
    )
    parser.add_argument(
        "--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="PDF 说明书目录"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="使用 .env 配置的 Chroma 服务（需先执行 PDF 入库）",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    args = parser.parse_args(argv)

    if args.k <= 0:
        parser.error("--k 必须大于 0")

    try:
        cases = load_cases(args.cases)
        if args.live:
            client = get_chroma_client()
            corpus_ids = _live_corpus_ids(client)
            if not corpus_ids:
                raise RuntimeError(
                    "线上 Chroma 集合为空，请先执行 python -m app.rag.ingestion"
                )
            _validate_relevant(cases, corpus_ids)
            results = evaluate_cases(client, cases, args.k)
            mode = "live（Chroma 服务 + 已配置 embedding）"
        else:
            client = chromadb.EphemeralClient()
            with _offline_embeddings():
                corpus_ids = _ingest_manuals(client, args.data_dir)
                _validate_relevant(cases, corpus_ids)
                results = evaluate_cases(client, cases, args.k)
            mode = "offline（EphemeralClient + 哈希向量）"
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2

    summary = summarize(results, args.k)
    if args.as_json:
        print(_to_json(mode, len(corpus_ids), results, summary))
    else:
        _print_report(mode, len(corpus_ids), results, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
