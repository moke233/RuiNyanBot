#!/usr/bin/env python3
"""Local plugin character data for fast QQ replies.

Like Yunzai-style plugins, character guide/material data lives in local
JSON datasets under data/plugin/ and fast replies are filled from there
without touching the network. Bilibili game Wiki (BWIKI) is only the
upstream source for periodic sync and for supplementing a local miss.

Usage:
  guide.py genshin|starrail|zzz|bh3|any <角色名> [--materials]
  （any=不带游戏名跨四款匹配，唯一命中直出、撞名追问）
  guide.py sync [genshin|starrail|zzz|bh3|all]
  （游戏名也认中文：原神/星铁/绝区零/崩坏三）
Output: one line JSON {ok, text} or {ok:false, error}.
"""
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
PLUGIN_DIR = os.path.join(BASE, "data", "plugin")
os.makedirs(PLUGIN_DIR, exist_ok=True)
UA = "Mozilla/5.0 RuiMiaoQQBot/1.0"
SITES = {"genshin": "ys", "starrail": "sr", "zzz": "zzz", "bh3": "bh3"}
GAME_ALIASES = {"原神": "genshin", "星铁": "starrail", "崩铁": "starrail",
                "绝区零": "zzz", "崩坏三": "bh3", "崩坏3": "bh3",
                "崩三": "bh3"}
# 角色名单来源：原神/星铁走 Category:角色；绝区零/崩坏三的分类不全
# （崩坏三装甲分类漏页），改按角色模板的嵌入页枚举，更接近实装名单。
EMBEDDED_TEMPLATES = {
    "zzz": ["Template:角色图鉴"],
    "bh3": ["Template:角色", "Template:女武神装甲"],
}
MIN_COUNT = {"genshin": 50, "starrail": 50, "zzz": 30, "bh3": 60}
MANUAL_ALIASES = {
    "genshin": {
        "水神": "芙宁娜", "仆人": "阿蕾奇诺", "公子": "达达利亚",
        "散兵": "流浪者", "雷神": "雷电将军", "岩神": "钟离",
        "风神": "温迪", "草神": "纳西妲", "火神": "玛薇卡",
        "冰神": "安娜丝塔夏",
    },
    "starrail": {
        "卡妈": "卡芙卡", "饮月": "丹恒·饮月", "龙尊": "丹恒·饮月",
    },
    # zzz/bh3 别名主要由 Wiki 全名/昵称/简称字段同步派生（见
    # sync_aliases），这里只放派生不到、又确有出处的。
    "zzz": {},
    "bh3": {},
}


def load_aliases(game):
    """Local alias table (miao-plugin reference data) + manual overrides."""
    aliases = {}
    try:
        with open(os.path.join(PLUGIN_DIR, "aliases.json"),
                  encoding="utf-8") as f:
            data = json.load(f)
            aliases.update(data.get(game, {}))
            aliases.update(data.get("learned", {}).get(game, {}))
    except Exception:
        pass
    aliases.update(MANUAL_ALIASES.get(game, {}))
    return aliases


def dataset_path(game):
    return os.path.join(PLUGIN_DIR, f"{game}_characters.json")


def load_dataset(game):
    try:
        with open(dataset_path(game), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("characters"), dict):
            return d
    except Exception:
        pass
    return {"game": game, "source": "哔哩哔哩游戏Wiki",
            "updated_at": None, "characters": {}}


def save_dataset(game, dataset):
    path = dataset_path(game)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dataset, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def api(site, params):
    url = f"https://wiki.biligame.com/{site}/api.php?" + urllib.parse.urlencode(
        {**params, "format": "json"})
    # BWIKI truncates Python urllib responses (IncompleteRead) from this
    # network; curl --compressed reliably returns the full JSON.
    last_err = None
    for _ in range(3):
        try:
            r = subprocess.run(
                ["curl", "-fsS", "-L", "--compressed",
                 "-A", UA, "--max-time", "30", url],
                capture_output=True, timeout=35, check=True)
            return json.loads(r.stdout.decode("utf-8"))
        except Exception as e:
            last_err = e
            time.sleep(0.5)
    raise last_err


