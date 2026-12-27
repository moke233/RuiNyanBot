#!/usr/bin/env python3
"""Genshin showcase panel lookup by UID for QQ bot 锐喵.

Data: Enka.Network public API (international), profile.microgg.cn (CN/Bilibili
servers, same Enka-shaped payload, as used by Yunzai/miao-plugin panel services).
Reference data (character names/icons, localization): EnkaNetwork/API-docs store.
No account login involved; only the public in-game showcase is read.

Usage:
  genshin_panel.py <uid>              overview of showcase characters (text)
  genshin_panel.py <uid> <角色名>      one character: text + rendered card image
Output: one JSON object {ok, text, image_path?, characters?} or {ok:false,error}
"""
import json, os, sys, time, urllib.request, urllib.error
from collections import Counter

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
CACHE = os.path.join(BASE, "data", "genshin")
os.makedirs(CACHE, exist_ok=True)
UA = {"User-Agent": "RuiMiaoQQBot/1.0 (personal QQ bot; genshin panel lookup)"}

ELEM_ZH = {"Fire": "火", "Water": "水", "Wind": "风", "Electric": "雷",
           "Grass": "草", "Ice": "冰", "Rock": "岩"}
ELEM_DMG_ID = {"Fire": "40", "Electric": "41", "Water": "42", "Grass": "43",
               "Wind": "44", "Rock": "45", "Ice": "46"}
PROP_ZH = {
    "FIGHT_PROP_HP": "生命值", "FIGHT_PROP_ATTACK": "攻击力",
    "FIGHT_PROP_DEFENSE": "防御力", "FIGHT_PROP_HP_PERCENT": "生命值%",
    "FIGHT_PROP_ATTACK_PERCENT": "攻击力%", "FIGHT_PROP_DEFENSE_PERCENT": "防御力%",
    "FIGHT_PROP_CRITICAL": "暴击率", "FIGHT_PROP_CRITICAL_HURT": "暴击伤害",
    "FIGHT_PROP_CHARGE_EFFICIENCY": "元素充能效率", "FIGHT_PROP_HEAL_ADD": "治疗加成",
    "FIGHT_PROP_ELEMENT_MASTERY": "元素精通", "FIGHT_PROP_PHYSICAL_ADD_HURT": "物理伤害加成",
    "FIGHT_PROP_FIRE_ADD_HURT": "火元素伤害加成", "FIGHT_PROP_ELEC_ADD_HURT": "雷元素伤害加成",
    "FIGHT_PROP_WATER_ADD_HURT": "水元素伤害加成", "FIGHT_PROP_WIND_ADD_HURT": "风元素伤害加成",
    "FIGHT_PROP_ICE_ADD_HURT": "冰元素伤害加成", "FIGHT_PROP_ROCK_ADD_HURT": "岩元素伤害加成",
    "FIGHT_PROP_GRASS_ADD_HURT": "草元素伤害加成", "FIGHT_PROP_BASE_ATTACK": "基础攻击力",
}
PERCENT_PROPS = {k for k in PROP_ZH if k.endswith(("_PERCENT", "_CRITICAL", "_HURT",
                 "_EFFICIENCY", "_HEAL_ADD")) or k == "FIGHT_PROP_CRITICAL"}
SLOT_ZH = {"EQUIP_BRACER": "生之花", "EQUIP_NECKLACE": "死之羽", "EQUIP_SHOES": "时之沙",
           "EQUIP_RING": "空之杯", "EQUIP_DRESS": "理之冠"}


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


def ref_data():
    chars = cached_json("characters.json",
                        "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/characters.json")
    loc = cached_json("loc.json",
                      "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/loc.json")
    weapons = {}
    avatars = {}
    try:
        weapons = (cached_json("yatta-weapon.json",
                               "https://gi.yatta.moe/api/v2/chs/weapon").get("data") or {}).get("items") or {}
        avatars = (cached_json("yatta-avatar.json",
                               "https://gi.yatta.moe/api/v2/chs/avatar").get("data") or {}).get("items") or {}
    except Exception:
        pass
    return chars, loc.get("zh-cn", {}), weapons, avatars


