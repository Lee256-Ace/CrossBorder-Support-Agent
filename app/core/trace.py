"""请求级 trace_id 上下文与中间件。

trace_id 优先复用调用方传入的 ``X-Trace-ID``，否则生成新的；
它同时被写入响应头与日志，便于把一次 HTTP 请求与图执行日志串起来。
"""

from contextvars import ContextVar
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

TRACE_HEADER = "X-Trace-ID"

_trace_id_ctx: ContextVar[str] = ContextVar("trace_id", default="")


def get_trace_id() -> str:
    """取当前请求的 trace_id；不在请求上下文时返回空串。"""
    return _trace_id_ctx.get()


def set_trace_id(trace_id: str):
    """设置当前上下文的 trace_id，返回可用于重置的 token。"""
    return _trace_id_ctx.set(trace_id)


def reset_trace_id(token) -> None:
    _trace_id_ctx.reset(token)


class TraceIdMiddleware(BaseHTTPMiddleware):
    """为每个请求生成 / 透传 trace_id，并写入响应头。"""

    async def dispatch(self, request: Request, call_next):
        trace_id = request.headers.get(TRACE_HEADER) or uuid4().hex
        request.state.trace_id = trace_id
        token = set_trace_id(trace_id)
        try:
            response = await call_next(request)
            response.headers[TRACE_HEADER] = trace_id
            return response
        finally:
            reset_trace_id(token)
