#!/usr/bin/env bash
# 备用巡检：每 15 分钟跑一次，防主看门狗本身停摆。
# 主看门狗每分钟写 state.json；超过 5 分钟没更新说明主看门狗
# 可能停了（timer 没了、脚本报错、机器换了），备用巡检直接跑
# 一遍主巡检兜底，并把「主看门狗停摆」一并报出来。
# 用 agent 定时任务做备用巡检的，口径示例见 README「备用巡检」。
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${WATCHDOG_CONFIG:-$DIR/watchdog_config.json}"
STATE_DIR="$(python3 -c "
import json, pathlib, sys
cfg = json.load(open(sys.argv[1]))
print(pathlib.Path(cfg.get('state_dir', '~/.local/state/bridge-watchdog')).expanduser())
" "$CONFIG")"
STATE_FILE="$STATE_DIR/state.json"
STALE_SECS="${WATCHDOG_STALE_SECS:-300}"

now="$(date +%s)"
mtime=0
[ -f "$STATE_FILE" ] && mtime="$(stat -c %Y "$STATE_FILE" 2>/dev/null || echo 0)"
if [ $((now - mtime)) -le "$STALE_SECS" ]; then
  exit 0  # 主看门狗新鲜，备用巡检安静
fi

echo "[watchdog-backup] 主看门狗状态已 $((now - mtime)) 秒未更新，兜底跑一遍巡检"
out="$(python3 "$DIR/bridge_watchdog.py" --config "$CONFIG")"
case "$out" in
  WAKE\ *)
    detail="主看门狗可能停摆（状态 $((now - mtime)) 秒未更新）。${out#WAKE }"
    if [ -n "${WATCHDOG_WAKE_CMD:-}" ]; then
      printf '%s' "$detail" | bash -c "$WATCHDOG_WAKE_CMD"
    else
      echo "[watchdog-backup] $detail"
    fi
    ;;
  *)
    echo "[watchdog-backup] 兜底巡检完成，渠道状态见 $STATE_FILE"
    ;;
esac
