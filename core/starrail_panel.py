#!/usr/bin/env python3
"""Honkai: Star Rail showcase panel lookup by UID for QQ bot 锐喵.

Data: Enka.Network public HSR API (https://enka.network/api/hsr/uid/<uid>).
Only the public in-game showcase is read; no login/cookie involved.
Reference data: EnkaNetwork/API-docs store/hsr (avatar/light-cone base stats,
relic sets, icons) and Mar-7th/StarRailRes index_new/cn (Chinese names,
skill-tree trace properties). Panel stats are computed locally from base
stats + light cone + relic props + set bonuses + unlocked trace nodes,
since the Enka payload only carries raw props. Conditional effects
(light-cone passives with triggers, eidolon effects, in-battle buffs)
are not included, so numbers can differ slightly from in-game.

Usage:
  starrail_panel.py <uid>              overview of showcase characters (text)
  starrail_panel.py <uid> <角色名>      one character: text + rendered card image
Output: one JSON object {ok, text, image_path?, characters?, source}
        or {ok:false, error}
"""
import json, os, sys, time, urllib.request, urllib.error
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
CACHE = os.path.join(BASE, "data", "starrail")
os.makedirs(CACHE, exist_ok=True)
UA = {"User-Agent": "RuiMiaoQQBot/1.0 (personal QQ bot; starrail panel lookup)"}

ELEM_ZH = {"Physical": "物理", "Fire": "火", "Ice": "冰", "Thunder": "雷",
           "Wind": "风", "Quantum": "量子", "Imaginary": "虚数"}
PATH_ZH = {"Warrior": "毁灭", "Rogue": "巡猎", "Mage": "智识", "Shaman": "同谐",
           "Warlock": "虚无", "Knight": "存护", "Priest": "丰饶", "Memory": "记忆",
           "Elation": "欢愉"}
SLOT_ZH = {1: "头部", 2: "手部", 3: "躯干", 4: "脚部", 5: "位面球", 6: "连结绳"}
PROP_ZH = {
    "HPDelta": "生命值", "AttackDelta": "攻击力", "DefenceDelta": "防御力",
    "HPAddedRatio": "生命值%", "AttackAddedRatio": "攻击力%",
    "DefenceAddedRatio": "防御力%", "SpeedDelta": "速度",
    "SpeedAddedRatio": "速度%", "CriticalChance": "暴击率",
    "CriticalChanceBase": "暴击率", "CriticalDamage": "暴击伤害",
    "CriticalDamageBase": "暴击伤害", "BreakDamageAddedRatio": "击破特攻",
    "SPRatioBase": "能量回复效率", "HealRatioBase": "治疗量加成",
    "StatusProbability": "效果命中", "StatusProbabilityBase": "效果命中",
    "StatusResistance": "效果抵抗", "StatusResistanceBase": "效果抵抗",
    "PhysicalAddedRatio": "物理属性伤害提高", "FireAddedRatio": "火属性伤害提高",
    "IceAddedRatio": "冰属性伤害提高", "ThunderAddedRatio": "雷属性伤害提高",
    "WindAddedRatio": "风属性伤害提高", "QuantumAddedRatio": "量子属性伤害提高",
    "ImaginaryAddedRatio": "虚数属性伤害提高",
    "AllDamageTypeAddedRatio": "全属性伤害提高",
}
FLAT_PROPS = {"HPDelta", "AttackDelta", "DefenceDelta", "SpeedDelta"}


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def cached_json(name, url, max_age=7 * 86400):
    path = os.path.join(CACHE, name)
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    data = json.loads(fetch(url))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


ENKA_STORE = "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/hsr"
SRRES = "https://raw.githubusercontent.com/Mar-7th/StarRailRes/master/index_new/cn"


