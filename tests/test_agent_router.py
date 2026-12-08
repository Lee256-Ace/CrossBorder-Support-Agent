"""Router 单元测试。

覆盖语种识别、意图优先级、风险打分、LLM 结构化输出与降级路径。
LLM 路径通过 monkeypatch 替换 ``_classify_with_llm``，不访问真实 API。
"""

import pytest
from langchain_core.messages import HumanMessage

from app.agents import router as router_module
from app.agents.router import (
    RouterDecision,
    classify_intent,
    detect_language,
    router_node,
    score_risk,
)
from app.agents.state import Intent


@pytest.mark.parametrize(
    "text, expected",
    [
        ("请问我的包裹到哪了？", "zh"),
        ("私の荷物はどこですか？", "ja"),
        ("내 소포가 어디에 있나요?", "ko"),
        ("Ich habe eine Frage zur Rücksendung.", "de"),
        ("Where is my package?", "en"),
    ],
)
def test_detect_language(text, expected):
    assert detect_language(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("我的包裹到哪了？", Intent.LOGISTICS),
        ("我要修改收货地址", Intent.ADDRESS_CHANGE),
        ("这个商品我要退货", Intent.RETURN),
        ("设备安装后报错，无法使用", Intent.TROUBLESHOOTING),
        ("破壁机刀片和杯体应该怎么清洗？", Intent.TROUBLESHOOTING),
        ("Wie reinige ich den Mixer nach dem Gebrauch?", Intent.TROUBLESHOOTING),
        ("ミキサーの保証期間はどのくらいですか？", Intent.TROUBLESHOOTING),
        ("电水壶最低和最高水位是多少？", Intent.TROUBLESHOOTING),
        ("Adakah produk ini ada waranti?", Intent.TROUBLESHOOTING),
        ("你好，想咨询一下", Intent.OTHER),
    ],
)
def test_classify_intent(text, expected):
    assert classify_intent(text) == expected


def test_address_change_wins_over_logistics():
    """同时提到地址与物流时，写操作优先，避免被当成普通咨询。"""
    assert classify_intent("物流太慢了，帮我改地址") == Intent.ADDRESS_CHANGE


def test_score_risk_detects_escalation():
    assert score_risk("我要起诉你们") == 0.8


def test_score_risk_ignores_routine_message():
    assert score_risk("你好，想咨询一下") == 0.0


def test_score_risk_caps_at_one():
    assert score_risk("起诉 法院 律师 曝光 投诉 差评") == 1.0


def test_decision_rejects_out_of_range_risk():
    """LLM 返回越界风险分时，Pydantic 校验必须拒绝，触发上层降级。"""
    with pytest.raises(ValueError):
        RouterDecision(language="en", intent=Intent.OTHER, risk_score=1.5)


async def test_router_node_uses_llm_decision(monkeypatch):
    """正常路径：直接采用 LLM 的结构化结果。"""
    seen: list[str] = []

    async def fake_classify(text: str) -> RouterDecision:
        seen.append(text)
        return RouterDecision(language="de", intent=Intent.RETURN, risk_score=0.9)

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)

    state = {
        "messages": [HumanMessage(content="你好"), HumanMessage(content="我要退货")],
    }
    update = await router_node(state)

    assert seen == ["我要退货"]
    assert update == {"language": "de", "intent": Intent.RETURN, "risk_score": 0.9}


async def test_router_node_falls_back_to_rules_on_llm_error(monkeypatch):
    """LLM 异常时降级到关键词规则，图不应因此中断。"""
    async def broken_classify(text: str) -> RouterDecision:
        raise RuntimeError("LLM 不可用")

    monkeypatch.setattr(router_module, "_classify_with_llm", broken_classify)

    update = await router_node({"messages": [HumanMessage(content="我要退货")]})

    assert update == {"language": "zh", "intent": Intent.RETURN, "risk_score": 0.0}


async def test_router_node_skips_llm_without_customer_message(monkeypatch):
    """没有买家消息时直接走规则，不浪费一次 LLM 调用。"""
    called = False

    async def fake_classify(text: str) -> RouterDecision:
        nonlocal called
        called = True
        return RouterDecision(language="en", intent=Intent.OTHER, risk_score=0.0)

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)

    update = await router_node({"messages": []})

    assert called is False
    assert update == {"language": "en", "intent": Intent.OTHER, "risk_score": 0.0}