def clean_wiki_value(v):
    v = re.sub(r"<!--.*?-->", "", v)
    v = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", v)
    # {{黑幕|X}} / {{颜色|橙|X}} 保留正文，其余模板整体去掉
    v = re.sub(r"\{\{(?:黑幕|颜色)\|(?:[^{}|]*\|)?([^{}]*)\}\}", r"\1", v)
    v = re.sub(r"\{\{[^{}]*\}\}", "", v)
    v = re.sub(r"<[^>]+>", "", v)
    return v.replace("'''", "").strip(" 、，,;；")


def template_params_all(wikitext, name):
    out = []
    for m in re.finditer(r"\{\{" + re.escape(name) + r"\b(.*?)\n\}\}",
                         wikitext, re.S):
        params = {}
        for line in m.group(1).splitlines():
            line = line.strip()
            if line.startswith("|") and "=" in line:
                k, v = line[1:].split("=", 1)
                params[k.strip()] = clean_wiki_value(v)
        out.append(params)
    return out


def template_params(wikitext, name):
    all_params = template_params_all(wikitext, name)
    return all_params[0] if all_params else {}


def icon_names(raw):
    """{{图标/驱动盘|极地重金属|||4件套}} 这类图标模板里抠出名字。"""
    return [n.strip() for n in
            re.findall(r"\{\{图标(?:/[^|}]*)?\|([^|}]*)", raw) if n.strip()]


def raw_param(wikitext, key):
    m = re.search(r"^\|" + re.escape(key) + r"=(.*)$", wikitext, re.M)
    return m.group(1).strip() if m else ""


def split_aliases(*values):
    out = []
    for v in values:
        for a in re.split(r"[、，,;；/]", v or ""):
            a = a.strip()
            if a and len(a) <= 24 and a not in out:
                out.append(a)
    return out


def render(record, materials_only=False):
    name = record["name"]
    out = []
    if record.get("basic") and not materials_only:
        out.append("【基本】" + " · ".join(record["basic"]))
    for title, lines in record.get("materials", {}).items():
        if lines:
            out.append(f"【{title}】\n" + "\n".join(lines))
    if not materials_only:
        for title, lines in record.get("guide_sections", {}).items():
            if lines:
                out.append(f"【{title}】\n" + "\n".join(lines))
    if not out:
        return None
    return (f"{name}（本地插件数据）\n" + "\n".join(out))[:1800]