def ref_data():
    avatars = cached_json("enka-avatars.json", f"{ENKA_STORE}/avatars.json")
    weapons = cached_json("enka-weapons.json", f"{ENKA_STORE}/weapons.json")
    relics = cached_json("enka-relics.json", f"{ENKA_STORE}/relics.json")
    names = {}
    for key, fname in (("characters", "characters"), ("light_cones", "light_cones"),
                       ("relics", "relics"), ("relic_sets", "relic_sets")):
        try:
            names[key] = cached_json(f"srres-{fname}.json", f"{SRRES}/{fname}.json")
        except Exception:
            names[key] = {}
    try:
        names["skill_trees"] = cached_json("srres-character_skill_trees.json",
                                           f"{SRRES}/character_skill_trees.json")
    except Exception:
        names["skill_trees"] = {}
    return avatars, weapons, relics, names


def fetch_panel(uid):
    cache_path = os.path.join(CACHE, f"uid-{uid}.json")
    cached = None
    if os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as f:
                cached = json.load(f)
        except Exception:
            cached = None
    if cached and time.time() - cached.get("_fetched_at", 0) < max(60, cached.get("ttl", 60)):
        return cached, "enka"
    try:
        data = json.loads(fetch(f"https://enka.network/api/hsr/uid/{uid}"))
    except Exception:
        if cached:
            when = time.strftime("%m-%d %H:%M", time.localtime(cached.get("_fetched_at", 0)))
            return cached, f"enka(旧缓存，{when}的数据)"
        raise
    if "detailInfo" not in data:
        raise RuntimeError("no detailInfo in response")
    data["_fetched_at"] = time.time()
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data, "enka"


def fmt_prop(prop, value):
    if prop in FLAT_PROPS:
        return f"{value:.0f}" if prop != "SpeedDelta" else f"{value:.1f}"
    return f"{value * 100:.1f}%"