def fetch_panel(uid):
    """Enka first for every region (verified 2026-12-15: Enka serves CN UIDs,
    region=CN); microgg (http, per miao-plugin profile_system.js) and Hutao
    are fallbacks only. profile.microgg.cn DNS was dead on 2026-12-15
    (Cloudflare error 1001), so it must not be tried first."""
    cache_path = os.path.join(CACHE, f"uid-{uid}.json")
    cached = None
    if os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as f:
                cached = json.load(f)
        except Exception:
            cached = None  # corrupt cache must not crash the lookup
    if cached and time.time() - cached.get("_fetched_at", 0) < max(60, cached.get("ttl", 60)):
        return cached, cached.get("_source", "cache")
    sources = [("enka", f"https://enka.network/api/uid/{uid}"),
               ("microgg", f"http://profile.microgg.cn/api/uid/{uid}"),
               ("hutao", f"http://enka-api.hut.ao/{uid}")]
    errors = []
    for name, url in sources:
        try:
            data = json.loads(fetch(url))
            if "playerInfo" not in data:
                errors.append(f"{name}: no playerInfo")
                continue
            data["_fetched_at"] = time.time()
            data["_source"] = name
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            return data, name
        except Exception as e:  # HTTPError 404 = uid not found / showcase hidden
            errors.append(f"{name}: {e}")
    # 接口全挂时用旧缓存兜底, 总比报错强
    if cached:
        when = time.strftime("%m-%d %H:%M", time.localtime(cached.get("_fetched_at", 0)))
        return cached, cached.get("_source", "cache") + f"(旧缓存，{when}的数据)"
    raise RuntimeError("; ".join(errors))


def fmt_stat(prop, value):
    if prop in PERCENT_PROPS:
        return f"{value:.1f}%"
    return f"{value:.0f}"


def parse_character(av, chars, zh, weapons=None, avatars=None):
    cid = str(av["avatarId"])
    meta = chars.get(cid) or chars.get(cid.split("-")[0]) or {}
    # Traveler variants are keyed like 10000007-703 (by skillDepotId)
    if not meta:
        meta = chars.get(f"{cid}-{av.get('skillDepotId')}", {})
    name = zh.get(str(meta.get("NameTextMapHash")))
    if not name and avatars:
        name = (avatars.get(cid) or {}).get("name")
    name = name or f"角色{cid}"
    element = meta.get("Element", "")
    level = int(av.get("propMap", {}).get("4001", {}).get("val", 0) or 0)
    constellation = len(av.get("talentIdList") or [])
    skill_order = meta.get("SkillOrder") or []
    skill_levels = av.get("skillLevelMap") or {}
    talents = [int(skill_levels.get(str(s), 0)) for s in skill_order[:3]]

    fp = av.get("fightPropMap") or {}
    def f(k):
        return float(fp.get(k, 0) or 0)
    stats = {
        "生命值": round(f("2000")), "攻击力": round(f("2001")), "防御力": round(f("2002")),
        "元素精通": round(f("28")), "暴击率": round(f("20") * 100, 1),
        "暴击伤害": round(f("22") * 100, 1), "元素充能效率": round(f("23") * 100, 1),
    }
    dmg_id = ELEM_DMG_ID.get(element)
    if dmg_id and f(dmg_id):
        stats[f"{ELEM_ZH.get(element, '')}元素伤害加成"] = round(f(dmg_id) * 100, 1)
    if f("30"):
        stats["物理伤害加成"] = round(f("30") * 100, 1)
    stats["双爆分"] = round(stats["暴击率"] * 2 + stats["暴击伤害"], 1)

    weapon, artifacts = None, []
    for eq in av.get("equipList") or []:
        flat = eq.get("flat") or {}
        ename = zh.get(str(flat.get("nameTextMapHash") or flat.get("nameTextHashMap")))
        if not ename and weapons:
            ename = (weapons.get(str(eq.get("itemId"))) or {}).get("name")
        ename = ename or "未知装备"
        if flat.get("itemType") == "ITEM_WEAPON":
            w = eq.get("weapon") or {}
            refine = (list((w.get("affixMap") or {}).values()) or [0])[0] + 1
            weapon = {"name": ename, "level": w.get("level"), "refine": refine,
                      "icon": flat.get("icon"), "rarity": flat.get("rankLevel")}
        elif flat.get("itemType") == "ITEM_RELIQUARY":
            r = eq.get("reliquary") or {}
            main = flat.get("reliquaryMainstat") or {}
            subs = [{"prop": PROP_ZH.get(s.get("appendPropId"), s.get("appendPropId")),
                     "raw_prop": s.get("appendPropId"),
                     "value": s.get("statValue")} for s in flat.get("reliquarySubstats") or []]
            artifacts.append({
                "slot": SLOT_ZH.get(flat.get("equipType"), flat.get("equipType")),
                "name": ename,
                "set": zh.get(str(flat.get("setNameTextMapHash") or flat.get("setNameHashMap")), ""),
                "level": (r.get("level") or 1) - 1,
                "rarity": flat.get("rankLevel"), "icon": flat.get("icon"),
                "main": {"prop": PROP_ZH.get(main.get("mainPropId"), main.get("mainPropId")),
                         "raw_prop": main.get("mainPropId"), "value": main.get("statValue")},
                "subs": subs,
            })
    slot_order = list(SLOT_ZH.values())
    artifacts.sort(key=lambda a: slot_order.index(a["slot"]) if a["slot"] in slot_order else 9)
    sets = Counter(a["set"] for a in artifacts if a["set"])
    # Rough artifact crit score, miao-plugin style: CR*2 + CD summed over substats
    arti_crit = 0.0
    for a in artifacts:
        for s in a["subs"]:
            if s["raw_prop"] == "FIGHT_PROP_CRITICAL":
                arti_crit += (s["value"] or 0) * 2
            elif s["raw_prop"] == "FIGHT_PROP_CRITICAL_HURT":
                arti_crit += s["value"] or 0
    icon = (meta.get("SideIconName") or "").replace("_Side_", "_")
    return {"id": cid, "name": name, "element": ELEM_ZH.get(element, element),
            "level": level, "constellation": constellation, "talents": talents,
            "stats": stats, "weapon": weapon, "artifacts": artifacts,
            "sets": [f"{s}{n}件套" for s, n in sets.most_common() if n >= 2],
            "artifact_crit_score": round(arti_crit, 1), "icon": icon}


