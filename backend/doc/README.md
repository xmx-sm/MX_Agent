# backend/docs

> 当前版本：`v0.33.38`

> **遇到问题请联系：mingxin0108@139.com**



后端配套文档。按用途查，不必通读。

| 文档 | 什么时候读 | 内容 |
|---|---|---|
| [接口说明.md](./接口说明.md) | 前后端联调 / 新增接口前 | 全部 HTTP 接口、请求体、响应结构、错误码 |
| [接口参考.md](./接口参考.md) | 查接口入参 / 出参 | 根据 OpenAPI 与冒烟测试生成的接口参考（当前 245 个路由） |
| [压力测试报告.md](./压力测试报告.md) | 评估接口稳定性 | 10 / 30 / 60 / 100 并发的成功率、状态码与延迟分位 |
| [深度压力测试报告.md](./深度压力测试报告.md) | 评估高并发 / 写压力 / 恢复能力 | PostgreSQL 下 soak、spike 到 300、100% 写突发 |
| [x-world_压力测试报告.md](./x-world_压力测试报告.md) | 线上容量评估 | x-world.site 真实域名压测：稳定并发、504 阈值与瓶颈判断 |
| [mxhy_压力测试报告.md](./mxhy_压力测试报告.md) | 对照本地 Nginx 容量 | mxhy.site:5080 压测：200 混合 / 500 纯读 / 50 写全部通过 |
| [智能体对话.md](./智能体对话.md) | 改 Agent 对话 / 排查流式问题前 | 会话表、SSE 事件、模型配置、工具装配、安全边界、已知限制 |
| [参数说明.md](./参数说明.md) | 改服务层 / 调服务函数前 | 字典传参约定、通用键、返回契约 |
| [服务函数索引.md](./服务函数索引.md) | 查函数入参/功能 | **全部服务函数的路径、入参、功能说明**（自动生成） |
| [CODE_INDEX.md](./CODE_INDEX.md) | 找文件 / 改代码前 | 目录、文件行数、符号清单、依赖方向、路由映射 |
| [配置说明.md](./配置说明.md) | 部署 / 改默认值前 | `.env` 变量、数据库、Redis、系统配置项、权限模型参数 |
| [数据库说明.md](./数据库说明.md) | 改表 / 排查数据问题前 | 表结构、种子数据、迁移约定 |
| [安全与权限.md](./安全与权限.md) | 改权限 / 安全策略前 | IAM 分级、有效权限、Agent 防注入、输出脱敏、安全边界 |
| [安全测试报告.md](./安全测试报告.md) | 安全回归 / 上线前 | 参数错误、跨用户隔离、越狱拦截、SSRF、路径穿越、SQL 注入、文件访问沙箱、越权提示、逐次确认与权限决策审计测试结果 |
| [全接口深度测试报告.md](./全接口深度测试报告.md) | 发布前全量回归 | 245 路由正/负向遍历（未登录、无效 Token、缺必填、类型错误、非法 JSON、不存在路径）+ 跨接口权限联动场景 + 全量 pytest 回归 |
| [部署与CI.md](./部署与CI.md) | 打包 / 发布 / 流水线 | pyproject 与依赖声明、Dockerfile 多阶段构建、GitHub Actions CI、契约检查命令 |
| [踩坑记录.md](./踩坑记录.md) | 报错时 / 重构前 | 本项目实际踩过的坑、误诊与修复依据 |
| [开发记录.md](./开发记录.md) | 了解进度 | 版本进度、设计决策、已知限制 |

## 三十秒上手

```bash
cd backend
cp .env.example .env
../.venv/bin/python run.py
```

```python
# 服务层统一字典传参
await user_query.async_list_users({
    "session": db,
    "page": 1,
    "page_size": 10,
    "keyword": "",
    "role": "",
    "viewer": operator,
})
```

服务层校验与索引生成：

```bash
cd backend
../.venv/bin/python scripts/check_service_contract.py
../.venv/bin/python scripts/generate_service_index.py
```

自动化测试（使用隔离 SQLite，不访问业务数据库；当前 80 passed，含 scope/ 工具层契约测试）：

```bash
uv pip install --python .venv/bin/python -r backend/requirements-dev.txt
# 从仓库根目录运行（读取 pyproject.toml 的 testpaths / pythonpath）
.venv/bin/python -m pytest -q
```

服务层字典键契约检查：

```bash
cd backend
../.venv/bin/python scripts/check_service_contract.py
```

安全专题回归：

```bash
cd backend
../.venv/bin/python -m pytest tests/test_security_api.py tests/test_file_access.py tests/test_tool_confirm.py tests/test_tool_switches.py -q
```

全部接口冒烟测试（隔离 SQLite，不访问真实外部服务）：

```bash
cd backend
../.venv/bin/python scripts/api_smoke.py      # 生成 doc/api_smoke_report.json
../.venv/bin/python scripts/gen_api_docs.py   # 生成 doc/接口参考.md
```

全接口深度测试（正/负向参数 + 跨接口权限联动，生成 Markdown/JSON 报告）：

```bash
cd backend
../.venv/bin/python scripts/api_deep_test.py  # 生成 doc/全接口深度测试报告.md + api_deep_test_report.json
```

接口压力测试（隔离 SQLite + 本地 uvicorn）：