def parse_character(av, avatars, weapons, relics_ref, names):
    cid = str(av.get("avatarId"))
    meta = avatars.get(cid) or {}
    name = (names["characters"].get(cid) or {}).get("name") or f"角色{cid}"
    level = int(av.get("level") or 0)
    promotion = int(av.get("promotion") or 0)
    rank = int(av.get("rank") or 0)  # 星魂

    # 行迹: main points end in 001普攻 002战技 003终结技 004天赋
    tree = {str(p.get("pointId")): int(p.get("level") or 0)
            for p in av.get("skillTreeList") or []}
    # point prefix usually equals avatarId, but some forms use e.g. 11310 for 1310
    prefix = cid
    for pid in tree:
        if pid.endswith("001"):
            prefix = pid[:-3]
            break
    skills = [tree.get(f"{prefix}00{i}", 0) for i in (1, 2, 3, 4)]

    # ---- accumulate props ----
    props = defaultdict(float)
    # unlocked trace nodes (minor stat nodes carry properties)
    for pid, lv in tree.items():
        if lv < 1:
            continue
        node = names["skill_trees"].get(pid) or {}
        levels = node.get("levels") or []
        if levels:
            for p in levels[min(lv, len(levels)) - 1].get("properties") or []:
                props[p["type"]] += float(p.get("value") or 0)

    # light cone
    lc = None
    eq = av.get("equipment") or {}
    lc_base = {"BaseHP": 0.0, "BaseAttack": 0.0, "BaseDefence": 0.0}
    if eq.get("tid"):
        tid = str(eq["tid"])
        for p in (eq.get("_flat") or {}).get("props") or []:
            if p["type"] in lc_base:
                lc_base[p["type"]] = float(p.get("value") or 0)
        # unconditional light-cone passive props, if the data carries any
        skill = ((weapons.get(tid) or {}).get("EquipmentSkill") or {})
        for ptype, val in ((skill.get(str(eq.get("rank") or 1)) or {}).get("props") or {}).items():
            props[ptype] += float(val or 0)
        lc = {"name": (names["light_cones"].get(tid) or {}).get("name") or f"光锥{tid}",
              "level": eq.get("level"), "rank": eq.get("rank"),
              "icon_url": f"https://raw.githubusercontent.com/Mar-7th/StarRailRes/master/icon/light_cone/{tid}.png"}

    # relics
    relic_list, set_counts = [], Counter()
    for r in av.get("relicList") or []:
        flat = r.get("_flat") or {}
        plist = flat.get("props") or []
        for p in plist:
            props[p["type"]] += float(p.get("value") or 0)
        set_id = str(flat.get("setID") or "")
        if set_id:
            set_counts[set_id] += 1
        item_ref = (relics_ref.get("Items") or {}).get(str(r.get("tid"))) or {}
        relic_list.append({
            "slot": SLOT_ZH.get(r.get("type"), str(r.get("type"))),
            "slot_id": r.get("type") or 9,
            "name": (names["relics"].get(str(r.get("tid"))) or {}).get("name") or "",
            "set": (names["relic_sets"].get(set_id) or {}).get("name") or "",
            "level": r.get("level") or 0,
            "icon": item_ref.get("Icon"),
            "main": plist[0] if plist else None,
            "subs": plist[1:],
        })
    relic_list.sort(key=lambda x: x["slot_id"])
    sets = []
    for set_id, n in set_counts.most_common():
        set_ref = (relics_ref.get("Sets") or {}).get(set_id) or {}
        for need in (2, 4):
            if n >= need:
                for ptype, val in ((set_ref.get("SetSkills") or {}).get(str(need)) or {}).get("props", {}).items():
                    props[ptype] += float(val or 0)
        if n >= 2:
            sname = (names["relic_sets"].get(set_id) or {}).get("name") or f"套装{set_id}"
            sets.append(f"{sname}{'4' if n >= 4 else '2'}件套")

    # ---- panel stats ----
    prom = (meta.get("Promotion") or {}).get(str(promotion)) or {}
    def base(key_base, key_add, lc_key):
        return (float(prom.get(key_base) or 0)
                + float(prom.get(key_add) or 0) * max(level - 1, 0)
                + lc_base[lc_key])
    stats = {}
    stats["生命值"] = round(base("HPBase", "HPAdd", "BaseHP") * (1 + props["HPAddedRatio"]) + props["HPDelta"])
    stats["攻击力"] = round(base("AttackBase", "AttackAdd", "BaseAttack") * (1 + props["AttackAddedRatio"]) + props["AttackDelta"])
    stats["防御力"] = round(base("DefenceBase", "DefenceAdd", "BaseDefence") * (1 + props["DefenceAddedRatio"]) + props["DefenceDelta"])
    stats["速度"] = round(float(prom.get("SpeedBase") or 0) * (1 + props["SpeedAddedRatio"]) + props["SpeedDelta"], 1)
    stats["暴击率"] = round((float(prom.get("CriticalChance") or 0.05)
                             + props["CriticalChance"] + props["CriticalChanceBase"]) * 100, 1)
    stats["暴击伤害"] = round((float(prom.get("CriticalDamage") or 0.5)
                               + props["CriticalDamage"] + props["CriticalDamageBase"]) * 100, 1)
    stats["击破特攻"] = round(props["BreakDamageAddedRatio"] * 100, 1)
    stats["能量回复效率"] = round((1 + props["SPRatioBase"]) * 100, 1)
    stats["效果命中"] = round((props["StatusProbability"] + props["StatusProbabilityBase"]) * 100, 1)
    stats["效果抵抗"] = round((props["StatusResistance"] + props["StatusResistanceBase"]) * 100, 1)
    if props["HealRatioBase"]:
        stats["治疗量加成"] = round(props["HealRatioBase"] * 100, 1)
    for ptype in ("PhysicalAddedRatio", "FireAddedRatio", "IceAddedRatio",
                  "ThunderAddedRatio", "WindAddedRatio", "QuantumAddedRatio",
                  "ImaginaryAddedRatio", "AllDamageTypeAddedRatio"):
        if props[ptype]:
            stats[PROP_ZH[ptype]] = round(props[ptype] * 100, 1)
    stats["双爆分"] = round(stats["暴击率"] * 2 + stats["暴击伤害"], 1)

    # relic substat crit score, miao-plugin style: CR*2 + CD over substats
    arti_crit = 0.0
    for r in relic_list:
        for p in r["subs"]:
            if p["type"] in ("CriticalChance", "CriticalChanceBase"):
                arti_crit += float(p.get("value") or 0) * 200
            elif p["type"] in ("CriticalDamage", "CriticalDamageBase"):
                arti_crit += float(p.get("value") or 0) * 100

    icon_path = meta.get("AvatarSideIconPath") or ""
    return {"id": cid, "name": name,
            "element": ELEM_ZH.get(meta.get("Element"), meta.get("Element") or ""),
            "path": PATH_ZH.get(meta.get("AvatarBaseType"), meta.get("AvatarBaseType") or ""),
            "level": level, "rank": rank, "skills": skills, "stats": stats,
            "light_cone": lc, "relics": relic_list, "sets": sets,
            "artifact_crit_score": round(arti_crit, 1),
            "icon_url": f"https://enka.network{icon_path}" if icon_path else None}


