"""LangGraph Router 条件边测试。

对应 docs/DEVELOPMENT_PLAN.md P3 第三步：Router 输出 intent / language /
risk_score 后，图能正确分流到对应节点。

图测试不访问真实 LLM：通过 autouse fixture 用规则结果模拟结构化输出，
这样路由断言与模型质量解耦。
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.agents.graph as graph_module
from app.agents import router as router_module
from app.agents.graph import build_graph
from app.agents.router import RouterDecision, classify_intent, detect_language, score_risk
from app.agents.state import Intent, build_initial_state
from app.schemas.unified import Platform


@pytest.fixture(autouse=True)
def _router_uses_rules(monkeypatch):
    """把 LLM 分类替换为确定性规则，保证图测试稳定、可离线运行。"""

    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(
            language=detect_language(text),
            intent=classify_intent(text),
            risk_score=score_risk(text),
        )

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)


@pytest.fixture(autouse=True)
def _synthesizer_passes_through(monkeypatch):
    """路由测试只关心分流，跳过多语言合成（由 test_agent_synthesizer 覆盖）。"""

    def stub(state):
        return {}

    monkeypatch.setattr(graph_module, "response_synthesizer_node", stub)


@pytest.fixture(autouse=True)
def _stub_verify_identity(monkeypatch):
    """路由测试跳过真实核验，核验逻辑由 tests/test_agent_entry.py 覆盖。"""

    def stub(state):
        return {"is_verified": True}

    monkeypatch.setattr(graph_module, "verify_identity_node", stub)


@pytest.fixture(autouse=True)
def _stub_order_agent(monkeypatch):
    """图路由测试只关心分流，用桩节点替换真实 Order Agent。

    真实 Order Agent 的工具调用链路由 tests/test_agent_order.py 覆盖。
    """

    def stub(state):
        return {
            "messages": [AIMessage(content="[占位] Order Action Agent 已接管该请求。")]
        }

    monkeypatch.setattr(graph_module, "order_agent_node", stub)


@pytest.fixture(autouse=True)
def _stub_rag_agent(monkeypatch):
    """图路由测试不访问 Chroma / LLM，真实 RAG 链路由 tests/test_agent_rag.py 覆盖。"""

    def stub(state):
        return {"messages": [AIMessage(content="[占位] Agentic RAG 已接管该请求。")]}

    monkeypatch.setattr(graph_module, "rag_agent_node", stub)


_ORDER_IDS = {
    Platform.AMAZON: "AMZ-1001",
    Platform.SHOPIFY: "SHP-9021",
    Platform.SHOPEE: "SPE-77301",
}


async def _run(text: str, platform: Platform = Platform.SHOPIFY):
    """用一条买家消息跑完整图，返回最终状态。"""
    initial = build_initial_state(
        platform=platform,
        order_id=_ORDER_IDS[platform],
        messages=[HumanMessage(content=text)],
    )
    return await build_graph().ainvoke(initial)


@pytest.mark.parametrize("platform", [Platform.AMAZON, Platform.SHOPIFY, Platform.SHOPEE])
async def test_router_preserves_platform(platform):
    """平台枚举穿过 Router 后保持不变。"""
    result = await _run("你好", platform)

    assert result["platform"] == platform


@pytest.mark.parametrize(
    "text, expected_intent, expected_marker",
    [
        ("我的包裹到哪了？", Intent.LOGISTICS, "Order Action Agent"),
        ("我要修改收货地址", Intent.ADDRESS_CHANGE, "Order Action Agent"),
        ("这个商品我要退货", Intent.RETURN, "Order Action Agent"),
        ("设备安装后报错，无法使用", Intent.TROUBLESHOOTING, "Agentic RAG"),
        ("你好，想咨询一下", Intent.OTHER, "兜底节点"),
    ],
)
async def test_router_dispatches_by_intent(text, expected_intent, expected_marker):
    """不同意图应落到不同分支，最后一条消息来自该分支的占位节点。"""
    result = await _run(text)

    assert result["intent"] == expected_intent
    assert isinstance(result["messages"][-1], AIMessage)
    assert expected_marker in result["messages"][-1].content


async def test_high_risk_goes_to_human_approval():
    """风险分达到阈值时，即使意图是物流也应优先转人工。"""
    result = await _run("包裹丢了，我要起诉你们")

    assert result["intent"] == Intent.LOGISTICS
    assert result["risk_score"] >= 0.7
    assert "人工审批" in result["messages"][-1].content


async def test_language_is_recorded():
    """Router 应把识别出的语种写回状态，供后续多语言回复使用。"""
    result = await _run("我的包裹到哪了？")

    assert result["language"] == "zh"


async def test_graph_accumulates_messages_via_reducer():
    """节点返回的新消息应追加到历史，而不是覆盖买家原话。"""
    result = await _run("我的包裹到哪了？")

    assert len(result["messages"]) == 2
    assert result["messages"][0].content == "我的包裹到哪了？"
    assert isinstance(result["messages"][1], AIMessage)


async def test_each_invoke_is_independent():
    """图实例可复用，但两次调用之间不能串状态。"""
    graph = build_graph()

    first = await graph.ainvoke(
        build_initial_state(platform=Platform.AMAZON, order_id="AMZ-1001")
    )
    second = await graph.ainvoke(
        build_initial_state(platform=Platform.AMAZON, order_id="AMZ-1001")
    )

    assert len(first["messages"]) == 1
    assert len(second["messages"]) == 1
