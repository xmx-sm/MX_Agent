"""轻量级 Prometheus 指标（无第三方依赖）。

- HTTP 请求计数：method / route / status
- HTTP 请求耗时：sum / count
- 进程启动时间与版本信息
- 可选：业务指标通过 ``set_gauge`` / ``inc_counter`` 注入

供 ``GET /api/metrics`` 以 Prometheus 文本格式暴露，Prometheus 可直接抓取。
"""

from __future__ import annotations

import threading
import time
from typing import Dict, Tuple

_lock = threading.Lock()
_http_requests: Dict[Tuple[str, str, str], int] = {}
_http_duration_sum: Dict[Tuple[str, str], float] = {}
_http_duration_count: Dict[Tuple[str, str], int] = {}
_in_flight = 0
_start_time = time.time()
_extra_counters: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], float] = {}
_extra_gauges: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], float] = {}


def _escape(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels(labels: Dict[str, str] | None) -> str:
    if not labels:
        return ""
    body = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(labels.items()))
    return "{" + body + "}"


def inc_counter(name: str, amount: float = 1.0, labels: Dict[str, str] | None = None) -> None:
    key = (name, tuple(sorted((str(k), str(v)) for k, v in (labels or {}).items())))
    with _lock:
        _extra_counters[key] = _extra_counters.get(key, 0.0) + float(amount)


def set_gauge(name: str, value: float, labels: Dict[str, str] | None = None) -> None:
    key = (name, tuple(sorted((str(k), str(v)) for k, v in (labels or {}).items())))
    with _lock:
        _extra_gauges[key] = float(value)


def record_http_request(method: str, path: str, status: int, duration: float) -> None:
    method = str(method or "GET").upper()
    path = str(path or "/")
    status_text = str(status)
    with _lock:
        _http_requests[(method, path, status_text)] = \
            _http_requests.get((method, path, status_text), 0) + 1
        _http_duration_sum[(method, path)] = \
            _http_duration_sum.get((method, path), 0.0) + float(duration)
        _http_duration_count[(method, path)] = \
            _http_duration_count.get((method, path), 0) + 1


class MetricsMiddleware:
    """ASGI 中间件：统计 HTTP 请求次数与耗时（不缓冲响应，兼容 SSE）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        raw_path = str(scope.get("path") or "/")
        if raw_path in ("/api/metrics", "/metrics"):
            await self.app(scope, receive, send)
            return
        global _in_flight
        start = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status") or 200)
            await send(message)

        with _lock:
            _in_flight += 1
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status_holder["status"] = 500
            raise
        finally:
            duration = time.perf_counter() - start
            route = scope.get("route")
            route_path = getattr(route, "path", None) or (
                raw_path if raw_path.startswith("/api/") else "__unmatched__"
            )
            record_http_request(
                scope.get("method", "GET"), route_path,
                status_holder["status"], duration,
            )
            with _lock:
                _in_flight = max(0, _in_flight - 1)


def render_metrics(version: str = "", app_name: str = "MX_Agent") -> str:
    """生成 Prometheus 文本暴露格式。"""
    lines: list[str] = []
    lines.append("# HELP mx_agent_build_info Build information")
    lines.append("# TYPE mx_agent_build_info gauge")
    lines.append(
        f'mx_agent_build_info{{app="{_escape(app_name)}",version="{_escape(version)}"}} 1'
    )
    lines.append("# HELP mx_agent_process_start_time_seconds Process start time")
    lines.append("# TYPE mx_agent_process_start_time_seconds gauge")
    lines.append(f"mx_agent_process_start_time_seconds {_start_time:.3f}")
    lines.append("# HELP mx_agent_http_requests_in_flight Current in-flight HTTP requests")
    lines.append("# TYPE mx_agent_http_requests_in_flight gauge")
    lines.append(f"mx_agent_http_requests_in_flight {_in_flight}")
    with _lock:
        requests = dict(_http_requests)
        duration_sum = dict(_http_duration_sum)
        duration_count = dict(_http_duration_count)
        counters = dict(_extra_counters)
        gauges = dict(_extra_gauges)

    lines.append("# HELP mx_agent_http_requests_total Total HTTP requests")
    lines.append("# TYPE mx_agent_http_requests_total counter")
    for (method, path, status), value in sorted(requests.items()):
        lines.append(
            f'mx_agent_http_requests_total{{method="{_escape(method)}",'
            f'path="{_escape(path)}",status="{_escape(status)}"}} {value}'
        )
    lines.append("# HELP mx_agent_http_request_duration_seconds_sum HTTP request duration sum")
    lines.append("# TYPE mx_agent_http_request_duration_seconds_sum counter")
    for (method, path), value in sorted(duration_sum.items()):
        lines.append(
            f'mx_agent_http_request_duration_seconds_sum{{method="{_escape(method)}",'
            f'path="{_escape(path)}"}} {value:.6f}'
        )
    lines.append("# HELP mx_agent_http_request_duration_seconds_count HTTP request count")
    lines.append("# TYPE mx_agent_http_request_duration_seconds_count counter")
    for (method, path), value in sorted(duration_count.items()):
        lines.append(
            f'mx_agent_http_request_duration_seconds_count{{method="{_escape(method)}",'
            f'path="{_escape(path)}"}} {value}'
        )
    for (name, labels), value in sorted(counters.items()):
        label_text = "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels) + "}" \
            if labels else ""
        lines.append(f"{name}{label_text} {value}")
    for (name, labels), value in sorted(gauges.items()):
        label_text = "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels) + "}" \
            if labels else ""
        lines.append(f"{name}{label_text} {value}")
    lines.append("")
    return "\n".join(lines)


def reset_metrics() -> None:
    """测试用：清空 HTTP 与自定义指标。"""
    with _lock:
        _http_requests.clear()
        _http_duration_sum.clear()
        _http_duration_count.clear()
        _extra_counters.clear()
        _extra_gauges.clear()
