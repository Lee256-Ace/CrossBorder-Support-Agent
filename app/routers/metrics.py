"""运行指标快照：``GET /api/metrics``。

只读暴露进程内聚合指标（请求 P95、工具调用成功率、护栏通过率），
便于本地与演示环境直接观察；生产多实例聚合与鉴权留给 P7 部署阶段。
"""

from typing import Any

from fastapi import APIRouter

from app.core.metrics import metrics

router = APIRouter(prefix="/api/metrics", tags=["Metrics"])


@router.get("")
def get_metrics() -> dict[str, Any]:
    """返回当前进程的指标快照。"""
    return metrics.snapshot()
