# 部署与 CI

## 一、依赖声明

- 根目录 `pyproject.toml`：项目元数据、运行依赖、可选依赖（`dev` / `a2a`）与 pytest 配置（`testpaths=backend/tests`、`pythonpath=backend .`）。
- `backend/requirements.txt`：与 `pyproject.toml` 运行依赖保持同步，供 Docker 与已有部署脚本使用。
- `backend/requirements-dev.txt`：`-r requirements.txt` + `pytest` + `aiosqlite`。
- `backend/requirements-a2a.txt`：可选标准 A2A SDK（`a2a-sdk>=1.1.1`）。

本地安装：

```bash
uv pip install --python .venv/bin/python -r backend/requirements-dev.txt
```

## 二、契约检查与测试

```bash
cd backend

# 服务层契约：公开入口只接收 params 字典，字典键必须为字符串字面量
../.venv/bin/python scripts/check_service_contract.py

# 全量自动化测试（含 scope/ 工具层契约测试 backend/tests/test_scope_tools_contract.py）
cd ..
.venv/bin/python -m pytest -q
```

说明：

- `check_service_contract.py` 不再要求每个函数写 docstring，改为用 AST 检查：
  - 顶层公开服务入口只接收 `params`；
  - `params["key"]`、`params.get("key")`、`params.pop("key")`、`"key" in params` 的键必须是字符串字面量。
  - 纯路径/辅助/进程入口在脚本内显式白名单声明。
- `scope/` 工具层契约测试覆盖：非字典入参、缺失/未知 `function`、统一 `{code,data,message}` 信封、工具分支清单与声明一致、`scope.main.async_dispatch` 分发契约、网路文件闸门信封。

## 三、Docker

根目录 `Dockerfile` 为多阶段构建：

1. `node:20-alpine` 构建前端（默认 `VITE_BASE=/agent_scope/`、`VITE_API_BASE=/agent_scope/api`，可用 `--build-arg` 覆盖）。
2. `python:3.12-slim` 安装 `backend/requirements.txt`、复制 `backend/` 与 `scope/`、复制前端 `dist` 到 `/app/frontend/dist`。
3. 非 root 用户运行，暴露 `8000`，健康检查 `GET /api/health`，`/app/backend/uploads` 为持久化卷。

```bash
docker build -t agent-scope:latest .
docker run -d --name agent-scope \
  -p 8000:8000 \
  -e DATABASE_URL='postgresql+asyncpg://user:pass@host:5432/agent_scope' \
  -e REDIS_HOST=host -e REDIS_PORT=6379 \
  -e JWT_SECRET='replace-with-long-random-secret' \
  -e AGENT_SCOPE_ALLOW_INTERNAL_URLS=false \
  -e AGENT_SCOPE_ALLOW_UNSAFE_TOOLS=false \
  -v agent_scope_uploads:/app/backend/uploads \
  agent-scope:latest
```

> 生产部署请同时放置 Nginx（见 `deploy/nginx/agent_scope.conf`）并配置 HTTPS、强密码与 `DB_APP_URL`（启用 RLS 强制）。

## 四、GitHub Actions CI

`.github/workflows/ci.yml` 在 push 到 `master` / `main` 与 PR 时运行：

| Job | 内容 |
|---|---|
| `backend` | Python 3.12；安装 `backend/requirements-dev.txt`；运行 `scripts/check_service_contract.py`；运行 `pytest -q`（含全接口守护测试与 scope 工具契约测试） |
| `frontend` | Node 20；`npm install`；`npm run build` |
| `docker` | 依赖 backend/frontend 通过；校验 `docker compose config`；构建 app 与 nginx 前端两个镜像（不推送） |

## 四-2、CD 自动部署、回滚与监控

