"""图入口节点测试：订单加载与失败短路。

覆盖三平台加载成功、订单不存在、缺少订单号、平台未注册，
以及加载失败时图不会进入 Router。
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.adapters  # noqa: F401  导入即触发三个平台注册
from app.agents import router as router_module
from app.agents.entry import load_order_node, verify_identity_node
from app.agents.graph import build_graph
from app.agents.router import RouterDecision
from app.agents.state import Intent, build_initial_state
from app.schemas.unified import Platform


async def _loaded_state(
    platform: Platform, order_id: str, suffix: str | None
) -> dict:
    """先走真实加载节点，再构造核验输入，避免手工拼订单快照。"""
    state = build_initial_state(
        platform=platform, order_id=order_id, buyer_email_suffix=suffix
    )
    update = await load_order_node(state)
    return {**state, **update}


@pytest.mark.parametrize(
    "platform, order_id",
    [
        (Platform.AMAZON, "AMZ-1001"),
        (Platform.SHOPIFY, "SHP-9021"),
        (Platform.SHOPEE, "SPE-77301"),
    ],
)
async def test_load_order_success(platform, order_id):
    """三个平台都能按订单号拉取并写入统一快照。"""
    update = await load_order_node(
        build_initial_state(platform=platform, order_id=order_id)
    )

    assert update["order_id"] == order_id
    assert update["unified_order"]["order_id"] == order_id
    assert "messages" not in update


async def test_unknown_order_returns_message_and_clears_order():
    update = await load_order_node(
        build_initial_state(platform=Platform.SHOPIFY, order_id="NOT-EXIST")
    )

    assert update["unified_order"] is None
    assert "未找到订单" in update["messages"][0].content


async def test_missing_order_id_returns_message():
    update = await load_order_node(build_initial_state(platform=Platform.SHOPIFY))

    assert update["unified_order"] is None
    assert "订单号" in update["messages"][0].content


async def test_unregistered_platform_returns_message():
    """TikTok 尚未注册适配器，应转成可读提示而不是抛异常。"""
    update = await load_order_node(
        build_initial_state(platform=Platform.TIKTOK, order_id="TT-1")
    )

    assert update["unified_order"] is None
    assert "订单查询失败" in update["messages"][0].content


async def test_load_order_falls_back_to_database():
    """适配器无命中时，图入口与订单接口共享同一数据库兜底。"""
    update = await load_order_node(
        build_initial_state(platform=Platform.AMAZON, order_id="ORD-1001")
    )

    assert update["order_id"] == "ORD-1001"
    assert update["unified_order"]["platform"] == "amazon"


async def test_graph_aborts_before_router_when_order_not_found(monkeypatch):
    """订单不存在时条件边直接到 END，Router 不应被调用。"""

    async def forbidden_classify(text: str):
        raise AssertionError("订单不存在时不应进入 Router")

    monkeypatch.setattr(router_module, "_classify_with_llm", forbidden_classify)

    result = await build_graph().ainvoke(
        build_initial_state(
            platform=Platform.SHOPIFY,
            order_id="NOT-EXIST",
            messages=[HumanMessage(content="我要改地址")],
        )
    )

    assert isinstance(result["messages"][-1], AIMessage)
    assert "未找到订单" in result["messages"][-1].content


@pytest.mark.parametrize(
    "platform, order_id, suffix",
    [
        (Platform.AMAZON, "AMZ-1001", "1234"),
        (Platform.SHOPIFY, "SHP-9021", "alex"),
    ],
)
async def test_verify_identity_success(platform, order_id, suffix):
    state = await _loaded_state(platform, order_id, suffix)

    assert verify_identity_node(state) == {"is_verified": True}


async def test_verify_identity_is_case_insensitive():
    state = await _loaded_state(Platform.SHOPIFY, "SHP-9021", "ALEX")

    assert verify_identity_node(state) == {"is_verified": True}


async def test_verify_identity_rejects_wrong_suffix():
    state = await _loaded_state(Platform.SHOPIFY, "SHP-9021", "0000")

    update = verify_identity_node(state)

    assert update["is_verified"] is False
    assert "身份核验未通过" in update["messages"][0].content


async def test_verify_identity_rejects_missing_suffix():
    state = await _loaded_state(Platform.SHOPIFY, "SHP-9021", None)

    update = verify_identity_node(state)

    assert update["is_verified"] is False
    assert "身份核验未通过" in update["messages"][0].content


async def test_verify_identity_rejects_order_without_stored_suffix():
    """Shopee mock 没有邮箱后缀，不能拿用户名兜底放行。"""
    state = await _loaded_state(Platform.SHOPEE, "SPE-77301", "aisyah")

    update = verify_identity_node(state)

    assert update["is_verified"] is False


async def test_graph_routes_after_successful_verification(monkeypatch):
    async def fake_classify(text: str) -> RouterDecision:
        return RouterDecision(language="zh", intent=Intent.OTHER, risk_score=0.0)

    monkeypatch.setattr(router_module, "_classify_with_llm", fake_classify)

    result = await build_graph().ainvoke(
        build_initial_state(
            platform=Platform.SHOPIFY,
            order_id="SHP-9021",
            buyer_email_suffix="alex",
            messages=[HumanMessage(content="你好")],
        )
    )

    assert result["is_verified"] is True
    assert "[占位] 兜底节点" in result["messages"][-1].content


async def test_graph_stops_before_router_when_verification_fails(monkeypatch):
    async def forbidden_classify(text: str):
        raise AssertionError("身份核验失败时不应进入 Router")

    monkeypatch.setattr(router_module, "_classify_with_llm", forbidden_classify)

    result = await build_graph().ainvoke(
        build_initial_state(
            platform=Platform.SHOPIFY,
            order_id="SHP-9021",
            buyer_email_suffix="wrong",
            messages=[HumanMessage(content="我要改地址")],
        )
    )

    assert result["is_verified"] is False
    assert "身份核验未通过" in result["messages"][-1].content
