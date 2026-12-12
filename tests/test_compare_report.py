"""对比报告测试：方向与容差判定、skip 语义、门禁退出码与 Markdown 输出。"""

import json

import pytest

from evals.compare_report import build_report, compare_value, get_nested, main


def test_get_nested_supports_dotted_keys():
    summary = {"latency_ms": {"p95": 123.0}, "cases": 3}
    assert get_nested(summary, "latency_ms.p95") == 123.0
    assert get_nested(summary, "cases") == 3
    assert get_nested(summary, "latency_ms.max.missing") is None
    assert get_nested(summary, "nope") is None


@pytest.mark.parametrize(
    ("value", "spec", "expected"),
    [
        (0.95, {"baseline": 0.941, "direction": "higher", "tolerance": 0}, "pass"),
        (0.90, {"baseline": 0.941, "direction": "higher", "tolerance": 0}, "fail"),
        # 容差边界：恰好等于 baseline - tolerance 仍算通过
        (0.90, {"baseline": 0.95, "direction": "higher", "tolerance": 0.05}, "pass"),
        (0.89, {"baseline": 0.95, "direction": "higher", "tolerance": 0.05}, "fail"),
        (0.0, {"baseline": 0.0, "direction": "lower", "tolerance": 0}, "pass"),
        (0.2, {"baseline": 0.0, "direction": "lower", "tolerance": 0.1}, "fail"),
        (None, {"baseline": 1.0, "direction": "higher", "tolerance": 0}, "skip"),
    ],
)
def test_compare_value_direction_tolerance_and_skip(value, spec, expected):
    assert compare_value(value, spec) == expected


def _baseline(enforce: bool) -> dict:
    return {
        "retrieval": {
            "title": "检索评估",
            "metrics": {
                "recall_at_k": {
                    "baseline": 0.941,
                    "direction": "higher",
                    "tolerance": 0,
                    "enforce": enforce,
                }
            },
        }
    }


def _payload(recall: float) -> dict:
    return {"mode": "offline", "corpus_size": 20, "summary": {"cases": 34, "k": 3, "recall_at_k": recall}}


def test_enforced_regression_fails_gate():
    report, passed = build_report([("retrieval", _payload(0.5))], _baseline(enforce=True))
    assert passed is False
    assert "❌ 退化" in report
    assert "存在门禁指标退化" in report


def test_non_enforced_regression_does_not_fail_gate():
    report, passed = build_report([("retrieval", _payload(0.5))], _baseline(enforce=False))
    assert passed is True
    assert "❌ 退化" in report  # 仍展示退化，只是不门禁
    assert "门禁指标全部通过" in report


def test_none_value_is_skipped_not_failed():
    report, passed = build_report([("retrieval", _payload(None))], _baseline(enforce=True))
    assert passed is True
    assert "⏭️ 无数据" in report


def test_main_exit_code_and_output(tmp_path):
    result_path = tmp_path / "retrieval.json"
    baseline_path = tmp_path / "baseline.json"
    output_path = tmp_path / "report.md"
    baseline_path.write_text(json.dumps(_baseline(enforce=True)), encoding="utf-8")

    result_path.write_text(json.dumps(_payload(0.971)), encoding="utf-8")
    ok = main([
        "--retrieval", str(result_path),
        "--baseline", str(baseline_path),
        "--output", str(output_path),
    ])
    assert ok == 0
    assert "评估对比报告" in output_path.read_text(encoding="utf-8")

    # 第二次追加写（模拟同一 GITHUB_STEP_SUMMARY 累积）
    result_path.write_text(json.dumps(_payload(0.5)), encoding="utf-8")
    degraded = main([
        "--retrieval", str(result_path),
        "--baseline", str(baseline_path),
        "--output", str(output_path),
    ])
    assert degraded == 1
    assert output_path.read_text(encoding="utf-8").count("# 评估对比报告") == 2


def test_main_requires_at_least_one_result(capsys):
    with pytest.raises(SystemExit):
        main([])
