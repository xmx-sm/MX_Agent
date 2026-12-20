#!/usr/bin/env bash
# 生产部署脚本：拉取指定镜像 tag -> docker compose 启动 -> 健康检查 -> 失败自动回滚
#
# 用法：
#   APP_IMAGE_REPO=ghcr.io/xmx-sm/mx-agent \
#   NGINX_IMAGE_REPO=ghcr.io/xmx-sm/mx-agent-nginx \
#   bash deploy/scripts/deploy.sh <image_tag>
#
# 可选环境变量：
#   SKIP_PULL=1            跳过 docker compose pull（本地镜像测试）
#   SKIP_AUTO_ROLLBACK=1   部署失败时不自动回滚
# 状态文件：.deploy/current_tag、.deploy/previous_tag、.deploy/deploy.log

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

TAG="${1:-${APP_IMAGE_TAG:-}}"
if [ -z "$TAG" ]; then
  echo "用法: $0 <image_tag>" >&2
  exit 2
fi

STATE_DIR="$ROOT_DIR/.deploy"
mkdir -p "$STATE_DIR"
# 并发发布互斥：同一时刻只允许一个发布/回滚流程修改服务
if command -v flock >/dev/null 2>&1; then
  exec 9>"$STATE_DIR/deploy.lock"
  flock 9
fi
CURRENT=""
if [ -f "$STATE_DIR/current_tag" ]; then
  CURRENT="$(cat "$STATE_DIR/current_tag" 2>/dev/null || true)"
fi
CURRENT_FP=""
if [ -f "$STATE_DIR/current_fingerprint" ]; then
  CURRENT_FP="$(cat "$STATE_DIR/current_fingerprint" 2>/dev/null || true)"
fi
FINGERPRINT="${RELEASE_FINGERPRINT:-$( { cat "$ROOT_DIR/docker-compose.yml" "$ROOT_DIR/deploy/docker/nginx.conf" "$ROOT_DIR/deploy/docker/nginx.Dockerfile" 2>/dev/null || true; } | sha256sum | cut -d' ' -f1 )}"
LOG_FILE="$STATE_DIR/deploy.log"

log() {
  echo "[deploy] $(date -Iseconds) $*"
}

wait_healthy() {
  local service="$1"
  local timeout="${2:-180}"
  local start
  start="$(date +%s)"
  while true; do
    local cid status
    cid="$(docker compose ps -q "$service" 2>/dev/null | head -1 || true)"
    if [ -n "$cid" ]; then
      status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || echo unknown)"
      if [ "$status" = "healthy" ]; then
        log "$service 健康检查通过"
        return 0
      fi
      if [ "$status" = "exited" ] || [ "$status" = "dead" ]; then
        log "$service 状态异常: $status"
        return 1
      fi
    fi
    local now
    now="$(date +%s)"
    if [ $((now - start)) -ge "$timeout" ]; then
      log "$service 等待健康超时 (${timeout}s)"
      return 1
    fi
    sleep 3
  done
}

verify_release() {
  wait_healthy app 180 || return 1
  wait_healthy nginx 90 || return 1
  # 通过 Nginx 入口验证后端与前端
  docker compose exec -T nginx wget -qO- http://127.0.0.1/agent_scope/api/health 2>/dev/null \
    | grep -q '"status":"ok"' || {
      log "Nginx 代理 /agent_scope/api/health 校验失败"
      return 1
    }
  local html
  html="$(docker compose exec -T nginx wget -qO- http://127.0.0.1/agent_scope/ 2>/dev/null | head -c 200 || true)"
  if [ -z "$html" ]; then
    log "Nginx 前端首页校验失败"
    return 1
  fi
  return 0
}

log "开始部署 tag=$TAG (当前: ${CURRENT:-none})"

# 幂等发布：同一 tag + 同一发布指纹（compose/nginx 配置）且当前服务健康时直接跳过
if [ "${FORCE_REDEPLOY:-0}" != "1" ] && [ "$CURRENT" = "$TAG" ] \
   && [ -z "$CURRENT_FP" -o "$CURRENT_FP" = "$FINGERPRINT" ]; then
  export APP_IMAGE_TAG="$TAG"
  if verify_release; then
    echo "$FINGERPRINT" > "$STATE_DIR/current_fingerprint"
    echo "$(date -Iseconds) deploy_idempotent_skip tag=$TAG" >> "$LOG_FILE"
    log "幂等发布：tag=$TAG 已是健康运行的当前版本，跳过重复发布（FORCE_REDEPLOY=1 可强制）"
    exit 0
  fi
  log "当前版本健康检查未通过，继续重新发布 tag=$TAG"
fi

export APP_IMAGE_TAG="$TAG"

if [ "${SKIP_PULL:-0}" != "1" ]; then
  log "拉取镜像 app/nginx tag=$TAG"
  if ! docker compose pull app nginx; then
    log "镜像拉取失败"
    echo "$(date -Iseconds) deploy_failed tag=$TAG reason=pull_failed" >> "$LOG_FILE"
    exit 1
  fi
fi

log "启动服务"
if docker compose up -d --no-build --remove-orphans && verify_release; then
  if [ -n "$CURRENT" ] && [ "$CURRENT" != "$TAG" ]; then
    echo "$CURRENT" > "$STATE_DIR/previous_tag"
  fi
  echo "$TAG" > "$STATE_DIR/current_tag"
  echo "$FINGERPRINT" > "$STATE_DIR/current_fingerprint"
  printf '{"tag":"%s","fingerprint":"%s","status":"success","deployed_at":"%s"}\n' \
    "$TAG" "$FINGERPRINT" "$(date -Iseconds)" > "$STATE_DIR/last_release.json"
  echo "$(date -Iseconds) deploy_success tag=$TAG" >> "$LOG_FILE"
  log "部署成功 tag=$TAG（上一版本: ${CURRENT:-none}，已记录用于回滚）"
  exit 0
fi

log "部署失败 tag=$TAG"
echo "$(date -Iseconds) deploy_failed tag=$TAG" >> "$LOG_FILE"

if [ "${SKIP_AUTO_ROLLBACK:-0}" != "1" ] && [ -n "$CURRENT" ] && [ "$CURRENT" != "$TAG" ]; then
  log "自动回滚到上一版本 tag=$CURRENT"
  export APP_IMAGE_TAG="$CURRENT"
  if docker compose up -d --no-build --remove-orphans && verify_release; then
    echo "$(date -Iseconds) auto_rollback_success tag=$CURRENT from=$TAG" >> "$LOG_FILE"
    log "自动回滚成功，已恢复到 tag=$CURRENT"
  else
    echo "$(date -Iseconds) auto_rollback_failed tag=$CURRENT from=$TAG" >> "$LOG_FILE"
    log "自动回滚失败，请人工介入"
  fi
else
  log "未自动回滚（无历史版本或已禁用）"
fi
exit 1
