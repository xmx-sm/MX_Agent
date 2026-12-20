# CI/CD 自动部署与回滚

## 1. 总览

```text
push tag v* / 手动触发
        │
        ▼
GitHub Actions: .github/workflows/deploy.yml
  1) 构建并推送 app 镜像 + nginx 前端镜像到 GHCR（tag + sha-xxxxxxx）
  2) SSH 上传 docker-compose.yml / deploy/ 到服务器 DEPLOY_PATH
  3) 远端执行 deploy/scripts/deploy.sh <tag>：
       docker compose pull app nginx
       docker compose up -d --no-build --remove-orphans
       健康检查（app healthy + nginx healthy + 经 Nginx 请求 /agent_scope/api/health + 前端首页）
       成功：记录 .deploy/current_tag、.deploy/previous_tag、.deploy/deploy.log
       失败：自动回滚到 .deploy/current_tag 并重新健康检查
```

CI（`.github/workflows/ci.yml`）继续在 push master / PR 时跑后端契约与 106+ 测试、前端构建/E2E、Docker Compose 配置校验、app 与 nginx 两个镜像构建。
CD 只在推送 `v*` tag 或 `workflow_dispatch` 时触发。

## 2. 服务器准备（一次性）

1. 安装 Docker 与 Docker Compose v2，并允许部署用户执行 docker。
2. 创建部署目录并放置 `.env`（从 `deploy/docker/.env.example` 复制并修改密码/密钥）：

   ```bash
   sudo mkdir -p /opt/mx-agent && sudo chown $USER /opt/mx-agent
   cd /opt/mx-agent
   cp deploy/docker/.env.example .env   # 首次需先拿到模板，或手工创建
   # 至少修改 POSTGRES_PASSWORD / JWT_SECRET / BOT_CREDENTIAL_KEY / SEED_ADMIN_PASSWORD
   ```

3. 服务器可访问 GHCR：工作流会用 `GITHUB_TOKEN` 登录 `ghcr.io`；若服务器无法拉取，可在 GitHub 生成 PAT（`read:packages`）并配置仓库 Secret `GHCR_TOKEN`。
4. 防火墙只需开放前端端口（默认 `WEB_PORT=5080`，生产建议前面再加 HTTPS 反代）；后端 8000 / 数据库 5432 / Redis 6379 不建议暴露公网。

## 3. GitHub Secrets / Environment

在仓库 Settings → Environments 新建 `production`（可配置审批人），并配置以下 Secrets：

| Secret | 必填 | 说明 |
|---|---|---|
| `SSH_HOST` | ✅ | 服务器 IP / 域名 |
| `SSH_USER` | ✅ | SSH 部署用户 |
| `SSH_KEY` | ✅ | SSH 私钥（对应公钥加入服务器 authorized_keys） |
| `SSH_PORT` | 否 | SSH 端口，默认 `22` |
| `DEPLOY_PATH` | 否 | 部署目录，默认 `/opt/mx-agent` |
| `GHCR_TOKEN` | 否 | 拉取私有镜像的 PAT；不配则用 `GITHUB_TOKEN` |

## 4. 触发自动部署

```bash
git tag v0.33.43
git push github v0.33.43
```

或在 GitHub Actions 页面手动运行 **Build, Push & Deploy**（可填写 `image_tag`）。
镜像标签：

- `ghcr.io/<owner>/mx-agent:<tag>`、`:sha-<7位提交>`
- `ghcr.io/<owner>/mx-agent-nginx:<tag>`、`:sha-<7位提交>`

部署成功后，下次部署会先把当前 tag 写入 `.deploy/previous_tag`。

### 幂等发布

`deploy.sh` 支持幂等发布：

- 同一 `image_tag` + 同一发布指纹（workflow 传入 `RELEASE_FINGERPRINT=commit sha`，本地默认按 compose/nginx 配置计算 hash）且当前服务健康时，直接跳过重复发布并返回成功，不重建容器。
- 使用 `flock .deploy/deploy.lock` 防止并发发布/回滚同时修改服务。
- 需要强制重新发布时：`FORCE_REDEPLOY=1 bash deploy/scripts/deploy.sh <tag>`；或部署不同 fingerprint（配置有变更会自动重新发布）。
- 成功发布写入 `.deploy/last_release.json`、`.deploy/current_fingerprint`，日志记录 `deploy_idempotent_skip` / `deploy_success` / `deploy_failed`。

## 5. 回滚

### 方式 A：GitHub Actions 手动回滚（推荐）

Actions → **Rollback Deployment** → Run workflow，填写目标 `image_tag`（例如 `v0.33.41`）和原因。
流程会拉取目标 tag 镜像、`docker compose up -d --no-build`、执行同样的健康检查；成功后当前版本变为目标 tag，原版本自动成为下一次回滚的 `previous_tag`（可回滚回去）。

### 方式 B：服务器手动回滚

```bash
cd /opt/mx-agent
# 默认回滚到上一次成功部署的版本（.deploy/previous_tag）
bash deploy/scripts/rollback.sh

# 或回滚到指定 tag
APP_IMAGE_REPO=ghcr.io/xmx-sm/mx-agent \
NGINX_IMAGE_REPO=ghcr.io/xmx-sm/mx-agent-nginx \
bash deploy/scripts/rollback.sh v0.33.41
```

部署失败时 `deploy.sh` 会自动回滚到 `.deploy/current_tag`；如需禁用自动回滚：`SKIP_AUTO_ROLLBACK=1`。

### 状态与日志

```bash
cat .deploy/current_tag
cat .deploy/previous_tag
tail -n 50 .deploy/deploy.log
```

## 6. 本地/离线测试部署脚本

```bash
# 使用本地镜像（不拉取仓库），指定临时端口避免冲突
APP_PORT=18000 WEB_PORT=18080 SKIP_PULL=1 \
  bash deploy/scripts/deploy.sh local-test
```

## 7. 注意事项

- 数据库变更仍需自行备份；回滚只回滚应用镜像，不回滚数据库结构与数据。涉及不兼容迁移时请先备份并评估。
- `.env` 不在仓库与工作流上传内容中，服务器上的 `.env` 不会被覆盖。
- 部署脚本会把 compose/scripts 同步到 `DEPLOY_PATH`，但不会覆盖 `.env`。
