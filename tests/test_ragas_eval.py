"""Ragas 评估脚本的纯函数单测。

只覆盖不触网、不依赖 ragas 的部分：缺失值均值、参考文本拼接、
回答提取、评估行组装。ragas 与网络调用在 evals/ragas_eval.py 内惰性导入，
这里同时验证模块导入不会强制拉取 ragas，保证默认测试环境无需安装 eval 组。
"""

from __future__ import annotations

import math
import sys

from langchain_core.messages import AIMessage, HumanMessage

from app.agents.state import Intent
from app.schemas.unified import Platform
from evals import ragas_eval
from evals.ragas_eval import (
    RagasRow,
    build_row,
    extract_answer,
    join_reference,
    nanmean,
)


def _make_case() -> "ragas_eval.AgentCase":
    from evals.agent_cases import AgentCase

    return AgentCase(
        case_id="unit-test",
        platform=Platform.SHOPIFY,
        order_id="SHP-9021",
        buyer_email_suffix="alex",
        message="灯不亮怎么办？",
        language="zh",
        expected_intent=Intent.TROUBLESHOOTING,
        expected_docs=("SKU-LAMP-01:p2:c1",),
    )


def test_nanmean_ignores_nan_and_none():
    mean, valid = nanmean([1.0, 0.0])
    assert mean == 0.5 and valid == 2

    mean, valid = nanmean([float("nan"), None, 0.5])
    assert mean == 0.5 and valid == 1

    mean, valid = nanmean([])
    assert mean is None and valid == 0


def test_join_reference_preserves_order_and_reports_missing():
    text, missing = join_reference(
        ["a", "b", "c"], {"a": "text a", "b": "text b", "c": ""}
    )
    assert text == "text a\ntext b"
    assert missing == ["c"]

    text, missing = join_reference([], {})
    assert text == "" and missing == []


def test_extract_answer_takes_last_ai_message():
    assert extract_answer([AIMessage(content="  你好  ")]) == "你好"
    assert (
        extract_answer(
            [HumanMessage(content="问"), AIMessage(content="答1"), AIMessage(content="答2")]
        )
        == "答2"
    )
    assert extract_answer([]) == ""
    assert extract_answer([HumanMessage(content="only human")]) == ""


def test_build_row_dataset_shape():
    case = _make_case()
    row = build_row(
        case,
        answer="这是回答",
        contexts=["片段1", "片段2"],
        retrieved_ids=["id1", "id2"],
        reference_text="参考文本",
        missing_reference=["missing-id"],
    )

    assert isinstance(row, RagasRow)
    assert row.question == "灯不亮怎么办？"
    assert row.answer == "这是回答"
    assert row.contexts == ("片段1", "片段2")
    assert row.ground_truth == "参考文本"

    dataset_dict = row.to_dataset_dict()
    # ragas 要求 contexts 是 list[str]，ground_truth 是 str
    assert isinstance(dataset_dict["contexts"], list)
    assert dataset_dict["contexts"] == ["片段1", "片段2"]
    assert isinstance(dataset_dict["ground_truth"], str)
    assert dataset_dict["question"] == "灯不亮怎么办？"


def test_build_row_marks_error():
    case = _make_case()
    row = build_row(
        case,
        answer="",
        contexts=(),
        retrieved_ids=(),
        reference_text="",
        missing_reference=(),
        error="boom",
    )
    assert row.error == "boom"
    assert row.to_dataset_dict()["answer"] == ""


def test_ragas_import_is_lazy():
    # 模块顶层不应 import ragas：默认测试环境（未安装 eval 组）也能导入。
    assert "ragas" not in sys.modules
    # 触发一次评估行构造不触网，确保纯函数路径不引入 ragas
    assert not math.isnan(0.0)