def parse_character(game, name, wikitext):
    site = SITES[game]
    record = {
        "name": name,
        "basic": [],
        "materials": {},
        "url": f"https://wiki.biligame.com/{site}/{urllib.parse.quote(name)}",
        "updated_at": datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
    }
    if game == "starrail":
        basic = template_params(wikitext, "角色图鉴")
        if not basic:
            return None
        record["basic"] = [basic[k] for k in
                           ("稀有度", "元素属性", "命途", "阵营")
                           if basic.get(k)]
        keys = ("命途材料", "晋阶属性材料", "晋阶系列材料", "周本材料")
        lines = [f"{k}：{basic[k]}" for k in keys if basic.get(k)]
        if lines:
            record["materials"]["培养材料"] = lines
    elif game == "zzz":
        basic = template_params(wikitext, "角色图鉴")
        if not basic:
            return None
        rarity = basic.get("稀有度", "")
        record["basic"] = ([f"{rarity}级"] if rarity else []) + [
            basic[k] for k in ("属性", "特性", "阵营") if basic.get(k)]
        record["aliases"] = split_aliases(
            basic.get("全名"), basic.get("英文名称"),
            basic.get("昵称/外号"), name.strip("「」"))
        lines = []
        for grade in ("A", "S"):
            m = re.search(r"\|(?:核心技)?材料" + grade + r"=([^\n|}]+)",
                          wikitext)
            if m and clean_wiki_value(m.group(1)):
                lines.append(f"核心技材料（{grade}）："
                             f"{clean_wiki_value(m.group(1))}")
        m = re.search(r"\{\{角色/技能升级材料\|属性=([^|}]+)", wikitext)
        attr = (m.group(1).strip() if m
                else basic.get("属性名称") or basic.get("属性"))
        if attr:
            lines.append(f"技能升级材料：{attr}属性系列")
        if lines:
            record["materials"]["培养材料"] = lines
        points = []
        if basic.get("角色定位"):
            points.append("定位：" + basic["角色定位"][:220])
        for key, label in (("驱动盘4", "驱动盘4件套"),
                           ("驱动盘2", "驱动盘2件套"),
                           ("毕业音擎", "毕业音擎")):
            names = icon_names(raw_param(wikitext, key))
            if names:
                points.append(f"{label}：" + "、".join(names[:4]))
        for params in template_params_all(wikitext, "角色/配装推荐/分表"):
            if params.get("主词条四号位"):
                main = " / ".join(
                    f"{i}号位 {params[k]}" for i, k in
                    (("四", "主词条四号位"), ("五", "主词条五号位"),
                     ("六", "主词条六号位")) if params.get(k))
                points.append("驱动盘主词条：" + main)
                if params.get("副词条推荐"):
                    points.append("副词条：" + params["副词条推荐"])
                break
        # {{图标|按钮|核心技}}：技能名在第二个参数
        skill_order = re.findall(
            r"\{\{图标\|按钮\|([^|}]+)",
            raw_param(wikitext, "技能升级推荐"))
        if skill_order:
            points.append("技能升级顺序：" + " > ".join(skill_order))
        if points:
            record["guide_sections"] = {"培养要点": points}
    elif game == "bh3":
        suit = template_params(wikitext, "女武神装甲")
        if suit:
            rarity = suit.get("稀有度", "")
            record["basic"] = ([f"{rarity}级"] if rarity else []) + [
                suit[k] for k in ("属性", "角色名") if suit.get(k)]
            if suit.get("特色") and len(suit["特色"]) <= 30:
                record["basic"].append(suit["特色"])
            record["aliases"] = split_aliases(suit.get("简称"),
                                              suit.get("装甲名"))
            points = []
            for label, wkey, skeys in (
                    ("毕业", "毕业武器",
                     ("毕业上位", "毕业中位", "毕业下位")),
                    ("肝物", "肝物武器",
                     ("肝物上位", "肝物中位", "肝物下位")),
                    ("新手", "新手武器",
                     ("新手上位", "新手中位", "新手下位"))):
                if suit.get(wkey):
                    points.append(f"{label}武器：{suit[wkey]}")
                stigma = [suit[k] for k in skeys if suit.get(k)]
                if stigma:
                    points.append(f"{label}圣痕（上/中/下）："
                                  + " / ".join(stigma))
            if suit.get("词缀推荐"):
                points.append("词缀推荐：" + suit["词缀推荐"])
            if suit.get("特色") and len(suit["特色"]) > 30:
                points.insert(0, "特色：" + suit["特色"][:120])
            if points:
                record["guide_sections"] = {"培养要点": points}
            # 崩坏三 Wiki 装甲页没有培养材料表，materials 如实留空，
            # /材料 时回退到培养要点并明说（见 fetch）。
        else:
            basic = template_params(wikitext, "角色")
            if not basic:
                return None
            record["basic"] = [basic[k] for k in ("所属", "出身地区")
                               if basic.get(k)] or ["崩坏三角色"]
            short = name.split("·")[0]
            record["aliases"] = split_aliases(
                basic.get("昵称"), basic.get("英文名"),
                basic.get("中文名"),
                short if short != name else "")
    else:
        basic = template_params(wikitext, "角色")
        if not basic:
            return None
        record["basic"] = [basic[k] for k in
                           ("稀有度", "元素属性", "武器类型", "所属")
                           if basic.get(k)]
        asc = template_params(wikitext, "角色/突破简")
        lines = [f"{k}：{v}" for k, v in asc.items()
                 if v and "新天赋" not in k]
        if lines:
            record["materials"]["突破材料"] = lines
        talent = template_params(wikitext, "角色/技能升级材料简")
        lines = [f"{k}：{v}" for k, v in talent.items() if v]
        if lines:
            record["materials"]["天赋材料"] = lines[:10]
    if not (record["materials"] or record["basic"]
            or record.get("guide_sections")):
        return None
    record["guide_text"] = render(record, materials_only=False)
    record["materials_text"] = render(record, materials_only=True)
    return record


