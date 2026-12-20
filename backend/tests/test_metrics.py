# -*- coding: utf-8 -*-
"""Prometheus 指标中间件与文本渲染测试。"""

import asyncio

from app.core.metrics import (
    MetricsMiddleware, inc_counter, render_metrics, reset_metrics, set_gauge,
)


def test_metrics_middleware_and_render():
    reset_metrics()

    class Route:
        path = "/api/demo/{item_id}"

    async def app(scope, receive, send):
        scope["route"] = Route()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def scenario():
        mw = MetricsMiddleware(app)
        scope = {"type": "http", "method": "GET", "path": "/api/demo/1"}
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = []
        async def send(message):
            sent.append(message)
        await mw(scope, receive, send)
        assert sent[0]["status"] == 200

    asyncio.run(scenario())
    inc_counter("mx_agent_ai_calls_total", 2, {"agent": "demo"})
    set_gauge("mx_agent_ai_cost_total", 0.25)
    text = render_metrics(version="0.33.42", app_name="MX_Agent")
    assert 'mx_agent_build_info{app="MX_Agent",version="0.33.42"} 1' in text
    assert 'mx_agent_http_requests_total{method="GET",path="/api/demo/{item_id}",status="200"} 1' in text
    assert 'mx_agent_http_request_duration_seconds_count{method="GET",path="/api/demo/{item_id}"} 1' in text
    assert "mx_agent_http_requests_in_flight 0" in text
    assert 'mx_agent_ai_calls_total{agent="demo"} 2' in text
    assert "mx_agent_ai_cost_total 0.25" in text
    reset_metrics()
