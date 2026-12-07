"""仿真工单数据集：加载、结构校验与适配器一致性校验。

数据集同时服务两个目标：

- 工具调用准确率：``expected_intent`` / ``expected_tool`` / ``forbidden_tools``；
- Ragas 与检索评估：``expected_docs`` 指向说明书片段 id。

``load_cases`` 只做与外部依赖无关的结构校验；``validate_against_adapters``
额外确认订单真实存在、核验后缀匹配、预期工具确实属于该平台能力清单。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import app.adapters  # noqa: F401  导入即触发三个平台适配器注册
from app.adapters.base import Capability
from app.adapters.factory import get_adapter
from app.agents.state import Intent
from app.schemas.unified import Platform

DEFAULT_CASES = Path(__file__).resolve().parent / "agent_cases.json"

_CAPABILITY_VALUES = {capability.value for capability in Capability}


@dataclass(frozen=True)
class AgentCase:
    """一条仿真工单及其标注。"""

    case_id: str
    platform: Platform
    order_id: str
    buyer_email_suffix: str
    message: str
    language: str
    expected_intent: Intent
    expected_tool: str | None = None
    forbidden_tools: tuple[str, ...] = ()
    expected_approval: bool = False
    expected_docs: tuple[str, ...] = ()
    notes: str = ""


def _require_text(item: dict, key: str, case_id: str) -> str:
    value = str(item.get(key) or "").strip()
    if not value:
        raise ValueError(f"用例 {case_id} 缺少必填字段 {key}")
    return value


def _text_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def load_cases(path: Path = DEFAULT_CASES) -> list[AgentCase]:
    """读取并做结构校验，返回冻结的用例列表。

    Raises:
        ValueError: 数据集为空、字段缺失、枚举值非法、id 重复或工具名未知。
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError(f"仿真工单集为空或格式错误: {path}")

    cases: list[AgentCase] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_cases, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 条用例不是对象")

        case_id = str(item.get("id") or f"case-{index}").strip()
        if case_id in seen:
            raise ValueError(f"用例 id 重复: {case_id}")
        seen.add(case_id)

        try:
            platform = Platform(_require_text(item, "platform", case_id))
        except ValueError as exc:
            raise ValueError(f"用例 {case_id} 的平台非法") from exc

        try:
            expected_intent = Intent(
                _require_text(item, "expected_intent", case_id)
            )
        except ValueError as exc:
            raise ValueError(f"用例 {case_id} 的 expected_intent 非法") from exc

        expected_tool = item.get("expected_tool")
        if expected_tool is not None:
            expected_tool = str(expected_tool).strip()
            if expected_tool not in _CAPABILITY_VALUES:
                raise ValueError(
                    f"用例 {case_id} 的 expected_tool 未知: {expected_tool}"
                )

        forbidden_tools = _text_tuple(item.get("forbidden_tools"))
        unknown_tools = set(forbidden_tools) - _CAPABILITY_VALUES
        if unknown_tools:
            raise ValueError(
                f"用例 {case_id} 的 forbidden_tools 未知: "
                f"{', '.join(sorted(unknown_tools))}"
            )
        if expected_tool and expected_tool in forbidden_tools:
            raise ValueError(f"用例 {case_id} 的 expected_tool 不能同时被禁止")

        cases.append(
            AgentCase(
                case_id=case_id,
                platform=platform,
                order_id=_require_text(item, "order_id", case_id),
                buyer_email_suffix=_require_text(
                    item, "buyer_email_suffix", case_id
                ),
                message=_require_text(item, "message", case_id),
                language=_require_text(item, "language", case_id),
                expected_intent=expected_intent,
                expected_tool=expected_tool,
                forbidden_tools=forbidden_tools,
                expected_approval=bool(item.get("expected_approval", False)),
                expected_docs=_text_tuple(item.get("expected_docs")),
                notes=str(item.get("notes") or "").strip(),
            )
        )

    return cases


async def validate_against_adapters(cases: list[AgentCase]) -> None:
    """校验用例在真实 Mock 适配器上可执行。

    检查三点：订单存在、买家核验后缀匹配、``expected_tool`` 属于该平台能力。
    ``forbidden_tools`` 可以存在于平台能力内（例如禁止误取消订单），因此不要求缺席。

    Raises:
        ValueError: 任一用例不满足上述约束。
    """
    for case in cases:
        adapter = get_adapter(case.platform)
        order = await adapter.fetch_order(case.order_id)
        if order is None:
            raise ValueError(
                f"用例 {case.case_id} 引用了不存在的订单 {case.order_id}"
            )

        expected_suffix = str(order.customer_email_suffix or "").strip().lower()
        if expected_suffix != case.buyer_email_suffix.strip().lower():
            raise ValueError(
                f"用例 {case.case_id} 的核验后缀与订单不匹配: "
                f"{case.buyer_email_suffix} != {expected_suffix or '-'}"
            )

        capabilities = {
            capability.value for capability in adapter.list_capabilities()
        }
        if case.expected_tool and case.expected_tool not in capabilities:
            raise ValueError(
                f"用例 {case.case_id} 的 expected_tool {case.expected_tool} "
                f"不在 {case.platform.value} 能力清单内"
            )
