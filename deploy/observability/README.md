# 监控与可观测性（Prometheus + Grafana）

## 1. 启动监控栈

监控服务放在 `docker-compose.yml` 的 `observability` profile 中，默认不启动：

```bash
# 只启动业务栈
docker compose up -d

# 启动业务栈 + 监控栈
docker compose --profile observability up -d --build
```

监控栈包含：

| 服务 | 说明 | 默认端口 |
|---|---|---|
| `prometheus` | 指标采集与存储，保留 15 天 | `9090` |
| `grafana` | 仪表盘，自动预置 Prometheus 数据源与「MX_Agent 运行监控」 | `3000` |
| `node-exporter` | 主机 CPU / 内存 / 磁盘 / 网络指标 | 内部 9100 |
| `postgres-exporter` | PostgreSQL 指标 | 内部 9187 |
| `redis-exporter` | Redis 指标 | 内部 9121 |

在 `.env` 中可配置：

```env
PROMETHEUS_PORT=9090
GRAFANA_PORT=3000
GRAFANA_USER=admin
GRAFANA_PASSWORD=admin_change_me   # 生产务必修改
METRICS_ENABLED=true
# 可选：设置后抓取 /api/metrics 需带 X-Metrics-Token 请求头
METRICS_TOKEN=
```

访问：

- Grafana：`http://127.0.0.1:3000`（默认 `admin / admin`，以 `.env` 为准）
- Prometheus：`http://127.0.0.1:9090`
- 应用指标：`http://127.0.0.1:8000/api/metrics`

## 2. 应用指标

后端 `/api/metrics` 以 Prometheus 文本格式暴露（不依赖第三方库）：

| 指标 | 类型 | 说明 |
|---|---|---|
| `mx_agent_build_info{app,version}` | gauge | 应用版本信息 |
| `mx_agent_process_start_time_seconds` | gauge | 进程启动时间 |
| `mx_agent_http_requests_in_flight` | gauge | 当前处理中请求数 |
| `mx_agent_http_requests_total{method,path,status}` | counter | HTTP 请求数（按路由模板、状态码） |
| `mx_agent_http_request_duration_seconds_sum{method,path}` | counter | 请求耗时总和 |
| `mx_agent_http_request_duration_seconds_count{method,path}` | counter | 请求耗时计数（用于计算平均耗时） |

`/api/metrics` 支持 `METRICS_ENABLED=false` 关闭；配置 `METRICS_TOKEN` 后需携带请求头 `X-Metrics-Token`。
如需 Prometheus 带 token 抓取，可在 `deploy/observability/prometheus.yml` 的 `mx-agent` job 中配置对应请求头（或保持仅内网访问）。

## 3. Grafana 仪表盘

`deploy/observability/grafana/dashboards/mx-agent.json` 预置「MX_Agent 运行监控」，包含：

- 各抓取目标存活状态 `up`
- HTTP 请求速率（按 path）
- HTTP 平均响应时间
- HTTP 5xx 错误速率
- 主机 CPU 使用率
- 主机可用内存

新增面板可继续使用 Prometheus 指标；业务侧需要额外指标时，可在后端调用
`app.core.metrics.inc_counter()` / `set_gauge()`。

## 4. 日志与追踪

- 容器日志：`docker compose logs -f app nginx postgres redis`；compose 已为 app/nginx/redis 配置 json-file 日志轮转（单文件 10MB，保留 3 个）。
- 应用执行日志：任务日志、工具审计、AI 执行记录见 `scope/docs/独立运行时.md`（`rt_task_logs` / `rt_audit_logs` / `rt_ai_executions`）。
- 请求追踪：后端访问日志由 uvicorn 输出；下一步如需全链路 Trace 可接入 OpenTelemetry Collector（当前不强制依赖）。

## 5. 常用检查

```bash
curl -s http://127.0.0.1:8000/api/metrics | head
curl -s http://127.0.0.1:9090/-/healthy
curl -s http://127.0.0.1:9090/api/v1/targets | head -c 500
docker compose --profile observability ps
```
