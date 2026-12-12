"""Langfuse 可观测接入（P6.4）。

设计取舍：

- **默认关闭**：``LANGFUSE_PUBLIC_KEY`` 与 ``LANGFUSE_SECRET_KEY`` 任一为空时，
  ``build_trace_config`` 直接返回空配置，既不导入 langfuse，也不创建客户端，
  保证离线开发 / 单元测试零依赖、零网络请求。
- **惰性初始化**：只有首次真正需要追踪时才构造客户端与回调，避免无 Key 环境
  在导入阶段就打印鉴权错误（langfuse SDK 会在缺少 public_key 时输出警告）。
- **trace 对齐**：沿用 HTTP 层的 ``X-Trace-ID`` 作为 Langfuse 的 trace_id，
  使响应头、结构化日志与平台追踪三处使用同一个标识。调用方可能传入任意字符串，
  因此只有规范化为 32 位十六进制时才复用，否则交给 SDK 自行生成。
- **会话聚合**：``conversation_id`` / ``thread_id`` 通过
  ``langfuse_session_id`` 元数据传入，平台侧即可按会话串起多轮对话。
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

# Langfuse 的 trace_id 必须是 32 位小写十六进制（W3C traceparent 规范）
_TRACE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def langfuse_enabled() -> bool:
    """两项 Key 都配置时才启用追踪。"""
    return bool(settings.LANGFUSE_PUBLIC_KEY and settings.LANGFUSE_SECRET_KEY)


def normalize_trace_id(trace_id: str | None) -> str | None:
    """把调用方传入的 trace_id 规范化成 Langfuse 可接受的形式。

    ``uuid4().hex`` 本身就是 32 位十六进制，可直接复用；
    带连字符的标准 UUID 去掉连字符后同样可用；
    其余（如自定义业务单号）返回 None，由 SDK 自行生成 trace_id。
    """
    if not trace_id:
        return None
    candidate = trace_id.strip().lower().replace("-", "")
    return candidate if _TRACE_ID_PATTERN.fullmatch(candidate) else None


@lru_cache(maxsize=1)
def _get_client() -> Any | None:
    """惰性创建并缓存 Langfuse 客户端；未启用时返回 None。

    显式传入配置而不依赖 SDK 自行读取环境变量：项目配置来自 ``.env``，
    由 pydantic-settings 加载，并不会写入 ``os.environ``。
    """
    if not langfuse_enabled():
        return None

    from langfuse import Langfuse

    client = Langfuse(
        public_key=settings.LANGFUSE_PUBLIC_KEY,
        secret_key=settings.LANGFUSE_SECRET_KEY,
        host=settings.LANGFUSE_HOST or None,
        environment=settings.LANGFUSE_ENVIRONMENT or None,
    )
    logger.info(
        "Langfuse 追踪已启用: host=%s environment=%s",
        settings.LANGFUSE_HOST,
        settings.LANGFUSE_ENVIRONMENT or "default",
    )
    return client


def _create_handler(trace_id: str | None) -> Any | None:
    """为单次图调用创建回调处理器；未启用时返回 None。"""
    if _get_client() is None:
        return None

    from langfuse.langchain import CallbackHandler

    kwargs: dict[str, Any] = {"public_key": settings.LANGFUSE_PUBLIC_KEY}
    normalized = normalize_trace_id(trace_id)
    if normalized:
        kwargs["trace_context"] = {"trace_id": normalized}
    return CallbackHandler(**kwargs)


def build_trace_config(
    *,
    name: str,
    trace_id: str | None = None,
    session_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """构造可合并进 LangGraph / LangChain 调用的追踪配置。

    Args:
        name: 追踪名称，平台列表里区分「对话」与「审批恢复」等入口。
        trace_id: HTTP 层 trace_id，规范化成功时复用为 Langfuse trace_id。
        session_id: 会话标识，多轮对话按此聚合。
        metadata: 附加业务字段（平台、订单号、意图等），空值会被剔除。
        tags: 标签，用于平台侧筛选。

    Returns:
        未启用时返回空 dict，调用方可直接解包合并，无需分支判断。
    """
    handler = _create_handler(trace_id)
    if handler is None:
        return {}

    run_metadata = {
        key: value for key, value in (metadata or {}).items() if value is not None
    }
    run_metadata["langfuse_trace_name"] = name
    if session_id:
        run_metadata["langfuse_session_id"] = session_id
    if tags:
        run_metadata["langfuse_tags"] = tags

    return {"callbacks": [handler], "metadata": run_metadata}


def flush_tracing() -> None:
    """把缓冲区中的 span 立即上报；进程退出前调用，避免最后一批数据丢失。"""
    client = _get_client()
    if client is None:
        return
    try:
        client.flush()
    except Exception:  # 上报失败不应影响服务退出
        logger.warning("Langfuse flush 失败", exc_info=True)
