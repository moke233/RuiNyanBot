#!/usr/bin/env python3
"""Latest codes for a group, reusing codes_watch routing+state
(data/codes_routing.json, data/codes_state.json; data dir overridable
via CODES_WATCH_DATA_DIR).
Usage: codes_latest.py <group_openid|group_id|all> [game]

Routing entries match on group_openid (QQ official, channel="qq"),
group_id (generic platforms) or channel_id (Discord). Unknown group
defaults to genshin+starrail (project rule: groups unrelated to
hanshuang/wujin use that set unless specially configured; whether
codes are actively pushed is codes_watch's side, not this lookup).
Missing routing/state files read as empty (no codes), never crash.
No source-trust filter: codes_watch already vets before pushing,
and filtering here hid still-valid codes from /兑换码 replies.
"""
import json, os, sys, time, datetime
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("CODES_WATCH_DATA_DIR") or os.path.join(BASE, "data")


def _load(name, default):
    try:
        return json.load(open(os.path.join(DATA, name), encoding="utf-8"))
    except Exception:
        return default


routing = _load("codes_routing.json", {"groups": []})
state = _load("codes_state.json", {"pushed": {}})
NAMES = {"genshin": "原神", "starrail": "崩坏：星穹铁道",
         "wujin": "无尽冬日", "hanshuang": "寒霜启示录", "zzz": "绝区零", "bh3": "崩坏三"}
target = sys.argv[1] if len(sys.argv) > 1 else "all"
only = sys.argv[2] if len(sys.argv) > 2 else None
games = None
if target != "all":
    for g in routing.get("groups", []) or []:
        ids = {str(g.get(k)) for k in ("group_openid", "group_id",
                                        "channel_id") if g.get(k)}
        if target in ids:
            games = list(g.get("games") or []); break
    if games is None:
        games = ["genshin", "starrail"]  # 新群默认套, 不主动推只影响推送侧
else:
    games = ["genshin", "starrail", "zzz", "bh3", "wujin", "hanshuang"]
if only:
    if only not in NAMES:
        print(json.dumps({"__bad_game__": only}, ensure_ascii=False)); sys.exit(0)
    games = [only]
now = time.time(); today = datetime.date.today().isoformat()
out = {}
for game in games:
    rows = []; seen = set()
    for rec in (state.get("pushed", {}) or {}).values():
        if rec.get("game") != game: continue
        if rec.get("status") not in ("pushed", "active", "pushed_preview"): continue
        code = rec.get("code_raw")
        if not code or code in seen: continue
        exp = rec.get("expiry")
        if exp and exp < today: continue
        seen_at = rec.get("last_seen_at") or rec.get("at") or 0
        if now - seen_at > 7 * 86400: continue
        seen.add(code)
        rows.append({"code": code, "expiry": exp, "channel": rec.get("channel"),
                     "last_seen": datetime.datetime.fromtimestamp(seen_at).strftime("%m-%d %H:%M")})
    rows.sort(key=lambda r: r["last_seen"], reverse=True)
    out[NAMES[game]] = rows[:6]
print(json.dumps(out, ensure_ascii=False, indent=1))
