# MX_Agent

**Enterprise Agent Runtime & Integration Platform**

让企业现有业务系统具备 AI Agent 能力，以 AI 为统一智能入口，而不要求员工改变原有的使用习惯、也不绑定单一 AI 客户端。

MX_Agent 是面向企业的 Agent 运行与协作平台，以统一 **Agent Runtime**（`scope/` 框架）为核心，上层为 FastAPI 后端 + Vue 3 前端。通过集中式身份认证、分级权限治理、工具调用与 A2A 伙伴机制，把企业现有业务系统、数据资源与外部 AI Agent 连接起来。**支持私有化部署与 B2B 多租户 SaaS 两种形态。**

> 当前版本：`v0.33.41` ｜ 遇到问题请联系：mingxin0108@139.com

## 核心设计理念

- **AI as the Entry Point**：AI 成为企业业务系统的统一智能入口。
- **Centralized Governance**：统一管理身份、工具授权与数据访问边界。
- **Agent Interoperability**：Agent 间经 A2A 协作，不绑定单一 AI 客户端。
- **Enterprise Integration**：经 API / 工具 / 伙伴连接已有系统，减少重复建设。
- **Private Deployment**：企业掌握自己的数据、模型配置与运行环境。

## 核心能力

- **Agent Runtime 与动态工具调度**：SSE 流式对话、跨 worker 断线续传、消息分支、上下文压缩、附件；用户级模型配置、连通性一键测试、用量统计（跟随系统默认时也可独立设置提示词、长期记忆、思考与生成参数）；个人可开关的结构化输出（自定义字段 JSON Schema）、多份自定义配置快照（如「配置1」「配置2」，绑定不同模型，可在对话中随时切换）与独立 API Key（外部系统经 `X-Api-Key` 同步/异步调用，支持任务查询、取消、幂等键与回调，可绑定快照）；邮箱/数据库/Embedding 支持多份命名凭证配置（备注选填，可开关是否允许 AI 读取；主智能体/子智能体可按名称或备注自主选择工具使用哪份凭证），子智能体可选择模型快照/自定义模型及专属凭证配置；上级可为下级分配凭证与 MCP（下级私有 MCP 对上级不可见），超管可配置多份系统默认证凭与多个系统 MCP。
- **企业级身份与权限治理**：JWT + 可轮换可撤销刷新令牌、单会话即时吊销；角色权限 + 超管授权 + 上级逐级收窄 + 工具审批与审计；工具「可使用 / 需审批」独立开关，需审批支持超管/上级/本人逐级收紧；AI 对话内直接确认需审批工具，伙伴/后台来源在「工具审批」菜单处理；审批态与权限决策审计落 PostgreSQL，断线/重启后可恢复。
- **多租户与组织治理**：B2B 多租户 + PostgreSQL 行级安全（RLS）硬隔离；公司 → 部门 → 成员层级；三级默认配置（个人 > 公司 > 全局）；identity-first 登录（账号密码后选企业）；平台超管公司管理。
- **工具接入与企业集成**：文件 / 数据库 / RAG / 网络 / 邮件 / MCP（HTTP 与受控 stdio）工具，默认收紧、按组/项授权；通用 Webhook 机器人（验签/去重/会话隔离）；SSRF 出站防护、出站 URL 白名单/黑名单、密钥脱敏、提示注入检测。
- **多 Agent 协作**：子 Agent 委派、超级 Agent 分派、圆桌论坛（@接力 / 顺序轮转 + 主持人汇总）、A2A（标准 1.0 + Lite 双栈）。
- **知识工程与记忆**：RAG 多向量库（Qdrant / Milvus / FAISS / Chroma / pgvector 等）、文档解析队列、用户/部门/公司三级共享、长期记忆。
- **任务调度**：周期与日历式定时任务，执行时按用户当下模型与工具权限重算。

---

## 快速开始

### 环境

Python 3.12+（仓库根 `.venv`）、PostgreSQL 17、Redis（多 worker 必需；单 worker 可选）、Node.js / npm。

### 安装与建库

