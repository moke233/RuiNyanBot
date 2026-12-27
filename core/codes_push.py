#!/usr/bin/env python3
"""兑换码按游戏推码开关(纯本地可用): 群类型定默认, 单款开关覆盖。
管理员群内 /推码 查看六款状态, /推码 原神 开|关|默认 设置。
覆盖存 data/codes_push.json: {"qq:<group_key>": {"genshin": true}}。
默认: acg=米哈游四款, wos=寒霜+无尽, mixed=六款, unknown=不推。
已有路由配置(codes_routing.json)的群以路由 games/no_push 为默认,
单款开关覆盖之; 不在路由里的 QQ/Discord 群按群类型默认合成目标。"""
import json, os
BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.environ.get("CODES_PUSH_PATH") or os.path.join(BASE, "data", "codes_push.json")
GAMES = ["genshin", "starrail", "zzz", "bh3", "hanshuang", "wujin"]
NAMES = {"genshin": "原神", "starrail": "星铁", "zzz": "绝区零",
         "bh3": "崩坏三", "hanshuang": "寒霜", "wujin": "无尽"}
ALIASES = {"原神": "genshin", "genshin": "genshin", "星铁": "starrail",
           "星穹铁道": "starrail", "starrail": "starrail", "绝区零": "zzz",
           "zzz": "zzz", "崩坏三": "bh3", "崩三": "bh3", "bh3": "bh3",
           "寒霜": "hanshuang", "寒霜启示录": "hanshuang", "hanshuang": "hanshuang",
           "无尽": "wujin", "无尽冬日": "wujin", "wujin": "wujin"}
KIND_DEFAULT = {"acg": ["genshin", "starrail", "zzz", "bh3"],
                "wos": ["hanshuang", "wujin"], "mixed": GAMES, "unknown": []}

def load():
    try: return json.load(open(PATH, encoding="utf-8"))
    except Exception: return {}

def _save(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, PATH); os.chmod(PATH, 0o600)

def override(platform, group_key, game):
    """单款覆盖: True/False, 没设返回 None。"""
    v = load().get(f"{platform}:{group_key}", {}).get(game)
    return v if isinstance(v, bool) else None

def effective(platform, group_key, game, kind="unknown", routed=None):
    """routed: 路由配置默认(True/False), None 表示不在路由里按群类型默认。"""
    ov = override(platform, group_key, game)
    if ov is not None: return ov
    if routed is not None: return routed
    return game in KIND_DEFAULT.get(kind, [])

def synth_targets(game, routed_keys):
    """不在路由配置里、但群类型默认或单款开关打开的 QQ/Discord 群目标。
    routed_keys: {(channel, id)} 已在路由里的, 跳过防重复。"""
    out = []
    try:
        import group_kind
        kinds = group_kind.load()
    except Exception:
        kinds = {}
    keys = set(kinds) | set(load())
    for key in keys:
        platform, _, gk = key.partition(":")
        if platform == "qq":
            channel, tid = "qq", gk
        elif platform in ("dc", "discord"):
            channel, tid = "discord", gk[3:] if gk.startswith("dc:") else gk
        else:
            continue
        if not tid or (channel, tid) in routed_keys: continue
        if effective(platform, gk, game, kinds.get(key, "unknown")):
            t = {"channel": channel, "games": [game], "name": ""}
            t["group_openid" if channel == "qq" else "channel_id"] = tid
            out.append(t)
    return out

def _routed_games(platform, gk):
    """本群在路由配置里的默认推码游戏集; 不在路由返回 None。"""
    try:
        groups = json.load(open(os.path.join(BASE, "data", "codes_routing.json"),
                                encoding="utf-8")).get("groups", [])
    except Exception:
        return None
    for g in groups:
        if platform == "qq" and g.get("channel") == "qq" and g.get("group_openid") == gk:
            return [] if g.get("no_push") else g.get("games", [])
        if platform in ("dc", "discord") and g.get("channel") == "discord" and \
                g.get("channel_id") == (gk[3:] if gk.startswith("dc:") else gk):
            return [] if g.get("no_push") else g.get("games", [])
    return None

def handle(ctx, arg):
    if ctx.get("group_kind") == "c2c" or not ctx.get("group_key"):
        return "推码开关在群里设。"
    platform, gk = ctx.get("platform"), ctx.get("group_key")
    kind = ctx.get("group_kind") or "unknown"
    parts = (arg or "").strip().split()
    if not parts:
        routed = _routed_games(platform, gk)
        lines = []
        for g in GAMES:
            ov = override(platform, gk, g)
            on = effective(platform, gk, g, kind,
                           None if routed is None else g in routed)
            src = "单款开关" if ov is not None else ("路由默认" if routed is not None else "群类型默认")
            lines.append(f"{NAMES[g]}：{'开' if on else '关'}（{src}）")
        return ("本群推码：\n" + "\n".join(lines) +
                "\n管理员改：/推码 原神 开|关|默认（六款：原神/星铁/绝区零/崩坏三/寒霜/无尽）")
    game = ALIASES.get(parts[0].lower())
    if not game or len(parts) < 2 or parts[1] not in ("开", "关", "默认", "on", "off", "auto"):
        return "写法：/推码 原神 开|关|默认（游戏：原神/星铁/绝区零/崩坏三/寒霜/无尽）"
    if not (ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break")):
        return "推码开关只有主人/管理员能改。"
    d = load(); key = f"{platform}:{gk}"
    if parts[1] in ("默认", "auto"):
        d.get(key, {}).pop(game, None)
        if not d.get(key): d.pop(key, None)
        _save(d)
        routed = _routed_games(platform, gk)
        on = (game in routed) if routed is not None else game in KIND_DEFAULT.get(kind, [])
        return f"{NAMES[game]}推码已恢复群类型默认（当前{'开' if on else '关'}）。"
    on = parts[1] in ("开", "on")
    d.setdefault(key, {})[game] = on
    _save(d)
    return f"本群{NAMES[game]}兑换码推送已{'开' if on else '关'}。"
