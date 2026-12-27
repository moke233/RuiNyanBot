#!/usr/bin/env python3
"""状态迁移(纯本地可用, 2026-12-24):
个人: /绑定账号 生成/确认 一次性码跨平台共用钱包游戏数据(batch3_econ, /绑定 别名)。
群: 同名/相似旧群(去特殊字符空格全半角归一化模糊匹配)首次触发问确认不自动认; 没同名目标群 /群迁移 列表 选旧群;
拿不到群名靠发指令的群定位; 私信主人 /群迁移 列最近新群选目标再选旧群;
主人手动映射; 导出/导入兜底。迁移群设置(类型/推码/订阅源/群开关),
个人数据不随群合并防冒充。状态 data/migration.json(0600)。"""
import difflib, json, os, time, unicodedata
BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.environ.get("MIGRATION_PATH") or os.path.join(BASE, "data", "migration.json")
EXPORT = os.environ.get("MIGRATION_EXPORT") or os.path.join(BASE, "data", "migration_export.json")
def _p(env, *parts): return os.environ.get(env) or os.path.join(BASE, *parts)
FILES = {  # key -> (env, path) 按 platform:group_key 存的群设置
 "kinds": ("GROUP_KINDS_PATH", ("data", "group_kinds.json")),
 "push": ("CODES_PUSH_PATH", ("data", "codes_push.json")),
 "switch": ("GROUP_SWITCH_PATH", ("data", "group_switch.json")),
}
SUB = ("BATCH2_STATE", ("data", "batch2", "sub_state.json"))
def load(path=PATH):
    try: return json.load(open(path, encoding="utf-8"))
    except Exception: return {}
