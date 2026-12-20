#!/usr/bin/env bash
# 手动回滚脚本：回滚到指定 tag，或默认回滚到上一次成功部署的 previous_tag
#
# 用法：
#   bash deploy/scripts/rollback.sh [image_tag]
# 状态文件：.deploy/current_tag、.deploy/previous_tag（与 deploy.sh 共用）

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"
STATE_DIR="$ROOT_DIR/.deploy"

TARGET="${1:-}"
if [ -z "$TARGET" ]; then
  if [ -f "$STATE_DIR/previous_tag" ]; then
    TARGET="$(cat "$STATE_DIR/previous_tag" 2>/dev/null || true)"
  fi
fi
if [ -z "$TARGET" ]; then
  echo "[rollback] 没有可回滚的历史版本（.deploy/previous_tag 不存在），请显式传入 image_tag" >&2
  exit 2
fi

CURRENT=""
if [ -f "$STATE_DIR/current_tag" ]; then
  CURRENT="$(cat "$STATE_DIR/current_tag" 2>/dev/null || true)"
fi
echo "[rollback] 当前版本: ${CURRENT:-none}，目标版本: $TARGET"
if [ "$CURRENT" = "$TARGET" ]; then
  echo "[rollback] 目标版本已是当前版本，无需回滚"
  exit 0
fi

export APP_IMAGE_TAG="$TARGET"
# 回滚必须真正切换版本，不受幂等跳过影响
export FORCE_REDEPLOY="${FORCE_REDEPLOY:-1}"
exec bash "$ROOT_DIR/deploy/scripts/deploy.sh" "$TARGET"
