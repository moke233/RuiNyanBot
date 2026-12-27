#!/usr/bin/env bash
# Pinggy free TCP tunnel -> plain http://host:port for 锐喵CQ.
# The client is a feature-phone app and does not need https, so a
# plain-http address is fine (and simpler than TLS on old devices).
#
# Why pinggy + ssh instead of ngrok: on machines whose outbound
# traffic must go through an HTTP proxy, ngrok's free tier refuses
# to run its agent through an http proxy (ERR_NGROK_9009) and the
# tunnel never comes up. ssh accepts a ProxyCommand, so we route
# `ssh -R` through connect_proxy.py (HTTP CONNECT) and it works.
# If your machine has direct outbound access you can drop the
# ProxyCommand option entirely.
#
# Modes (data/onebot_tunnel_mode.json, written by your /夺舍 开|关
# handler; see POSSESSION.md):
#   single (default): free tunnel expires after ~60 min; when ssh
#     exits, do not reconnect, do not push a new address, stop the
#     service. Forgetting to close it only exposes one round.
#   continuous: reconnect on expiry; when the address changes and
#     is verified serving, push the new address to the owner.
# The mode file is re-read every round, so switching modes takes
# effect without restarting this service.
#
# Configuration via environment:
#   ONEBOT_BASE        bridge directory (default: script's ../..)
#   ONEBOT_PORT        local backend port (default 5700)
#   ONEBOT_TOKEN_FILE  token file for verify/notify (default
#                      $ONEBOT_BASE/data/onebot_token.txt)
#   ONEBOT_NOTIFY_CMD  command that reads the new-address message on
#                      stdin and delivers it to the owner privately
#                      (e.g. your bridge's notify-owner). Unset =
#                      log only, no push.
#   ONEBOT_SERVICE     systemd service name to stop in single mode
#                      (default onebot-pinggy)
set -a
[ -f /etc/environment ] && . /etc/environment
set +a
BASE="${ONEBOT_BASE:-$(cd "$(dirname "$0")/../.." && pwd)}"
PORT="${ONEBOT_PORT:-5700}"
ADDR_FILE="$BASE/data/onebot_pinggy_addr.txt"
MODE_FILE="$BASE/data/onebot_tunnel_mode.json"
TOKEN_FILE="${ONEBOT_TOKEN_FILE:-$BASE/data/onebot_token.txt}"
LOG="$BASE/tunnel/pinggy.log"
SSH_BIN="${SSH_BIN:-ssh}"
SYSTEMCTL_BIN="${SYSTEMCTL_BIN:-systemctl}"
SERVICE="${ONEBOT_SERVICE:-onebot-pinggy}"
mkdir -p "$BASE/data" "$BASE/tunnel"

mode_field() {
  python3 - "$MODE_FILE" "$1" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    print(d.get(sys.argv[2], ""))
except Exception:
    print("")
PY
}

while true; do
  "$SSH_BIN" -tt -p 443 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/tmp/pinggy_known_hosts \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ConnectTimeout=15 \
    -o ProxyCommand="python3 $BASE/tunnel/connect_proxy.py %h %p" \
    -R0:127.0.0.1:"$PORT" tcp@free.pinggy.io 2>&1 | while IFS= read -r line; do
      echo "$line" >> "$LOG"
      addr=$(printf '%s' "$line" | grep -oE 'tcp://[A-Za-z0-9.-]+:[0-9]+' | head -n1)
      if [ -n "$addr" ]; then
        http_addr="http://${addr#tcp://}"
        prev=$(cat "$ADDR_FILE" 2>/dev/null || true)
        printf '%s' "$http_addr" > "$ADDR_FILE"
        mode=$(mode_field mode)
        suppress=$(mode_field suppress_notify_until)
        now_s=$(date +%s)
        # Only continuous mode pushes new addresses; in single mode
        # the address is handed back by the /夺舍 开 reply itself.
        # The suppress window covers a just-opened tunnel whose
        # address was already given in that reply.
        if [ "$mode" = "continuous" ] && [ -n "$prev" ] && [ "$prev" != "$http_addr" ] \
           && [ "${suppress:-0}" -lt "$now_s" ] 2>/dev/null; then
          token=$(cat "$TOKEN_FILE" 2>/dev/null || true)
          # Verify the tunnel actually serves before pushing.
          code=""
          for i in 1 2 3; do
            code=$(curl -s -m 8 -o /dev/null -w '%{http_code}' "$http_addr/get_status?access_token=$token")
            [ "$code" = "200" ] && break
            sleep 3
          done
          if [ "$code" = "200" ] && [ -n "${ONEBOT_NOTIFY_CMD:-}" ]; then
            printf '%s' "锐喵CQ 地址更新（纯 http，不用 https）：
$http_addr
access_token 不变：$token
持续模式：免费隧道约 1 小时过期，过期自动重连，地址变了我再推新的。发 /夺舍 关 停。" \
              | $ONEBOT_NOTIFY_CMD >> "$LOG" 2>&1 || true
          fi
        fi
      fi
    done
  mode=$(mode_field mode)
  if [ "$mode" != "continuous" ]; then
    echo "$(date -Is) single mode: tunnel round ended, stopping service" >> "$LOG"
    # Restart=always would resurrect us; stop ourselves explicitly.
    # --no-block avoids deadlock waiting for our own exit.
    "$SYSTEMCTL_BIN" stop --no-block "$SERVICE" 2>/dev/null || true
    exit 0
  fi
  sleep 5
done