def save(d, path=PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"; json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, path); os.chmod(path, 0o600)
def key(ctx): return f"{ctx.get('platform') or 'qq'}:{ctx.get('group_key')}"
def gname(ctx): return str(ctx.get("group_name") or ctx.get("channel_name") or "").strip()
def is_dm(ctx): return ctx.get("group_kind") == "c2c" or not ctx.get("group_key")
def is_admin(ctx): return bool(ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break"))
def touch(ctx):
    """记录见过的群(名+最近活跃), 供同名检测/私信列表。"""
    if is_dm(ctx): return
    d = load(); g = d.setdefault("groups", {}).setdefault(key(ctx), {})
    if gname(ctx): g["name"] = gname(ctx)
    g["platform"] = ctx.get("platform") or "qq"; g["group_key"] = ctx.get("group_key")
    g["last_seen"] = int(time.time()); save(d)
def _settings_keys():
    ks = set()
    for env, parts in FILES.values(): ks |= set(load(_p(env, *parts)))
    return ks
def known_groups():
    d = load(); out = dict(d.get("groups") or {})
    for k in _settings_keys():
        out.setdefault(k, {"platform": k.split(":",1)[0], "group_key": k.split(":",1)[1]})
    # 路由配置里的群名(旧配置)
    try:
        for g in load(_p("CODES_ROUTING_PATH","data","codes_routing.json")).get("groups",[]):
            gid = g.get("group_openid") or g.get("channel_id")
            plat = "qq" if g.get("channel")=="qq" else "dc"
            if gid and g.get("name"):
                out.setdefault(f"{plat}:{gid}", {"name": g["name"], "platform": plat, "group_key": gid})
    except Exception: pass
    return out
def has_settings(k): return k in _settings_keys()
def norm_name(name):
    """群名归一化: 全半角(NFKC)/大小写统一, 去空格与特殊字符标点符号, 只留文字数字。"""
    t = unicodedata.normalize("NFKC", str(name or "")).casefold()
    return "".join(ch for ch in t if ch.isalnum())
def _similar(a, b):
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb: return 0.0
    if na == nb: return 1.0
    if min(len(na), len(nb)) >= 4 and (na in nb or nb in na): return 0.9
    return difflib.SequenceMatcher(None, na, nb).ratio()
def same_name_old(ctx):
    """同名/相似旧群(模糊匹配只提示确认, 不自动认): 精确>归一化相同>相似度>=0.85。"""
    name = gname(ctx)
    if not name or is_dm(ctx): return []
    d = load()
    if key(ctx) in (d.get("migrated") or {}) or key(ctx) in (d.get("declined") or {}): return []
    if has_settings(key(ctx)): return []
    scored = []
    for k, g in known_groups().items():
        if k == key(ctx) or not has_settings(k): continue
        old = g.get("name") or ""
        if old == name: scored.append((2.0, k))
        else:
            r = _similar(name, old)
            if r >= 0.85: scored.append((r, k))
    return [k for _, k in sorted(scored, reverse=True)]
def prompt(ctx):
    """首次触发同名检测: 有待确认迁移返回提示文案, 否则 None。"""
    olds = same_name_old(ctx)
    if not olds: return None
    kg = known_groups()
    if len(olds) == 1 and (kg.get(olds[0], {}).get("name") or "") != gname(ctx):
        head = f"检测到相似旧群「{kg[olds[0]].get('name')}」（本群「{gname(ctx)}」），是同一个群换端吗？"
    elif len(olds) > 1:
        head = f"检测到 {len(olds)} 个同名/相似旧群，要迁移旧设置吗？"
    else:
        head = f"检测到同名旧群「{gname(ctx)}」，要迁移旧设置吗？"
    return (head + "管理员回复 /群迁移 确认 带过来（群类型/推码/订阅/开关），"
            "不用就 /群迁移 拒绝。个人数据不随群合并，各自 /绑定账号 绑定。")
def migrate(old, new):
    moved = []
    for env, parts in FILES.values():
        path = _p(env, *parts); d = load(path)
        if old in d: d[new] = d.pop(old); save(d, path); moved.append(env)
    # 订阅源作用域 old group_key -> new
    sp = _p(*SUB); st = load(sp); ogk, ngk = old.split(":",1)[1], new.split(":",1)[1]
    changed = False
    for src in (st.get("sources") or {}).values() if isinstance(st.get("sources"), dict) else []:
        sc = src.get("scope") or {}
        if sc.get("group_key") == ogk:
            sc["group_key"] = ngk; changed = True
    if ogk in (st.get("groups") or {}):
        st["groups"][ngk] = st["groups"].pop(ogk); changed = True
    if changed: save(st, sp); moved.append("订阅源")
    d = load(); d.setdefault("migrated", {})[new] = {"from": old, "at": int(time.time())}
    save(d)
    return moved
def _list_text(items, title):
    lines = [title]
    for i, (k, g) in enumerate(items, 1):
        lines.append(f"{i}. {g.get('name') or '(无群名)'}（{g.get('platform') or k.split(':')[0]}）")
    return "\n".join(lines)
def _old_candidates(exclude=None):
    return [(k, g) for k, g in sorted(known_groups().items(),
            key=lambda kv: -(kv[1].get("last_seen") or 0))
            if k != exclude and has_settings(k) and k not in (load().get('migrated') or {})]
def _pick(items, token):
    token = token.strip()
    if token.isdigit() and 1 <= int(token) <= len(items): return items[int(token)-1][0]
    hits = [k for k, g in items if (g.get("name") or "") == token]
    if len(hits) == 1: return hits[0]
    fuzzy = [k for k, g in items if _similar(token, g.get("name") or "") >= 0.85]
    return fuzzy[0] if len(fuzzy) == 1 else None
def handle(ctx, arg):
    touch(ctx)
    a = (arg or "").strip(); parts = a.split(None, 1)
    head = parts[0] if parts else ""; rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("导出", "export"):
        if not ctx.get("is_owner") and not ctx.get("rule_break"):
            return "导出只有主人能做。"
        data = {name: load(_p(env, *parts)) for name, (env, parts) in FILES.items()}
        data["groups"] = load().get("groups") or {}
        save(data, EXPORT)
        return ("已导出群设置到 data/migration_export.json（不含凭证/个人数据）。"
                "新端把文件放回 data/ 后私信 /群迁移 导入 确认。")
    if head in ("导入", "import"):
        if not ctx.get("is_owner") and not ctx.get("rule_break"):
            return "导入只有主人能做。"
        if rest != "确认":
            return "导入会覆盖同名群设置，确认就发 /群迁移 导入 确认。"
        data = load(EXPORT)
        if not data: return "没找到 data/migration_export.json，先在旧端 /群迁移 导出。"
        for name, (env, parts) in FILES.items():
            if isinstance(data.get(name), dict):
                cur = load(_p(env, *parts)); cur.update(data[name]); save(cur, _p(env, *parts))
        return "导入好了，群设置已恢复；个人数据各自 /绑定账号 绑定，不随群合并。"
    if is_dm(ctx):
        if not ctx.get("is_owner") and not ctx.get("rule_break"):
            return "私信迁移只有主人能做；群里管理员可 /群迁移 列表。"
        d = load(); flow = d.setdefault("dm_flow", {})
        uid = str(ctx.get("uid") or "owner")
        if head in ("", "列表", "list"):
            recent = [(k, g) for k, g in sorted(known_groups().items(),
                      key=lambda kv: -(kv[1].get("last_seen") or 0))][:10]
            flow[uid] = {"step": "target", "items": [k for k, _ in recent]}; save(d)
            return _list_text(recent, "最近出现的新群，回复 /群迁移 <序号> 选目标群：") \
                if recent else "还没见过新群，先去目标群发一条指令再来。"
        if head.isdigit() or head:
            st = flow.get(uid) or {}
            items = [(k, known_groups().get(k) or {}) for k in st.get("items") or []]
            picked = _pick(items, a)
            if not picked:
                return "没对上，先 /群迁移 列表 再按序号选。"
            if st.get("step") == "target":
                olds = _old_candidates(exclude=picked)
                flow[uid] = {"step": "old", "target": picked,
                             "items": [k for k, _ in olds]}; save(d)
                return _list_text(olds, "选要继承的旧群，回复 /群迁移 <序号>：") \
                    if olds else "没有带设置的旧群可迁移。"
            if st.get("step") == "old":
                moved = migrate(picked, st["target"]); flow.pop(uid, None); save(d)
                return f"迁移好了，群设置带过来了（{len(moved)} 项）。个人数据各自绑定，不随群合并。"
        return "用法：/群迁移 列表（私信选目标群再选旧群）｜导出｜导入 确认"
    # 群内
    if head in ("确认", "confirm"):
        if not is_admin(ctx): return "迁移确认只有主人/管理员能做。"
        olds = same_name_old(ctx)
        if not olds: return "没有待确认的同名旧群；没同名就 /群迁移 列表 选。"
        if len(olds) > 1:
            return _list_text([(k, known_groups()[k]) for k in olds],
                              "同名旧群有多个，管理员发 /群迁移 映射 <序号> 选：")
        migrate(olds[0], key(ctx))
        return "迁移好了，群类型/推码/订阅/开关都带过来了。个人数据各自 /绑定账号 绑定。"
    if head in ("拒绝", "decline", "不用"):
        if not is_admin(ctx): return "只有主人/管理员能拒绝迁移。"
        d = load(); d.setdefault("declined", {})[key(ctx)] = int(time.time()); save(d)
        return "好，不迁移旧设置，之后不再问。"
    if head in ("列表", "list", ""):
        olds = _old_candidates(exclude=key(ctx))
        if not olds: return "没有带设置的旧群可迁移。"
        return _list_text(olds, "旧群列表，管理员发 /群迁移 映射 <序号或旧群名> 迁移到本群：")
    if head in ("映射", "map"):
        if not is_admin(ctx): return "手动映射只有主人/管理员能做。"
        olds = _old_candidates(exclude=key(ctx))
        picked = _pick(olds, rest)
        if not picked:
            return _list_text(olds, "没对上那个旧群，按序号选：/群迁移 映射 <序号>")
        migrate(picked, key(ctx))
        return "映射迁移好了，群设置带过来了。个人数据各自绑定，不随群合并。"
    return "用法：/群迁移 列表｜确认｜拒绝｜映射 <序号或旧群名>"