def player_avatar_url(player, chars, chars_parsed):
    """玩家头像(2026-12-24): Enka playerInfo.profilePicture.avatarId
    -> 角色图标; 拿不到退展柜首角色图标, 再拿不到回空(渲染层退
    锐喵头像)。"""
    pic = player.get("profilePicture") or {}
    aid = str(pic.get("avatarId") or pic.get("id") or "") \
        if isinstance(pic, dict) else str(pic or "")
    meta = chars.get(aid) or chars.get(aid.split("-")[0]) or {}
    icon = (meta.get("SideIconName") or "").replace("_Side_", "_")
    return f"https://enka.network/ui/{icon}.png" if icon else ""


def showcase_avatar_url(chars_parsed):
    """展柜首角色图标: 优先级最低一档(锐喵之前), 不抢米游社/QQ头像。"""
    icon = chars_parsed[0].get("icon") if chars_parsed else ""
    return f"https://enka.network/ui/{icon}.png" if icon else ""


def overview_text(uid, player, chars_parsed, source):
    lines = [f"UID {uid} · {player.get('nickname', '')}（冒险等级{player.get('level', '?')}，"
             f"世界等级{player.get('worldLevel', '?')}，成就{player.get('finishAchievementNum', '?')}）"]
    if not chars_parsed:
        lines.append("展柜里没有公开详情的角色。需要在游戏内「角色展柜」放入角色并开启「显示详情」，等几分钟再查。")
        return "\n".join(lines)
    lines.append("展柜角色：")
    for c in chars_parsed:
        w = c["weapon"]["name"] if c["weapon"] else "无武器"
        lines.append(f"· {c['name']} Lv{c['level']} {c['constellation']}命 天赋{'/'.join(map(str, c['talents'])) or '-'}"
                     f" {w} 双爆{c['stats']['暴击率']}/{c['stats']['暴击伤害']}")
    lines.append("想看谁的详细面板，发 /面板 角色名 就行。")
    return "\n".join(lines)