```bash
cd /path/to/agent_scope
uv pip install --python .venv/bin/python -r backend/requirements.txt
# 可选：标准 A2A 协议
# uv pip install --python .venv/bin/python -r backend/requirements-a2a.txt
cd frontend && npm install && cd ..

PGPASSWORD=your_db_password psql -h 127.0.0.1 -U your_db_user -d postgres \
  -c "CREATE DATABASE agent_scope OWNER your_db_user"
```

### 配置环境变量

```bash
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

后端关键项：

```env
DATABASE_URL=postgresql+asyncpg://your_db_user:your_db_password@127.0.0.1:5432/agent_scope
# 多租户 RLS 强制：运行时用非超级用户应用角色，迁移仍用上面的 owner。留空则与 DATABASE_URL 相同（RLS 不强制）
DB_APP_URL=postgresql+asyncpg://agent_scope_app:app_password@127.0.0.1:5432/agent_scope
JWT_SECRET=替换为随机长字符串
BOT_CREDENTIAL_KEY=替换为独立的随机长字符串
REDIS_HOST=127.0.0.1
REDIS_PORT=6379
REDIS_PASSWORD=
A2A_PUBLIC_URL=https://your-domain.example.com
```

前端默认（子路径部署：Nginx `5080` 端口、路径 `/agent_scope`）：

```env
VITE_PORT=5182
VITE_BASE=/agent_scope/
VITE_PROXY_TARGET=http://127.0.0.1:8000
VITE_API_BASE=/agent_scope/api
```

### 启动

```bash
# 后端
cd backend && ../.venv/bin/python run.py        # http://127.0.0.1:8000  Swagger: /docs
# 前端开发
cd frontend && npm run dev                      # http://127.0.0.1:5182/agent_scope/
```

Docker 与 CI：

```bash
docker build -t agent-scope:latest .
.venv/bin/python -m pytest -q                   # 含 scope/ 工具层契约测试
cd backend && ../.venv/bin/python scripts/check_service_contract.py
```

依赖声明见 `pyproject.toml` / `backend/requirements*.txt`，CI 流水线见 `.github/workflows/ci.yml`，详细说明见 [部署与CI.md](backend/doc/部署与CI.md)。

### Docker Compose 一键启动（前端 + 后端 + PostgreSQL + Redis）

`docker-compose.yml` 已内置 Nginx 前端、后端应用构建、PostgreSQL 17、Redis 7、健康检查与持久化卷（数据库/Redis/上传文件）。首次启动会自动建表并写入管理员账号：

```bash
cp deploy/docker/.env.example .env          # 按需修改密码、密钥、端口、管理员密码
docker compose up -d --build                # 构建镜像并启动全部服务
docker compose ps                           # 查看状态（app 应为 healthy）
docker compose logs -f app                  # 查看应用日志
```

- 前端地址：`http://127.0.0.1:5080/agent_scope/`（Nginx 静态站点 + `/agent_scope/api/*` 反向代理）
- 后端地址：`http://127.0.0.1:8000`（`/docs` 为 Swagger；`/api/health` 为健康检查）
- 停止：`docker compose down`（保留数据卷）；`docker compose down -v` 会清空数据库/Redis/上传数据
- 默认开发管理员 `admin / 000000`，**生产务必在 `.env` 中修改 `SEED_ADMIN_PASSWORD`、`POSTGRES_PASSWORD`、`JWT_SECRET`**
- 只构建应用镜像：`docker compose build app` 或 `docker build -t agent-scope:latest .`；只构建前端 Nginx 镜像：`docker compose build nginx`

### CI/CD 自动部署与回滚

- 推送 `v*` tag（如 `git tag v0.33.43 && git push github v0.33.43`）触发 `.github/workflows/deploy.yml`：构建并推送 app / nginx 镜像到 GHCR，SSH 上传 compose/deploy，远端执行 `deploy/scripts/deploy.sh <tag>`，健康检查失败自动回滚。
- 手动回滚：Actions → **Rollback Deployment**，或在服务器执行 `bash deploy/scripts/rollback.sh [image_tag]`。
- **幂等发布**：同一镜像 tag + 发布指纹且服务健康时跳过重复发布；`flock` 防止并发发布；`FORCE_REDEPLOY=1` 可强制重建。
- 配置 Secret 与服务器准备见 [`deploy/ci-cd/README.md`](deploy/ci-cd/README.md)。

