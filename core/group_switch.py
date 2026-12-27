#!/usr/bin/env python3
"""群/频道总开关(纯本地可用): data/group_switch.json 按 platform:group_key 存
false=关(不回复不推码, 只认 /群开关 开回来), 没记录=开。
管理员群内 /群开关 开|关 设置, /群开关 查看。QQ/TG/DC 三桥同口径。"""
import json, os
BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.environ.get("GROUP_SWITCH_PATH") or os.path.join(BASE, "data", "group_switch.json")
ALIASES = {"开": True, "開啟": True, "开启": True, "on": True, "オン": True,
           "关": False, "關": False, "关闭": False, "關閉": False, "off": False, "オフ": False}
CMDS = ("群开关", "群開關", "グループスイッチ", "groupswitch", "group-switch")
def load():
    try: return json.load(open(PATH, encoding="utf-8"))
    except Exception: return {}
def is_enabled(platform, group_key):
    if not group_key: return True
    return load().get(f"{platform}:{group_key}") is not False
def set_enabled(platform, group_key, on):
    d = load(); key = f"{platform}:{group_key}"
    if on: d.pop(key, None)
    else: d[key] = False
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"; json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, PATH); os.chmod(PATH, 0o600)
def handle(ctx, arg):
    if ctx.get("group_kind") == "c2c" or not ctx.get("group_key"):
        return "群开关在群里设。"
    platform, gk = ctx.get("platform"), ctx.get("group_key")
    a = (arg or "").strip()
    if not a:
        on = is_enabled(platform, gk)
        return (f"本群锐喵：{'开' if on else '关'}。管理员改：/群开关 开|关"
                "（关了不回复不推码，只认开关命令开回来）。")
    if a.lower() not in ALIASES:
        return "写法：/群开关 开|关"
    if not (ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break")):
        return "群开关只有主人/管理员能改。"
    on = ALIASES[a.lower()]
    set_enabled(platform, gk, on)
    return ("本群锐喵已开，正常回复和推码。" if on else
            "本群锐喵已关，不回复不推码。管理员发 /群开关 开 恢复。")
