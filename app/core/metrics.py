"""进程内运行指标采集。

P6.2 的可观测基线：先不引入 Prometheus / Langfuse 依赖，用线程安全的内存
聚合器记录三类指标：

- 请求延迟：保留最近 N 个样本，用于计算 P95；
- 工具调用：按工具名统计成功 / 失败次数与成功率；
- 护栏结果：按「请求最终是否通过合规审查」统计通过率。

这是单进程内存指标，多 worker 部署时每个进程独立；跨实例聚合与持久化
留给 P6 后续的 Langfuse / Prometheus 接入。
"""

from __future__ import annotations

import math
import threading
from collections import deque
from typing import Any

_MAX_LATENCY_SAMPLES = 2000


def _percentile(sorted_values: list[float], percentile: float) -> float:
    """最近秩法计算分位数；空样本返回 0。"""
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(percentile * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


class MetricsCollector:
    """线程安全的指标聚合器。

    所有写入都在锁内完成，读取时复制一份快照，避免调用方拿到可变内部状态。
    """

    def __init__(self, max_latency_samples: int = _MAX_LATENCY_SAMPLES) -> None:
        self._lock = threading.Lock()
        self._latencies: deque[float] = deque(maxlen=max(1, max_latency_samples))
        self._requests = {
            "total": 0,
            "completed": 0,
            "pending_approval": 0,
            "error": 0,
        }
        self._intents: dict[str, int] = {}
        self._tool_calls = {"total": 0, "ok": 0, "failed": 0}
        self._tool_by_name: dict[str, dict[str, int]] = {}
        self._guardrail = {"total": 0, "passed": 0, "failed": 0}

    def record_request(
        self,
        *,
        duration_ms: float,
        status: str,
        intent: str | None = None,
        guardrail_passed: bool | None = None,
    ) -> None:
        """记录一次 HTTP 请求。

        Args:
            duration_ms: 请求耗时（毫秒）。
            status: completed / pending_approval / error。
            intent: Router 识别出的意图；核验失败或异常时为 None。
            guardrail_passed: 最终是否通过护栏；未进入护栏（如核验失败）为 None，
                不计入合规率分母。
        """
        with self._lock:
            self._requests["total"] += 1
            if status in self._requests:
                self._requests[status] += 1
            self._latencies.append(max(0.0, float(duration_ms)))

            if intent:
                self._intents[intent] = self._intents.get(intent, 0) + 1

            if guardrail_passed is not None:
                self._guardrail["total"] += 1
                self._guardrail["passed" if guardrail_passed else "failed"] += 1

    def record_tool_call(self, tool: str, *, ok: bool) -> None:
        """记录一次工具执行结果（含工具不存在与适配器异常）。"""
        with self._lock:
            self._tool_calls["total"] += 1
            self._tool_calls["ok" if ok else "failed"] += 1

            bucket = self._tool_by_name.setdefault(
                tool, {"total": 0, "ok": 0, "failed": 0}
            )
            bucket["total"] += 1
            bucket["ok" if ok else "failed"] += 1

    def snapshot(self) -> dict[str, Any]:
        """返回可 JSON 序列化的指标快照。"""
        with self._lock:
            latencies = sorted(self._latencies)
            requests = dict(self._requests)
            intents = dict(self._intents)
            tool_calls = dict(self._tool_calls)
            tool_by_name = {
                name: {
                    **bucket,
                    "success_rate": round(bucket["ok"] / bucket["total"], 4)
                    if bucket["total"]
                    else 0.0,
                }
                for name, bucket in self._tool_by_name.items()
            }
            guardrail = dict(self._guardrail)

        tool_calls["success_rate"] = (
            round(tool_calls["ok"] / tool_calls["total"], 4)
            if tool_calls["total"]
            else 0.0
        )
        tool_calls["by_tool"] = tool_by_name
        guardrail["pass_rate"] = (
            round(guardrail["passed"] / guardrail["total"], 4)
            if guardrail["total"]
            else 0.0
        )

        return {
            "requests": requests,
            "latency_ms": {
                "count": len(latencies),
                "p95": round(_percentile(latencies, 0.95), 2),
                "avg": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                "max": round(latencies[-1], 2) if latencies else 0.0,
            },
            "intents": intents,
            "tool_calls": tool_calls,
            "guardrail": guardrail,
        }

    def reset(self) -> None:
        """清空全部指标，供测试或手动重置。"""
        with self._lock:
            self._latencies.clear()
            self._requests = {
                "total": 0,
                "completed": 0,
                "pending_approval": 0,
                "error": 0,
            }
            self._intents.clear()
            self._tool_calls = {"total": 0, "ok": 0, "failed": 0}
            self._tool_by_name.clear()
            self._guardrail = {"total": 0, "passed": 0, "failed": 0}


# 进程级单例：无 I/O，导入即安全。
metrics = MetricsCollector()
