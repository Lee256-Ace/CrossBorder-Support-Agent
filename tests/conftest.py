"""全局测试配置。

默认把 Policy LLM 审查替换为「通过」，避免单测访问真实模型；
需要验证拦截逻辑的用例可在测试内再次 monkeypatch 覆盖。
"""

import pytest

import app.guardrails.node as guardrail_node_module
from app.guardrails.policy import PolicyReview


@pytest.fixture(autouse=True)
def _policy_passes_by_default(monkeypatch):
    async def fake_review(draft: str, state_values: dict) -> PolicyReview:
        return PolicyReview(passed=True, critique=None)

    monkeypatch.setattr(guardrail_node_module, "review_policy", fake_review)
