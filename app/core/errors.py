"""统一错误响应。

所有异常出口都返回同一种结构：

    {"code": "not_found", "message": "订单不存在", "trace_id": "..."}

并附带 ``X-Trace-ID`` 响应头，前端与日志可据此定位同一次请求。
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.trace import TRACE_HEADER, get_trace_id

logger = logging.getLogger(__name__)

_HTTP_CODE_MAP = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
    503: "service_unavailable",
}


class AppError(Exception):
    """业务异常：由调用方显式指定错误码与 HTTP 状态。"""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", "") or get_trace_id()


def _error_response(
    request: Request, *, code: str, message: str, status_code: int
) -> JSONResponse:
    trace_id = _trace_id(request)
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "trace_id": trace_id},
        headers={TRACE_HEADER: trace_id} if trace_id else None,
    )


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return _error_response(
        request, code=exc.code, message=exc.message, status_code=exc.status_code
    )


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    detail: Any = exc.detail
    if isinstance(detail, dict):
        code = str(detail.get("code") or _HTTP_CODE_MAP.get(exc.status_code, "http_error"))
        message = str(detail.get("message") or detail)
    else:
        code = _HTTP_CODE_MAP.get(exc.status_code, "http_error")
        message = str(detail)

    return _error_response(
        request, code=code, message=message, status_code=exc.status_code
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # 只暴露第一条错误，避免把内部字段结构整体返回给调用方
    errors = exc.errors()
    message = "请求参数校验失败"
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        message = f"请求参数校验失败: {location} {first.get('msg', '')}".strip()

    return _error_response(
        request, code="validation_error", message=message, status_code=422
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未处理异常: %s", exc)
    return _error_response(
        request,
        code="internal_error",
        message="服务内部错误，请稍后重试。",
        status_code=500,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """注册全局异常处理器，统一错误响应结构。"""
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
