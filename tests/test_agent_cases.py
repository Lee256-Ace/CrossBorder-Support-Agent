"""仿真工单数据集校验测试。"""

import json
from pathlib import Path

import pytest

from app.agents.state import Intent
from app.rag.ingestion import documents_from_pdf
from app.schemas.unified import Platform
from evals.agent_cases import (
    AgentCase,
    load_cases,
    validate_against_adapters,
)

_MANUALS_DIR = Path(__file__).resolve().parents[1] / "data" / "manuals"


def _corpus_ids() -> set[str]:
    ids: set[str] = set()
    for pdf_path in sorted(_MANUALS_DIR.glob("*.pdf")):
        ids.update(str(document["id"]) for document in documents_from_pdf(pdf_path))
    return ids


def _minimal_case(case_id: str = "case", **overrides) -> dict:
    case = {
        "id": case_id,
        "platform": "shopify",
        "order_id": "SHP-9021",
        "buyer_email_suffix": "alex",
        "message": "hello",
        "language": "en",
        "expected_intent": "other",
        "expected_tool": None,
    }
    case.update(overrides)
    return case


def test_seed_dataset_covers_three_platforms_and_five_intents():
    cases = load_cases()

    assert len(cases) == 100
    assert {case.platform for case in cases} == {
        Platform.AMAZON,
        Platform.SHOPIFY,
        Platform.SHOPEE,
    }
    assert {case.expected_intent for case in cases} == set(Intent)
    assert len({case.case_id for case in cases}) == len(cases)


async def test_each_case_matches_mock_order_and_capabilities():
    """每条用例的订单、核验后缀与预期工具都能在适配器上成立。"""
    await validate_against_adapters(load_cases())


def test_expected_docs_exist_in_manual_corpus():
    """RAG 用例引用的片段必须真实存在，避免“永远召回不到”的假低分。"""
    referenced = {doc for case in load_cases() for doc in case.expected_docs}

    assert referenced
    assert referenced <= _corpus_ids()


def test_duplicate_case_id_is_rejected(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(
        json.dumps(
            {"cases": [_minimal_case("dup"), _minimal_case("dup")]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="重复"):
        load_cases(path)


def test_unknown_expected_tool_is_rejected(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(
        json.dumps(
            {"cases": [_minimal_case(expected_tool="delete_everything")]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="expected_tool 未知"):
        load_cases(path)


async def test_expected_tool_must_be_available_on_platform():
    """Amazon 不能把改地址标注为预期工具，否则该用例根本不可能通过。"""
    case = AgentCase(
        case_id="amazon-address",
        platform=Platform.AMAZON,
        order_id="AMZ-1001",
        buyer_email_suffix="1234",
        message="please change my address",
        language="en",
        expected_intent=Intent.ADDRESS_CHANGE,
        expected_tool="update_shipping_address",
    )

    with pytest.raises(ValueError, match="能力清单"):
        await validate_against_adapters([case])
