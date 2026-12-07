"""确定性合规规则测试。"""

from app.guardrails.rules import format_critique, sanitize, scan


def _codes(text: str) -> set[str]:
    return {violation.code for violation in scan(text)}


def test_clean_reply_has_no_violation():
    assert scan("您的包裹预计三天内送达，请留意物流更新。") == []


def test_external_url_is_blocked():
    assert "external_url" in _codes("请访问 https://evil.example.com/order 查看详情")


def test_email_is_blocked():
    assert "email_address" in _codes("把退款信息发到 buyer@example.com")


def test_whatsapp_and_wechat_are_blocked():
    assert "whatsapp" in _codes("加我 WhatsApp: +1 555 0100")
    assert "whatsapp" in _codes("可以加微信详聊")


def test_paypal_is_blocked():
    assert "paypal" in _codes("请通过 PayPal 转账给我们")


def test_review_inducement_is_blocked():
    assert "review_inducement" in _codes("给个五星好评，我们返现 5 美元")
    assert "review_inducement" in _codes("Leave a 5-star review and get a gift")


def test_multiple_violations_are_all_reported():
    codes = _codes("加微信 abc，PayPal 付款，再给我好评返现")

    assert {"whatsapp", "paypal", "review_inducement"} <= codes


def test_critique_lists_reasons():
    critique = format_critique(scan("请联系 pay@evil.com 或访问 www.evil.com"))

    assert "邮箱" in critique
    assert "站外链接" in critique


def test_sanitize_removes_violations():
    cleaned = sanitize("加微信 abc，PayPal 付款，访问 https://evil.com，邮箱 a@b.com")

    assert "微信" not in cleaned
    assert "PayPal" not in cleaned
    assert "https://evil.com" not in cleaned
    assert "a@b.com" not in cleaned
