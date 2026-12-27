#!/usr/bin/env bash
# 看门狗外层脚本：每分钟由 systemd timer / cron / hook 跑一次。
# bridge_watchdog.py 输出 quiet 就安静退出；输出 WAKE 说明有渠道
# 持续掉线或恢复，把说明交给 WATCHDOG_WAKE_CMD 处理（发消息、喊
# agent 等），没配就打印到 stdout 记日志。
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${WATCHDOG_CONFIG:-$DIR/watchdog_config.json}"
out="$(python3 "$DIR/bridge_watchdog.py" --config "$CONFIG")"
case "$out" in
  WAKE\ *)
    detail="${out#WAKE }"
    if [ -n "${WATCHDOG_WAKE_CMD:-}" ]; then
      printf '%s' "$detail" | bash -c "$WATCHDOG_WAKE_CMD"
    else
      echo "[watchdog] $detail"
    fi
    ;;
  *)
    : # quiet
    ;;
esac