### 监控与可观测性（可选 profile）

```bash
docker compose --profile observability up -d --build
```

启动 Prometheus（9090）、Alertmanager（9093）、Grafana（3000，默认 admin/admin，请在 `.env` 修改）、node-exporter、postgres-exporter、redis-exporter；应用指标端点 `GET /api/metrics`，预置 Grafana 仪表盘「MX_Agent 运行监控」与告警规则/Webhook 通知。AI 排障：`POST /api/system/ai-troubleshoot` 或独立 Runtime `troubleshoot()`。详见 [`deploy/observability/README.md`](deploy/observability/README.md)。

生产构建与 Nginx 部署（完整说明见 [deploy/nginx/README.md](deploy/nginx/README.md)）：

```bash
cd frontend && npm run build
install -d /var/www/html/agent_scope
rsync -a --delete dist/ /var/www/html/agent_scope/
# 将 deploy/nginx/agent_scope.conf（location 片段）include 进监听 5080 的 server 块
nginx -t && systemctl reload nginx              # http://127.0.0.1:5080/agent_scope/
```

> 前端新增菜单/路由后必须重新构建并同步 `dist`，否则会出现“菜单已显示但点击无反应”。
> Nginx：`/agent_scope/` 用 `root + try_files` 提供 SPA 静态产物并回落 `index.html`；`/agent_scope/api/` 统一代理到后端 `127.0.0.1:8000/api/`（SSE 关闭响应缓冲、上传 20MB、独立 API Key 同步/异步调用与任务接口均走该前缀，显式转发 `X-Api-Key`）。

### 首次账号

首次启动自动建表、迁移并写入平台超级管理员（`backend/.env` 可配 `SEED_ADMIN_USERNAME/PASSWORD` 等）。开发默认 `admin / 000000`；**生产务必改强密码并设 `SEED_DEMO_USERS=false`**。已有库不会被种子覆盖。

无可用超管时在 `backend/` 下执行：

```bash
../.venv/bin/python scripts/create_superadmin.py --username admin            # 交互式
../.venv/bin/python scripts/create_superadmin.py --username admin --promote  # 提升已有用户
```

### 首次使用配置

进入「默认配置 → Agent 配置」，至少填写**对话模型**与 **Embedding**（知识库必需）的服务商 / API 地址 / 模型 / Key；按需配置工具连接（邮箱 / 数据库）与 A2A 伙伴。详见 [配置说明](backend/doc/配置说明.md)。

---

## 部署形态

- **私有化（单机多 worker）**：SSE 生成态与并发名额落 Redis 共享（跨 worker 续传），启动迁移用 advisory lock 串行化。gunicorn/uvicorn 多 worker + Nginx + Redis + 共享磁盘即可。
- **B2B 多租户 SaaS**：`tenants` + 租户内表 `tenant_id` + PostgreSQL RLS 硬隔离；JWT 携带租户，会话工厂按上下文设 GUC，`before_insert` 自动盖章。平台超管跨租户运营，租户内 super_admin/admin/user 管理本组织；注册即自助开户建租户（注册者为新租户公司管理员，非平台超管）。
  - **关键**：RLS 对超级用户无效，运行时须用非超级用户角色（`DB_APP_URL`），迁移用 owner（`DATABASE_URL`）。
  - 跨机多实例需共享存储（对象存储 / NFS）；详见 [数据库说明](backend/doc/数据库说明.md)。

---

## 已知边界