def resolve_name(game, name):
    aliases = load_aliases(game)
    if name in aliases:
        return aliases[name]
    core = name
    for suffix in ("大人", "先生", "小姐", "姐姐", "哥哥", "老师"):
        if core.endswith(suffix) and len(core) > len(suffix):
            core = core[:-len(suffix)]
            break
    if core in aliases:
        return aliases[core]
    hits = [(len(a), target) for a, target in aliases.items()
            if len(a) >= 2 and a in name]
    if hits:
        return max(hits)[1]
    return core


def local_lookup(game, name):
    dataset = load_dataset(game)
    chars = dataset["characters"]
    query = resolve_name(game, name)
    if query in chars:
        return chars[query]
    hits = [rec for key, rec in chars.items() if query and query in key]
    if len(hits) == 1:
        return hits[0]
    return None


def save_learned_alias(game, alias, canonical):
    if not alias or alias == canonical:
        return
    path = os.path.join(PLUGIN_DIR, "aliases.json")
    import fcntl
    fd = os.open(path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            data = {}
        except Exception:
            return  # 坏JSON不覆盖别名表
        data.setdefault("learned", {}).setdefault(game, {})[alias] = canonical
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)


def fetch_remote(game, name):
    """Supplement a local miss from Wiki and store it locally.

    Strategy: local hit answers instantly; a local miss is never answered
    with a bare "not found" first. Try the exact Wiki title, then Wiki
    search for nicknames, store whatever is found (plus the learned
    alias) so the next ask is a local instant hit.
    """
    site = SITES[game]
    query = resolve_name(game, name)
    candidates = [query]
    try:
        d = api(site, {"action": "query", "list": "search",
                       "srsearch": query, "srlimit": "5"})
        for hit in d.get("query", {}).get("search", []):
            title = hit.get("title", "")
            if title and ":" not in title and "/" not in title \
                    and title not in candidates \
                    and (query in title or title in query):
                candidates.append(title)
    except Exception:
        pass
    saw_page = False
    for title in candidates:
        try:
            d = api(site, {"action": "parse", "prop": "wikitext",
                           "page": title})
        except Exception:
            continue  # one candidate failing must not abandon the rest
        if "error" in d:
            continue
        saw_page = True
        record = parse_character(game, title, d["parse"]["wikitext"]["*"])
        if not record:
            continue
        dataset = load_dataset(game)
        dataset["characters"][title] = record
        dataset["updated_at"] = record["updated_at"]
        save_dataset(game, dataset)
        save_learned_alias(game, name, title)
        return record, None
    if saw_page:
        return None, f"查过了，「{name}」相关页面里没解析到材料"
    return None, f"本地查过、Wiki也搜过了，没找到「{name}」（也可能是Wiki暂时连不上，稍后再试）"


def fetch(game, name, materials_only=False):
    record = local_lookup(game, name)
    if record is None:
        record, error = fetch_remote(game, name)
        if record is None:
            return {"ok": False, "error": error}
    text = record.get("materials_text" if materials_only else "guide_text")
    if not text:
        text = render(record, materials_only=materials_only)
    if materials_only and not text:
        # 如崩坏三 Wiki 没收录培养材料表：明说并给培养要点/基本信息，
        # 不编材料。
        text = record.get("guide_text") or render(record)
        if text:
            text += "\n（本地数据里没收录单独的培养材料表，先给你上面这些）"
    if not text:
        return {"ok": False, "error": f"「{name}」本地数据不完整"}
    return {"ok": True, "text": text, "url": record.get("url"),
            "source": "local-plugin-data"}


