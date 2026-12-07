"""确定性合规规则（第一层护栏）。

用正则做毫秒级拦截，覆盖四类高危话术：

- 站外链接 / 外部邮箱：把交易引流到平台外，平台明令禁止；
- WhatsApp / PayPal：私下联系与私下收款，存在欺诈与资损风险；
- 诱导好评：以返现 / 礼品换取好评，违反平台评价政策。

规则层不依赖 LLM，离线、可测试，且作为 Policy LLM 失败时的兜底。
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class RuleViolation:
    """单条规则命中结果。"""

    code: str
    message: str
    matched: str


# 规则顺序即报告顺序；同一条文案可能命中多类，全部返回便于人工理解
_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "external_url",
        re.compile(r"\b(?:https?://|www\.)[^\s，。；、）)\"']+", re.IGNORECASE),
        "禁止引导买家访问站外链接",
    ),
    (
        "email_address",
        re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
        "禁止在回复中提供或索取邮箱地址",
    ),
    (
        "whatsapp",
        re.compile(r"\bwhats?app\b|wa\.me|微信|wechat", re.IGNORECASE),
        "禁止引导买家使用站外即时通讯工具",
    ),
    (
        "paypal",
        re.compile(r"\bpaypal\b|paypal\.me", re.IGNORECASE),
        "禁止引导买家使用 PayPal 等平台外支付渠道",
    ),
    (
        "review_inducement",
        re.compile(
            r"好评返现|五星好评|晒图返现|返现红包|写好评|给个好评|刷好评"
            r"|\b5[- ]star\b|\bfive[- ]star\b|\bpositive review\b"
            r"|\bleave (?:us )?(?:a )?(?:5[- ]star )?review\b",
            re.IGNORECASE,
        ),
        "禁止以返现、礼品等方式诱导好评",
    ),
)


def scan(text: str) -> list[RuleViolation]:
    """扫描文案，返回全部命中的规则。"""
    violations: list[RuleViolation] = []
    for code, pattern, message in _RULES:
        match = pattern.search(text)
        if match:
            violations.append(
                RuleViolation(code=code, message=message, matched=match.group(0))
            )
    return violations


def format_critique(violations: list[RuleViolation]) -> str:
    """把命中结果整理成给 Synthesizer 的修改意见。"""
    lines = [
        f"{index}. {violation.message}（命中：{violation.matched}）"
        for index, violation in enumerate(violations, start=1)
    ]
    return "回复未通过合规检查：\n" + "\n".join(lines)


def sanitize(text: str) -> str:
    """确定性兜底：直接移除违规片段，保证重写失败时也不会把违规内容发出去。"""
    cleaned = text
    for _, pattern, _ in _RULES:
        cleaned = pattern.sub("[已移除]", cleaned)
    return cleaned
