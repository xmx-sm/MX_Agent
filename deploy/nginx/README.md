# MX_Agent Nginx 部署说明

> 适用版本：`v0.33.41` 及之后。仓库内配置片段：[`deploy/nginx/agent_scope.conf`](./agent_scope.conf)
>
> **Docker Compose 一键部署**：仓库根目录 `docker-compose.yml` 已包含 `nginx` 服务（`deploy/docker/nginx.Dockerfile` + `deploy/docker/nginx.conf`），
> 自动构建前端并按相同路由规则提供 `/agent_scope/` 与 `/agent_scope/api/*` 反向代理，无需手工安装 Nginx；访问 `http://127.0.0.1:5080/agent_scope/`。
> 下文适用于宿主机直接部署 Nginx 的场景。

MX_Agent 默认以 **子路径 `/agent_scope/`** 部署在同一域名/端口下：

```text
浏览器 / 外部系统
        │
        ▼
 Nginx :5080（或 HTTPS :443）
        ├── /agent_scope/                → 前端静态文件 /var/www/html/agent_scope（SPA 回落 index.html）
        ├── /agent_scope/api/*           → 后端 127.0.0.1:8000/api/*（REST / SSE / 上传 / API Key 调用）
        └── /agent_scope/.well-known/... → 后端 / .well-known/agent-card.json（标准 A2A Agent Card）
```

## 1. 构建前端

在 `frontend/.env` 或构建环境中使用默认子路径配置：

```env
VITE_BASE=/agent_scope/
VITE_API_BASE=/agent_scope/api
VITE_PROXY_TARGET=http://127.0.0.1:8000
```

```bash
cd frontend
npm install
npm run build
```

构建产物在 `frontend/dist/`。如果修改了 `VITE_BASE` / `VITE_API_BASE`，必须同步修改 Nginx 配置中的 location 与静态目录。

## 2. 部署静态文件与 Nginx 配置

```bash
# 1) 发布前端
install -d /var/www/html/agent_scope
rsync -a --delete frontend/dist/ /var/www/html/agent_scope/

# 2) 放置 location 片段
install -d /etc/nginx/snippets
cp deploy/nginx/agent_scope.conf /etc/nginx/snippets/mx_agent.conf
```

在监听 `5080` 的 `server` 块中 `include`：

```nginx
server {
    listen 5080;
    server_name _;
    include /etc/nginx/snippets/mx_agent.conf;
}
```

> 文件 `deploy/nginx/agent_scope.conf` 是 **server 块内的 location 片段**，不要直接作为主配置文件使用。  
> 如果使用 HTTPS，把同样的 `include` 放进监听 443 的 `server` 块即可（证书、HTTP→HTTPS 跳转按实际环境配置）。

校验并重载：

```bash
nginx -t
systemctl reload nginx
# 访问：http://<host>:5080/agent_scope/
```

## 3. 路由与功能对应关系

| 路径 | 处理 | 说明 |
|---|---|---|
| `/agent_scope` | 301 → `/agent_scope/` | 统一入口 |
| `/agent_scope/index.html` | 静态文件 + `no-store` | 入口 HTML 不缓存 |
| `/agent_scope/assets/*` | 静态文件 + 30d 缓存 | 带 hash 的资源；缺失返回 404 |
| `/agent_scope/` | SPA 回落 `index.html` | 支持 `/agent_scope/agent-settings`、`/agent_scope/agent-async-tasks`、`/agent_scope/admin/agent` 等深链刷新 |
| `/agent_scope/api/*` | 反向代理到 `127.0.0.1:8000/api/*` | 所有后端接口统一入口 |
| `/agent_scope/.well-known/agent-card.json` | 反向代理到后端根路径 | 标准 A2A Agent Card |

### 与近期功能相关的 Nginx 配置点

- **SSE 流式对话 / 断线续传**：`/agent_scope/api/agent/chat/stream`、`/agent_scope/api/agent/roundtable/stream` 等
  - 已配置 `proxy_buffering off`（并保留后端 `X-Accel-Buffering: no`）、`proxy_read_timeout 3600s`、`proxy_send_timeout 3600s`
  - 不要在这些 location 上开启 `proxy_cache` 或响应缓冲，否则会出现“回答一次性出现”或 504。
- **附件 / 知识库文档上传**：`/agent_scope/api/agent/attachments`、知识库上传等
  - `client_max_body_size 20m`（与后端附件 20MB 限制对齐）；需要更大文件时同时调整后端限制。
  - `proxy_request_buffering off` 让上传流式转发到后端。
