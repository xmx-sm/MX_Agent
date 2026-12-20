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
| `prometheus` | 指标采集与存储，保留 15 天，加载告警规则 `alerts.yml` | `9090` |
| `alertmanager` | 告警分组/抑制/去重/通知，支持 Webhook | `9093` |
| `grafana` | 仪表盘，自动预置 Prometheus 数据源与「MX_Agent 运行监控」 | `3000` |
| `node-exporter` | 主机 CPU / 内存 / 磁盘 / 网络指标 | 内部 9100 |
| `postgres-exporter` | PostgreSQL 指标 | 内部 9187 |
| `redis-exporter` | Redis 指标 | 内部 9121 |

在 `.env` 中可配置：

```env
PROMETHEUS_PORT=9090
ALERTMANAGER_PORT=9093
GRAFANA_PORT=3000
GRAFANA_USER=admin
GRAFANA_PASSWORD=admin_change_me   # 生产务必修改
ALERT_WEBHOOK_URL=http://your-webhook.example.com/alerts  # 接收 Alertmanager JSON 告警
METRICS_ENABLED=true
# 可选：设置后抓取 /api/metrics 需带 X-Metrics-Token 请求头
METRICS_TOKEN=
```

访问：

- Grafana：`http://127.0.0.1:3000`（默认 `admin / admin`，以 `.env` 为准）
- Prometheus：`http://127.0.0.1:9090`
- Alertmanager：`http://127.0.0.1:9093`
- 应用指标：`http://127.0.0.1:8000/api/metrics`

### 告警规则

`deploy/observability/alerts.yml` 预置：

| 告警 | 条件 | 级别 |
|---|---|---|
| `MXAgentServiceDown` | app 指标抓取失败 > 1m | critical |
| `MXAgentHigh5xxRate` | 5xx 比例 > 5% 持续 2m | warning |
| `MXAgentHighLatency` | 平均响应时间 > 2s 持续 3m | warning |
| `MXAgentPostgresDown` / `MXAgentRedisDown` | 依赖 exporter 抓取失败 > 1m | critical |
| `MXAgentHostHighCpu` / `MXAgentHostHighMemory` | CPU/内存 > 90% 持续 5m | warning |
| `MXAgentHostDiskLow` | 根分区可用 < 10% 持续 5m | warning |

告警通过 Alertmanager 的 Webhook 接收器发送；`ALERT_WEBHOOK_URL` 可指向飞书/钉钉/企微中转服务或自建 Webhook。默认占位地址仅保留告警状态，可在 Alertmanager UI/Prometheus `/alerts` 查看。
Alertmanager 配置模板：`deploy/observability/alertmanager.yml`（启动时自动替换 `__ALERT_WEBHOOK_URL__`）。
查看规则与告警：

```bash
curl -s http://127.0.0.1:19090/api/v1/rules | head -c 500   # 端口按 PROMETHEUS_PORT
curl -s http://127.0.0.1:9093/api/v2/alerts
```

### AI 排障

- 独立 Runtime：`ScopeRuntime.troubleshoot(question, task_id=..., identity=...)` / `Troubleshooter`（`scope/runtime/troubleshooting.py`）自动采集失败任务、AI 执行错误与 token 消耗、工具拒绝审计、调度失败、错误日志与主机资源，调用模型输出 JSON 诊断（严重级别、根因、证据、修复建议、排查命令）；模型不可用时返回规则启发的诊断。排障调用本身记录到 `rt_ai_executions`（`call_type=troubleshoot`）。
- 后端接口：`POST /api/system/ai-troubleshoot`，需要 `system.status` 权限；Body `{"question": "为什么任务失败"}`。使用当前登录用户生效的模型配置（系统默认或个人配置），返回诊断快照、发现项与 AI 诊断；未配置模型或调用失败时自动降级为规则诊断并返回 `used_ai=false`。
- 指标：`mx_agent_ai_troubleshoot_total{status="success|error"}`。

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