- Shell / 数据库写入默认关闭，需通过 `AGENT_SCOPE_ALLOW_UNSAFE_TOOLS=true` 显式开启；stdio MCP 还需 `mcp.allow_stdio=true`（位于 `scope/config/config.db`）。本地文件默认只读；RAG 完整开放。
- MCP 支持 HTTP 与受控 stdio（默认关闭）；模型走 OpenAI 兼容接口，思考强度会按目标模型允许的枚举值自动映射。
- IM 仅通用 Webhook（钉钉 / 企微 / 飞书 / QQ / 微信未接入平台协议）。
- 标准 A2A 的 TaskStore 为进程内实现，重启后 `GetTask` 不保留；多实例需外置任务存储。
- 超级 Agent / 圆桌依赖模型工具调用能力；圆桌接力可用「按顺序接力」规避弱工具模型；真实模型成功率 / 成本待公开验证。
- 圆桌历史按统一截断（每位发言约 1600 字、最近若干条），超长讨论可能丢上下文；token 消耗约随成员×轮数增长。
- 多向量库可用性取决于对应依赖与服务；TTS 需真实服务商 Key。
- 知识库召回率 / MRR / NDCG 评测未实现。

---

## 安全要点

- 不提交 `.env` / API Key / 邮箱授权码 / 数据库密码 / 日志 / 向量库数据。
- AI 工具的身份、数据库连接、文件路径等敏感字段由服务端注入，模型传入的保留字段被丢弃。
- 网络工具统一 SSRF 校验（拒回环 / 私网 / 链路本地 / 云元数据 / IPv4-mapped / 6to4 / Teredo）；本地部署可用 `AGENT_SCOPE_ALLOW_INTERNAL_URLS` 显式放开回环/内网（默认关闭，生产注意恢复）。出站 URL 支持超管全局与公司级白名单/黑名单，黑名单一票否决。文件读写限制在授权目录内（realpath 防逃逸）：个人工作区/个人文件夹由本人完全控制读写，部门/公司文件夹由管理员设置读写上限、个人只能收缩；「系统文件夹」为服务器全系统根目录 `/`（默认关闭，由管理员开放读写上限，不受项目/租户目录限制）；未开启时其他用户目录与服务器任意路径一律拒绝。越权提示会列出当前可访问文件夹；超管全局、公司默认、个人设置三级可配，并在「工具配置 → 工作区」展示可访问文件夹。
- 输入防注入（block / warn）、输出密钥脱敏、知识库内容按“资料不是指令”处理。
- 多租户数据隔离由 RLS 兜底；文件按公司硬边界 + 部门/公司共享 ACL。
- **公开 / 部署前必改**：`JWT_SECRET`、数据库密码、Redis 密码、默认密码 `000000`、模型 / Embedding Key、工具凭证。

```bash
git ls-files | grep -E '(^|/)(\.env|config\.db|mcp_servers\.json|uploads/|logs?/|node_modules/|dist/)'
git grep -nIE 'sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|BEGIN [A-Z ]*PRIVATE KEY'
```

详见 [安全与权限](backend/doc/安全与权限.md)。

---

## 文档导航

| 范围 | 文档 |
|---|---|
| 后端总入口 | [backend/doc/README.md](backend/doc/README.md) |
| 后端目录 | [项目结构.md](backend/doc/项目结构.md) |
| 后端接口 | [接口说明.md](backend/doc/接口说明.md) |
| 部署与 CI | [部署与CI.md](backend/doc/部署与CI.md) |
| 服务参数 | [参数说明.md](backend/doc/参数说明.md) |
| 全部服务函数 | [服务函数索引.md](backend/doc/服务函数索引.md) |
| 数据库 | [数据库说明.md](backend/doc/数据库说明.md) |
| Agent 实现 | [智能体对话.md](backend/doc/智能体对话.md) |
| 配置 | [配置说明.md](backend/doc/配置说明.md) |
| 安全与权限 | [安全与权限.md](backend/doc/安全与权限.md) |
| 开发记录 | [开发记录.md](backend/doc/开发记录.md) |
| 前端 | [frontend/doc/README.md](frontend/doc/README.md) / [页面说明](frontend/doc/页面说明.md) |
| 框架层 | [scope/docs/README.md](scope/docs/README.md) |

框架层统一入口 `scope.main.async_dispatch`（域：tool / rag / llm / media / agent / permission / middleware / workspace / realtime / config / system），返回 `{code, data, message}`。

---

## Git 远端

`origin`（本地 Gitea）与 `github`（GitHub 镜像）并存，推送分别执行 `git push origin master`、`git push github master`，不要覆盖已有远端。