def character_text(uid, player, c):
    s = c["stats"]
    lines = [f"{c['name']} Lv{c['level']} {c['constellation']}命 · 天赋{'/'.join(map(str, c['talents'])) or '-'}"
             f"（{player.get('nickname', '')} UID {uid}）"]
    if c["weapon"]:
        w = c["weapon"]
        lines.append(f"武器：{w['name']} Lv{w['level']} 精{w['refine']}")
    if c["sets"]:
        lines.append("圣遗物：" + " + ".join(c["sets"]) + f"（副词条双爆分 {c['artifact_crit_score']}）")
    stat_bits = [f"生命{s['生命值']}", f"攻击{s['攻击力']}", f"防御{s['防御力']}",
                 f"精通{s['元素精通']}", f"暴击{s['暴击率']}%", f"爆伤{s['暴击伤害']}%",
                 f"充能{s['元素充能效率']}%"]
    for k, v in s.items():
        if k.endswith("伤害加成"):
            stat_bits.append(f"{k}{v}%")
    lines.append("面板：" + " ".join(stat_bits) + f" 双爆分{s['双爆分']}")
    return "\n".join(lines)


def download_icon(icon):
    if not icon:
        return None
    path = os.path.join(CACHE, f"{icon}.png")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    try:
        data = fetch(f"https://enka.network/ui/{icon}.png", timeout=15)
        with open(path, "wb") as f:
            f.write(data)
        return path
    except Exception:
        return None