GAME_LABELS = {"genshin": "原神", "starrail": "星铁",
               "zzz": "绝区零", "bh3": "崩坏三"}


def _cross_candidates(name):
    """跨四款本地匹配: 先正名/别名精确命中, 没有再子串命中。
    返回 [(game, canonical), ...] 去重保序。"""
    exact, fuzzy = [], []
    for game in SITES:
        chars = load_dataset(game)["characters"]
        aliases = load_aliases(game)
        hits = []
        if name in chars:
            hits.append(name)
        if name in aliases and aliases[name] in chars:
            hits.append(aliases[name])
        for canonical, record in chars.items():
            if name in (record.get("aliases") or []):
                hits.append(canonical)
        for canonical in dict.fromkeys(hits):
            exact.append((game, canonical))
        if not hits and len(name) >= 2:
            for canonical, record in chars.items():
                if name in canonical or any(
                        name in a for a in record.get("aliases") or []):
                    fuzzy.append((game, canonical))
    return exact or fuzzy


def fetch_any(name, materials_only=False):
    """不带游戏名: 四款本地数据集+别名表唯一命中直接出;
    多款同名/别名撞车追问选哪款; 本地全 miss 按缺失补齐
    逐款查 Wiki, 唯一命中出、多命中追问、全无如实说查过。"""
    candidates = _cross_candidates(name)
    if not candidates:
        for game in SITES:
            record, _error = fetch_remote(game, name)
            if record:
                candidates.append((game, record["name"]))
    if len(candidates) == 1:
        game, canonical = candidates[0]
        result = fetch(game, canonical, materials_only)
        result["game"] = game
        return result
    cmd = "材料" if materials_only else "攻略"
    if candidates:
        lines = [f"「{name}」几款游戏都有，你要查哪款？"]
        for game, canonical in candidates:
            lines.append(f"· {GAME_LABELS[game]}「{canonical}」"
                         f"发 /{cmd} {GAME_LABELS[game]} {canonical}")
        return {"ok": True, "ambiguous": True,
                "candidates": [{"game": g, "name": c}
                               for g, c in candidates],
                "text": "\n".join(lines)}
    return {"ok": False,
            "error": f"本地四款和 Wiki 都查过了，没找到「{name}」"}


def derived_aliases(game):
    """别名从本地数据集记录的 aliases 字段派生（Wiki 全名/昵称/简称）。

    指向多个角色的别名（如崩坏三「爱莉」同时是两套装甲的简称）丢弃，
    不猜。"""
    chars = load_dataset(game)["characters"]
    amap, ambiguous = {}, set()
    for target, record in chars.items():
        for a in record.get("aliases", []):
            a = (a or "").strip()
            if not a or a == target or a in chars:
                continue
            if a in amap and amap[a] != target:
                ambiguous.add(a)
            else:
                amap[a] = target
    for a in ambiguous:
        amap.pop(a, None)
    return amap


