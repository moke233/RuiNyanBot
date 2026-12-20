#!/usr/bin/env python3
"""Health JSON for upstream bridge watchdog: parse service.log tail."""
import json, re
from datetime import datetime, timezone
from pathlib import Path
log = Path(__file__).parent / "service.log"
connected = False; last_alive = None
try:
    lines = log.read_text(errors="ignore").splitlines()[-400:]
except Exception:
    lines = []
for line in lines:
    m = re.match(r"(\S+) (.*)", line)
    if not m: continue
    ts, rest = m.groups()
    try: t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception: continue
    if rest.startswith(("RESUMED", "READY")): connected = True
    elif rest.startswith("disconnected"): connected = False
    if rest.startswith("alive"): last_alive = t
age = (datetime.now(timezone.utc) - last_alive).total_seconds() if last_alive else 99999
print(json.dumps({"bound": True, "gateway_connected": connected and age < 180,
                  "daemon_heartbeat_age_secs": int(age),
                  "api_base": "https://api.sgroup.qq.com"}))
