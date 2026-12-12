"""评估结果对比报告：把评估 JSON 与基线对比，输出 Markdown 并决定是否门禁。

用法：
    python -m evals.compare_report --retrieval /tmp/retrieval.json
    python -m evals.compare_report --retrieval r.json --agent a.json --output report.md

设计说明：
- 基线契约在 ``evals/baseline.json``，按指标声明方向（higher / lower）、容差与
  是否门禁（enforce），代码不硬编码指标清单，新增指标只改配置；
- CI 的 Agent 评估是 smoke 抽样，不代表全量基线，因此除 ``errors`` 外的指标
  均为 enforce=false（只展示）；检索评估离线确定，可硬门禁；
- 指标值为 None（如抽样用例没有 expected_docs 导致 doc_recall 为空）时记 skip，
  不参与门禁；
- 退出码：任一 enforce 指标失败返回 1，供 CI 判定。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DEFAULT_BASELINE = Path(__file__).with_name("baseline.json")

_STATUS_LABELS = {"pass": "✅ 通过", "fail": "❌ 退化", "skip": "⏭️ 无数据"}


def get_nested(mapping: dict[str, Any], dotted_key: str) -> Any:
    """按 ``a.b.c`` 形式取值；任一层缺失返回 None。"""
    current: Any = mapping
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def compare_value(value: float | int | None, spec: dict[str, Any]) -> str:
    """按方向与容差判定单个指标；无数据时返回 skip。"""
    if value is None:
        return "skip"
    baseline = spec["baseline"]
    tolerance = spec.get("tolerance", 0)
    if spec.get("direction", "higher") == "higher":
        return "pass" if value >= baseline - tolerance else "fail"
    return "pass" if value <= baseline + tolerance else "fail"


def _fmt(value: Any) -> str:
    return "-" if value is None else f"{value:g}"


def _meta_line(kind: str, payload: dict[str, Any]) -> str:
    summary = payload.get("summary", {})
    parts = [f"用例 {summary.get('cases', '-')}"]
    if kind == "retrieval":
        parts.append(f"K={summary.get('k', '-')}")
        parts.append(f"语料片段 {payload.get('corpus_size', '-')}")
        parts.append(str(payload.get("mode", "")))
    else:
        parts.append(f"错误 {summary.get('errors', '-')}")
        p95 = get_nested(summary, "latency_ms.p95")
        if p95 is not None:
            parts.append(f"P95 {p95:.0f}ms")
    return " | ".join(part for part in parts if part)


def build_report(
    sections: list[tuple[str, dict[str, Any]]], baseline: dict[str, Any]
) -> tuple[str, bool]:
    """生成 Markdown 报告，返回 (报告文本, 门禁是否全部通过)。

    Args:
        sections: ``(类别, 评估结果 JSON)`` 列表，类别须存在于基线配置中。
        baseline: ``evals/baseline.json`` 解析后的配置。
    """
    lines = ["# 评估对比报告", ""]
    all_passed = True

    for kind, payload in sections:
        config = baseline[kind]
        summary = payload.get("summary", {})
        lines.append(f"## {config.get('title', kind)}")
        lines.append("")
        lines.append(_meta_line(kind, payload))
        lines.append("")
        lines.append("| 指标 | 基线 | 本次 | Δ | 判定 | 门禁 |")
        lines.append("| --- | ---: | ---: | ---: | --- | --- |")

        for key, spec in config["metrics"].items():
            value = get_nested(summary, key)
            status = compare_value(value, spec)
            enforced = spec.get("enforce", False)
            if status == "fail" and enforced:
                all_passed = False
            delta = (
                f"{value - spec['baseline']:+g}"
                if value is not None and status != "skip"
                else "-"
            )
            lines.append(
                f"| `{key}` | {_fmt(spec['baseline'])} | {_fmt(value)} | {delta} "
                f"| {_STATUS_LABELS[status]} | {'是' if enforced else '否'} |"
            )
        lines.append("")

    lines.append(
        "**结论：✅ 门禁指标全部通过**" if all_passed else "**结论：❌ 存在门禁指标退化**"
    )
    lines.append("")
    return "\n".join(lines), all_passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="评估结果与基线对比报告")
    parser.add_argument("--retrieval", type=Path, help="检索评估 JSON（retrieval_eval --json）")
    parser.add_argument("--agent", type=Path, help="Agent 评估 JSON（agent_eval --json）")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="基线配置路径")
    parser.add_argument("--output", type=Path, help="Markdown 输出路径（追加写，适配 GITHUB_STEP_SUMMARY）")
    args = parser.parse_args(argv)

    sections: list[tuple[str, dict[str, Any]]] = []
    for kind, path in (("retrieval", args.retrieval), ("agent", args.agent)):
        if path is not None:
            sections.append((kind, json.loads(path.read_text(encoding="utf-8"))))
    if not sections:
        parser.error("至少提供 --retrieval 或 --agent 之一")

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    report, all_passed = build_report(sections, baseline)

    print(report)
    if args.output:
        with args.output.open("a", encoding="utf-8") as fh:
            fh.write(report + "\n")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