def render_card(uid, player, c):
    from PIL import Image, ImageDraw, ImageFont
    W, H = 900, 1260
    img = Image.new("RGB", (W, H), (32, 36, 48))
    d = ImageDraw.Draw(img)
    font_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    bold_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
    if not os.path.exists(font_path):
        font_path = bold_path = "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"
    F = lambda size, bold=False: ImageFont.truetype(bold_path if bold else font_path, size)
    white, dim, accent = (240, 242, 248), (165, 172, 190), (240, 198, 110)

    icon_path = download_icon(c["icon"])
    if icon_path:
        try:
            icon = Image.open(icon_path).convert("RGBA").resize((220, 220))
            img.paste(icon, (40, 36), icon)
        except Exception:
            pass
    d.text((290, 56), f"{c['name']}  Lv{c['level']}  {c['constellation']}命", font=F(52, True), fill=white)
    d.text((290, 128), f"{c['element']}元素 · 天赋 {'/'.join(map(str, c['talents'])) or '-'}",
           font=F(34), fill=dim)
    d.text((290, 182), f"{player.get('nickname', '')} · UID {uid}", font=F(30), fill=dim)
    if c["weapon"]:
        w = c["weapon"]
        wicon = download_icon(w["icon"])
        if wicon:
            try:
                wi = Image.open(wicon).convert("RGBA").resize((72, 72))
                img.paste(wi, (290, 226), wi)
            except Exception:
                pass
        d.text((378, 240), f"{w['name']} Lv{w['level']} 精{w['refine']}", font=F(36), fill=accent)

    y = 330
    d.line([(40, y), (W - 40, y)], fill=(70, 76, 95), width=2)
    y += 26
    s = c["stats"]
    rows = [("生命值", s["生命值"]), ("攻击力", s["攻击力"]), ("防御力", s["防御力"]),
            ("元素精通", s["元素精通"]), ("暴击率", f"{s['暴击率']}%"),
            ("暴击伤害", f"{s['暴击伤害']}%"), ("元素充能效率", f"{s['元素充能效率']}%")]
    for k, v in s.items():
        if k.endswith("伤害加成"):
            rows.append((k, f"{v}%"))
    rows.append(("双爆分", s["双爆分"]))
    for i, (k, v) in enumerate(rows):
        x = 48 if i % 2 == 0 else 478
        yy = y + (i // 2) * 52
        d.text((x, yy), k, font=F(30), fill=dim)
        d.text((x + 250, yy), str(v), font=F(30, True), fill=white)
    y += ((len(rows) + 1) // 2) * 52 + 18
    d.line([(40, y), (W - 40, y)], fill=(70, 76, 95), width=2)
    y += 24
    if c["sets"]:
        d.text((48, y), "圣遗物：" + " + ".join(c["sets"]) +
               f"  副词条双爆分 {c['artifact_crit_score']}", font=F(30), fill=accent)
        y += 52
    for a in c["artifacts"]:
        aicon = download_icon(a["icon"])
        if aicon:
            try:
                ai = Image.open(aicon).convert("RGBA").resize((64, 64))
                img.paste(ai, (48, y), ai)
            except Exception:
                pass
        main = a["main"]
        d.text((128, y), f"{a['slot']} +{a['level']}  {main['prop']} {fmt_stat(main['raw_prop'], main['value'] or 0)}",
               font=F(30, True), fill=white)
        subs = "  ".join(f"{s2['prop']}{fmt_stat(s2['raw_prop'], s2['value'] or 0)}" for s2 in a["subs"])
        d.text((128, y + 40), subs, font=F(25), fill=dim)
        y += 86
        if y > H - 90:
            break
    d.text((48, H - 52), "数据来源：游戏内角色展柜（Enka/MiniGG 面板服务）· 锐喵", font=F(24), fill=dim)
    out = os.path.join(CACHE, f"card-{uid}-{c['id']}.png")
    img.save(out)
    return out


def main():
    if len(sys.argv) < 2 or not sys.argv[1].isdigit() or not (9 <= len(sys.argv[1]) <= 10):
        hint = "（你发的是8位，是不是少打了一位？）" if len(sys.argv) > 1 and sys.argv[1].isdigit() and len(sys.argv[1]) == 8 else ""
        print(json.dumps({"ok": False, "error": f"需要 9 位数字 UID{hint}"}, ensure_ascii=False))
        return
    uid = sys.argv[1]
    want = sys.argv[2] if len(sys.argv) > 2 else None
    if want:
        try:
            with open(os.path.join(BASE, "data", "plugin", "aliases.json"),
                      encoding="utf-8") as f:
                _al = json.load(f)
                want = _al.get("genshin", {}).get(want) or _al.get("learned", {}).get("genshin", {}).get(want, want)
        except Exception:
            pass
        want = {"冰神": "安娜丝塔夏", "水神": "芙宁娜",
                "仆人": "阿蕾奇诺"}.get(want, want)
    try:
        data, source = fetch_panel(uid)
    except Exception as e:
        print(json.dumps({"ok": False,
                          "error": f"查不到 UID {uid} 的展柜（{e}）。请确认 UID 没输错，"
                                   "并在游戏内「角色展柜」放入角色、开启「显示详情」，等几分钟再查。"},
                         ensure_ascii=False))
        return
    chars, zh, weapons, avatars = ref_data()
    player = data.get("playerInfo") or {}
    parsed = [parse_character(av, chars, zh, weapons, avatars) for av in data.get("avatarInfoList") or []]
    if want:
        match = [c for c in parsed if want in c["name"] or c["name"] in want]
        if not match:
            names = "、".join(c["name"] for c in parsed) or "（展柜为空）"
            print(json.dumps({"ok": False,
                              "error": f"展柜里没有「{want}」，现在展柜里是：{names}。"
                                       "把角色放进游戏内展柜并开启显示详情，等几分钟再查。"},
                             ensure_ascii=False))
            return
        c = match[0]
        image = None
        try:
            image = render_card(uid, player, c)
        except Exception:
            image = None
        print(json.dumps({"ok": True, "text": character_text(uid, player, c),
                          "image_path": image, "character": c["name"], "source": source,
                          "avatar_url": player_avatar_url(player, chars, parsed),
                          "showcase_avatar_url": showcase_avatar_url(parsed)},
                         ensure_ascii=False))
    else:
        print(json.dumps({"ok": True, "text": overview_text(uid, player, parsed, source),
                          "characters": [c["name"] for c in parsed], "source": source,
                          "avatar_url": player_avatar_url(player, chars, parsed),
                          "showcase_avatar_url": showcase_avatar_url(parsed)},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