def player_avatar_url(player, parsed):
    """玩家头像(2026-12-24): Enka detailInfo.headIcon -> 头像图;
    拿不到退展柜首角色图标, 再拿不到回空(渲染层退锐喵头像)。"""
    head = player.get("headIcon")
    if head:
        return ("https://enka.network/ui/hsr/SpriteOutput/"
                f"AvatarRoundIcon/{head}.png")
    return ""


def showcase_avatar_url(parsed):
    """展柜首角色图标: 优先级最低一档(锐喵之前), 不抢米游社/QQ头像。"""
    return parsed[0].get("icon_url") or "" if parsed else ""


def overview_text(uid, player, parsed):
    lines = [f"UID {uid} · {player.get('nickname', '')}（开拓等级{player.get('level', '?')}，"
             f"均衡等级{player.get('worldLevel', '?')}，成就{(player.get('recordInfo') or {}).get('achievementCount', '?')}）"]
    if not parsed:
        lines.append("展柜里没有公开详情的角色。需要在游戏内打开个人资料的「角色展柜」，"
                     "放入角色并开启公开详情，等几分钟再查。")
        return "\n".join(lines)
    lines.append("展柜角色：")
    for c in parsed:
        lc = c["light_cone"]["name"] if c["light_cone"] else "无光锥"
        lines.append(f"· {c['name']} Lv{c['level']} {c['rank']}魂 行迹{'/'.join(map(str, c['skills']))}"
                     f" {lc} 双爆{c['stats']['暴击率']}/{c['stats']['暴击伤害']}")
    lines.append("想看谁的详细面板，发 /面板 角色名 就行。")
    return "\n".join(lines)


def character_text(uid, player, c):
    s = c["stats"]
    lines = [f"{c['name']} Lv{c['level']} {c['rank']}魂 · 行迹{'/'.join(map(str, c['skills']))}"
             f"（{player.get('nickname', '')} UID {uid}）"]
    if c["light_cone"]:
        lc = c["light_cone"]
        lines.append(f"光锥：{lc['name']} Lv{lc['level']} 叠影{lc['rank']}")
    if c["sets"]:
        lines.append("遗器：" + " + ".join(c["sets"]) + f"（副词条双爆分 {c['artifact_crit_score']}）")
    bits = [f"生命{s['生命值']}", f"攻击{s['攻击力']}", f"防御{s['防御力']}",
            f"速度{s['速度']}", f"暴击{s['暴击率']}%", f"暴伤{s['暴击伤害']}%",
            f"击破{s['击破特攻']}%", f"回能{s['能量回复效率']}%"]
    for k, v in s.items():
        if k.endswith("伤害提高"):
            bits.append(f"{k}{v}%")
    lines.append("面板：" + " ".join(bits) + f" 双爆分{s['双爆分']}")
    return "\n".join(lines)