- **自动部署**：`.github/workflows/deploy.yml`，push `v*` tag 或手动触发；构建推送 app/nginx 镜像到 GHCR，SSH 同步 compose/scripts 到服务器并执行 `deploy/scripts/deploy.sh <tag>`，包含健康检查与失败自动回滚。
- **手动回滚**：`.github/workflows/rollback.yml` 或服务器 `deploy/scripts/rollback.sh [tag]`；状态记录在服务器 `.deploy/current_tag` / `.deploy/previous_tag` / `.deploy/current_fingerprint` / `.deploy/last_release.json` / `.deploy/deploy.log`。
- **幂等发布**：同一 tag + 发布指纹且服务健康时跳过重复发布；`flock` 防并发发布；`FORCE_REDEPLOY=1` 可强制重建。
- **部署说明**：完整 Secrets、服务器准备与操作步骤见 [`deploy/ci-cd/README.md`](../../deploy/ci-cd/README.md)。
- **监控与告警**：`docker compose --profile observability up -d` 启动 Prometheus + Alertmanager + Grafana + node/postgres/redis exporter；后端提供 `GET /api/metrics`（Prometheus 文本格式，可用 `METRICS_TOKEN` 保护），预置 `alerts.yml` 告警规则并通过 Alertmanager Webhook 通知；详见 [`deploy/observability/README.md`](../../deploy/observability/README.md)。
- **AI 排障**：后端 `POST /api/system/ai-troubleshoot`（需 `system.status` 权限）与独立 Runtime `ScopeRuntime.troubleshoot()`；汇总系统状态、指标、失败任务/AI 调用/调度/日志交给模型输出根因与修复建议，无模型时规则降级。

## 五、Alembic 数据库迁移（v0.33.30）

已加入 Alembic 依赖与配置：

```bash
cd backend
# 新库/存量库升级到最新（baseline 使用 Metadata create_all，幂等）
../.venv/bin/python -m alembic upgrade head
# 查看当前版本
../.venv/bin/python -m alembic current
# 后续模型变更生成迁移
../.venv/bin/python -m alembic revision --autogenerate -m "describe change"
```

- 数据库 URL 由 `migrations/env.py` 从应用配置 `settings.database_url`（或环境变量 `DATABASE_URL`）读取。
- 启动时 `create_all` + 幂等补列仍保留作为兜底；生产复杂变更请走 Alembic 并先备份。

## 六、前端 E2E（Playwright）

```bash
cd frontend
npm install
npm run build
npx playwright install chromium
npm run test:e2e
```

- `playwright.config.js` 使用 `vite preview` 启动构建产物，`tests/e2e/smoke.spec.js` 用接口 mock 覆盖登录页、Agent 设置 API Key 作用域入口、异步任务页。
- CI `frontend` job 已包含 Playwright 浏览器安装与 E2E smoke 运行。

## 七、Nginx 反向代理（v0.33.31 重写）

完整说明见仓库 [`deploy/nginx/README.md`](../../deploy/nginx/README.md)，配置片段见 [`deploy/nginx/agent_scope.conf`](../../deploy/nginx/agent_scope.conf)。

要点：

- 前端按 `VITE_BASE=/agent_scope/`、`VITE_API_BASE=/agent_scope/api` 构建，静态产物放 `/var/www/html/agent_scope`；`agent_scope.conf` 是 **server 块内的 location 片段**，include 到监听 `5080`（或 HTTPS `443`）的 server 块。
- `/agent_scope/` 使用 `root /var/www/html;` + `try_files $uri $uri/ /agent_scope/index.html`，支持所有 Vue history 深链（含 `/agent_scope/agent-async-tasks`、`/agent_scope/agent-settings`、`/agent_scope/admin/agent`）；`assets/` 长缓存，`index.html` 不缓存，缺失资源 404。
- `/agent_scope/api/` 直接 `proxy_pass http://127.0.0.1:8000/api/`（不再依赖 rewrite）；配置 `proxy_http_version 1.1`、`Connection ""`、`proxy_buffering off`、`proxy_request_buffering off`、读写超时 `3600s`、`client_max_body_size 20m`、`X-Api-Key` 显式转发。
- 覆盖新功能路径：SSE 流式对话/续传、附件/知识库上传、独立 API Key 同步 `POST /agent_scope/api/agent/invoke` 与异步 `POST /agent_scope/api/agent/invoke/async`、异步任务查询/取消；异步回调是后端出站请求，不经 Nginx 入站。
- 标准 A2A Agent Card `/agent_scope/.well-known/agent-card.json` 独立直连后端根路径。
- 已使用 `nginx -t` 对 location 片段做语法校验；文档包含排障表（深链 404、SSE 缓冲/504、上传 413、API Key 401、回调未收到等）。