def sync_aliases():
    """Refresh local alias table.

    原神/星铁别名来自 miao-plugin 参考数据（只读同步）；绝区零/崩坏三
    没有对应的 miao 别名表，改从本地数据集里 Wiki 的全名/昵称/简称
    字段派生。任一来源失败只保留该游戏旧表，不拖垮其他游戏。
    """
    path = os.path.join(PLUGIN_DIR, "aliases.json")
    try:
        old = json.load(open(path, encoding="utf-8"))
    except Exception:
        old = {}
    out = {
        "source": ("原神/星铁: yoimiya-kokomi/miao-plugin "
                   "resources/meta-*/character/alias.js; "
                   "绝区零/崩坏三: 哔哩哔哩游戏Wiki 全名/昵称/简称字段派生"),
        "updated_at": datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
    }
    errors = {}
    for game, meta in (("genshin", "meta-gs"), ("starrail", "meta-sr")):
        try:
            url = ("https://raw.githubusercontent.com/yoimiya-kokomi/"
                   f"miao-plugin/master/resources/{meta}/character/alias.js")
            r = subprocess.run(["curl", "-fsSL", "--max-time", "30", url],
                               capture_output=True, timeout=35, check=True)
            text = r.stdout.decode("utf-8")
            chars = load_dataset(game)["characters"]
            pairs = re.findall(r"^\s*'?([^':\n]+?)'?\s*:\s*'([^']*)',?\s*$",
                               text, re.M)
            amap, ambiguous = {}, set()
            for target, aliases in pairs:
                target = target.strip()
                if target not in chars:
                    continue
                for a in aliases.split(","):
                    a = a.strip().strip("|")
                    if not a or a in chars:
                        continue
                    if a in amap and amap[a] != target:
                        ambiguous.add(a)
                    else:
                        amap[a] = target
            for a in ambiguous:
                amap.pop(a, None)
            if len(amap) < 100:
                raise ValueError(f"{game} alias sync abnormal: {len(amap)}")
            out[game] = amap
        except Exception as e:
            errors[game] = type(e).__name__
            if old.get(game):
                out[game] = old[game]  # 保留旧表，不清空
    for game in ("zzz", "bh3"):
        amap = derived_aliases(game)
        if amap:
            out[game] = amap
        elif old.get(game):
            out[game] = old[game]
            errors[game] = "本地数据集为空，保留旧表"
    if old.get("learned"):
        out["learned"] = old["learned"]  # locally learned aliases survive sync
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    counts = {g: len(out.get(g, {})) for g in SITES}
    if errors:
        counts["_errors"] = errors
    return counts


def list_titles(game):
    site = SITES[game]
    titles = []
    if game in EMBEDDED_TEMPLATES:
        for tpl in EMBEDDED_TEMPLATES[game]:
            cont = None
            while True:
                params = {"action": "query", "list": "embeddedin",
                          "eititle": tpl, "eilimit": "500",
                          "einamespace": "0"}
                if cont:
                    params["eicontinue"] = cont
                d = api(site, params)
                titles += [m["title"]
                           for m in d["query"]["embeddedin"]]
                cont = d.get("continue", {}).get("eicontinue")
                if not cont:
                    break
    else:
        d = api(site, {"action": "query", "list": "categorymembers",
                       "cmtitle": "Category:角色", "cmlimit": "500",
                       "cmtype": "page"})
        titles = [m["title"] for m in d["query"]["categorymembers"]]
    seen, out = set(), []
    for t in titles:
        if t in seen or ":" in t or "/" in t or "需要内容" in t:
            continue
        seen.add(t)
        out.append(t)
    return out


def sync(game):
    site = SITES[game]
    titles = list_titles(game)
    characters = {}
    failed = []
    for i in range(0, len(titles), 40):
        batch = titles[i:i + 40]
        d = api(site, {"action": "query", "prop": "revisions",
                       "rvprop": "content", "rvslots": "main",
                       "titles": "|".join(batch), "formatversion": "2"})
        for page in d["query"]["pages"]:
            title = page["title"]
            try:
                wikitext = page["revisions"][0]["slots"]["main"]["content"]
            except Exception:
                failed.append(title)
                continue
            record = parse_character(game, title, wikitext)
            if record:
                characters[title] = record
            else:
                failed.append(title)
    old_count = len(load_dataset(game).get("characters", {}))
    if len(characters) < MIN_COUNT.get(game, 50) or \
            (old_count and len(characters) < old_count * 0.8):
        return {"ok": False, "game": game,
                "error": (f"同步结果异常：只解析到{len(characters)}个角色"
                          f"（旧数据{old_count}个），未覆盖旧数据"),
                "failed": failed[:20]}
    dataset = {
        "game": game,
        "source": ("哔哩哔哩游戏Wiki " + (
            "模板嵌入页 " + "/".join(EMBEDDED_TEMPLATES[game])
            if game in EMBEDDED_TEMPLATES else "Category:角色")),
        "updated_at": datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
        "characters": characters,
    }
    save_dataset(game, dataset)
    return {"ok": True, "game": game, "count": len(characters),
            "skipped": len(failed), "skipped_names": failed[:20],
            "path": dataset_path(game), "updated_at": dataset["updated_at"]}


