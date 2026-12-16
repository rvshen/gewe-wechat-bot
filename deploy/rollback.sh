#!/usr/bin/env bash
# 手动回滚到某次部署备份。
# 用法：bash deploy/rollback.sh [备份包路径]   （不给路径则取 backups/ 下最新的 deploy-*.tar.gz）
set -euo pipefail

APP="${APP:-/opt/gewe-wechat-bot}"
SERVICE="${SERVICE:-gewebot}"
SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8787/healthz}"
TAR="${1:-$(ls -1t "$APP"/backups/deploy-*.tar.gz | head -1)}"

[ -f "$TAR" ] || { echo "找不到备份包：$TAR" >&2; exit 1; }
echo "回滚到 $TAR"
tar -xzf "$TAR" -C "$APP"
$SUDO systemctl restart "$SERVICE"
sleep 3
if curl -fsS "$HEALTH_URL" >/dev/null; then echo "回滚完成：服务已恢复"; else
  echo "回滚后健康检查失败，请立刻排查 systemctl status $SERVICE / data/callback_server.log" >&2; exit 1; fi
