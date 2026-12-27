#!/usr/bin/env python3
"""群游戏类型定义(纯本地可用): data/group_kinds.json 按 platform:group_key 存
acg(米哈游)/wos(寒霜无尽)/mixed(兼顾)/unknown(未定,默认,不推码)。
管理员群内 /群类型 寒霜|米哈游|兼顾|未定 设置, /群类型 查看。
也可直接改配置文件: {"qq:<group_key>": "wos"}。"""
import json, os
BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.environ.get("GROUP_KINDS_PATH") or os.path.join(BASE, "data", "group_kinds.json")
ALIASES = {"acg":"acg","米哈游":"acg","原神":"acg","星铁":"acg","wos":"wos","寒霜":"wos","无尽":"wos",
 "mixed":"mixed","兼顾":"mixed","unknown":"unknown","未定":"unknown","清除":"unknown"}
LABELS = {"acg":"米哈游(acg)","wos":"寒霜/无尽(wos)","mixed":"兼顾(mixed)","unknown":"未定(unknown,不推码)"}
def load():
    try: return json.load(open(PATH, encoding="utf-8"))
    except Exception: return {}
def get(platform, group_key):
    return load().get(f"{platform}:{group_key}") or "unknown"
def set_kind(platform, group_key, kind):
    d = load(); d[f"{platform}:{group_key}"] = kind
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"; json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, PATH); os.chmod(PATH, 0o600)
def handle(ctx, arg):
    if ctx.get("group_kind") == "c2c" or not ctx.get("group_key"):
        return "私聊不用设群类型。"
    cur = ctx.get("group_kind") or get(ctx.get("platform"), ctx.get("group_key"))
    a = (arg or "").strip()
    if not a:
        return (f"本群类型：{LABELS.get(cur,cur)}。管理员可改：/群类型 米哈游|寒霜|兼顾|未定"
                "（菜单按类型显隐，兑换码推送按类型走，未定不推码）。")
    kind = ALIASES.get(a.lower())
    if not kind:
        return "没认出这个类型，写 米哈游 / 寒霜 / 兼顾 / 未定。"
    if not (ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break")):
        return "群类型只有主人/管理员能改。"
    set_kind(ctx.get("platform"), ctx.get("group_key"), kind)
    return f"本群类型已设为{LABELS[kind]}，菜单和兑换码推送按这个走。"