```bash
cd backend
../.venv/bin/python scripts/api_stress.py     # 生成 doc/api_stress_report.json 与 压力测试报告.md
```

深度压测（建议用独立 PostgreSQL 测试库）：

```bash
cd backend
DATABASE_URL=postgresql+asyncpg://user:pass@127.0.0.1:5432/agent_scope_stress \
  ../.venv/bin/python scripts/api_deep_stress.py
```

线上域名压测：

```bash
cd backend
STRESS_ACCOUNT=admin STRESS_PASSWORD=000000 \
  ../.venv/bin/python scripts/api_prod_stress.py --levels 10,30,60 --write-ratio 0
```

关键约定：

1. **路由层只解析**：`app/routers/<domain>/` 或 `app/routers/<domain>.py` 不写业务。
2. **服务层按域拆包**：`app/services/<domain>/`，Agent 领域再按子域拆分。
3. **服务函数只收一个字典**：键名见《参数说明.md》。
4. **身份只信 JWT**：不读前端传入的 user_id。
5. **响应统一**：`{"code": 200, "data": ..., "msg": "success"}`。

## 技术栈

- Python 3.12+（仓库根 `.venv`）
- FastAPI / Uvicorn
- SQLAlchemy 2.x async + asyncpg
- PostgreSQL 17
- PyJWT（HS256）+ scrypt 密码哈希
- Redis 滑动窗口限流（不可用自动降级进程内）
- psutil / nvidia-smi 运行状态采集

## 本地启动

```bash
# 仓库根目录
uv pip install --python .venv/bin/python -r backend/requirements.txt

cd backend
cp .env.example .env          # 按需修改数据库账号、连接池、JWT_SECRET、Redis
../.venv/bin/python run.py    # http://127.0.0.1:8000 ，文档 /docs
```

数据库连接池参数（`DB_POOL_SIZE`、`DB_MAX_OVERFLOW`、`DB_POOL_TIMEOUT`、`DB_POOL_RECYCLE`）和 Redis 连接上限属于启动参数，修改后需要重启。AI/SSE、RAG 与外部调用并发等运行资源由超管在「系统设置 → 运行资源」动态调整，详见《配置说明.md》。

数据库不存在时先创建：

```bash
PGPASSWORD=your_db_password psql -h 127.0.0.1 -U your_db_user -d postgres \
  -c "CREATE DATABASE agent_scope OWNER your_db_user"
```

首次启动自动建表并写入种子数据（幂等）。管理员账号可通过环境变量配置，详细恢复方式见《配置说明.md》。

| 账号 | 密码 | 角色 |
|---|---|---|
| `admin` | `000000` | 超级管理员 |
| `张三` | `000000` | 管理员（领导） |
| `李四` | `000000` | 普通用户（上级：张三） |

## 目录

```text
backend/app/
├── main.py                    # 应用装配、生命周期、异常处理
├── core/                      # 基础设施（不写业务）
├── models/                    # ORM：account / access / system / agent / integrations
├── schemas/                   # 请求模型：account / access / system / agent / integrations
├── routers/                   # 路由：account / access / system / agent / integrations
├── services/                  # 业务：account / access / system / agent / llm / integrations
└── utils/                     # Redis / 限流 / 运行配置快照 / 动态并发名额 / 脱敏
```

Agent 领域再按子域拆分：

```text
models/agent/          conversation / config / knowledge / collaboration / automation / resources
schemas/agent/         同上
routers/agent/         chat / config / knowledge / resources / collaboration / automation / media
services/agent/        runtime / conversation / knowledge / resources / collaboration / automation / media / config / analytics
```

完整目录、领域对应表和“新功能放哪里”见 [项目结构.md](./项目结构.md)；文件级索引见 [CODE_INDEX.md](./CODE_INDEX.md)。

## 分层约定

1. `routers/<domain>.py` 只做三件事：声明路径与方法、解析参数/依赖、调用 `services/<domain>/` 并包装响应。
2. `services/<domain>/` 是路由对应的业务包；按职责拆文件，避免单文件过长。
3. 路由文件与同名服务文件夹一一对应：`routers/user.py` ↔ `services/user/`。
4. 跨域复用逻辑放在对应域包内（如 `services/permissions/evaluate.py`），不要复制。
5. `core/` 只放基础设施；`models/`、`schemas/` 按领域拆文件。
6. 新增接口固定动作：`routers/x.py` 加路由 → `services/x/` 下新增或扩展处理文件。

## 服务层字典传参约定

服务层函数只接收一个字典，便于统一日志、调试和后续扩展：

```python
result = await user_query.async_list_users({
    "session": db,
    "page": page,
    "page_size": page_size,
    "keyword": keyword,
    "role": role,
    "viewer": operator,
})
```

| 键 | 说明 |
|---|---|
| `session` | 必填，SQLAlchemy AsyncSession |
| `user` / `viewer` / `operator` / `actor` | 当前操作人对象 |
| `data` | 已校验的请求体字典 |
| 其他键 | 该业务函数的显式输入 |

例外：FastAPI 路由处理函数（框架依赖注入要求显式参数）、纯工具函数（`clean_optional`、`parse_expire` 等）、无入参的系统采集函数。

每个函数的完整键表见 [参数说明.md](./参数说明.md)。
