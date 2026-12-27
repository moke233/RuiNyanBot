#!/usr/bin/env python3
"""寒霜启示录玩家查询 (Whiteout Stats API)。
GET https://api.whiteoutstats.com/v1/players/{id}?include=base
Authorization: Bearer <key>，key 存 data/whiteoutstats_key.txt (0600)。
数据最多旧1小时，兵线/援军实时行军信息接口没有。
"""
import json, os, re, urllib.request, urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
KEY_PATH = os.environ.get("WHITEOUTSTATS_KEY_PATH") or os.path.join(
    BASE, "data", "whiteoutstats_key.txt")
API = "https://api.whiteoutstats.com/v1/players/{}?include=base"
TZ = ZoneInfo("Asia/Shanghai")

def _key():
    try:
        return open(KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        return ""

def fetch_player(pid, opener=None):
    """返回 (player_dict, error_str)。opener 可注入 mock。"""
    key = _key()
    if not key:
        return None, "nokey"
    req = urllib.request.Request(
        API.format(pid),
        headers={"Authorization": f"Bearer {key}",
                 "User-Agent": "Mozilla/5.0"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return None, f"http{e.code}"
    except Exception as e:
        return None, type(e).__name__
    player = data.get("player") if isinstance(data, dict) else None
    if not player:
        return None, "notfound"
    return player, ""

def _fmt_num(n, ja=False):
    try:
        n = float(n)
    except Exception:
        return str(n) if n not in (None, "") else "?"
    if n >= 1e8:
        return f"{n/1e8:.2f}{'億' if ja else '亿'}"
    if n >= 1e4:
        return f"{n/1e4:.1f}万"
    return f"{int(n)}"

def _fmt_shield(ts, ja):
    try:
        ts = int(ts)
    except Exception:
        return None
    if ts <= 0:
        return "なし" if ja else "无盾"
    if ts > 1e12:
        ts //= 1000
    dt = datetime.fromtimestamp(ts, TZ)
    return dt.strftime("%Y/%m/%d %H:%M")

def format_player(p, ja=False):
    nick = p.get("nick_name") or "?"
    kid = p.get("kid", "?")
    power = _fmt_num(p.get("power"), ja)
    furnace = p.get("furnace_level", "?")
    vip = p.get("vip", "?")
    x, y = p.get("x"), p.get("y")
    kills = _fmt_num(p.get("kills"), ja)
    shield = _fmt_shield(p.get("shield_endtime"), ja)
    al = p.get("alliance") or {}
    if al:
        al_txt = f"[{al.get('abbr','')}] {al.get('name','')}".strip()
        if al.get("rank_label") or al.get("rank"):
            al_txt += f"（{al.get('rank_label') or al.get('rank')}）"
    else:
        al_txt = "なし" if ja else "无联盟"
    coord = f"({x}, {y})" if x is not None and y is not None else "?"
    if ja:
        lines = [
            f"❄️ {nick}（{kid}鯖）",
            f"戦力 {power}｜溶鉱炉 {furnace}｜VIP {vip}",
            f"座標 {coord}｜キル {kills}",
            f"シールド {shield or '?'}｜同盟 {al_txt}",
            "※データは最大1時間古い場合があります",
        ]
    else:
        lines = [
            f"❄️ {nick}（{kid}区）",
            f"战力 {power}｜熔炉 {furnace}级｜VIP {vip}",
            f"坐标 {coord}｜击杀 {kills}",
            f"护盾 {shield or '?'}｜联盟 {al_txt}",
            "※数据可能旧1小时",
        ]
    return "\n".join(lines)

def player_query(ctx, lang, arg):
    platform = str(ctx.get("platform") or "qq").lower()
    ja = ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang") and (lang == "ja" or platform == "dc"))
    m = re.search(r"\d{5,12}", arg or "")
    if not m:
        return {"ok": True, "text": (
            "使い方：/プレイヤー検索 プレイヤーID" if ja
            else "用法：/玩家查询 玩家ID")}
    pid = m.group(0)
    player, err = fetch_player(pid)
    if err == "nokey":
        return {"ok": True, "text": (
            "プレイヤー検索はまだAPIキーが設定されていません" if ja
            else "玩家查询还没配API key，配好就能查")}
    if err:
        return {"ok": True, "text": (
            f"見つかりませんでした（{err}）" if ja
            else f"没查到这个玩家（{err}）")}
    return {"ok": True, "text": format_player(player, ja)}

API_BASE = "https://api.whiteoutstats.com/v1"

def _fetch(path):
    key = _key()
    if not key:
        return None, "nokey"
    req = urllib.request.Request(API_BASE + path, headers={
        "Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8")), ""
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 4:
                return None, f"http{e.code}"
        except Exception as e:
            if attempt == 4:
                return None, type(e).__name__
        import time; time.sleep(1 + attempt)

def _ja(ctx, lang):
    return ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
        and (lang == "ja" or str(ctx.get("platform") or "").lower() == "dc"))

def _err(ja, err, what_ja="見つかりませんでした", what_zh="没查到"):
    if err == "nokey":
        return {"ok": True, "text": "APIキーが未設定です" if ja else "还没配API key"}
    if err.startswith("http404"):
        return {"ok": True, "text": f"{what_ja}" if ja else f"{what_zh}"}
    return {"ok": True, "text": "サーバーが不安定です。少し待って再試行してください" if ja else "接口不稳，稍后再试"}

def _pid(arg, ja, usage_ja, usage_zh):
    m = re.search(r"\d{5,12}", arg or "")
    if not m:
        return None, {"ok": True, "text": usage_ja if ja else usage_zh}
    return m.group(0), None

def _head(data, ja):
    p = (data or {}).get("player") or {}
    nick = p.get("nick_name") or (data or {}).get("nick_name") or "?"
    kid = p.get("kid") or (data or {}).get("kid") or "?"
    return f"❄️ {nick}（{kid}{'鯖' if ja else '区'}）"

def heroes_query(ctx, lang, arg):
    ja = _ja(ctx, lang)
    pid, bad = _pid(arg, ja, "使い方：/プレイヤーヒーロー プレイヤーID", "用法：/玩家英雄 玩家ID")
    if bad: return bad
    data, err = _fetch(f"/players/{pid}?include=base,heroes")
    if err: return _err(ja, err)
    heroes = data.get("heroes") or (data.get("player") or {}).get("heroes") or []
    lines = [_head(data, ja), "🏹 競技場防衛ヒーロー" if ja else "🏹 竞技场防守英雄"]
    if not heroes:
        lines.append("データなし" if ja else "暂无英雄数据")
    for h in heroes[:10]:
        name = h.get("name") or h.get("id") or "?"
        lv = h.get("level", "?"); star = h.get("star_label") or h.get("stars") or h.get("star") or ""
        pw = _fmt_num(h.get("power"), ja)
        ex = h.get("exclusive_gear") or {}
        ex_txt = f"｜専用{ex.get('level','?')}" if ja and ex else (f"｜专武{ex.get('level','?')}" if ex else "")
        lines.append(f"・{name} Lv{lv} {star} {pw}{ex_txt}")
    lines.append("※データは最大1時間古い場合があります" if ja else "※数据可能旧1小时")
    return {"ok": True, "text": "\n".join(lines)}

def gear_query(ctx, lang, arg):
    ja = _ja(ctx, lang)
    pid, bad = _pid(arg, ja, "使い方：/プレイヤー装備 プレイヤーID", "用法：/玩家装备 玩家ID")
    if bad: return bad
    data, err = _fetch(f"/players/{pid}?include=base,chief_gear")
    if err: return _err(ja, err)
    cg = data.get("chief_gear") or {}
    lines = [_head(data, ja), "🛡️ 領主装備" if ja else "🛡️ 领主装备"]
    if cg.get("hidden"):
        lines.append("非公開" if ja else "装备已隐藏")
    items = cg.get("items") or []
    if not items and not cg.get("hidden"):
        lines.append("データなし" if ja else "暂无装备数据")
    for it in items[:10]:
        lines.append(f"・{it.get('name') or it.get('slot') or '?'} "
                     f"{it.get('quality','')} T{it.get('tier','?')} ★{it.get('star','?')} "
                     f"+{it.get('strength_level','?')}")
    return {"ok": True, "text": "\n".join(lines)}

def troops_query(ctx, lang, arg):
    ja = _ja(ctx, lang)
    pid, bad = _pid(arg, ja, "使い方：/プレイヤー兵種 プレイヤーID", "用法：/玩家兵种 玩家ID")
    if bad: return bad
    data, err = _fetch(f"/players/{pid}?include=base,troops")
    if err: return _err(ja, err)
    troops = data.get("troops") or []
    names = {"infantry": ("歩兵", "步兵"), "lancer": ("槍兵", "枪兵"),
             "marksman": ("射手", "射手")}
    lines = [_head(data, ja), "⚔️ 兵種" if ja else "⚔️ 兵种"]
    if not troops:
        lines.append("データなし" if ja else "暂无兵种数据")
    for t in troops:
        n = names.get(t.get("type"), (t.get("type"), t.get("type")))[0 if ja else 1]
        fc = t.get("fire_crystal_level") or 0
        lines.append(f"・{n} T{t.get('tier','?')}" + (f" FC{fc}" if fc else ""))
    return {"ok": True, "text": "\n".join(lines)}

def ranks_query(ctx, lang, arg):
    ja = _ja(ctx, lang)
    pid, bad = _pid(arg, ja, "使い方：/プレイヤーランク プレイヤーID", "用法：/玩家排名 玩家ID")
    if bad: return bad
    data, err = _fetch(f"/players/{pid}?include=base,ranks")
    if err: return _err(ja, err)
    r = data.get("ranks") or {}
    fields = [("power", "戦力", "战力"), ("kills", "キル", "击杀"),
              ("furnace_level", "溶鉱炉", "熔炉"), ("migrant_score", "移民", "移民分"),
              ("labyrinth", "迷宮", "迷宫")]
    lines = [_head(data, ja), "🏆 鯖内ランク" if ja else "🏆 区内排名"]
    for key, jn, zn in fields:
        if r.get(key) is not None or r.get(key + "_rank") is not None:
            lines.append(f"・{jn if ja else zn} {_fmt_num(r.get(key), ja)}"
                         f"（{'#' if ja else '第'}{r.get(key+'_rank','?')}{'位' if not ja else ''}）")
    for b in (r.get("leaderboards") or [])[:5]:
        lines.append(f"・{b.get('name')} {_fmt_num(b.get('value'), ja)} #{b.get('state_rank','?')}")
    if len(lines) == 2:
        lines.append("データなし" if ja else "暂无排名数据")
    return {"ok": True, "text": "\n".join(lines)}

def stats_query(ctx, lang, arg):
    ja = _ja(ctx, lang)
    pid, bad = _pid(arg, ja, "使い方：/戦力構成 プレイヤーID", "用法：/战力构成 玩家ID")
    if bad: return bad
    data, err = _fetch(f"/players/{pid}/stats")
    if err: return _err(ja, err)
    s = data.get("stats") or {}
    fields = [("troop_power", "兵士", "部队"), ("building_power", "建物", "建筑"),
              ("research_power", "研究", "研究"), ("hero_power", "ヒーロー", "英雄"),
              ("hero_gear_power", "ヒーロー装備", "英雄装备"),
              ("chief_gear_power", "領主装備", "领主装备"),
              ("chief_charm_power", "領主チャーム", "领主饰品"),
              ("pet_power", "ペット", "宠物"), ("expert_power", "専門家", "专家")]
    lines = [_head(data, ja), "📊 戦力構成" if ja else "📊 战力构成"]
    for key, jn, zn in fields:
        v = s.get(key)
        if isinstance(v, dict) and v.get("value") is not None:
            lines.append(f"・{jn if ja else zn} {_fmt_num(v['value'], ja)} #{v.get('rank','?')}")
    if len(lines) == 2:
        lines.append("集計中、少し待って再試行" if ja else "统计采集中，稍后再查")
    return {"ok": True, "text": "\n".join(lines)}

def _alliance_args(arg, ja, usage_ja, usage_zh):
    parts = (arg or "").split()
    if len(parts) < 2 or not parts[0].isdigit():
        return None, None, {"ok": True, "text": usage_ja if ja else usage_zh}
    return parts[0], parts[1], None

def alliance_query(ctx, lang, arg):
    ja = _ja(ctx, lang)
    kid, tag, bad = _alliance_args(arg, ja, "使い方：/同盟検索 鯖番号 略称", "用法：/联盟查询 区号 联盟简称")
    if bad: return bad
    import urllib.parse
    data, err = _fetch(f"/alliances/{kid}/{urllib.parse.quote(tag)}?include=info")
    if err: return _err(ja, err, "同盟が見つかりません", "没查到这个联盟")
    a = data.get("alliance") or {}
    if ja:
        lines = [f"🏰 [{a.get('abbr',tag)}] {a.get('name','?')}（{kid}鯖）",
                 f"戦力 {_fmt_num(a.get('power'), ja)}｜メンバー {a.get('count','?')}｜盟主 {a.get('leader_name','?')}",
                 f"鯖内戦力ランク #{a.get('power_rank','?')}"]
    else:
        lines = [f"🏰 [{a.get('abbr',tag)}] {a.get('name','?')}（{kid}区）",
                 f"战力 {_fmt_num(a.get('power'))}｜人数 {a.get('count','?')}｜盟主 {a.get('leader_name','?')}",
                 f"区内战力第{a.get('power_rank','?')}名"]
    return {"ok": True, "text": "\n".join(lines)}

def alliance_members(ctx, lang, arg):
    ja = _ja(ctx, lang)
    kid, tag, bad = _alliance_args(arg, ja, "使い方：/同盟メンバー 鯖番号 略称", "用法：/联盟成员 区号 简称")
    if bad: return bad
    import urllib.parse
    data, err = _fetch(f"/alliances/{kid}/{urllib.parse.quote(tag)}?include=info,roster")
    if err: return _err(ja, err, "同盟が見つかりません", "没查到这个联盟")
    a = data.get("alliance") or {}
    members = sorted(data.get("members") or [], key=lambda m: -(m.get("power") or 0))
    lines = [f"🏰 [{a.get('abbr',tag)}] {a.get('name','')} "
             f"{'メンバー' if ja else '成员'} {len(members)}"]
    for m in members[:20]:
        lines.append(f"・{m.get('nick_name','?')} {_fmt_num(m.get('power'), ja)}"
                     f" R{m.get('alliance_rank','?')}")
    if len(members) > 20:
        lines.append(f"…他{len(members)-20}人" if ja else f"…还有{len(members)-20}人")
    return {"ok": True, "text": "\n".join(lines)}

def state_ranks(ctx, lang, arg):
    ja = _ja(ctx, lang)
    m = re.search(r"\d{1,6}", arg or "")
    if not m:
        return {"ok": True, "text": "使い方：/鯖ランキング 鯖番号" if ja else "用法：/区排行榜 区号"}
    kid = m.group(0)
    data, err = _fetch(f"/states/{kid}/ranks?limit=10")
    if err: return _err(ja, err, "鯖が見つかりません", "没查到这个区")
    boards = data.get("boards") or []
    board = next((b for b in boards if b.get("key") == "personal_power"), None)
    rows = (board or {}).get("rows") or data.get("ranks") or []
    lines = [f"🏆 {kid}{'鯖' if ja else '区'} "
             f"{'戦力ランキング' if ja else '战力排行榜'}"]
    for i, r in enumerate(rows[:10], 1):
        if isinstance(r, dict):
            lines.append(f"{i}. {r.get('nick_name') or r.get('name') or '?'} "
                         f"{_fmt_num(r.get('score') or r.get('power') or r.get('value'), ja)}")
    if len(lines) == 1:
        lines.append("データなし" if ja else "暂无排行数据")
    return {"ok": True, "text": "\n".join(lines)}
