#!/usr/bin/env bash
# Watchdog alert -> QQ private message to owner (never group).
set -euo pipefail
detail="$(cat)"
cd "$HOME/workspace/ruinyanbot-qq"
owner="$(python3 -c "import json;print(json.load(open('config.json'))['owner_openid'])")"
node send.mjs --type c2c --target "$owner" --content "🐱 看门狗：$detail" >/dev/null
