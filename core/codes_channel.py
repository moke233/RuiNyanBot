#!/usr/bin/env python3
"""Discord 推码指定子频道(纯本地可用): 服务器共用群类型/推码配置,
频道单独开关(/群开关), 兑换码只进指定频道。
管理员在目标频道发 /推码频道 设为推码频道 指定, /推码频道 查看,
/推码频道 取消 恢复按路由各频道推。存 data/codes_channel.json:
{"dc:<guild_id>": "<channel_id>"}。没指定=原路由行为不变。"""
import json, os
BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.environ.get("CODES_CHANNEL_PATH") or os.path.join(BASE, "data", "codes_channel.json")
CMDS = ("推码频道", "推碼頻道", "コード配信チャンネル", "codechannel", "code-channel")
SET_WORDS = ("设为推码频道", "设为", "设置", "設為推碼頻道", "設為", "設定",
             "ここに配信", "set", "on", "开", "開")
CLEAR_WORDS = ("取消", "清除", "解除", "off", "关", "關", "clear")

def load():
    try: return json.load(open(PATH, encoding="utf-8"))
    except Exception: return {}

def _save(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, PATH); os.chmod(PATH, 0o600)

def _channel_guild():
    for p in (os.environ.get("CHANNEL_GUILD_PATH"),
              os.path.join(os.path.dirname(BASE), "discord-bridge", "data", "channel_guild.json"),
              os.path.join(BASE, "data", "channel_guild.json")):
        if p:
            try: return json.load(open(p, encoding="utf-8"))
            except Exception: pass
    return {}

def guild_of(channel_id):
    if not channel_id: return None
    v = _channel_guild().get(str(channel_id))
    return str(v) if v else None

def designated(guild_id):
    if not guild_id: return None
    v = load().get(f"dc:{guild_id}")
    return str(v) if v else None

def set_designated(guild_id, channel_id):
    d = load()
    if channel_id: d[f"dc:{guild_id}"] = str(channel_id)
    else: d.pop(f"dc:{guild_id}", None)
    _save(d)

def remap_targets(targets):
    """推码目标收敛: 同 guild 有指定频道时, Discord 目标全改到指定频道并去重;
    指定频道群开关关了就不推。非 Discord 目标原样。"""
    out, seen_dc = [], {}
    for g in targets:
        if g.get("channel") != "discord":
            out.append(g); continue
        cid = str(g.get("channel_id") or "")
        des = designated(g.get("guild_id") or guild_of(cid))
        if des:
            try:
                import group_switch as _gs
                if not _gs.is_enabled("dc", f"dc:{des}"):
                    continue
            except Exception:
                pass
            g = dict(g); g["channel_id"] = des; cid = des
        if cid in seen_dc:
            prev = seen_dc[cid]
            for gm in g.get("games", []):
                if gm not in prev.setdefault("games", []):
                    prev["games"].append(gm)
            continue
        seen_dc[cid] = g; out.append(g)
    return out

def handle(ctx, arg):
    if ctx.get("platform") not in ("dc", "discord"):
        return "推码频道是 Discord 用的：在目标频道发 /推码频道 设为推码频道。"
    gk = str(ctx.get("group_key") or "")
    cid = str(ctx.get("channel_id") or (gk[3:] if gk.startswith("dc:") else gk))
    if ctx.get("group_kind") == "c2c" or not cid:
        return "推码频道在服务器频道里设。"
    guild = ctx.get("guild_id") or guild_of(cid)
    if not guild:
        return "没认出这个频道属于哪个服务器，先在频道里发一条普通消息再试。"
    cur = designated(guild)
    a = (arg or "").strip()
    if not a:
        if cur == cid:
            return "本频道就是推码频道：本服务器兑换码只推这里。管理员取消：/推码频道 取消"
        if cur:
            return ("本服务器推码频道已指定为其他频道，兑换码只推那边。"
                    "管理员改到本频道：/推码频道 设为推码频道")
        return ("本服务器还没指定推码频道，兑换码按路由各频道推。"
                "管理员指定本频道：/推码频道 设为推码频道")
    if a.lower() not in SET_WORDS and a.lower() not in CLEAR_WORDS:
        return "写法：/推码频道 设为推码频道｜取消（无参查看）"
    if not (ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break")):
        return "推码频道只有主人/管理员能改。"
    if a.lower() in CLEAR_WORDS:
        set_designated(guild, None)
        return "已取消指定推码频道，兑换码恢复按路由各频道推。"
    set_designated(guild, cid)
    return "本频道已设为推码频道：本服务器兑换码只推这里，其他频道不推码。"
