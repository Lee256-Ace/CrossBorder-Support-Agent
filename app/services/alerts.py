"""审批告警推送。

工单落库后，如果配置了 ``APPROVAL_WEBHOOK_URL``，以 JSON POST 推送一条告警；
未配置或推送失败都只记日志，不影响主链路。飞书 / 钉钉等渠道可在此适配。
"""

import logging
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


async def notify_pending_approval(payload: dict[str, Any]) -> None:
    """尽力推送待审批告警；失败不抛出。"""
    url = (settings.APPROVAL_WEBHOOK_URL or "").strip()
    if not url:
        return

    try:
        async with httpx.AsyncClient(
            timeout=settings.APPROVAL_WEBHOOK_TIMEOUT_SECONDS
        ) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
    except Exception as exc:
        logger.warning("审批告警推送失败: %s", exc)