DAILY_TALENT = {
    0: ["自由", "繁荣", "浮世", "诤言", "公平", "角逐", "月光", "慈爱"],
    1: ["抗争", "勤劳", "风雅", "巧思", "正义", "焚燔", "乐园", "坚忍"],
    2: ["诗文", "黄金", "天光", "笃行", "秩序", "纷争", "浪迹", "荣光"],
}


def daily_materials():
    """Today's farmable talent-book series (local rotation table)."""
    now = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8)))
    day = now - datetime.timedelta(hours=4)  # 04:00 daily reset
    weekday = day.weekday()
    names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    chars = load_dataset("genshin")["characters"]
    by_series = {}
    for name, rec in chars.items():
        for line in rec.get("materials", {}).get("天赋材料", []):
            if "天赋材料序列" in line:
                series = line.split("：")[-1].strip()
                by_series.setdefault(series, []).append(name)
    if weekday == 6:
        lines = [f"今天{names[weekday]}，天赋材料秘境全部开放，三种都能选。"]
        series_list = DAILY_TALENT[0] + DAILY_TALENT[1] + DAILY_TALENT[2]
    else:
        series_list = DAILY_TALENT[weekday % 3]
        lines = [f"今天{names[weekday]}能刷的天赋材料："]
    for series in series_list:
        users = "、".join(by_series.get(series, [])[:8])
        lines.append(f"· {series}" + (f"（{users}）" if users else ""))
    lines.append("武器突破材料秘境同轮换。查某个角色的材料发 /材料 角色名，比如 /材料 芙宁娜")
    return {"ok": True, "text": "\n".join(lines),
            "source": "local-plugin-data"}


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "daily":
        print(json.dumps(daily_materials(), ensure_ascii=False))
        sys.exit(0)
    if args and args[0] == "sync":
        which = args[1] if len(args) > 1 else "all"
        which = GAME_ALIASES.get(which, which)
        games = list(SITES) if which == "all" else [which]
        if any(g not in SITES for g in games):
            print(json.dumps(
                {"ok": False,
                 "error": "usage: guide.py sync [genshin|starrail|zzz|bh3|all]"},
                ensure_ascii=False))
            sys.exit(0)
        results = []
        for g in games:
            try:
                results.append(sync(g))
            except Exception as e:
                results.append({"ok": False, "game": g,
                                "error": f"同步失败：{type(e).__name__}"})
        alias_counts = None
        try:
            alias_counts = sync_aliases()
        except Exception as e:
            results.append({"ok": False, "game": "aliases",
                            "error": f"别名同步失败：{type(e).__name__}，保留旧别名表"})
        print(json.dumps({"ok": all(r["ok"] for r in results),
                          "results": results, "aliases": alias_counts},
                         ensure_ascii=False))
        sys.exit(0)
    game = GAME_ALIASES.get(args[0], args[0]) if args else ""
    if len(args) < 2 or (game not in SITES and game != "any"):
        print(json.dumps(
            {"ok": False,
             "error": ("usage: guide.py genshin|starrail|zzz|bh3|any "
                       "<角色名> [--materials] | guide.py sync [all]")},
            ensure_ascii=False))
        sys.exit(0)
    if game == "any":
        print(json.dumps(fetch_any(args[1], "--materials" in args),
                         ensure_ascii=False))
    else:
        print(json.dumps(fetch(game, args[1], "--materials" in args),
                         ensure_ascii=False))
