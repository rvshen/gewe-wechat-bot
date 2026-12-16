#!/usr/bin/env bash
# 线上部署（在 VPS 上跑）：跑单测 → 备份当前线上源码 → 同步新源码 → 重启 → 健康检查 → 失败自动回滚。
# 用法：
#   bash deploy/deploy.sh                 # 用脚本所在仓库作为新代码来源
#   SRC=/path/to/new APP=/opt/gewe-wechat-bot SERVICE=gewebot bash deploy/deploy.sh
#   SKIP_TESTS=1 bash deploy/deploy.sh    # 紧急跳过单测（不建议）
# 不会覆盖线上 .venv / data / bot.env / backups / .git（排除在外）。
set -euo pipefail

SRC="${SRC:-$(cd "$(dirname "$0")/.." && pwd)}"
APP="${APP:-/opt/gewe-wechat-bot}"
SERVICE="${SERVICE:-gewebot}"
SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"
PY="${PY:-$APP/.venv/bin/python}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8787/healthz}"
TS="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$APP/backups"
BACKUP_TAR="$BACKUP_DIR/deploy-$TS.tar.gz"
TAR_EX=(--exclude=./.venv --exclude=./data --exclude=./backups --exclude=./.git
        --exclude='./__pycache__' --exclude='*/__pycache__' --exclude='*.pyc'
        --exclude=./bot.env --exclude='./*.env' --exclude='./*.log')
RSYNC_EX=(--exclude=.venv --exclude=data --exclude=backups --exclude=.git --exclude=__pycache__
          --exclude='*.pyc' --exclude=bot.env --exclude='*.env' --exclude='*.log')

log() { printf '[deploy %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
health_ok() {
  "$PY" - "$HEALTH_URL" <<'EOF'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=5) as r:
        sys.exit(0 if json.loads(r.read().decode()).get("ok") is True else 1)
except Exception:
    sys.exit(1)
EOF
}

log "1/5 跑单测（SRC=$SRC）"
if [ "${SKIP_TESTS:-0}" = "1" ]; then log "  已跳过（SKIP_TESTS=1）";
else (cd "$SRC" && PY="$PY" bash tests/run_all.sh); fi

log "2/5 备份当前线上源码 → $BACKUP_TAR"
mkdir -p "$BACKUP_DIR"
tar -czf "$BACKUP_TAR" -C "$APP" "${TAR_EX[@]}" .

log "3/5 同步新源码 → $APP"
if command -v rsync >/dev/null 2>&1; then
  rsync -a "$SRC"/ "$APP"/ "${RSYNC_EX[@]}"
else
  tar -C "$SRC" "${TAR_EX[@]}" -cf - . | tar -C "$APP" -xf -
fi
if [ "${INSTALL_DEPS:-0}" = "1" ]; then log "  安装依赖"; "$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"; fi

log "4/5 重启服务 $SERVICE"
$SUDO systemctl restart "$SERVICE"
for i in 1 2 3 4 5 6; do sleep 2; if health_ok; then break; fi; if [ "$i" = 6 ]; then
  log "健康检查失败，自动回滚到 $BACKUP_TAR"
  tar -xzf "$BACKUP_TAR" -C "$APP"
  $SUDO systemctl restart "$SERVICE"
  sleep 3
  if health_ok; then log "已回滚，线上恢复（版本 = 部署前）"; else log "回滚后健康检查仍失败，请立刻 SSH 排查"; fi
  exit 1
fi; done

log "5/5 完成：线上健康，备份保留在 $BACKUP_TAR"
