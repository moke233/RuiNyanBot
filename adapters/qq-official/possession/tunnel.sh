#!/usr/bin/env bash
# Possession tunnel via pinggy free ssh through HTTP CONNECT proxy.
set -uo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDF="$DIR/tunnel.pid" ADDRF="$DIR/tunnel.addr" LOGF="$DIR/tunnel.log" MODEF="$DIR/tunnel.mode"
arg="${1:-状态}"
running() { [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; }
start_ssh() {
  : > "$LOGF"
  nohup ssh -tt -p 443 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/tmp/pinggy_known_hosts \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ConnectTimeout=15 \
    -o ProxyCommand="python3 $DIR/connect_proxy.py %h %p" \
    -R0:127.0.0.1:5700 tcp@free.pinggy.io >>"$LOGF" 2>&1 &
  echo $! > "$PIDF"
  local addr=""
  for i in $(seq 1 40); do
    addr="$(grep -oE 'tcp://[A-Za-z0-9.-]+:[0-9]+' "$LOGF" | tail -1)"
    [ -n "$addr" ] && break; sleep 1
  done
  [ -z "$addr" ] && return 1
  echo "${addr#tcp://}" > "$ADDRF"
}
case "$arg" in
  开*)
    systemctl start ruinyan-possession.service 2>/dev/null || true
    if running && [ -f "$ADDRF" ]; then
      echo "夺舍隧道已开"
    else
      if ! start_ssh; then echo "隧道没开起来，看日志 possession/tunnel.log"; exit 1; fi
      echo "夺舍已开"
    fi
    if [[ "$arg" == *持续* ]]; then echo continuous > "$MODEF"; echo "持续模式：约1小时过期自动重连，地址变了私聊推你。发 /夺舍 关 停。"
    else echo single > "$MODEF"; echo "单次模式：约1小时过期自动关。"; fi
    echo "锐喵CQ 地址填：$(cat "$ADDRF")"
    echo "口令填：$(cat "$DIR/token.txt")"
    echo "勾上「记住 access-token」和「接收群消息」，点登录。"
    ;;
  关)
    if running; then kill "$(cat "$PIDF")" 2>/dev/null; rm -f "$PIDF" "$ADDRF"; echo "夺舍隧道已关"; else echo "夺舍隧道本来就没开"; fi
    ;;
  *)
    if running && [ -f "$ADDRF" ]; then echo "夺舍隧道开着：地址 $(cat "$ADDRF") 口令 $(cat "$DIR/token.txt")"
    else echo "夺舍隧道关着。发 /夺舍 开 打开（单次约1小时），/夺舍 开 持续 常开，/夺舍 关 关闭。"; fi
    ;;
esac