def download_icon(url, fname):
    if not url:
        return None
    path = os.path.join(CACHE, fname)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    try:
        data = fetch(url, timeout=15)
        with open(path, "wb") as f:
            f.write(data)
        return path
    except Exception:
        return None


def render_card(uid, player, c):
    from PIL import Image, ImageDraw, ImageFont
    W, H = 900, 1380
    img = Image.new("RGB", (W, H), (32, 36, 48))
    d = ImageDraw.Draw(img)
    font_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    bold_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
    if not os.path.exists(font_path):
        font_path = bold_path = "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"
    F = lambda size, bold=False: ImageFont.truetype(bold_path if bold else font_path, size)
    white, dim, accent = (240, 242, 248), (165, 172, 190), (240, 198, 110)

    icon_path = download_icon(c["icon_url"], f"avatar-{c['id']}.png")
    if icon_path:
        try:
            icon = Image.open(icon_path).convert("RGBA").resize((220, 220))
            img.paste(icon, (40, 36), icon)
        except Exception:
            pass
    d.text((290, 56), f"{c['name']}  Lv{c['level']}  {c['rank']}魂", font=F(52, True), fill=white)
    d.text((290, 128), f"{c['element']}属性 · {c['path']} · 行迹 {'/'.join(map(str, c['skills']))}",
           font=F(34), fill=dim)
    d.text((290, 182), f"{player.get('nickname', '')} · UID {uid}", font=F(30), fill=dim)
    if c["light_cone"]:
        lc = c["light_cone"]
        lc_icon = download_icon(lc["icon_url"], f"lc-{lc['name']}.png")
        if lc_icon:
            try:
                li = Image.open(lc_icon).convert("RGBA").resize((72, 72))
                img.paste(li, (290, 226), li)
            except Exception:
                pass
        d.text((378, 240), f"{lc['name']} Lv{lc['level']} 叠影{lc['rank']}", font=F(36), fill=accent)

    y = 330
    d.line([(40, y), (W - 40, y)], fill=(70, 76, 95), width=2)
    y += 26
    s = c["stats"]
    rows = [("生命值", s["生命值"]), ("攻击力", s["攻击力"]), ("防御力", s["防御力"]),
            ("速度", s["速度"]), ("暴击率", f"{s['暴击率']}%"),
            ("暴击伤害", f"{s['暴击伤害']}%"), ("击破特攻", f"{s['击破特攻']}%"),
            ("能量回复效率", f"{s['能量回复效率']}%"),
            ("效果命中", f"{s['效果命中']}%"), ("效果抵抗", f"{s['效果抵抗']}%")]
    if "治疗量加成" in s:
        rows.append(("治疗量加成", f"{s['治疗量加成']}%"))
    for k, v in s.items():
        if k.endswith("伤害提高"):
            rows.append((k, f"{v}%"))
    rows.append(("双爆分", s["双爆分"]))
    for i, (k, v) in enumerate(rows):
        x = 48 if i % 2 == 0 else 478
        yy = y + (i // 2) * 52
        d.text((x, yy), k, font=F(28), fill=dim)
        d.text((x + 260, yy), str(v), font=F(30, True), fill=white)
    y += ((len(rows) + 1) // 2) * 52 + 18
    d.line([(40, y), (W - 40, y)], fill=(70, 76, 95), width=2)
    y += 24
    if c["sets"]:
        d.text((48, y), "遗器：" + " + ".join(c["sets"]) +
               f"  副词条双爆分 {c['artifact_crit_score']}", font=F(30), fill=accent)
        y += 52
    for r in c["relics"]:
        r_icon = download_icon(f"https://enka.network{r['icon']}" if r["icon"] else None,
                               f"relic-{os.path.basename(r['icon'])}" if r["icon"] else "x.png")
        if r_icon:
            try:
                ri = Image.open(r_icon).convert("RGBA").resize((64, 64))
                img.paste(ri, (48, y), ri)
            except Exception:
                pass
        main = r["main"] or {}
        d.text((128, y), f"{r['slot']} +{r['level']}  {PROP_ZH.get(main.get('type'), main.get('type', ''))} "
                         f"{fmt_prop(main.get('type'), float(main.get('value') or 0))}",
               font=F(30, True), fill=white)
        subs = "  ".join(f"{PROP_ZH.get(p['type'], p['type'])}{fmt_prop(p['type'], float(p.get('value') or 0))}"
                         for p in r["subs"])
        d.text((128, y + 40), subs, font=F(25), fill=dim)
        y += 86
        if y > H - 90:
            break
    d.text((48, H - 52), "数据来源：游戏内角色展柜（Enka.Network）· 锐喵", font=F(24), fill=dim)
    out = os.path.join(CACHE, f"card-{uid}-{c['id']}.png")
    img.save(out)
    return out


def main():
    if len(sys.argv) < 2 or not sys.argv[1].isdigit() or not (9 <= len(sys.argv[1]) <= 10):
        hint = "（你发的是8位，是不是少打了一位？）" if len(sys.argv) > 1 and sys.argv[1].isdigit() and len(sys.argv[1]) == 8 else ""
        print(json.dumps({"ok": False, "error": f"需要 9 位数字星铁 UID{hint}"}, ensure_ascii=False))
        return
    uid = sys.argv[1]
    want = sys.argv[2] if len(sys.argv) > 2 else None
    if want:
        try:
            with open(os.path.join(BASE, "data", "plugin", "aliases.json"),
                      encoding="utf-8") as f:
                _al = json.load(f)
            want = _al.get("starrail", {}).get(want) or _al.get("learned", {}).get("starrail", {}).get(want, want)
        except Exception:
            pass
        want = {"卡妈": "卡芙卡", "饮月": "丹恒·饮月", "龙尊": "丹恒·饮月"}.get(want, want)
    try:
        data, source = fetch_panel(uid)
    except Exception as e:
        print(json.dumps({"ok": False,
                          "error": f"查不到 UID {uid} 的星铁展柜（{e}）。请确认 UID 没输错，"
                                   "并在游戏内打开个人资料的「角色展柜」，放入角色并开启公开详情，"
                                   "等几分钟再查。"},
                         ensure_ascii=False))
        return
    avatars, weapons, relics_ref, names = ref_data()
    player = data.get("detailInfo") or {}
    parsed = [parse_character(av, avatars, weapons, relics_ref, names)
              for av in player.get("avatarDetailList") or []]
    if want:
        match = [c for c in parsed if want in c["name"] or c["name"] in want]
        if not match:
            cnames = "、".join(c["name"] for c in parsed) or "（展柜为空）"
            print(json.dumps({"ok": False,
                              "error": f"展柜里没有「{want}」，现在展柜里是：{cnames}。"
                                       "把角色放进游戏内个人资料的角色展柜并开启公开详情，等几分钟再查。"},
                             ensure_ascii=False))
            return
        c = match[0]
        try:
            image = render_card(uid, player, c)
        except Exception:
            image = None
        print(json.dumps({"ok": True, "text": character_text(uid, player, c),
                          "image_path": image, "character": c["name"], "source": source,
                          "avatar_url": player_avatar_url(player, parsed),
                          "showcase_avatar_url": showcase_avatar_url(parsed)},
                         ensure_ascii=False))
    else:
        print(json.dumps({"ok": True, "text": overview_text(uid, player, parsed),
                          "characters": [c["name"] for c in parsed], "source": source,
                          "avatar_url": player_avatar_url(player, parsed),
                          "showcase_avatar_url": showcase_avatar_url(parsed)},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