- **独立 API Key 外部调用**（事件驱动/同步/异步）：
  - 同步：`POST /agent_scope/api/agent/invoke`
  - 异步：`POST /agent_scope/api/agent/invoke/async`
  - 查询/取消：`GET /agent_scope/api/agent/invoke/tasks/{id}`、`GET /agent_scope/api/agent/invoke/tasks`、`POST /agent_scope/api/agent/invoke/tasks/{id}/cancel`
  - 请求头 `X-Api-Key` 已通过 `proxy_set_header` 显式转发。
  - **异步回调方向是后端主动出站**（`callback_url`），不经过 Nginx 入站；`callback_url` 需是外部系统可访问地址，且要通过后端出站安全校验。回调带 `X-MX-Signature`（HMAC-SHA256）签名。
- **前端异步任务页面**：`/agent_scope/agent-async-tasks` 属于 SPA 深链，依赖 `try_files ... /agent_scope/index.html`。
- **API Key 自身限流**：在后端按 Key 独立滑动窗口限流（429），不依赖 Nginx；如需边缘层 `limit_req` 可按实际网关策略另加，但注意不要把正常 SSE/异步轮询误杀。
- **A2A 标准 Agent Card**：`A2A_PUBLIC_URL` 配置为 `https://<域名>/agent_scope` 时，Card 地址为 `/agent_scope/.well-known/agent-card.json`，已由独立 location 直连后端根路径。

## 4. 外部调用示例（经 Nginx）

```bash
# 同步调用
curl -X POST "http://<host>:5080/agent_scope/api/agent/invoke" \
  -H "X-Api-Key: mxk_xxx" \
  -H "Content-Type: application/json" \
  -d '{"input": "你好"}'

# 异步提交（事件驱动）
curl -X POST "http://<host>:5080/agent_scope/api/agent/invoke/async" \
  -H "X-Api-Key: mxk_xxx" \
  -H "Content-Type: application/json" \
  -d '{"input": "处理这条事件", "callback_url": "https://your-system.example.com/hook", "idempotency_key": "evt-001"}'
```

## 5. 检查与排障

```bash
nginx -t                       # 配置语法检查
nginx -T | grep -A5 agent_scope  # 查看生效配置
tail -f /var/log/nginx/error.log
curl -i http://127.0.0.1:5080/agent_scope/api/health
```

| 现象 | 优先检查 |
|---|---|
| 刷新前端深链 404 | `location /agent_scope/` 是否配置 `try_files $uri $uri/ /agent_scope/index.html`，`root` 是否指向包含 `agent_scope/index.html` 的父目录 |
| 菜单已显示但点击页面空白 / 新页面 404 | 修改前端后是否重新构建并同步 `dist/`；确认 `/agent_scope/assets/` 存在新 hash 文件 |
| SSE 回答一次性输出、卡住或 504 | API location 是否 `proxy_buffering off`、`proxy_read_timeout/proxy_send_timeout` 是否足够；上游 8000 是否可达 |
| 上传报 413 | 调整 `client_max_body_size`（同时检查后端限制） |
| 外部 API Key 调用 401 | 确认调用的是 `/agent_scope/api/agent/invoke*`、请求头 `X-Api-Key` 存在且未被上游网关剥离；Key 未撤销/轮换 |
| 异步任务回调没收到 | 回调是后端出站请求，查后端日志与 `agent_async_tasks.callback_status/callback_error`；确认 `callback_url` 公网可达并通过出站安全策略 |
| A2A Agent Card 404 | 检查 `/agent_scope/.well-known/agent-card.json` location 是否 include，后端 A2A 配置是否开启 |
| 高并发 504 | 结合压力测试报告检查 Nginx `worker_processes` / `worker_connections` / keepalive 与后端 worker、数据库连接池；不要只调大超时 |

## 6. 容量与安全提示

- 生产务必启用 HTTPS，限制后端 8000 仅监听 `127.0.0.1` / 内网，不直接暴露到公网。
- 多 worker / 多实例部署时 Redis、共享磁盘（附件/知识库）按 README 与 `backend/doc/部署与CI.md` 准备。
- 数据库、Redis、JWT、API Key、第三方凭证不要写入前端静态目录或提交到仓库。
- 反向代理需保留 `X-Forwarded-For` / `X-Forwarded-Proto`，便于后端审计与出站策略；如果前方还有云 WAF/负载均衡，注意 `X-Api-Key`、`Authorization` 等 Header 透传。
