#!/usr/bin/env python3
"""第三批模块D：游戏工具深化 + 活动。

协调者合并（与 batch1/batch2 同接口）:
  python3 batch3_tools.py <sub> --ctx '<json>' --arg '<参数>'
  输出一行 JSON {ok:true,text,action?} / {ok:false,error|unknown}
建议 routes（cmd -> sub，本文件也接受中文 cmd 名作 sub）:
  反制配队->counter 配装反搜->gear 收藏清单->collection 环境增益->env
  集结->rally 寒霜计算->wos 周常看板->weekly 小众->niche
  提案审批->proposal 每日一问->ama 秘密搭子->buddy 舞台->stage
  AA分账->aa 习惯打卡->checkin
catalog: data/batch3/catalog_tools.json（四语，example 原样可跑；
  小众 groups=["opt-in"] 默认不进菜单、按群开关，Epic 已在订阅中心不重复）。
状态: data/batch3/tools_state.json（0600+flock+原子写；
  env BATCH3_TOOLS_STATE 覆盖供自测，BATCH3_NO_NET=1 关闭网络查询）。
口径（收紧）:
  - 工具/活动不耗 batch2_core 行动力（产出型共享池，查看/互动不耗）。
  - 攻略/收藏/环境/寒霜数值都是本地人工整理小库，逐项标注估算/来源/
    更新时间/可能过时，不装成熟工具；寒霜活动时间各盟自排不硬编码。
  - 截图走 batch2_tools 已有 OCR/词条解析，识别不到明说降级，不假装。
  - 网络查询（小众）默认关、按群选装、限频+缓存+主机白名单，失败明说
    不绕风控；开关/审批/开奖等管理动作需 owner/admin/rule_break。
  - rule_break 跳过冷却/条数上限/管理权限，不跳过 SSRF 防护、长度硬上限、
    秘密搭子排除互配与 AA 计算本身。
  - 周常/收藏不做群排名羞辱；AMA 在 QQ 明说后台可见、不是真匿名；
    AA 只计算不碰支付；舞台是文字队列，DC 语音举手明说需客户端操作；
    秘密搭子开奖只走 action.private_messages，群里不公布配对。
  - 集结倒计时只在 /集结 检查 被调用时报关键节点（30/10/5/1/0 分），
    不逐秒刷；打卡播报只在有人问时合并播，不整点报时。
"""
import argparse, fcntl, hashlib, itertools, json, os, random, re, sys
import time, urllib.parse, urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH3_TOOLS_STATE") or os.path.join(
    BASE, "data", "batch3", "tools_state.json")
CATALOG_PATH = os.path.join(BASE, "data", "batch3", "catalog_tools.json")
TZ = ZoneInfo("Asia/Shanghai")
LIB_UPDATED = "2026-12-18"
NO_NET = os.environ.get("BATCH3_NO_NET") == "1"


def ok(text, **kw):
    return {"ok": True, "text": text, **kw}


def lang_of(ctx):
    lang = ctx.get("menu_lang") or ctx.get("trigger_lang")
    if lang in ("zh", "zh-tw", "ja", "en"):
        return lang
    return "ja" if ctx.get("platform") == "dc" else "zh"


def T(ctx, zh, ja=None, en=None):
    """关键文案四语：ja 必备，en 有则用，zh-tw 暂同 zh（catalog 有繁体名）。"""
    lang = lang_of(ctx)
    if lang == "ja" and ja:
        return ja
    if lang == "en" and en:
        return en
    return zh


def uid_of(ctx):
    return str(ctx.get("uid") or "").strip() or f"name:{name_of(ctx)}"


def name_of(ctx):
    n = re.sub(r"[\r\n\t]+", " ", str(ctx.get("name") or "群友")).strip()
    return (n[:32] or "群友")


def gkey(ctx):
    gk = str(ctx.get("group_key") or "").strip()
    return gk or f"{ctx.get('platform') or 'qq'}:private:{uid_of(ctx)}"


def is_private(ctx):
    return ctx.get("group_kind") == "c2c" or not ctx.get("group_key")


def rb(ctx):
    return bool(ctx.get("rule_break"))


def is_admin(ctx):
    # rule_break 只跳冷却/上限, 不等于管理员(审批/开奖/开关要 owner/管理员)
    return bool(ctx.get("is_owner") or ctx.get("is_admin"))


def now():
    return datetime.now(TZ)


def today():
    return now().strftime("%Y-%m-%d")


def week_key(d=None):
    d = d or now().date()
    return (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")


def clean(s, cap=120):
    return re.sub(r"[\r\n]+", " ", str(s or "")).strip()[:cap]


# ------------------------------------------------------------------ state
def empty_state():
    return {"counter_votes": {}, "gear": {}, "collection": {},
            "env_overrides": {}, "rally": {}, "weekly": {"users": {},
            "board": {}}, "niche": {"groups": {}, "cache": {}, "rate": {}},
            "proposals": {}, "ama": {}, "buddy": {}, "stage": {},
            "checkin": {}, "cooldown": {}, "seq": {}}


def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.chmod(STATE_PATH + ".lock", 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                st = json.load(f)
            if not isinstance(st, dict):
                raise ValueError("tools_state 格式异常")
        except FileNotFoundError:
            st = empty_state()
        except Exception:
            return {"ok": False, "error": "状态文件损坏，已停下没敢覆盖，找主人处理。"}
        for k, v in empty_state().items():
            st.setdefault(k, v)
        result = fn(st)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        fd2 = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd2, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
            f.flush(); os.fsync(f.fileno())
        os.replace(tmp, STATE_PATH)
        os.chmod(STATE_PATH, 0o600)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def cooldown_hit(st, ctx, key, secs):
    """同人同动作冷却（收紧防刷）；rule_break 跳过。命中返回剩余秒。"""
    if rb(ctx):
        return 0
    k = f"{uid_of(ctx)}:{key}"
    left = st["cooldown"].get(k, 0) + secs - time.time()
    if left > 0:
        return int(left) + 1
    st["cooldown"][k] = time.time()
    if len(st["cooldown"]) > 2000:
        cut = time.time() - 3600
        st["cooldown"] = {a: b for a, b in st["cooldown"].items() if b > cut}
    return 0


def next_seq(st, key):
    st["seq"][key] = int(st["seq"].get(key, 0)) + 1
    return st["seq"][key]


# ------------------------------------------------------- 本地角色/敌人数据
_CHAR_CACHE = None


def characters():
    """data/plugin 原神/星铁角色（元素/命途），只读复用不重复建库。"""
    global _CHAR_CACHE
    if _CHAR_CACHE is None:
        _CHAR_CACHE = {}
        for fn in ("genshin_characters.json", "starrail_characters.json"):
            try:
                d = json.load(open(os.path.join(BASE, "data", "plugin", fn),
                                   encoding="utf-8"))
                for name, c in (d.get("characters") or {}).items():
                    basic = c.get("basic") or []
                    _CHAR_CACHE[name] = {
                        "game": d.get("game"), "star": basic[0] if basic else "",
                        "elem": basic[1] if len(basic) > 1 else "",
                        "role": basic[2] if len(basic) > 2 else ""}
            except Exception:
                pass
    return _CHAR_CACHE


def enemy_index():
    try:
        d = json.load(open(os.path.join(BASE, "data", "batch1",
                                        "enemy_index.json"), encoding="utf-8"))
        return d.get("enemies") or []
    except Exception:
        return []


def ocr_ctx(ctx):
    """截图走 batch2_tools 已有 OCR；返回 (text, note)，失败明说。"""
    if ctx.get("_ocr_text") is not None:
        return ctx.get("_ocr_text") or "", ctx.get("_ocr_note") or ""
    if not ctx.get("image_path"):
        return "", "没收到截图文件"
    try:
        sys.path.insert(0, BASE)
        import batch2_tools
        text, note = batch2_tools.ocr_image(ctx["image_path"])
        return text or "", note or ""
    except Exception as e:
        return "", f"已有截图识别调用失败（{type(e).__name__}）"


# ================================================================ 反制配队
# 人工整理小库：队伍是常见解法示例，不是当期最优保证，可能过时。
COUNTER_LIB = [
    {"name": "无相之雷", "aliases": ["雷无相"], "game": "原神",
     "weak": "免疫雷；棱镜阶段用草/火/冰清小棱镜", "avoid": "纯雷队",
     "teams": [["纳西妲", "久岐忍", "行秋", "瑶瑶"],
               ["胡桃", "行秋", "夜兰", "钟离"],
               ["神里绫华", "申鹤", "枫原万叶", "珊瑚宫心海"]]},
    {"name": "无相之火", "aliases": ["火无相"], "game": "原神",
     "weak": "火盾先用水/冰破盾再输出", "avoid": "纯火队",
     "teams": [["那维莱特", "芙宁娜", "枫原万叶", "钟离"],
               ["神里绫华", "申鹤", "枫原万叶", "珊瑚宫心海"]]},
    {"name": "急冻树", "aliases": ["冰树"], "game": "原神",
     "weak": "火打花冠/根部弱点瘫痪", "avoid": "纯冰队",
     "teams": [["胡桃", "行秋", "夜兰", "钟离"],
               ["宵宫", "行秋", "云堇", "钟离"]]},
    {"name": "爆炎树", "aliases": ["火树"], "game": "原神",
     "weak": "水打花冠/根部弱点", "avoid": "纯火队",
     "teams": [["那维莱特", "芙宁娜", "枫原万叶", "白术"],
               ["达达利亚", "香菱", "班尼特", "枫原万叶"]]},
    {"name": "纯水精灵", "aliases": ["纯水"], "game": "原神",
     "weak": "水免疫；冰冻/雷感电清召唤物", "avoid": "纯水队",
     "teams": [["神里绫华", "申鹤", "枫原万叶", "珊瑚宫心海"],
               ["雷电将军", "香菱", "行秋", "班尼特"]]},
    {"name": "魔偶剑鬼", "aliases": ["剑鬼"], "game": "原神",
     "weak": "冰风双抗偏高，火/雷/水反应更稳；注意格挡反击",
     "avoid": "纯冰/纯风队",
     "teams": [["胡桃", "行秋", "夜兰", "钟离"],
               ["雷电将军", "香菱", "行秋", "班尼特"]]},
    {"name": "深渊12层", "aliases": ["深渊", "12层", "螺旋12层"], "game": "原神",
     "weak": "当期敌人/祝福以游戏内为准，这里只给通用双队骨架",
     "avoid": "两队抢同一核心角色",
     "teams": [["那维莱特", "芙宁娜", "枫原万叶", "白术"],
               ["胡桃", "行秋", "夜兰", "钟离"],
               ["纳西妲", "久岐忍", "行秋", "瑶瑶"]]},
    {"name": "幻想真境剧诗", "aliases": ["剧诗"], "game": "原神",
     "weak": "限定元素+角色借用规则以当期为准，多备同元素角色",
     "avoid": "只养一队",
     "teams": [["那维莱特", "芙宁娜", "行秋", "夜兰"],
               ["胡桃", "香菱", "班尼特", "托马"]]},
    {"name": "混沌回忆12", "aliases": ["混沌回忆", "混沌12"], "game": "星铁",
     "weak": "当期弱点/增益以游戏内为准，这里只给通用双队骨架",
     "avoid": "两队抢同一限定辅助",
     "teams": [["黄泉", "椒丘", "银狼", "砂金"],
               ["流萤", "阮•梅", "姬子", "灵砂"]]},
    {"name": "虚构叙事", "aliases": ["虚构"], "game": "星铁",
     "weak": "群攻/追击清杂优先，当期增益以游戏内为准", "avoid": "纯单体队硬打",
     "teams": [["姬子", "黑塔", "阮•梅", "藿藿"],
               ["翡翠", "姬子", "知更鸟", "砂金"]]},
    {"name": "末日幻影", "aliases": ["末日"], "game": "星铁",
     "weak": "击破韧性条抢行动值，当期弱点以游戏内为准", "avoid": "不带击破手段",
     "teams": [["流萤", "阮•梅", "姬子", "灵砂"],
               ["黄泉", "椒丘", "银狼", "砂金"]]},
    {"name": "萨姆", "aliases": ["流萤boss"], "game": "星铁",
     "weak": "注意燃烧状态与弱点（以游戏内图鉴为准），带净化/奶更稳",
     "avoid": "无生存位",
     "teams": [["黄泉", "椒丘", "银狼", "砂金"],
               ["镜流", "布洛妮娅", "佩拉", "罗刹"]]},
    {"name": "砂金", "aliases": ["砂金boss"], "game": "星铁",
     "weak": "骰子阶段群攻清点数更稳（以游戏内为准）", "avoid": "纯单体无群攻",
     "teams": [["姬子", "黑塔", "阮•梅", "藿藿"],
               ["黄泉", "椒丘", "银狼", "符玄"]]},
    {"name": "可可利亚", "aliases": ["可可"], "game": "星铁",
     "weak": "冰弱点常见（以游戏内为准），注意召唤冰柱",
     "avoid": "无生存位",
     "teams": [["姬子", "艾丝妲", "阮•梅", "藿藿"],
               ["希儿", "银狼", "布洛妮娅", "符玄"]]},
]


def find_counter(query):
    q = clean(query, 40)
    for e in COUNTER_LIB:
        if q == e["name"] or q in e["aliases"]:
            return e
    for e in COUNTER_LIB:
        if q and (q in e["name"] or any(q in a for a in e["aliases"])):
            return e
    for e in enemy_index():
        if q == e.get("name") or q in (e.get("aliases") or []):
            return {"name": e["name"], "game": e.get("game", ""),
                    "weak": e.get("weakness", ""), "avoid": "",
                    "teams": [], "index_only": True,
                    "tips": e.get("tips", "")}
    return None


def element_candidates(weak_text, game, used):
    """索引兜底：从本地角色库按弱点里提到的元素挑候选（粗配，标注）。"""
    chars = characters()
    elems = [e for e in "火水冰雷风岩草量子虚数物理" if e in (weak_text or "")]
    out = []
    for elem in elems:
        pool = [n for n, c in chars.items()
                if c["elem"] == elem and n not in used
                and ((game == "原神") == (c["game"] == "genshin"))]
        pool.sort(key=lambda n: (chars[n]["star"] != "5星", n))
        out.extend(pool[:3])
    return out[:8]


def cmd_counter(ctx, arg, st):
    text = clean(arg, 300)
    head = text.split()[0] if text else ""
    note = T(ctx, f"（本地人工整理小库 {LIB_UPDATED} 更新，可能过时；"
                  "当期敌人/祝福以游戏内为准）",
             f"（手作業の小さな攻略庫 {LIB_UPDATED} 更新、古い可能性あり。"
             "当期の敵・祝福はゲーム内が正）",
             f"(hand-kept local guide, updated {LIB_UPDATED}, may be stale)")
    if not text or head in ("列表", "list", "一覧"):
        names = "、".join(e["name"] for e in COUNTER_LIB)
        return ok(T(ctx, "🧭 反制配队小库有：", "🧭 反制編成の庫：",
                    "🧭 Counter-team library: ") + names +
                  f"\n用法：/反制配队 <敌人/关卡> [2队] [我有 角色…]；"
                  f"多目标用 + 连接，如 /反制配队 无相之雷+急冻树\n{note}")
    if head in ("赞", "踩", "👍", "👎"):
        parts = text.split()
        if len(parts) < 3 or not parts[2].isdigit():
            return ok("用法：/反制配队 赞 <敌人> <队号>（踩同理），队号看推荐里的「队N」")
        entry = find_counter(parts[1])
        if not entry or not entry.get("teams"):
            return ok(f"小库里没有「{parts[1]}」的可投票队伍。{note}")
        idx = int(parts[2]) - 1
        if not (0 <= idx < len(entry["teams"])):
            return ok(f"「{entry['name']}」只有 {len(entry['teams'])} 队，没有队{parts[2]}。")
        votes = st["counter_votes"].setdefault(entry["name"], {})
        mine = votes.setdefault(str(idx), {})
        mine[uid_of(ctx)] = 1 if head in ("赞", "👍") else -1
        score = sum(mine.values())
        return ok(f"{'👍' if head in ('赞', '👍') else '👎'} 已记："
                  f"{entry['name']} 队{idx+1} 当前净票 {score:+d}，"
                  "下次推荐按净票调排序（同一人改票覆盖旧票）。")
    if head in ("截图", "图") or ctx.get("image_path"):
        ocr, onote = ocr_ctx(ctx)
        hit = None
        for e in COUNTER_LIB + [{"name": x["name"], "aliases": x.get("aliases", [])}
                                for x in enemy_index()]:
            if e["name"] in ocr or any(a and a in ocr for a in e.get("aliases", [])):
                hit = e["name"]; break
        if not hit:
            return ok(T(ctx, f"📸 截图反制：{onote or 'OCR 没匹配到敌人名'}，"
                        "没识别出来就不假装。降级：把敌人/关卡名打字发我，"
                        "如 /反制配队 无相之雷。发图前记得裁掉 UID。",
                        "📸 スクショ反制：敵名を認識できませんでした。"
                        "敵名を文字で送ってください。例 /反制配队 无相之雷"))
        text = hit + (" " + text.split(None, 1)[1] if head in ("截图", "图")
                      and len(text.split(None, 1)) > 1 else "")
    owned = []
    m = re.search(r"(?:我有|拥有|box)[:：]?\s*(.+)$", text)
    if m:
        owned = [w for w in re.split(r"[\s,，、]+", m.group(1)) if w][:40]
        text = text[:m.start()].strip()
    n_teams = 2  # 默认推荐多队
    explicit_teams = False
    m = re.search(r"([123])\s*队", text)
    if m:
        n_teams = int(m.group(1)); explicit_teams = True
        text = text.replace(m.group(0), " ").strip()
    targets = [t.strip() for t in re.split(r"[+＋、]", text) if t.strip()][:3]
    if not targets:
        return ok("用法：/反制配队 <敌人/关卡> [2队] [我有 角色…]")
    used, lines = set(), [T(ctx, "🧭 反制配队", "🧭 反制編成",
                            "🧭 Counter teams")]
    for target in targets:
        entry = find_counter(target)
        if not entry:
            sug = [e["name"] for e in COUNTER_LIB if target[:2] in e["name"]]
            lines.append(f"· 「{target}」本地小库没有"
                         + (f"，相近：{'、'.join(sug)}" if sug else "")
                         + "。不瞎编队伍；弱点可先 /敌人 " + target + " 看。")
            continue
        lines.append(f"【{entry['name']}】{entry.get('game','')} "
                     f"弱点/机制：{entry.get('weak','')}"
                     + (f"；避开：{entry['avoid']}" if entry.get("avoid") else ""))
        if entry.get("index_only"):
            cand = element_candidates(entry.get("weak", ""), entry.get("game", ""), used)
            lines.append("  小库暂无现成队伍，按弱点元素从本地角色库粗配候选："
                         + ("、".join(cand) if cand else "（没挑出来）")
                         + (f"；{entry.get('tips','')}" if entry.get("tips") else ""))
            continue
        votes = st["counter_votes"].get(entry["name"], {})
        scored = []
        for i, team in enumerate(entry["teams"]):
            net = sum((votes.get(str(i)) or {}).values())
            have = sum(1 for c in team if c in owned)
            scored.append((-(net + (have * 2 if owned else 0)), i, team, net))
        scored.sort()
        shown = 0
        skipped = []
        limit = n_teams if explicit_teams or len(targets) == 1 else 1
        for _, i, team, net in scored:
            if shown >= max(limit, 1):
                break
            overlap = [c for c in team if c in used]
            if overlap and len(targets) > 1:
                skipped.append((i, team, net, overlap))
                continue
            mark = ""
            if owned:
                mark = "（有：" + ("、".join(c for c in team if c in owned) or "无") + \
                       "；缺：" + ("、".join(c for c in team if c not in owned) or "无") + "）"
            lines.append(f"  队{i+1}（净票{net:+d}）：{' + '.join(team)}{mark}")
            used.update(team); shown += 1
        if shown == 0 and skipped:
            i, team, net, overlap = skipped[0]
            lines.append(f"  队{i+1}（净票{net:+d}）：{' + '.join(team)}"
                         f"（与前面重复 {','.join(overlap)}，需替补，"
                         "没有不重复的现成队）")
            used.update(team)
        elif shown == 0:
            lines.append("  现成队伍都和前面重复了，换个核心或手动替补。")
    lines.append("点赞踩调排序：/反制配队 赞 <敌人> <队号>")
    lines.append(note)
    return ok("\n".join(lines))


# ================================================================ 配装反搜
STAT_ALIAS = [("暴击伤害", "暴击伤害"), ("暴伤", "暴击伤害"),
              ("暴击率", "暴击率"), ("暴率", "暴击率"),
              ("元素充能效率", "充能"), ("充能效率", "充能"), ("充能", "充能"),
              ("能量回复效率", "充能"), ("攻击力", "攻击"), ("攻击", "攻击"),
              ("生命值", "生命"), ("生命", "生命"), ("防御力", "防御"),
              ("防御", "防御"), ("元素精通", "精通"), ("精通", "精通"),
              ("击破特效", "击破"), ("击破", "击破"),
              ("效果命中", "命中"), ("命中", "命中"),
              ("效果抵抗", "抵抗"), ("抵抗", "抵抗"), ("速度", "速度")]
SLOTS = ["花", "羽", "沙", "杯", "冠", "头", "手", "躯干", "脚", "球", "绳",
         "截图"]
GEAR_NODE_CAP = 200000
GEAR_PER_SLOT_CAP = 12


def parse_piece_stats(s):
    stats = {}
    for alias, canon in STAT_ALIAS:
        m = re.search(re.escape(alias) + r"\s*[:：]?\s*([\d.]+)\s*%?", s)
        if m and canon not in stats:
            try:
                stats[canon] = float(m.group(1))
            except ValueError:
                pass
    return stats


def parse_pieces(text):
    """花:暴击率10.5,暴伤21 羽:充能11 ... -> [{slot,stats}]"""
    pieces = []
    for m in re.finditer(r"(" + "|".join(SLOTS) + r")\s*[:：]\s*([^\s]+)", text):
        stats = parse_piece_stats(m.group(2).replace("，", ","))
        if stats:
            pieces.append({"slot": m.group(1), "stats": stats})
    return pieces


def gear_search(pieces, thresholds):
    """按槽位组合反搜；上限防爆炸：每槽按相关性剪枝 + 节点上限 + 时限。"""
    by_slot = {}
    for i, p in enumerate(pieces):
        by_slot.setdefault(p["slot"], []).append((i, p))
    slots, pruned = [], 0
    for slot, lst in by_slot.items():
        def rel(item):
            return sum(min(item[1]["stats"].get(k, 0) / v, 1.5)
                       for k, v in thresholds.items() if v > 0)
        lst.sort(key=rel, reverse=True)
        if len(lst) > GEAR_PER_SLOT_CAP:
            pruned += len(lst) - GEAR_PER_SLOT_CAP
            lst = lst[:GEAR_PER_SLOT_CAP]
        slots.append((slot, lst))
    # 每槽各属性最大值，用于阈值剪枝
    suffix_max = [dict.fromkeys(thresholds, 0.0) for _ in range(len(slots) + 1)]
    for i in range(len(slots) - 1, -1, -1):
        for k in thresholds:
            suffix_max[i][k] = suffix_max[i + 1][k] + max(
                (p["stats"].get(k, 0) for _, p in slots[i][1]), default=0)
    best, closest, nodes = [], [None], [0]
    deadline = time.time() + 2.0

    def dfs(i, chosen, totals):
        nodes[0] += 1
        if nodes[0] > GEAR_NODE_CAP or (nodes[0] % 5000 == 0
                                        and time.time() > deadline):
            return True  # 截断
        if i == len(slots):
            deficit = sum(max(0.0, v - totals.get(k, 0)) / v
                          for k, v in thresholds.items() if v > 0)
            waste = sum(max(0.0, totals.get(k, 0) - v) / v
                        for k, v in thresholds.items() if v > 0)
            rec = (deficit, waste, list(chosen), dict(totals))
            if deficit == 0:
                best.append(rec); best.sort(key=lambda r: r[1])
                del best[3:]
            if closest[0] is None or (deficit, waste) < closest[0][:2]:
                closest[0] = rec
            return False
        for k, v in thresholds.items():
            if totals.get(k, 0) + suffix_max[i][k] < v and best:
                return False  # 已有达标解时剪掉不可能达标的分支
        for idx, p in slots[i][1]:
            for k, val in p["stats"].items():
                totals[k] = totals.get(k, 0) + val
            chosen.append((idx, p))
            cut = dfs(i + 1, chosen, totals)
            chosen.pop()
            for k, val in p["stats"].items():
                totals[k] -= val
            if cut:
                return True
        return False

    truncated = dfs(0, [], {})
    return {"best": best, "closest": closest[0], "nodes": nodes[0],
            "pruned": pruned, "truncated": bool(truncated),
            "slots": [s for s, _ in slots]}


def fmt_stats(stats):
    return " ".join(f"{k}{v:g}" for k, v in stats.items() if v)


def cmd_gear(ctx, arg, st):
    text = clean(arg, 2000)
    head = text.split()[0] if text else ""
    mine = st["gear"].setdefault(uid_of(ctx), [])
    usage = ("用法：\n· 导入：/配装反搜 导入 花:暴击率10.5,暴伤21 羽:充能11"
             "（槽位 花羽沙杯冠 / 头手躯干脚球绳，手输或截图）\n"
             "· 反搜：/配装反搜 充能>=180 暴击率>=70 暴伤>=140 速度>=134"
             "（也可同句带件一次性算）\n· /配装反搜 列表｜删 <编号>｜清空｜截图导入（带图）")
    if not text or head in ("帮助", "help"):
        return ok("🎒 配装反搜（从你导入的圣遗物/遗器里凑门槛）\n" + usage)
    if head in ("列表", "list"):
        if not mine:
            return ok("你还没导入件。\n" + usage)
        lines = [f"🎒 你导入的 {len(mine)} 件："]
        lines += [f"{i+1}. [{p['slot']}] {fmt_stats(p['stats'])}"
                  for i, p in enumerate(mine)]
        return ok("\n".join(lines))
    if head in ("清空", "clear"):
        n = len(mine); mine.clear()
        return ok(f"已清空你导入的 {n} 件。")
    if head in ("删", "删除", "del"):
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit() \
                and 1 <= int(parts[1]) <= len(mine):
            p = mine.pop(int(parts[1]) - 1)
            return ok(f"已删 [{p['slot']}] {fmt_stats(p['stats'])}，剩 {len(mine)} 件。")
        return ok("用法：/配装反搜 删 <编号>（编号看 /配装反搜 列表）")
    if head in ("截图导入", "截图") or (ctx.get("image_path") and head == "导入"):
        ocr, onote = ocr_ctx(ctx)
        stats = {}
        try:
            sys.path.insert(0, BASE)
            import batch2_tools
            raw = batch2_tools.parse_stats(ocr)
            conv = {"元素充能效率": "充能", "攻击力%": "攻击", "生命值%": "生命",
                    "防御力%": "防御", "元素精通": "精通", "击破特效": "击破",
                    "效果命中": "命中"}
            stats = {conv.get(k, k): v for k, v in raw.items()
                     if k != "伤害"}
        except Exception:
            stats = parse_piece_stats(ocr)
        if not stats:
            return ok(f"📸 截图导入：{onote or '没识别出词条'}，不假装导入成功。"
                      "降级手输：/配装反搜 导入 花:暴击率10.5,暴伤21。"
                      "发图前裁掉 UID。")
        cap = 200 if rb(ctx) else 60
        if len(mine) >= cap:
            return ok(f"导入件数到上限 {cap} 了，先删几件。")
        mine.append({"slot": "截图", "stats": stats})
        return ok(f"📸 已从截图导入 1 件（{onote}）：{fmt_stats(stats)}，"
                  f"你现在共 {len(mine)} 件。识别可能有误，/配装反搜 列表 核对。")
    inline = parse_pieces(text)
    thresholds = {}
    for alias, canon in STAT_ALIAS:
        m = re.search(re.escape(alias) + r"\s*(?:>=|≥|至少)\s*([\d.]+)", text)
        if m and canon not in thresholds:
            thresholds[canon] = float(m.group(1))
    if head in ("导入", "add") and not thresholds:
        if not inline:
            return ok("没解析出件，格式如 花:暴击率10.5,暴伤21 羽:充能11。\n" + usage)
        cap = 200 if rb(ctx) else 60
        room = cap - len(mine)
        if room <= 0:
            return ok(f"导入件数到上限 {cap} 了，先删几件。")
        add = inline[:min(room, 40 if rb(ctx) else 20)]
        mine.extend(add)
        return ok(f"🎒 已导入 {len(add)} 件，你现在共 {len(mine)} 件。"
                  "反搜：/配装反搜 充能>=180 暴击率>=70")
    if not thresholds:
        return ok("没看懂门槛，写成 充能>=180 暴击率>=70 暴伤>=140 速度>=134。\n"
                  + usage)
    pieces = inline if inline else mine
    if not pieces:
        return ok("你还没导入件，先 /配装反搜 导入 花:暴击率10.5,暴伤21 …，"
                  "或同句带件一次性算。")
    r = gear_search(pieces, thresholds)
    lines = [T(ctx, "🎒 配装反搜结果", "🎒 装備逆検索の結果",
               "🎒 Gear search results"),
             "门槛：" + " ".join(f"{k}>={v:g}" for k, v in thresholds.items())
             + f"；槽位 {'/'.join(r['slots'])}，查了 {r['nodes']} 个组合节点"
             + (f"，每槽剪枝掉 {r['pruned']} 件低相关件" if r["pruned"] else "")
             + ("（到计算上限截断，结果可能不是全局最优）" if r["truncated"] else "")]
    def show(rec, title):
        _, _, chosen, totals = rec
        parts = [f"[{p['slot']}]#{idx+1} {fmt_stats(p['stats'])}"
                 for idx, p in chosen]
        return [title, "  " + "；".join(parts),
                "  合计：" + fmt_stats({k: round(totals.get(k, 0), 1)
                                        for k in thresholds})]
    if r["best"]:
        for i, rec in enumerate(r["best"], 1):
            lines += show(rec, f"✅ 达标组合{i}（浪费最少优先）：")
    elif r["closest"]:
        lines.append("❌ 没有组合全达标，最接近的一组：")
        lines += show(r["closest"], "  最接近：")
        totals = r["closest"][3]
        lack = [f"{k} 还差 {v - totals.get(k, 0):g}"
                for k, v in thresholds.items() if totals.get(k, 0) < v]
        lines.append("  缺口：" + "、".join(lack))
    lines.append("只算你导入件的词条合计，不含主词条/套装/武器/角色基础值，"
                 "凑门槛时自己把基础值加回去。")
    return ok("\n".join(lines))


# ================================================================ 收藏清单
COLLECTION_LIB = {
    "食谱": [("甜甜花酿鸡", "初始/蒙德"), ("蒙德土豆饼", "蒙德猎鹿人"),
             ("北地烟熏鸡", "蒙德"), ("渔人吐司", "蒙德"),
             ("杏仁豆腐", "望舒客栈"), ("仙跳墙", "璃月"),
             ("珍珠翡翠白玉汤", "璃月万民堂"), ("满足沙拉", "蒙德"),
             ("冷肉拼盘", "蒙德"), ("堆高高", "蒙德"),
             ("兽肉薄荷卷", "璃月"), ("提瓦特煎蛋", "初始")],
    "卡牌": [(f"{n}角色牌", "七圣召唤酒馆挑战/邀请（粗）") for n in
             ["芙宁娜", "那维莱特", "纳西妲", "雷电将军", "钟离", "温迪",
              "胡桃", "神里绫华", "甘雨", "刻晴", "莫娜", "迪卢克"]],
    "成就": [("初入提瓦特", "主线推进"), ("风起鹤归", "璃月主线"),
             ("浮世浮生千岩间", "璃月主线"), ("千手百眼天下人间", "稻妻主线"),
             ("虚空鼓动劫火高扬", "须弥主线"), ("罪人舞步旋", "枫丹主线"),
             ("炽火与冰河", "纳塔探索（粗）"), ("深渊螺旋满星", "深渊12层"),
             ("幻想真境剧诗通关", "剧诗"), ("七圣召唤大师", "七圣召唤"),
             ("钓鱼大师", "钓鱼协会"), ("尘歌壶满信任", "尘歌壶")],
}


def cmd_collection(ctx, arg, st):
    text = clean(arg, 200)
    parts = text.split()
    head = parts[0] if parts else "缺失"
    mine = st["collection"].setdefault(uid_of(ctx), {})
    note = T(ctx, f"（本地人工整理小库 {LIB_UPDATED}，不全、可能过时；"
                  "来源是粗记，以游戏内为准。不做群排名，只看自己的）",
             f"（手作業の小さな庫 {LIB_UPDATED}、不完全な場合あり。"
             "グループ順位は作りません）")
    if head in ("勾选", "取消", "有", "没有"):
        item = clean(" ".join(parts[1:]), 40)
        cat = next((c for c, items in COLLECTION_LIB.items()
                    if any(n == item for n, _ in items)), None)
        if not cat:
            return ok(f"小库里没有「{item}」，先 /收藏清单 列表 看名字要一字不差。{note}")
        got = mine.setdefault(cat, [])
        if head in ("勾选", "有"):
            if item not in got:
                got.append(item)
            return ok(f"✅ 已勾选「{item}」（{cat} {len(got)}/"
                      f"{len(COLLECTION_LIB[cat])}）。")
        if item in got:
            got.remove(item)
        return ok(f"已取消勾选「{item}」（{cat} {len(got)}/"
                  f"{len(COLLECTION_LIB[cat])}）。")
    cat_filter = next((c for c in COLLECTION_LIB if c in text), None)
    cats = [cat_filter] if cat_filter else list(COLLECTION_LIB)
    if head in ("列表", "list"):
        lines = ["🗂️ 收藏小库（勾选：/收藏清单 勾选 <名字>）"]
        for cat in cats:
            got = mine.get(cat, [])
            lines.append(f"【{cat}】{len(got)}/{len(COLLECTION_LIB[cat])}")
            lines += [f"  {'✅' if n in got else '⬜'} {n}（{src}）"
                      for n, src in COLLECTION_LIB[cat]]
        lines.append(note)
        return ok("\n".join(lines))
    # 缺失 / 进度（默认）
    lines = [T(ctx, "🗂️ 你的收藏缺失清单", "🗂️ あなたの未所持リスト",
               "🗂️ Your missing collection items")]
    for cat in cats:
        got = mine.get(cat, [])
        missing = [(n, s) for n, s in COLLECTION_LIB[cat] if n not in got]
        lines.append(f"【{cat}】已有 {len(got)}/{len(COLLECTION_LIB[cat])}，"
                     f"缺 {len(missing)}")
        lines += [f"  ⬜ {n}（来源：{s}）" for n, s in missing] or ["  🎉 小库里全齐了"]
    lines.append("勾选：/收藏清单 勾选 <名字>；看全部：/收藏清单 列表")
    lines.append(note)
    return ok("\n".join(lines))


# ================================================================ 环境增益
ENV_LIB = {
    "深渊": {"aliases": ["螺旋", "深境螺旋"], "cycle": "约半月一期（以游戏内为准）",
             "buff": "当期祝福/地脉异常逐期变，本地不写死数值",
             "read": "先看祝福吃哪种反应/攻击类型，再决定主C；上下半元素盾分开配，"
                     "别两队抢同一破盾位。"},
    "混沌回忆": {"aliases": ["混沌"], "cycle": "约六周一期（以游戏内为准）",
                 "buff": "当期记忆紊流逐期变，本地不写死数值",
                 "read": "紊流通常奖励特定打法（击破/追加/终结技），顺着紊流配队"
                         "比硬堆面板省力；上下半弱点分开看。"},
    "虚构叙事": {"aliases": ["虚构"], "cycle": "约六周一期（以游戏内为准）",
                 "buff": "当期荒腔走板逐期变，本地不写死数值",
                 "read": "群攻清杂+击杀回能是核心，单体队容易超时；增益选与主C"
                         "攻击类型对口的。"},
    "末日幻影": {"aliases": ["末日"], "cycle": "约六周一期（以游戏内为准）",
                 "buff": "当期终末视界逐期变，本地不写死数值",
                 "read": "先击破韧性抢行动值，再爆发；带对弱点角色比纯增伤更关键。"},
    "幻想真境剧诗": {"aliases": ["剧诗"], "cycle": "约每月一期（以游戏内为准）",
                     "buff": "限定元素/开幕角色逐期变，本地不写死数值",
                     "read": "多备限定元素的中练度角色，借好友强力角色补短板；"
                             "幻剧之花别乱花，留给难关。"},
    "活动": {"aliases": ["限时活动"], "cycle": "各活动自定（以游戏内公告为准）",
             "buff": "活动增益只在活动关卡内生效",
             "read": "先看增益关键词（元素/攻击类型/击破），用对口队伍刷分，"
                     "奖励拿满就收，不必满分内卷。"},
}


def cmd_env(ctx, arg, st):
    text = clean(arg, 300)
    parts = text.split()
    head = parts[0] if parts else ""
    if head in ("更新", "update"):
        if not is_admin(ctx):
            return ok("环境增益的人工更新要 owner/管理员来，免得群里写乱。"
                      "你可以把当期说明发群里让管理员录。")
        if len(parts) < 3:
            return ok("用法：/环境增益 更新 <深渊/混沌回忆/…> <当期说明>")
        name = next((n for n, e in ENV_LIB.items()
                     if parts[1] == n or parts[1] in e["aliases"]), None)
        if not name:
            return ok("只有这些可更新：" + "、".join(ENV_LIB))
        st["env_overrides"][name] = {"text": clean(" ".join(parts[2:]), 300),
                                     "by": name_of(ctx), "date": today()}
        return ok(f"✅ 已人工更新「{name}」当期说明（{today()}，by {name_of(ctx)}），"
                  "卡上会标注人工确认。")
    if not text or head in ("列表", "list"):
        return ok("🌐 本期环境增益解读卡有：" + "、".join(ENV_LIB) +
                  "\n用法：/环境增益 深渊（管理员可 /环境增益 更新 深渊 <当期说明>）")
    entry_name = next((n for n, e in ENV_LIB.items()
                       if head == n or head in e["aliases"]
                       or head in n), None)
    if not entry_name:
        return ok(f"本地卡库没有「{head}」，有：" + "、".join(ENV_LIB) +
                  "。当期数值不瞎编，以游戏内为准。")
    e = ENV_LIB[entry_name]
    ov = st["env_overrides"].get(entry_name)
    lines = ["┌─ 🌐 " + T(ctx, "本期环境增益解读卡", "今期の環境バフ解説",
                          "Current environment buff card"),
             f"│ {entry_name}｜周期：{e['cycle']}",
             f"│ 增益：{e['buff']}",
             f"│ 怎么读：{e['read']}"]
    if ov:
        lines.append(f"│ 当期说明（人工确认 {ov['date']} by {ov['by']}）：{ov['text']}")
    else:
        lines.append(f"│ 当期说明：尚未人工确认（本地卡 {LIB_UPDATED} 整理，"
                     "可能过时；管理员可用 /环境增益 更新 录入）")
    lines.append("└─ 数值以游戏内当期页面为准，这张卡只帮你读懂往哪配队。")
    return ok("\n".join(lines))


# ================================================================ 集结/战报
RALLY_NODES = [30, 10, 5, 1, 0]


def parse_when(s):
    """分钟数 / HH:MM / MM-DD HH:MM -> epoch 或 None"""
    s = (s or "").strip()
    if re.fullmatch(r"\d{1,4}", s):
        mins = int(s)
        if 1 <= mins <= 10080:
            return time.time() + mins * 60
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m:
        t = now().replace(hour=int(m.group(1)), minute=int(m.group(2)),
                          second=0, microsecond=0)
        if t.timestamp() < time.time() - 60:
            t += timedelta(days=1)
        return t.timestamp()
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", s)
    if m:
        try:
            t = datetime(now().year, int(m.group(1)), int(m.group(2)),
                         int(m.group(3)), int(m.group(4)), tzinfo=TZ)
        except ValueError:
            return None
        if t.timestamp() < time.time() - 3600:
            t = t.replace(year=t.year + 1)
        return t.timestamp()
    return None


def fmt_left(ts):
    left = ts - time.time()
    if left <= 0:
        return "已到点"
    if left < 3600:
        return f"还有 {left/60:.0f} 分钟"
    return f"还有 {left/3600:.1f} 小时"


def cmd_rally(ctx, arg, st):
    text = clean(arg, 300)
    parts = text.split()
    head = parts[0] if parts else "列表"
    gk = gkey(ctx)
    book = st["rally"].setdefault(gk, {"events": [], "reports": {}})
    book["events"] = [e for e in book["events"]
                      if e["ts"] > time.time() - 86400]
    usage = ("用法：/集结 创建 <名> <分钟后|HH:MM>｜列表｜加入 <名>｜取消 <名>｜"
             "检查（关键节点）｜战报 <名> <伤害>｜战报汇总 <名>")
    if head in ("创建", "开", "create"):
        if len(parts) < 3:
            return ok(usage + "\n例：/集结 创建 熊坑 30（30分钟后）")
        name = clean(parts[1], 30)
        when = parse_when(" ".join(parts[2:4]) if "-" in parts[2]
                          else parts[2])
        if when is None:
            return ok("时间没看懂：写分钟数（如 30）或 HH:MM（如 21:00）。")
        for e in book["events"]:
            if e["name"] == name and e["ts"] > time.time():
                return ok(f"「{name}」已经在倒计时了："
                          f"{datetime.fromtimestamp(e['ts'], TZ):%m-%d %H:%M}"
                          f"（{fmt_left(e['ts'])}），没重复建。")
        if len(book["events"]) >= (50 if rb(ctx) else 10):
            return ok("本群集结倒计时太多了，先取消几个。")
        left = cooldown_hit(st, ctx, "rally_create", 10)
        if left:
            return ok(f"太快了，{left} 秒后再建。")
        book["events"].append({"name": name, "ts": when, "by": name_of(ctx),
                               "members": [{"uid": uid_of(ctx),
                                            "name": name_of(ctx)}],
                               "notified": []})
        return ok(T(ctx, f"⏰ 集结「{name}」定在 "
                    f"{datetime.fromtimestamp(when, TZ):%m-%d %H:%M}"
                    f"（{fmt_left(when)}）。只在关键节点提醒"
                    "（30/10/5/1/0 分），不逐秒刷；/集结 加入 "
                    f"{name} 报名，/集结 检查 看节点。",
                    f"⏰ 集結「{name}」は "
                    f"{datetime.fromtimestamp(when, TZ):%m-%d %H:%M}"
                    "。節目（30/10/5/1/0分）だけ通知します。"))
    if head in ("列表", "list", ""):
        if not book["events"]:
            return ok("⏰ 本群没有集结倒计时。\n" + usage)
        lines = ["⏰ 集结倒计时（关键节点提醒，不逐秒刷）"]
        for e in sorted(book["events"], key=lambda x: x["ts"]):
            lines.append(f"· {e['name']} "
                         f"{datetime.fromtimestamp(e['ts'], TZ):%m-%d %H:%M}"
                         f"（{fmt_left(e['ts'])}，已报名 {len(e['members'])} 人）")
        return ok("\n".join(lines))
    if head in ("加入", "报名", "join"):
        name = clean(parts[1], 30) if len(parts) > 1 else ""
        e = next((x for x in book["events"] if x["name"] == name), None)
        if not e:
            return ok(f"没有「{name}」这个集结，先 /集结 列表 看。")
        if any(m["uid"] == uid_of(ctx) for m in e["members"]):
            return ok(f"你已经报名「{name}」了（共 {len(e['members'])} 人）。")
        e["members"].append({"uid": uid_of(ctx), "name": name_of(ctx)})
        return ok(f"✅ {name_of(ctx)} 报名「{name}」，共 {len(e['members'])} 人，"
                  f"{fmt_left(e['ts'])}。")
    if head in ("取消", "cancel"):
        name = clean(parts[1], 30) if len(parts) > 1 else ""
        e = next((x for x in book["events"] if x["name"] == name), None)
        if not e:
            return ok(f"没有「{name}」这个集结。")
        if e["by"] != name_of(ctx) and not is_admin(ctx):
            return ok(f"「{name}」是 {e['by']} 建的，取消要创建者或管理员。")
        book["events"].remove(e)
        return ok(f"已取消集结「{name}」。")
    if head in ("检查", "check"):
        hits = []
        for e in book["events"]:
            left_min = (e["ts"] - time.time()) / 60
            for node in RALLY_NODES:
                if left_min <= node and node not in e["notified"]:
                    e["notified"].append(node)
                    hits.append({"name": e["name"], "node": node,
                                 "members": e["members"]})
                    break
        if not hits:
            return ok("⏰ 检查过了，没有到关键节点的集结（30/10/5/1/0 分才报，"
                      "不逐秒刷）。")
        lines = ["⏰ 集结关键节点："]
        for h in hits:
            when = "到点了！" if h["node"] == 0 else f"还有 {h['node']} 分钟"
            lines.append(f"· 「{h['name']}」{when}，报名 "
                         + "、".join(m["name"] for m in h["members"]))
        return ok("\n".join(lines),
                  action={"type": "rally_nodes", "hits": hits})
    if head in ("战报", "report"):
        if len(parts) < 2:
            return ok("用法：/集结 战报 <名> <伤害>（带截图也可，识别不到会明说）")
        name = clean(parts[1], 30)
        damage = None
        if len(parts) > 2:
            m = re.search(r"([\d,]+(?:\.\d+)?)\s*(万|亿|w|k)?", parts[2])
            if m:
                damage = float(m.group(1).replace(",", ""))
                damage *= {"万": 1e4, "亿": 1e8, "w": 1e4, "k": 1e3}.get(
                    m.group(2) or "", 1)
        note = ""
        if damage is None and (ctx.get("image_path") or len(parts) <= 2):
            ocr, onote = ocr_ctx(ctx)
            m = re.search(r"(?:总伤害|伤害)\s*[:：]?\s*([\d,]{4,})", ocr)
            if m:
                damage = float(m.group(1).replace(",", ""))
                note = f"（截图识别：{onote}）"
            else:
                return ok(f"📸 战报截图：{onote or '没识别出伤害数字'}，"
                          "不假装记上。降级手输：/集结 战报 "
                          f"{name} 123万。发图前裁掉 UID。")
        if damage is None or damage <= 0 or damage > 1e13:
            return ok("伤害数字不对，写如 123万 / 4567890。")
        reps = book["reports"].setdefault(name, [])
        reps[:] = [r for r in reps if r["uid"] != uid_of(ctx)]
        reps.append({"uid": uid_of(ctx), "name": name_of(ctx),
                     "damage": damage, "ts": time.time()})
        if len(reps) > 200:
            del reps[:-200]
        total = sum(r["damage"] for r in reps)
        return ok(f"📋 {name_of(ctx)} 战报「{name}」伤害 {damage:,.0f}{note}，"
                  f"已汇总 {len(reps)} 人、总伤害 {total:,.0f}。"
                  f"看全表：/集结 战报汇总 {name}")
    if head in ("战报汇总", "汇总", "summary"):
        name = clean(parts[1], 30) if len(parts) > 1 else ""
        reps = book["reports"].get(name) or []
        if not reps:
            return ok(f"「{name}」还没有战报，/集结 战报 {name} <伤害> 录入。")
        total = sum(r["damage"] for r in reps)
        lines = [T(ctx, f"📋 战报汇总「{name}」：{len(reps)} 人参加，"
                   f"总伤害 {total:,.0f}，人均 {total/len(reps):,.0f}",
                   f"📋 戦報まとめ「{name}」：{len(reps)} 人、"
                   f"総ダメージ {total:,.0f}")]
        for r in sorted(reps, key=lambda x: -x["damage"]):
            lines.append(f"· {r['name']} {r['damage']:,.0f}"
                         f"（{r['damage']/total*100:.1f}%）")
        return ok("\n".join(lines))
    return ok(usage)


# ================================================================ 寒霜计算
WOS_NOTE = ("（本地估算表，人工整理 " + LIB_UPDATED + "，来源：群内经验粗表+"
            "公开攻略量级；可能过时、不是官方数据，不装成熟工具，"
            "以游戏内界面为准）")
WOS_TIERS = ["灰", "绿", "蓝", "紫", "橙", "红"]


def wos_tier_idx(s):
    s = (s or "").strip()
    if s in WOS_TIERS:
        return WOS_TIERS.index(s)
    if s.isdigit() and 0 <= int(s) < len(WOS_TIERS):
        return int(s)
    return None


def cmd_wos(ctx, arg, st):
    text = clean(arg, 200)
    parts = text.split()
    head = parts[0] if parts else ""
    usage = ("用法：/寒霜计算 <项> …\n"
             "· 领主装备 <当前色> <目标色>（灰绿蓝紫橙红）\n"
             "· 护符 <当前级> <目标级>\n"
             "· 兵种晋升 <数量> <当前T> <目标T>（如 10000 9 10）\n"
             "· 疯狂乔 <目标积分> [已有积分]\n"
             "· 最强领主 <第几天1-7|目标积分>\n"
             "· 区龄 <开区日期YYYY-MM-DD>\n"
             "· 转区 <开区日期|区龄天数> [战力万]\n" + WOS_NOTE)
    if not head or head in ("列表", "帮助", "help"):
        return ok(T(ctx, "🧊 寒霜专项计算器组（大白话估算）",
                    "🧊 ホワサバ計算機（概算）", "🧊 WOS calculators (estimates)")
                  + "\n" + usage)
    if head in ("领主装备", "装备"):
        if len(parts) < 3:
            return ok("用法：/寒霜计算 领主装备 紫 橙")
        a, b = wos_tier_idx(parts[1]), wos_tier_idx(parts[2])
        if a is None or b is None or b <= a:
            return ok("颜色写灰/绿/蓝/紫/橙/红，目标要比当前高。")
        # 估算：每升一色（全套6件）合金/抛光液量级，逐级约翻倍
        alloy = sum(120 * (2 ** i) for i in range(a, b))
        polish = sum(60 * (2 ** i) for i in range(a, b))
        return ok(f"🧊 领主装备 {WOS_TIERS[a]}→{WOS_TIERS[b]}（全套量级估算）：\n"
                  f"· 合金约 {alloy}、抛光液约 {polish}（单件约除以6）\n"
                  "大白话：越往后越翻倍，橙到红最吃材料，先攒够再点，"
                  "别升一半卡住。\n" + WOS_NOTE)
    if head in ("护符",):
        nums = [int(x) for x in parts[1:] if x.isdigit()]
        if len(nums) < 2 or nums[1] <= nums[0] or nums[1] > 20:
            return ok("用法：/寒霜计算 护符 <当前级> <目标级>（目标≤20）")
        compass = sum(30 * (i + 1) for i in range(nums[0], nums[1]))
        design = sum(10 * (i + 1) for i in range(nums[0], nums[1]))
        return ok(f"🧊 护符 {nums[0]}→{nums[1]} 级（估算）：指南针约 {compass}、"
                  f"设计图约 {design}（单件量级，六件乘6）。\n"
                  "大白话：护符是细水长流，活动攒材料慢慢点。\n" + WOS_NOTE)
    if head in ("兵种晋升", "晋升", "兵种"):
        nums = [float(x) for x in parts[1:] if re.fullmatch(r"[\d.]+", x)]
        if len(nums) < 3:
            return ok("用法：/寒霜计算 兵种晋升 <数量> <当前T> <目标T>，如 10000 9 10")
        count, t_from, t_to = int(nums[0]), int(nums[1]), int(nums[2])
        if not (1 <= count <= 1000000 and 1 <= t_from < t_to <= 11):
            return ok("数量 1-100万，T 阶 1-11 且目标更高。")
        # 估算：每兵每阶资源量级（肉/木/煤/铁），高阶陡增
        per = sum(50 * (1.8 ** (t - 1)) for t in range(t_from, t_to))
        total = per * count
        hours = total / 50000
        return ok(f"🧊 兵种晋升 {count} 个 T{t_from}→T{t_to}（估算）：\n"
                  f"· 资源总量级约 {total/1e6:.1f}M（肉木煤铁合计粗算，"
                  "各资源占比以游戏内为准）\n"
                  f"· 训练时间量级约 {hours:.0f} 小时（未计加速/联盟帮助）\n"
                  "大白话：晋升比新招省时，但资源照样吃，活动日再批量晋升"
                  "更划算。\n" + WOS_NOTE)
    if head in ("疯狂乔", "乔"):
        nums = [int(x) for x in parts[1:] if x.isdigit()]
        if not nums or nums[0] > 10_000_000:
            return ok("用法：/寒霜计算 疯狂乔 <目标积分> [已有积分]")
        target = nums[0]; have = nums[1] if len(nums) > 1 else 0
        need = max(0, target - have)
        if need == 0:
            return ok("🎯 疯狂乔积分已经够目标了，收手别浪费加速。")
        # 估算积分来源量级（每单位）
        sources = [("打野怪/集结", 800, "次"), ("采集加速1小时", 600, "小时"),
                   ("建筑/研究加速1小时", 1000, "小时"),
                   ("训练士兵100个", 500, "批")]
        lines = [f"🎯 疯狂乔还差 {need} 分（估算凑法，单选一种量级）："]
        for name, per, unit in sources:
            lines.append(f"· {name}：约 {need/per:.1f} {unit}（{per}分/{unit}估算）")
        lines.append("大白话：优先用本来就要做的事凑，别为积分硬烧加速。")
        lines.append(WOS_NOTE)
        return ok("\n".join(lines))
    if head in ("最强领主", "最强"):
        nums = [int(x) for x in parts[1:] if x.isdigit()]
        if not nums:
            return ok("用法：/寒霜计算 最强领主 <第几天1-7> 或 <目标积分>")
        themes = ["建筑/加速日：留建筑加速与火晶", "研究日：留研究加速",
                  "训练日：留训练加速与资源", "英雄/装备日：留招募与装备材料",
                  "采集/野怪日：体力与采集加速", "综合日：什么都算一点",
                  "冲刺日：把攒的都砸下去"]
        if nums[0] <= 7:
            d = max(1, nums[0])
            return ok(f"🏆 最强领主第{d}天规划（常见轮换估算，"
                      f"各区排期可能不同、不硬编码日期）：\n· {themes[d-1]}\n"
                      "大白话：提前一天把对应加速/资源留住，当天再花，"
                      "别平时随手用光。\n" + WOS_NOTE)
        target = nums[0]
        return ok(f"🏆 最强领主目标 {target} 分规划（估算）：\n"
                  f"· 约等于 {target/1000:.0f} 小时加速量级，或等量资源/训练"
                  "混合凑（1000分≈1小时加速粗算）\n"
                  "· 分到7天主题里花，别第一天全砸完。\n" + WOS_NOTE)
    if head in ("区龄", "州龄", "鯖齢", "州齢", "世代", "开区", "开州"):
        if len(parts) < 2:
            return ok(T(ctx, "用法：/寒霜计算 区龄 <开区日期YYYY-MM-DD>",
                        "使い方：/ホワサバ計算 鯖齢 <開始日YYYY-MM-DD>"))
        try:
            opened = datetime.strptime(parts[1], "%Y-%m-%d").date()
        except ValueError:
            return ok(T(ctx, "日期格式 YYYY-MM-DD，如 2026-01-01。",
                        "日付形式は YYYY-MM-DD、例：2026-01-01。"))
        age = (now().date() - opened).days
        if age < 0:
            return ok(T(ctx, "开区日期在未来，还没开区呢。",
                        "開始日が未来です。まだ始まっていません。"))
        # 世代/阶段为估算区间，各区节奏不同
        if age < 60:
            gen, stage = "Gen1 前后", "新手期，熔炉冲30为主"
        elif age < 120:
            gen, stage = "Gen2 前后", "火晶阶段开始，英雄世代更替"
        elif age < 200:
            gen, stage = "Gen3 前后", "FC 中段，护符/装备拉开差距"
        elif age < 300:
            gen, stage = "Gen4 前后", "FC 后段，转区窗口常见"
        else:
            gen, stage = "Gen5+ 前后", "老区，世代以区内公告为准"
        if lang_of(ctx) == "ja":
            stage_ja = {"新手期，熔炉冲30为主": "序盤、溶鉱炉30を目指す時期",
                        "火晶阶段开始，英雄世代更替": "火晶段階の開始、英雄世代の交代期",
                        "FC 中段，护符/装备拉开差距": "FC中盤、チャーム/装備で差がつく時期",
                        "FC 后段，转区窗口常见": "FC後半、移民ウィンドウがよく開く時期",
                        "老区，世代以区内公告为准": "古い鯖、世代は鯖内告知が正"}.get(stage, stage)
            return ok(f"🧊 鯖齢：開始 {parts[1]}、今日まで約 {age} 日。\n"
                      f"· 世代の目安：{gen.replace('前后', '前後')}（粗い推定、鯖ごとにペースは違います）\n"
                      f"· 段階：{stage_ja}\n"
                      "鯖齢は世代とイベント段階の目安にだけ使ってください。"
                      "実際の英雄世代やイベントは鯖内告知を確認してください。\n"
                      "（ローカル推定表、公式データではありません）")
        return ok(f"🧊 区龄：开区 {parts[1]}，到今天约 {age} 天。\n"
                  f"· 世代线估算：{gen}（区间粗估，各区节奏不同）\n"
                  f"· 阶段：{stage}\n"
                  "大白话：区龄只用来粗判世代和活动阶段，"
                  "具体哪一代英雄/开什么活动看区内公告。\n" + WOS_NOTE)
    if head in ("转区", "转州", "移民"):
        if len(parts) < 2:
            return ok("用法：/寒霜计算 转区 <开区日期|区龄天数> [战力万]")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[1]):
            try:
                age = (now().date() - datetime.strptime(
                    parts[1], "%Y-%m-%d").date()).days
            except ValueError:
                return ok("日期格式 YYYY-MM-DD。")
        elif parts[1].isdigit():
            age = int(parts[1])
        else:
            return ok("写开区日期（YYYY-MM-DD）或区龄天数。")
        power = float(parts[2]) if len(parts) > 2 and \
            re.fullmatch(r"[\d.]+", parts[2]) else None
        band = "低" if age < 120 else "中" if age < 250 else "高"
        if power and power >= 500:
            band = "高（战力高，转区成本通常更贵）"
        return ok(f"🧊 转区估算：区龄约 {age} 天"
                  + (f"，战力约 {power:g} 万" if power else "") + "。\n"
                  f"· 成本量级：{band}（只给量级，不编具体券数）\n"
                  "· 先确认目标区世代与你差几代、转区窗口开没开、"
                  "盟友接不接，再决定。\n"
                  "大白话：转区界面里显示的券数才是准的，这里只帮你"
                  "判断贵不贵、值不值。\n" + WOS_NOTE)
    return ok(usage)


# ================================================================ 周常看板
WEEKLY_DEFAULTS = [("每日委托", "日"), ("原神周本", "周"), ("深渊", "周"),
                   ("星铁周本", "周"), ("模拟宇宙/差分宇宙", "周"),
                   ("寒霜集结/熊坑（时间各盟自排）", "周")]


def cmd_weekly(ctx, arg, st):
    text = clean(arg, 200)
    parts = text.split()
    head = parts[0] if parts else "我的"
    wk, day = week_key(), today()
    user = st["weekly"]["users"].setdefault(
        uid_of(ctx), {"items": list(WEEKLY_DEFAULTS), "done": {}})
    note = T(ctx, "（不排名、不羞辱，只汇总自报；寒霜活动时间各盟自排，"
                  "这里不硬编码）",
             "（順位付けしません。ホワサバの時間は各同盟次第で固定しません）")
    if head in ("加", "add"):
        if len(parts) < 2:
            return ok("用法：/周常看板 加 <事项> [日|周]")
        item = clean(parts[1], 30)
        cycle = "日" if len(parts) > 2 and parts[2] == "日" else "周"
        if any(i == item for i, _ in user["items"]):
            return ok(f"「{item}」已经在你的清单里了。")
        if len(user["items"]) >= (40 if rb(ctx) else 20):
            return ok("清单满了，先删几项。")
        user["items"].append([item, cycle])
        return ok(f"✅ 已加「{item}」（{cycle}重置）。")
    if head in ("删", "删除"):
        item = clean(parts[1], 30) if len(parts) > 1 else ""
        before = len(user["items"])
        user["items"] = [x for x in user["items"] if x[0] != item]
        user["done"].pop(item, None)
        return ok(f"已删「{item}」。" if len(user["items"]) < before
                  else f"清单里没有「{item}」。")
    if head in ("勾选", "完成", "done", "打卡"):
        item = clean(" ".join(parts[1:]), 30)
        found = next((x for x in user["items"] if x[0] == item), None)
        if not found:
            return ok(f"清单里没有「{item}」，先 /周常看板 加 {item} 或看 /周常看板 我的。")
        user["done"][item] = day if found[1] == "日" else wk
        return ok(f"✅ {name_of(ctx)} 完成「{item}」（{found[1]}重置）。")
    if head in ("自报", "报"):
        report = clean(" ".join(parts[1:]), 80)
        if not report:
            return ok("用法：/周常看板 自报 <本周进展>，如 /周常看板 自报 深渊满星了")
        left = cooldown_hit(st, ctx, "weekly_report", 30)
        if left:
            return ok(f"自报太勤了，{left} 秒后再更新。")
        board = st["weekly"]["board"].setdefault(gkey(ctx), {})
        if board.get("week") != wk:
            board.clear(); board.update({"week": wk, "entries": {}})
        board["entries"][uid_of(ctx)] = {"name": name_of(ctx),
                                         "text": report, "ts": time.time()}
        return ok(f"📋 已自报：{name_of(ctx)}「{report}」。"
                  f"/周常看板 汇总 看大家的。{note}")
    if head in ("汇总", "看板", "board"):
        board = st["weekly"]["board"].get(gkey(ctx)) or {}
        entries = (board.get("entries") or {}) if board.get("week") == wk else {}
        if not entries:
            return ok(f"📋 本周还没人自报。/周常看板 自报 <进展> 来一条。{note}")
        lines = [T(ctx, f"📋 本周周常自报汇总（{len(entries)} 人，{wk} 那周）",
                   f"📋 今週の自己申告まとめ（{len(entries)} 人）")]
        for e in sorted(entries.values(), key=lambda x: x["ts"]):
            lines.append(f"· {e['name']}：{e['text']}")
        lines.append(note)
        return ok("\n".join(lines))
    # 我的（默认）
    lines = [T(ctx, f"📋 {name_of(ctx)} 的周常清单", f"📋 {name_of(ctx)} の週間リスト",
               f"📋 {name_of(ctx)}'s weekly checklist")]
    for item, cycle in user["items"]:
        period = day if cycle == "日" else wk
        done = user["done"].get(item) == period
        lines.append(f"{'✅' if done else '⬜'} {item}（{cycle}重置）")
    lines.append("勾选：/周常看板 勾选 <事项>；自报：/周常看板 自报 <进展>；"
                 "汇总：/周常看板 汇总")
    lines.append(note)
    return ok("\n".join(lines))


# ================================================================ 小众选装
NICHE_ITEMS = {
    "MC": {"aliases": ["mc", "minecraft", "我的世界"], "desc": "MC服务器状态/皮肤/百科"},
    "方舟": {"aliases": ["arknights", "明日方舟"], "desc": "方舟公招标签"},
    "游戏王": {"aliases": ["ygo", "yugioh"], "desc": "游戏王查卡"},
    "httpcat": {"aliases": ["http.cat", "猫图"], "desc": "http.cat 状态码猫图"},
    "C++": {"aliases": ["cpp", "cplusplus"], "desc": "C++文档速查"},
    "塔科夫": {"aliases": ["tarkov", "eft"], "desc": "塔科夫市场价"},
}
NICHE_HOSTS = {"api.mcsrvstat.us", "api.ygoprodeck.com", "api.tarkov.dev"}
MC_WIKI = {"钻石": "钻石矿石在深层地下，铁镐以上可挖；做装备/附魔台。",
           "下界合金": "远古残骸在下界深处，烧成下界合金碎片，4碎片+4金锭合成锭。",
           "附魔": "附魔台+青金石，书架围满到30级；铁砧合并附魔书。",
           "红石": "红石粉传信号，中继器延时/续信号，比较器比信号强度。",
           "村民": "村民职业靠工作方块，交易刷折扣靠治愈僵尸村民（版本差异大）。",
           "末影龙": "末地主岛Boss，破坏末地水晶回血柱再打龙，床爆炸是速通打法。"}
CPP_DOC = {"vector": "std::vector 动态数组，push_back 尾插，[] 不查界、at() 查界。",
           "map": "std::map 有序键值（红黑树）；unordered_map 哈希、无序更快。",
           "智能指针": "unique_ptr 独占、shared_ptr 共享计数、weak_ptr 防循环引用。",
           "string": "std::string 可变字符串，c_str() 给 C 接口，size() 是字节数。",
           "sort": "std::sort(begin,end) 默认升序，可传比较函数/lambda。",
           "lambda": "[捕获](参数){函数体}，[&] 引用捕获、[=] 值捕获。"}
ARK_OPS = [("能天使", ["狙击", "输出", "爆发"]), ("银灰", ["近卫", "输出", "支援"]),
           ("塞雷娅", ["重装", "治疗", "支援"]), ("夜莺", ["医疗", "支援", "治疗"]),
           ("伊芙利特", ["术师", "输出", "削弱"]), ("安洁莉娜", ["辅助", "减速", "输出"]),
           ("推进之王", ["先锋", "费用回复", "输出"]), ("闪灵", ["医疗", "治疗", "支援"]),
           ("星熊", ["重装", "防护", "输出"]), ("陈", ["近卫", "爆发", "输出"]),
           ("黑", ["狙击", "输出"]), ("赫拉格", ["近卫", "输出", "生存"]),
           ("麦哲伦", ["辅助", "减速", "输出"]), ("莫斯提马", ["术师", "群攻", "控制"]),
           ("风笛", ["先锋", "费用回复", "输出"]), ("傀影", ["特种", "快速复活", "输出"])]
HTTP_CODES = {100, 101, 102, 103, 200, 201, 202, 203, 204, 205, 206, 207,
              208, 226, 300, 301, 302, 303, 304, 305, 307, 308, 400, 401,
              402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413,
              414, 415, 416, 417, 418, 421, 422, 423, 424, 425, 426, 428,
              429, 431, 451, 500, 501, 502, 503, 504, 505, 506, 507, 508,
              510, 511}


def niche_item(name):
    n = (name or "").strip()
    for k, v in NICHE_ITEMS.items():
        if n == k or n.lower() in [a.lower() for a in v["aliases"]]:
            return k
    return None


def fetch_json(url, payload=None, timeout=5):
    """网络查询：主机白名单+超时+大小上限；失败抛异常由调用方明说。"""
    if NO_NET:
        raise RuntimeError("网络查询已被 BATCH3_NO_NET 关闭")
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in NICHE_HOSTS:
        raise RuntimeError(f"主机 {host} 不在白名单")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": "ruimiao-qq-bridge/1.0",
        "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(200_000)
    return json.loads(body.decode("utf-8", "replace"))


def niche_net(ctx, st, item, query, ttl, fn):
    """缓存+限频包装；fn() 返回 text。st 在锁内，fn 在锁外由调用方执行——
    这里为简化在锁内调用，但超时5秒且有缓存，协调者可接受；失败明说。"""
    cache = st["niche"]["cache"]
    key = f"{item}:{query.lower()}"
    hit = cache.get(key)
    if hit and time.time() - hit["ts"] < ttl:
        return ok(hit["text"] + f"\n（缓存 {int(time.time()-hit['ts'])} 秒前）")
    rate = st["niche"]["rate"]
    gk = gkey(ctx)
    if not rb(ctx):
        if time.time() - rate.get(f"g:{gk}:{item}", 0) < 8:
            return ok(f"⏳ 「{item}」查太勤了，本群 8 秒内查过，稍等再查（限频防刷）。")
        if time.time() - rate.get(f"u:{uid_of(ctx)}", 0) < 4:
            return ok("⏳ 你查太勤了，4 秒后再查（限频防刷）。")
    rate[f"g:{gk}:{item}"] = time.time()
    rate[f"u:{uid_of(ctx)}"] = time.time()
    if len(rate) > 2000:
        cut = time.time() - 3600
        st["niche"]["rate"] = {a: b for a, b in rate.items() if b > cut}
    try:
        text = fn()
    except Exception as e:
        return ok(T(ctx, f"🌐 「{item}」查询失败（{type(e).__name__}: "
                    f"{clean(e, 80)}）。接口不可用/被限流就明说，"
                    "不绕风控，稍后再试。",
                    f"🌐 「{item}」の查詢に失敗しました。回避はしません、"
                    "後で再試行してください。"))
    cache[key] = {"text": text, "ts": time.time()}
    if len(cache) > 300:
        for k in sorted(cache, key=lambda k: cache[k]["ts"])[:100]:
            cache.pop(k, None)
    return ok(text)


def cmd_niche(ctx, arg, st):
    text = clean(arg, 300)
    parts = text.split()
    head = parts[0] if parts else "列表"
    gk = gkey(ctx)
    switches = st["niche"]["groups"].setdefault(gk, {})
    note = T(ctx, "（按群选装、默认全关，不全塞菜单；开关要管理员/owner）",
             "（グループ別オプション、既定は全部オフ。切替は管理者のみ）")
    if head in ("列表", "list", ""):
        lines = [T(ctx, "🧩 小众查询选装（本群开关）", "🧩 ニッチ查詢（このグループ）")]
        for k, v in NICHE_ITEMS.items():
            lines.append(f"{'✅开' if switches.get(k) else '⬜关'} {k}：{v['desc']}")
        lines.append("开关：/小众 开关 <项> 开|关，如 /小众 开关 MC 开")
        lines.append("查：/小众 MC 状态 <服务器>｜/小众 方舟 公招 输出 爆发｜"
                     "/小众 游戏王 青眼白龙｜/小众 httpcat 404｜"
                     "/小众 C++ vector｜/小众 塔科夫 <物品英文名>")
        lines.append(note + " Epic 免费游戏已在 /订阅 里，不重复。")
        return ok("\n".join(lines))
    if head in ("开关", "开", "关", "toggle"):
        if head == "开关":
            item = niche_item(parts[1]) if len(parts) > 1 else None
            want = parts[2] if len(parts) > 2 else ""
        else:
            item = niche_item(parts[1]) if len(parts) > 1 else None
            want = head
        if not item:
            return ok("可选装项：" + "、".join(NICHE_ITEMS)
                      + "。用法：/小众 开关 MC 开")
        if not is_admin(ctx) and not is_private(ctx):
            return ok(f"开关「{item}」要管理员/owner 来定，免得群里乱开。"
                      f"现在是{'开' if switches.get(item) else '关'}。")
        on = want in ("开", "on", "1") if want else not switches.get(item)
        switches[item] = on
        return ok(f"🧩 本群「{item}」已{'开启' if on else '关闭'}"
                  f"（{NICHE_ITEMS[item]['desc']}）。{note}")
    item = niche_item(head)
    if not item:
        return ok("小众项有：" + "、".join(NICHE_ITEMS) + "。/小众 列表 看开关。")
    if not switches.get(item):
        return ok(T(ctx, f"🧩 「{item}」本群没选装（默认关）。"
                    f"管理员可 /小众 开关 {item} 开 后再查。",
                    f"🧩 「{item}」はこのグループで無効です（既定オフ）。"
                    f"管理者が /小众 开关 {item} 开 で有効化できます。"))
    rest = parts[1:]
    query = clean(" ".join(rest), 80)
    if item == "MC":
        sub = rest[0] if rest else ""
        if sub in ("状态", "status", "服务器"):
            host = rest[1] if len(rest) > 1 else ""
            if not re.fullmatch(r"[A-Za-z0-9.\-]{1,80}(:\d{1,5})?", host) \
                    or host.split(":")[0].lower() in ("localhost",) \
                    or re.match(r"(10\.|127\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host) \
                    or host.endswith(".local"):
                return ok("服务器地址不对或像内网地址，不查。写公网域名/IP，如 mc.example.com")
            def fn():
                d = fetch_json("https://api.mcsrvstat.us/3/"
                               + urllib.parse.quote(host))
                if not d.get("online"):
                    return f"⛏️ MC 服务器 {host}：离线或查不到（接口 mcsrvstat.us）。"
                players = (d.get("players") or {})
                motd = " ".join((d.get("motd") or {}).get("clean") or [])
                return (f"⛏️ MC 服务器 {host}：在线，版本 {d.get('version','?')}，"
                        f"玩家 {players.get('online','?')}/{players.get('max','?')}"
                        + (f"\nMOTD：{clean(motd, 100)}" if motd else ""))
            return niche_net(ctx, st, item, "status:" + host, 300, fn)
        if sub in ("皮肤", "skin"):
            user = rest[1] if len(rest) > 1 else ""
            if not re.fullmatch(r"[A-Za-z0-9_]{3,16}", user):
                return ok("用法：/小众 MC 皮肤 <MC用户名>")
            return ok(f"⛏️ {user} 的皮肤（第三方 minotar）："
                      f"https://minotar.net/skin/{user}\n"
                      f"头像：https://minotar.net/helm/{user}/100.png")
        if sub in ("百科", "wiki"):
            word = rest[1] if len(rest) > 1 else ""
            if word in MC_WIKI:
                return ok(f"⛏️ MC百科「{word}」：{MC_WIKI[word]}\n"
                          f"（本地小库 {LIB_UPDATED}，可能过时）")
            return ok(f"⛏️ 本地百科小库没有「{word}」，有："
                      + "、".join(MC_WIKI)
                      + "\n查官方维基：https://zh.minecraft.wiki/w/"
                      + urllib.parse.quote(word or "Minecraft_Wiki"))
        return ok("用法：/小众 MC 状态 <服务器>｜皮肤 <用户名>｜百科 <词>")
    if item == "方舟":
        tags = [t for t in rest if t != "公招"][:6]
        if not tags:
            all_tags = sorted({t for _, ts in ARK_OPS for t in ts})
            return ok("用法：/小众 方舟 公招 <标签…>，本地小库标签："
                      + "、".join(all_tags))
        hits = [(n, ts) for n, ts in ARK_OPS if set(tags) <= set(ts)]
        lines = [f"🦉 方舟公招 {'+'.join(tags)}（本地人工小库 {LIB_UPDATED}，"
                 "不全、可能过时）："]
        if hits:
            lines += [f"· {n}（{'/'.join(ts)}）" for n, ts in hits]
        else:
            lines.append("小库里没有同时满足这些标签的干员，换一组标签试试；"
                         "不瞎编保底。")
        return ok("\n".join(lines))
    if item == "游戏王":
        if not query:
            return ok("用法：/小众 游戏王 <卡名>（英文名更准，如 Blue-Eyes White Dragon）")
        def fn():
            d = fetch_json("https://api.ygoprodeck.com/api/v7/cardinfo.php?name="
                           + urllib.parse.quote(query))
            c = (d.get("data") or [{}])[0]
            if not c:
                return f"🃏 没查到「{query}」（YGOPRODeck 接口）。"
            return (f"🃏 {c.get('name','?')}｜{c.get('type','')}"
                    + (f" ATK{c['atk']}/DEF{c['def']}" if "atk" in c else "")
                    + f"\n{clean(c.get('desc',''), 200)}")
        return niche_net(ctx, st, item, query, 3600, fn)
    if item == "httpcat":
        code = rest[0] if rest else ""
        if not code.isdigit() or int(code) not in HTTP_CODES:
            return ok("用法：/小众 httpcat <状态码>，如 404 / 418 / 500")
        return ok(f"🐱 HTTP {code}：https://http.cat/{code}")
    if item == "C++":
        word = rest[0] if rest else ""
        if word in CPP_DOC:
            return ok(f"📚 C++「{word}」：{CPP_DOC[word]}\n"
                      f"（本地速查小库 {LIB_UPDATED}）")
        return ok(f"📚 本地速查没有「{word}」，有：" + "、".join(CPP_DOC)
                  + "\ncppreference 搜：https://en.cppreference.com/mwiki/"
                  "index.php?search=" + urllib.parse.quote(word or "C++"))
    if item == "塔科夫":
        if not query:
            return ok("用法：/小众 塔科夫 <物品英文名>，如 /小众 塔科夫 Graphics card")
        def fn():
            d = fetch_json("https://api.tarkov.dev/graphql", payload={
                "query": "{ items(name: %s) { name avg24hPrice } }"
                         % json.dumps(query)})
            items = ((d.get("data") or {}).get("items") or [])[:5]
            if not items:
                return f"🎒 塔科夫没查到「{query}」（tarkov.dev 接口，英文名更准）。"
            lines = ["🎒 塔科夫市场价（tarkov.dev，24h均价，可能延迟）："]
            lines += [f"· {i['name']}：₽{i.get('avg24hPrice') or '?':,}"
                      if isinstance(i.get("avg24hPrice"), (int, float))
                      else f"· {i['name']}：无价" for i in items]
            return "\n".join(lines)
        return niche_net(ctx, st, item, query, 600, fn)
    return ok("用法：/小众 列表")


# ================================================================ 提案审批
def cmd_proposal(ctx, arg, st):
    text = clean(arg, 300)
    parts = text.split()
    head = parts[0] if parts else "列表"
    gk = gkey(ctx)
    queue = st["proposals"].setdefault(gk, [])
    if head in ("申请", "提", "apply"):
        title = clean(" ".join(parts[1:]), 80)
        if not title:
            return ok("用法：/提案审批 申请 <提案>，如 /提案审批 申请 周六一起开黑")
        if any(p["uid"] == uid_of(ctx) and p["status"] == "待审批"
               for p in queue) and not rb(ctx):
            return ok("你已经有一个待审批提案了，等批完再提新的（防刷屏）。")
        if len([p for p in queue if p["status"] == "待审批"]) >= \
                (50 if rb(ctx) else 20):
            return ok("待审批队列满了，等管理员处理。")
        left = cooldown_hit(st, ctx, "proposal", 60)
        if left:
            return ok(f"提案太勤了，{left} 秒后再提。")
        pid = next_seq(st, f"proposal:{gk}")
        queue.append({"id": pid, "uid": uid_of(ctx), "name": name_of(ctx),
                      "title": title, "status": "待审批", "ts": time.time()})
        del queue[:-100]
        return ok(T(ctx, f"📝 提案#{pid} 已进审批队列：「{title}」。"
                    "管理员 /提案审批 批准 "
                    f"{pid} 或 驳回 {pid}。",
                    f"📝 提案#{pid} を承認キューに入れました：「{title}」"),
                  action={"type": "proposal_new", "id": pid, "title": title})
    if head in ("列表", "list", ""):
        pending = [p for p in queue if p["status"] == "待审批"]
        done = [p for p in queue if p["status"] != "待审批"][-5:]
        if not queue:
            return ok("📝 还没有提案。/提案审批 申请 <提案> 来一条。")
        lines = ["📝 提案审批队列"]
        lines += [f"· #{p['id']} 待审批「{p['title']}」by {p['name']}"
                  for p in pending] or ["· （没有待审批的）"]
        lines += [f"· #{p['id']} {p['status']}「{p['title']}」" for p in done]
        return ok("\n".join(lines))
    if head in ("批准", "驳回", "approve", "reject"):
        if not is_admin(ctx):
            return ok("批准/驳回要管理员/owner 来。")
        pid = parts[1] if len(parts) > 1 else ""
        p = next((x for x in queue if str(x["id"]) == pid), None)
        if not p:
            return ok(f"没有提案#{pid}。")
        if p["status"] != "待审批":
            return ok(f"提案#{pid} 已经{p['status']}了。")
        p["status"] = "已批准" if head in ("批准", "approve") else "已驳回"
        p["by"] = name_of(ctx)
        return ok(f"{'✅' if p['status'] == '已批准' else '❌'} 提案#{pid}"
                  f"「{p['title']}」{p['status']}（by {name_of(ctx)}）。",
                  action={"type": "proposal_decided", "id": p["id"],
                          "status": p["status"], "uid": p["uid"]})
    if head in ("撤回", "withdraw"):
        pid = parts[1] if len(parts) > 1 else ""
        p = next((x for x in queue if str(x["id"]) == pid
                  and x["uid"] == uid_of(ctx)), None)
        if not p or p["status"] != "待审批":
            return ok("只能撤回自己待审批的提案。")
        p["status"] = "已撤回"
        return ok(f"已撤回提案#{pid}「{p['title']}」。")
    return ok("用法：/提案审批 申请 <提案>｜列表｜批准 <编号>｜驳回 <编号>｜撤回 <编号>")


# ================================================================ 每日一问 AMA
AMA_POOL = ["你最喜欢的角色是谁，为什么？", "最近入坑了什么新游戏/番？",
            "你养的第一只五星/限定是谁？", "群里谁的发言最有梗？",
            "你最想去的游戏世界是哪个？", "最近一次抽卡欧了吗？",
            "你手机里最常用的表情包是哪张？", "周末一般怎么过？",
            "你最拿手的游戏操作是什么？", "有什么冷门好物推荐？",
            "你入坑这个群的契机是什么？", "最近循环的歌是哪首？",
            "你最想给锐喵加什么功能？", "今年最期待的游戏/番是什么？"]
AMA_NOTE = "（QQ 里不是真匿名：群里不显示提问者，但后台/管理员能看到是谁问的，"
AMA_NOTE += "别问不想被知道来源的问题）"


def cmd_ama(ctx, arg, st):
    text = clean(arg, 300)
    parts = text.split()
    head = parts[0] if parts else "今日"
    gk = gkey(ctx)
    book = st["ama"].setdefault(gk, {"date": today(), "qs": []})
    if book.get("date") != today():
        book.update({"date": today(), "qs": []})
    if head in ("提问", "问", "ask"):
        q = clean(" ".join(parts[1:]), 120)
        if not q:
            return ok("用法：/每日一问 提问 <问题>\n" + AMA_NOTE)
        mine = [x for x in book["qs"] if x["uid"] == uid_of(ctx)]
        if len(mine) >= 3 and not rb(ctx):
            return ok("你今天已经问了 3 个了，明天再问（防刷屏）。")
        left = cooldown_hit(st, ctx, "ama", 30)
        if left:
            return ok(f"提问太勤了，{left} 秒后再问。")
        book["qs"].append({"uid": uid_of(ctx), "name": name_of(ctx),
                           "q": q, "answers": [], "ts": time.time()})
        return ok(T(ctx, f"❓ 已匿名投递问题#{len(book['qs'])}：「{q}」\n"
                    + AMA_NOTE + f"\n回答：/每日一问 回答 {len(book['qs'])} <答>",
                    f"❓ 質問#{len(book['qs'])} を投函しました（QQでは"
                    "完全匿名ではなく、管理者は送信者を確認できます）"))
    if head in ("回答", "答", "answer"):
        if len(parts) < 3 or not parts[1].isdigit():
            return ok("用法：/每日一问 回答 <编号> <回答>")
        idx = int(parts[1]) - 1
        if not (0 <= idx < len(book["qs"])):
            return ok(f"今天只有 {len(book['qs'])} 个问题。")
        ans = clean(" ".join(parts[2:]), 200)
        book["qs"][idx]["answers"].append({"name": name_of(ctx), "text": ans})
        return ok(f"💬 {name_of(ctx)} 回答了问题#{idx+1}：「{ans}」")
    if head in ("列表", "list"):
        if not book["qs"]:
            return ok("❓ 今天还没有人提问。/每日一问 提问 <问题>\n" + AMA_NOTE)
        lines = ["❓ 今日问题（不显示提问者）"]
        for i, x in enumerate(book["qs"], 1):
            lines.append(f"{i}. {x['q']}（{len(x['answers'])} 个回答）")
            lines += [f"   · {a['name']}：{a['text']}" for a in x["answers"][-3:]]
        lines.append(AMA_NOTE)
        return ok("\n".join(lines))
    # 今日一问（默认）
    seed = int(hashlib.sha1(f"{gk}|{today()}".encode()).hexdigest()[:8], 16)
    daily_q = random.Random(seed).choice(AMA_POOL)
    return ok(T(ctx, f"❓ 每日一问：{daily_q}\n"
                f"今天已投递 {len(book['qs'])} 个匿名问题，"
                "/每日一问 列表 看，/每日一问 提问 <问题> 投递。\n" + AMA_NOTE,
                f"❓ 今日の質問：{daily_q}"))


# ================================================================ 秘密搭子
def buddy_match(pool, excl):
    """随机配对（无自配、尊重排除）；返回 (pairs, bye) 或 None。"""
    uids = list(pool)
    rng = random.Random()
    for _ in range(200):
        rng.shuffle(uids)
        pairs, bye, ok_flag = [], None, True
        rest = list(uids)
        while len(rest) >= 2:
            a = rest.pop()
            cands = [b for b in rest
                     if b not in excl.get(a, []) and a not in excl.get(b, [])]
            if not cands:
                ok_flag = False; break
            b = rng.choice(cands)
            rest.remove(b)
            pairs.append((a, b))
        if ok_flag:
            bye = rest[0] if rest else None
            return pairs, bye
    # 回溯兜底（小池子精确找）
    def bt(rest, pairs):
        if len(rest) <= 1:
            return pairs, (rest[0] if rest else None)
        a = rest[0]
        for b in rest[1:]:
            if b in excl.get(a, []) or a in excl.get(b, []):
                continue
            r = bt([x for x in rest if x not in (a, b)], pairs + [(a, b)])
            if r:
                return r
        if len(rest) % 2 == 1:  # 允许一人轮空
            r = bt(rest[1:], pairs)
            if r:
                return r[0], a
        return None
    return bt(uids, [])


def cmd_buddy(ctx, arg, st):
    text = clean(arg, 200)
    parts = text.split()
    head = parts[0] if parts else "人数"
    gk = gkey(ctx)
    book = st["buddy"].setdefault(gk, {"pool": {}, "excl": {}})
    pool, excl = book["pool"], book["excl"]
    if ctx.get("platform") == "qq" and head in ("加入", "报名", "join", "开奖", "draw"):
        return ok("🎁 秘密搭子开奖要私聊通知，QQ官方机器人没法私聊群友，"
                  "这边开不了（池子没动、没清空）。去 Telegram/Discord 群里玩这个。")
    if head in ("加入", "报名", "join"):
        wish = clean(" ".join(parts[1:]), 80)
        if uid_of(ctx) in pool:
            if wish:
                pool[uid_of(ctx)]["wish"] = wish
            return ok(f"你已经在秘密搭子池里了（共 {len(pool)} 人）"
                      + (f"，愿望单已更新：「{wish}」" if wish else "。"))
        if len(pool) >= (100 if rb(ctx) else 50):
            return ok("搭子池满了，等开奖后再加入。")
        pool[uid_of(ctx)] = {"name": name_of(ctx), "wish": wish,
                             "raw_id": ctx.get("raw_id"), "ts": time.time()}
        return ok(T(ctx, f"🎁 {name_of(ctx)} 已加入秘密搭子池"
                    f"（共 {len(pool)} 人）"
                    + (f"，愿望单：「{wish}」" if wish else
                       "，可 /秘密搭子 愿望单 <想要的> 补上")
                    + "。开奖只私聊通知，不在群里公布配对。",
                    f"🎁 {name_of(ctx)} が参加しました（{len(pool)} 人）。"
                    "結果はDMのみで通知します。"))
    if head in ("退出", "leave"):
        pool.pop(uid_of(ctx), None)
        return ok(f"已退出秘密搭子池（剩 {len(pool)} 人）。")
    if head in ("愿望单", "愿望", "wish"):
        if uid_of(ctx) not in pool:
            return ok("先 /秘密搭子 加入 再填愿望单。")
        wish = clean(" ".join(parts[1:]), 80)
        if not wish:
            return ok(f"你的愿望单：「{pool[uid_of(ctx)].get('wish') or '（空）'}」")
        pool[uid_of(ctx)]["wish"] = wish
        return ok(f"🎁 愿望单已更新：「{wish}」（只给你的搭子私聊看）")
    if head in ("排除", "exclude"):
        target_name = clean(" ".join(parts[1:]), 32)
        target_uid = None
        for m in ctx.get("mentions") or []:
            if m.get("uid"):
                target_uid = str(m["uid"]); target_name = m.get("name") or target_name
                break
        if not target_uid:
            target_uid = next((u for u, p in pool.items()
                               if p["name"] == target_name), None)
        if not target_uid and not target_name:
            return ok("用法：/秘密搭子 排除 <@对方或名字>（不想和他互配）")
        key = target_uid or f"name:{target_name}"
        lst = excl.setdefault(uid_of(ctx), [])
        if key not in lst:
            lst.append(key)
        return ok(f"已排除与「{target_name}」互配（双向生效，不通知对方）。")
    if head in ("人数", "列表", "list", ""):
        return ok(f"🎁 秘密搭子池现在 {len(pool)} 人（自愿加入，名单不公布）。"
                  "/秘密搭子 加入 <愿望> 参加，管理员 /秘密搭子 开奖。")
    if head in ("开奖", "draw"):
        if not is_admin(ctx):
            return ok("开奖要管理员/owner 来，免得有人乱开。")
        if len(pool) < 2:
            return ok(f"池里只有 {len(pool)} 人，至少 2 人才能开奖。")
        # 名字型排除解析成 uid
        excl_uid = {}
        for u, lst in excl.items():
            resolved = []
            for x in lst:
                if x.startswith("name:"):
                    hit = next((uu for uu, p in pool.items()
                                if p["name"] == x[5:]), None)
                    if hit:
                        resolved.append(hit)
                else:
                    resolved.append(x)
            excl_uid[u] = resolved
        result = buddy_match(pool, excl_uid)
        if not result:
            return ok("🎁 按现在的排除规则配不出来（排除太多），"
                      "放宽排除或再拉几个人。没公布任何配对。")
        pairs, bye = result
        msgs = []
        for a, b in pairs:
            for giver, receiver in ((a, b), (b, a)):
                wish = pool[receiver].get("wish") or "（没填愿望单，自由发挥）"
                msgs.append({"uid": giver, "raw_id": pool[giver].get("raw_id"), "name": pool[giver]["name"],
                             "text": f"🎁 秘密搭子开奖：你要给 "
                                     f"{pool[receiver]['name']} 准备惊喜，"
                                     f"他的愿望单：「{wish}」。别提前说破哦。"})
        if bye:
            msgs.append({"uid": bye, "raw_id": pool[bye].get("raw_id"), "name": pool[bye]["name"],
                         "text": "🎁 秘密搭子开奖：这轮人数单数，你轮空，"
                                 "下一轮优先。"})
        book["pool"] = {}
        return ok(T(ctx, f"🎁 秘密搭子已开奖：{len(pairs)} 对"
                    + ("，1 人轮空" if bye else "")
                    + "。配对只私聊通知本人，群里不公布；"
                    "桥接需按 action.private_messages 逐个私聊发送。",
                    f"🎁 抽選完了：{len(pairs)} 組。結果はDMのみです。"),
                  action={"type": "private_messages", "messages": msgs})
    return ok("用法：/秘密搭子 加入 <愿望>｜愿望单 <…>｜排除 <@对方>｜"
              "退出｜人数｜开奖（管理员）")


# ================================================================ 舞台
def cmd_stage(ctx, arg, st):
    text = clean(arg, 200)
    parts = text.split()
    head = parts[0] if parts else "队列"
    gk = gkey(ctx)
    stage = st["stage"].setdefault(gk, {"open": False, "topic": "",
                                        "host": "", "queue": []})
    dc_note = ""
    if ctx.get("platform") == "dc":
        dc_note = ("\n（这是文字版举手队列；Discord 语音频道里的举手/上台"
                   "要在 DC 客户端里操作，我这边只能排文字顺序）")
    if head in ("开场", "开", "open"):
        if stage["open"] and not is_admin(ctx) \
                and stage["host"] != name_of(ctx):
            return ok(f"舞台已经开了（主持 {stage['host']}），先 /舞台 队列 看。")
        stage.update({"open": True, "topic": clean(" ".join(parts[1:]), 60),
                      "host": name_of(ctx), "queue": []})
        return ok(T(ctx, f"🎤 舞台开场：{stage['topic'] or '自由提问'}"
                    f"（主持 {stage['host']}）。/舞台 举手 <问题> 排队。",
                    f"🎤 ステージ開始：{stage['topic'] or '自由質問'}")
                  + dc_note)
    if head in ("举手", "raise"):
        q = clean(" ".join(parts[1:]), 100)
        if not stage["open"]:
            stage.update({"open": True, "topic": "自由提问",
                          "host": name_of(ctx), "queue": []})
        if any(x["uid"] == uid_of(ctx) for x in stage["queue"]):
            return ok("你已经在举手队列里了，等主持叫。")
        if len(stage["queue"]) >= (50 if rb(ctx) else 20):
            return ok("举手队列满了，等前面问完。")
        left = cooldown_hit(st, ctx, "stage_raise", 20)
        if left:
            return ok(f"举手太勤了，{left} 秒后再举。")
        stage["queue"].append({"uid": uid_of(ctx), "name": name_of(ctx),
                               "q": q, "ts": time.time()})
        return ok(f"🙋 {name_of(ctx)} 已举手（第 {len(stage['queue'])} 位）"
                  + (f"：「{q}」" if q else "") + dc_note)
    if head in ("队列", "列表", "list", ""):
        if not stage["open"]:
            return ok("🎤 舞台还没开。/舞台 开场 <主题> 开一个。" + dc_note)
        lines = [f"🎤 舞台「{stage['topic'] or '自由提问'}」"
                 f"主持 {stage['host']}，举手 {len(stage['queue'])} 人"]
        lines += [f"{i+1}. {x['name']}" + (f"：{x['q']}" if x["q"] else "")
                  for i, x in enumerate(stage["queue"])] or ["（还没人举手）"]
        return ok("\n".join(lines) + dc_note)
    if head in ("下一位", "叫号", "next"):
        if not stage["open"]:
            return ok("舞台还没开。")
        if stage["host"] != name_of(ctx) and not is_admin(ctx):
            return ok(f"叫号要主持（{stage['host']}）或管理员来。")
        if not stage["queue"]:
            return ok("举手队列空了，没人可叫。")
        nxt = stage["queue"].pop(0)
        return ok(f"🎤 请 {nxt['name']} 提问"
                  + (f"：「{nxt['q']}」" if nxt["q"] else "")
                  + f"（后面还有 {len(stage['queue'])} 人）",
                  action={"type": "stage_next", "uid": nxt["uid"],
                          "name": nxt["name"]})
    if head in ("取消举手", "放下"):
        before = len(stage["queue"])
        stage["queue"] = [x for x in stage["queue"]
                          if x["uid"] != uid_of(ctx)]
        return ok("已放下手。" if len(stage["queue"]) < before
                  else "你没在举手队列里。")
    if head in ("结束", "关", "close"):
        if stage["host"] != name_of(ctx) and not is_admin(ctx):
            return ok(f"结束舞台要主持（{stage['host']}）或管理员来。")
        stage.update({"open": False, "queue": []})
        return ok("🎤 舞台结束，谢谢大家。")
    return ok("用法：/舞台 开场 <主题>｜举手 <问题>｜队列｜下一位｜取消举手｜结束"
              + dc_note)


# ================================================================ AA分账
def cmd_aa(ctx, arg, st):
    text = clean(arg, 400)
    if not text:
        return ok("用法：/AA分账 张三付300 李四付60 参与 张三 李四 王五\n"
                  "或 /AA分账 300 张三 李四 王五（等分）\n"
                  "只计算不碰支付，算完你们自己转账。")
    paid, participants = {}, []
    if "参与" in text:
        left, right = text.split("参与", 1)
        participants = [w for w in re.split(r"[\s,，、]+", right) if w]
    else:
        left = text
    for m in re.finditer(r"([^\s,，、:：付]+)(?:付|:|：)\s*([\d.]+)", left):
        paid[m.group(1)] = paid.get(m.group(1), 0) + float(m.group(2))
    if not paid:
        nums = re.findall(r"[\d.]+", left)
        names = [w for w in re.split(r"[\s,，、]+", left)
                 if w and not re.fullmatch(r"[\d.]+", w)]
        if nums and names:
            paid[name_of(ctx)] = float(nums[0])
            participants = names
    if not paid:
        return ok("没看懂谁付了多少，写如：张三付300 李四付60 参与 张三 李四 王五")
    for n in paid:
        if n not in participants:
            participants.append(n)
    participants = list(dict.fromkeys(participants))[:50]
    total = sum(paid.values())
    if total <= 0 or total > 1e7 or len(participants) < 2:
        return ok("金额或人数不对：总额>0、至少2人参与。")
    share = total / len(participants)
    balance = {n: round(paid.get(n, 0) - share, 2) for n in participants}
    # 最少转账：贪心大额对冲，笔数 ≤ 人数-1
    debtors = sorted(([n, -b] for n, b in balance.items() if b < -0.005),
                     key=lambda x: -x[1])
    creditors = sorted(([n, b] for n, b in balance.items() if b > 0.005),
                       key=lambda x: -x[1])
    transfers = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        amt = min(debtors[i][1], creditors[j][1])
        if amt > 0.005:
            transfers.append((debtors[i][0], creditors[j][0], round(amt, 2)))
        debtors[i][1] -= amt; creditors[j][1] -= amt
        if debtors[i][1] <= 0.005:
            i += 1
        if creditors[j][1] <= 0.005:
            j += 1
    lines = [T(ctx, f"🧾 AA分账卡：总额 {total:g}，{len(participants)} 人，"
               f"人均 {share:.2f}",
               f"🧾 AA割り勘：合計 {total:g}、{len(participants)} 人、"
               f"1人 {share:.2f}",
               f"🧾 AA split: total {total:g}, {len(participants)} people, "
               f"{share:.2f} each")]
    lines += [f"· {n} 已付 {paid.get(n, 0):g}，"
              + (f"应收回 {balance[n]:.2f}" if balance[n] > 0.005 else
                 f"应补 {abs(balance[n]):.2f}" if balance[n] < -0.005
                 else "正好")]
    if transfers:
        lines.append(f"最少转账结算（{len(transfers)} 笔）：")
        lines += [f"  {a} → {b} {amt:.2f}" for a, b, amt in transfers]
    else:
        lines.append("不用转账，大家正好平了。")
    lines.append(T(ctx, "只计算不碰支付，算完你们自己转。",
                   "計算のみで支払いには触れません。"))
    return ok("\n".join(lines))


# ================================================================ 习惯打卡
def streak_of(dates):
    """连续天数：从今天或昨天往回数。"""
    s = set(dates)
    d = now().date()
    if d.strftime("%Y-%m-%d") not in s:
        d -= timedelta(days=1)
        if d.strftime("%Y-%m-%d") not in s:
            return 0
    n = 0
    while d.strftime("%Y-%m-%d") in s:
        n += 1; d -= timedelta(days=1)
    return n


def cmd_checkin(ctx, arg, st):
    text = clean(arg, 200)
    parts = text.split()
    head = parts[0] if parts else "列表"
    me = st["checkin"].setdefault(uid_of(ctx), {
        "name": name_of(ctx), "habits": {}, "morning": [], "evening": [],
        "sleep_start": None, "sleep_log": [], "group": gkey(ctx)})
    me["name"] = name_of(ctx); me["group"] = gkey(ctx)
    note = T(ctx, "（合并播报只在有人问时发，不整点报时刷屏）",
             "（まとめ通知は聞かれた時だけ、毎時通知はしません）")
    if head in ("早安", "morning"):
        if today() not in me["morning"]:
            me["morning"].append(today())
        dur = ""
        if me.get("sleep_start"):
            hours = (time.time() - me["sleep_start"]) / 3600
            if 0 < hours < 20:
                dur = f"，昨晚睡了约 {hours:.1f} 小时"
                me["sleep_log"].append({"date": today(),
                                        "hours": round(hours, 1)})
                del me["sleep_log"][:-60]
            me["sleep_start"] = None
        return ok(T(ctx, f"☀️ {name_of(ctx)} 早安！早安连续 "
                    f"{streak_of(me['morning'])} 天{dur}。",
                    f"☀️ {name_of(ctx)} おはよう！{streak_of(me['morning'])} 日連続。"))
    if head in ("晚安", "night"):
        if today() not in me["evening"]:
            me["evening"].append(today())
        me["sleep_start"] = time.time()
        return ok(T(ctx, f"🌙 {name_of(ctx)} 晚安，晚安连续 "
                    f"{streak_of(me['evening'])} 天。明早 /习惯打卡 早安 "
                    "我帮你算睡了多久。",
                    f"🌙 {name_of(ctx)} おやすみ。{streak_of(me['evening'])} 日連続。"))
    if head in ("加", "add"):
        habit = clean(" ".join(parts[1:]), 30)
        if not habit:
            return ok("用法：/习惯打卡 加 <习惯>，如 /习惯打卡 加 背单词")
        if habit in me["habits"]:
            return ok(f"「{habit}」已经在你的习惯里了。")
        if len(me["habits"]) >= (20 if rb(ctx) else 10):
            return ok("习惯太多了，先删几个，贪多嚼不烂。")
        me["habits"][habit] = []
        return ok(f"✅ 已加习惯「{habit}」，打卡：/习惯打卡 打卡 {habit}")
    if head in ("删", "删除"):
        habit = clean(" ".join(parts[1:]), 30)
        if me["habits"].pop(habit, None) is None:
            return ok(f"你没有习惯「{habit}」。")
        return ok(f"已删习惯「{habit}」。")
    if head in ("打卡", "check"):
        habit = clean(" ".join(parts[1:]), 30)
        if habit not in me["habits"]:
            return ok(f"你没有习惯「{habit}」，先 /习惯打卡 加 {habit}。")
        dates = me["habits"][habit]
        if today() in dates:
            return ok(f"「{habit}」今天已经打过卡了，连续 {streak_of(dates)} 天。")
        dates.append(today())
        del dates[:-400]
        return ok(f"✅ {name_of(ctx)}「{habit}」打卡成功，连续 "
                  f"{streak_of(dates)} 天（累计 {len(dates)} 天）。")
    if head in ("播报", "汇总", "board"):
        gk = gkey(ctx)
        morning = [u["name"] for u in st["checkin"].values()
                   if u.get("group") == gk and today() in u.get("morning", [])]
        evening = [u["name"] for u in st["checkin"].values()
                   if u.get("group") == gk and today() in u.get("evening", [])]
        return ok(f"📣 今日早晚安合并播报：早安 {len(morning)} 人"
                  + (f"（{'、'.join(morning[:20])}）" if morning else "")
                  + f"；晚安 {len(evening)} 人"
                  + (f"（{'、'.join(evening[:20])}）" if evening else "")
                  + f"。{note}")
    if head in ("睡眠", "sleep"):
        log = me.get("sleep_log") or []
        if not log:
            return ok("还没有睡眠记录：晚上 /习惯打卡 晚安，早上 /习惯打卡 早安，"
                      "我就记下来。")
        avg = sum(x["hours"] for x in log[-7:]) / len(log[-7:])
        lines = [f"😴 {name_of(ctx)} 近 {len(log[-7:])} 次睡眠平均 {avg:.1f} 小时"]
        lines += [f"· {x['date']} {x['hours']} 小时" for x in log[-7:]]
        return ok("\n".join(lines))
    if head in me["habits"]:  # 直接 /习惯打卡 <习惯名>
        return cmd_checkin(ctx, "打卡 " + head, st)
    lines = [T(ctx, f"📅 {name_of(ctx)} 的打卡", f"📅 {name_of(ctx)} のチェックイン")]
    lines.append(f"☀️ 早安连续 {streak_of(me['morning'])} 天｜"
                 f"🌙 晚安连续 {streak_of(me['evening'])} 天")
    for habit, dates in me["habits"].items():
        lines.append(f"{'✅' if today() in dates else '⬜'} {habit}：连续 "
                     f"{streak_of(dates)} 天（累计 {len(dates)} 天）")
    lines.append("用法：早安｜晚安｜加 <习惯>｜打卡 <习惯>｜播报｜睡眠")
    lines.append(note)
    return ok("\n".join(lines))


# ================================================================ catalog
def _cat(cmd, sub, aliases, ja, en, tw, category, desc, desc_ja, desc_en,
         desc_tw, example, groups):
    return {"cmd": cmd, "sub": sub, "script": "batch3_tools.py",
            "aliases": aliases, "ja": ja, "en": en, "tw": tw,
            "category": category, "desc": desc, "desc_ja": desc_ja,
            "desc_en": desc_en, "desc_tw": desc_tw, "example": example,
            "groups": groups, "platforms": ["qq", "tg", "dc"],
            "reserved": False}


CATALOG = [
    _cat("反制配队", "counter", ["配队推荐", "克制配队"], "反制編成", "counter",
         "反制配隊", "攻略",
         "输敌人/关卡名推荐多队避重复，点赞踩调排序；截图识别不到明说降级（人工小库可能过时）",
         "敵・ステージ名から反制編成を推薦、投票で順位調整（手作業庫、古い場合あり）",
         "Counter teams by enemy/stage, vote-ranked (hand-kept, may be stale)",
         "輸入敵人/關卡名推薦多隊避重複，點讚踩調排序（人工小庫可能過時）",
         "/反制配队 无相之雷", ["acg", "c2c"]),
    _cat("配装反搜", "gear", ["圣遗物反搜", "遗器反搜"], "装備逆検索",
         "gearsearch", "配裝反搜", "攻略",
         "手输/截图导入圣遗物遗器，按充能/暴击/速度等门槛反搜组合（计算上限防爆炸）",
         "聖遺物・遺物を登録し、ステータス条件で組み合わせ逆検索",
         "Import artifacts/relics and search combos meeting stat thresholds",
         "手輸/截圖導入聖遺物遺器，按門檻反搜組合",
         "/配装反搜 充能>=180 花:充能20,暴击率10 羽:充能20,暴击伤害21 "
         "沙:充能20 杯:充能20 冠:充能20", ["acg", "c2c"]),
    _cat("收藏清单", "collection", ["缺失清单"], "未所持リスト", "collection",
         "收藏清單", "攻略",
         "成就/食谱/卡牌自勾选看缺失与来源（本地小库，不做群排名）",
         "実績・レシピ・カードの未所持と入手先（順位付けなし）",
         "Check off achievements/recipes/cards, see missing + sources (no ranking)",
         "成就/食譜/卡牌自勾選看缺失與來源（不做群排名）",
         "/收藏清单 缺失 食谱", ["acg", "c2c"]),
    _cat("环境增益", "env", ["增益解读", "本期增益"], "環境バフ", "envbuff",
         "環境增益", "攻略",
         "深渊/混沌/活动规则解读卡，标注更新时间与人工确认状态",
         "深境螺旋・混沌・イベントの環境バフ解説カード",
         "Abyss/MoC/event environment buff explainer card",
         "深淵/混沌/活動規則解讀卡，標註更新時間與人工確認",
         "/环境增益 深渊", ["acg", "c2c"]),
    _cat("集结", "rally", ["集结倒计时", "战报"], "集結", "rally", "集結",
         "活动",
         "集结倒计时只报关键节点，战报截图/手输汇总伤害与参加者",
         "集結カウントダウン（節目のみ）と戦報まとめ",
         "Rally countdown at key nodes only, battle report summary",
         "集結倒計時只報關鍵節點，戰報彙總傷害與參加者",
         "/集结 创建 熊坑 30", ["all"]),
    _cat("寒霜计算", "wos", ["寒霜计算器", "wos计算"], "ホワサバ計算", "woscalc",
         "寒霜計算", "寒霜",
         "领主装备/护符/兵种晋升/疯狂乔/最强领主/区龄世代/转区估算（逐项标注估算可能过时）",
         "装備・チャーム・兵種・鯖齢・移民などの概算（推定と明記）",
         "WOS calculators: gear/charm/troops/state age/transfer (estimates)",
         "領主裝備/護符/兵種晉升/區齡世代/轉區估算（標註估算可能過時）",
         "/寒霜计算 区龄 2026-01-01", ["wos", "c2c"]),
    _cat("周常看板", "weekly", ["周常", "周常清单"], "週間ボード", "weeklyboard",
         "週常看板", "活动",
         "个人周常清单勾选日周重置，群友自报汇总不排名（寒霜时间不硬编码）",
         "個人週間リストと自己申告まとめ（順位付けなし）",
         "Personal weekly checklist + group self-reports (no ranking)",
         "個人週常清單勾選日週重置，群友自報彙總不排名",
         "/周常看板 我的", ["all"]),
    _cat("小众", "niche", ["小众查询", "选装查询"], "ニッチ查詢", "niche",
         "小眾", "查询",
         "按群选装（默认关、不进菜单）：MC状态/皮肤/百科、方舟公招、游戏王、http.cat、C++、塔科夫；/小众 开关 <项> 开|关",
         "グループ別オプション（既定オフ）：MC・方舟・遊戯王・http.cat・C++・タルコフ",
         "Per-group opt-in (off by default): MC/Arknights/YGO/http.cat/C++/Tarkov",
         "按群選裝（預設關）：MC/方舟/遊戲王/http.cat/C++/塔科夫",
         "/小众 列表", ["opt-in"]),
    _cat("提案审批", "proposal", ["提案申请", "审批队列"], "提案承認", "proposal",
         "提案審批", "活动",
         "提案申请进队列，管理员批准/驳回",
         "提案をキューに入れ、管理者が承認・却下",
         "Proposal queue with admin approve/reject",
         "提案申請進佇列，管理員批准/駁回",
         "/提案审批 申请 周六一起开黑", ["all"]),
    _cat("每日一问", "ama", ["匿名提问", "AMA"], "今日の質問", "ama",
         "每日一問", "活动",
         "每日一问+匿名AMA投递（QQ明说后台可见，不是真匿名）",
         "今日の質問と匿名AMA（QQでは管理者が送信者を確認可能と明記）",
         "Daily question + anonymous AMA (admin-visible on QQ, stated upfront)",
         "每日一問+匿名AMA投遞（QQ明說後台可見）",
         "/每日一问 提问 你最喜欢的角色是谁", ["all"]),
    _cat("秘密搭子", "buddy", ["秘密伙伴", "随机配对"], "秘密の相方", "buddy",
         "秘密搭子", "活动",
         "自愿池随机配对，愿望单+排除互配，开奖只私聊通知",
         "希望リストと除外設定付きランダムペア、結果はDMのみ",
         "Volunteer pool random pairing with wishlists/exclusions, DM-only draw",
         "自願池隨機配對，願望單+排除互配，開獎只私聊通知",
         "/秘密搭子 加入 想要一张表情包", ["all"]),
    _cat("舞台", "stage", ["举手提问", "提问队列"], "ステージ", "stage",
         "舞台", "活动",
         "文字版舞台举手提问队列（DC语音举手需客户端操作）",
         "文字版の挙手質問キュー（DC音声はクライアント操作が必要）",
         "Text stage hand-raise question queue (DC voice needs the client)",
         "文字版舞台舉手提問佇列（DC語音需客戶端操作）",
         "/舞台 开场 配队答疑", ["all"]),
    _cat("AA分账", "aa", ["AA", "分账"], "AA割り勘", "aasplit", "AA分賬",
         "活动",
         "AA分账卡：最少转账结算，只计算不碰支付",
         "AA割り勘カード：最小送金で精算、計算のみ",
         "AA split card with minimum transfers, calculation only",
         "AA分賬卡：最少轉賬結算，只計算不碰支付",
         "/AA分账 张三付300 李四付60 参与 张三 李四 王五", ["all"]),
    _cat("习惯打卡", "checkin", ["早晚安", "睡眠记录"], "習慣チェック", "checkin",
         "習慣打卡", "活动",
         "自定习惯连续天数+早晚安睡眠记录，合并播报不整点报时",
         "習慣の連続日数と睡眠記録、まとめ通知のみ",
         "Habit streaks + morning/night sleep log, merged reports only",
         "自定習慣連續天數+早晚安睡眠記錄，合併播報不整點報時",
         "/习惯打卡 早安", ["all"]),
]

def cmd_rally_due(ctx, arg, st):
    """内部: 集结关键节点到期认领(桥轮询), ack才算通知过, 失败同id重现。"""
    platform = ctx.get("platform") or ""
    pending = st.setdefault("rally_pending_due", {})
    for gk, book in (st.get("rally") or {}).items():
        plat = "tg" if gk.startswith("tg:") else "dc" if gk.startswith("dc:") else "qq"
        if platform and plat != platform:
            continue
        for e in book.get("events", []):
            left_min = (e["ts"] - time.time()) / 60
            if left_min < -30:
                continue
            for node in RALLY_NODES:
                if left_min <= node and node not in e.get("notified", []):
                    eid = f"rally:{gk}:{e['name']}:{int(e['ts'])}:{node}"
                    if eid not in pending:
                        when = "到点了！" if node == 0 else f"还有 {node} 分钟"
                        pending[eid] = {"id": eid, "platform": plat,
                            "group_key": gk, "group": gk, "event": e["name"],
                            "event_ts": e["ts"], "node": node,
                            "text": f"⏰ 集结「{e['name']}」{when}，报名 "
                                    + "、".join(m["name"] for m in e.get("members", [])),
                            "claimed_at": time.time()}
                    break
    out = []
    for eid, e in list(pending.items()):
        if platform and e.get("platform") != platform:
            continue
        if time.time() - e.get("claimed_at", 0) > 86400:
            pending.pop(eid, None)
            continue
        out.append({"id": eid, "platform": e["platform"],
                    "group_key": e["group_key"], "text": e["text"]})
    return {"ok": True, "due": out}

def cmd_rally_due_ack(ctx, arg, st):
    pending = st.setdefault("rally_pending_due", {})
    done = 0
    for eid in (arg or "").split():
        e = pending.pop(eid, None)
        if not e:
            continue
        done += 1
        book = (st.get("rally") or {}).get(e.get("group") or "") or {}
        for ev in book.get("events", []):
            if ev["name"] == e.get("event") and int(ev["ts"]) == int(e.get("event_ts", 0)):
                if e["node"] not in ev.setdefault("notified", []):
                    ev["notified"].append(e["node"])
    return {"ok": True, "acked": done}

HANDLERS = {"rally_due": cmd_rally_due, "rally_due_ack": cmd_rally_due_ack,
            "counter": cmd_counter, "gear": cmd_gear,
            "collection": cmd_collection, "env": cmd_env, "rally": cmd_rally,
            "wos": cmd_wos, "weekly": cmd_weekly, "niche": cmd_niche,
            "proposal": cmd_proposal, "ama": cmd_ama, "buddy": cmd_buddy,
            "stage": cmd_stage, "aa": cmd_aa, "checkin": cmd_checkin}
CMD_TO_SUB = {e["cmd"]: e["sub"] for e in CATALOG}
CMD_TO_SUB.update({a: e["sub"] for e in CATALOG for a in e["aliases"]})
CMD_TO_SUB.update({e["ja"]: e["sub"] for e in CATALOG})
CMD_TO_SUB.update({e["en"]: e["sub"] for e in CATALOG})
CMD_TO_SUB.update({e["tw"]: e["sub"] for e in CATALOG})


def run_cmd(sub, ctx, arg):
    sub = CMD_TO_SUB.get(sub, sub)
    if sub not in HANDLERS:
        return {"ok": False, "unknown": True,
                "error": f"未知子命令 {sub}，可用：{', '.join(HANDLERS)}"}
    arg = arg or ""
    cap = 2000 if sub == "gear" else 600
    if len(arg) > (4000 if rb(ctx) else cap):
        return ok(f"参数太长了（上限 {cap} 字），精简一下再发。")
    if sub in ("counter", "gear", "rally") and ctx.get("image_path") \
            and ctx.get("_ocr_text") is None:
        text, note = ocr_ctx(ctx)  # OCR 在锁外跑，不堵其他指令
        ctx = dict(ctx, _ocr_text=text, _ocr_note=note)
    return with_state(lambda st: HANDLERS[sub](ctx, arg, st))


# ================================================================ selftest
def _selftest():
    import tempfile
    global STATE_PATH, NO_NET
    fails = []

    def check(name, cond, extra=""):
        print(("ok  " if cond else "FAIL"), name, extra if not cond else "")
        if not cond:
            fails.append(name)

    def ctx(uid="u1", name="测试员", **kw):
        base = {"platform": "qq", "group_key": "qq:g1", "group_kind": "acg",
                "uid": uid, "name": name, "menu_lang": "zh"}
        base.update(kw)
        return base

    with tempfile.TemporaryDirectory() as td:
        STATE_PATH = os.path.join(td, "tools_state.json")
        NO_NET = True
        # catalog 文件与内嵌一致 + example 原样可跑（顺序执行，同一状态）
        try:
            file_cat = json.load(open(CATALOG_PATH, encoding="utf-8"))
        except Exception as e:
            file_cat = []
            check("catalog file readable", False, str(e))
        check("catalog count", len(CATALOG) == 14 and len(file_cat) == 14,
              f"{len(CATALOG)}/{len(file_cat)}")
        check("catalog file matches embedded",
              [(e["cmd"], e["sub"], e["example"]) for e in file_cat]
              == [(e["cmd"], e["sub"], e["example"]) for e in CATALOG])
        check("catalog four-lang fields",
              all(e.get(k) for e in CATALOG
                  for k in ("cmd", "tw", "ja", "en", "desc", "desc_tw",
                            "desc_ja", "desc_en", "example")))
        check("niche opt-in groups",
              next(e for e in CATALOG if e["cmd"] == "小众")["groups"]
              == ["opt-in"])
        # 与既有菜单 cmd/alias 冲突检查（已合并的同名条目跳过）
        try:
            menu = json.load(open(os.path.join(
                BASE, "data", "batch1", "menu_catalog.json"), encoding="utf-8"))
            taken = {}
            for e in menu:
                if e["cmd"] in CMD_TO_SUB and e.get("script") == "batch3_tools.py":
                    continue
                for k in [e["cmd"]] + (e.get("aliases") or []):
                    taken.setdefault(k, e["cmd"])
            clash = [e["cmd"] for e in CATALOG if e["cmd"] in taken]
            check("no cmd clash with existing menu", not clash, str(clash))
        except Exception as e:
            check("menu clash check ran", False, str(e))
        for e in CATALOG:
            ex = e["example"]
            assert ex.startswith("/" + e["cmd"]), ex
            arg = ex[len(e["cmd"]) + 1:].strip()
            r = run_cmd(e["sub"], ctx(is_owner=True), arg)
            check(f"example {ex}", bool(r.get("ok") and r.get("text")
                                         and "用法：" not in r["text"][:20]),
                  str(r)[:200])
        check("state file 0600",
              oct(os.stat(STATE_PATH).st_mode)[-3:] == "600")
        # 反制：投票排序/多目标避重复/截图降级/角色名都在本地库
        chars = characters()
        missing = [c for e in COUNTER_LIB for t in e["teams"] for c in t
                   if c not in chars]
        check("counter teams chars in plugin data", not missing, str(missing))
        r = run_cmd("counter", ctx(), "无相之雷+急冻树")
        check("counter multi no dup note", "急冻树" in r["text"]
              and "人工整理" in r["text"])
        run_cmd("counter", ctx(uid="v1"), "赞 无相之雷 2")
        run_cmd("counter", ctx(uid="v2"), "赞 无相之雷 2")
        r = run_cmd("counter", ctx(), "无相之雷")
        check("counter vote sorts first",
              r["text"].index("队2") < r["text"].index("队1"))
        r = run_cmd("counter", ctx(_ocr_text="", _ocr_note="本机没装 tesseract"),
                    "截图")
        check("counter screenshot degrade", "不假装" in r["text"])
        r = run_cmd("counter", ctx(), "不存在的敌人xyz")
        check("counter unknown no invent", "不瞎编" in r["text"])
        # 配装：导入/反搜/最接近/爆炸上限/截图降级
        run_cmd("gear", ctx(uid="g1"), "导入 花:暴击率10,暴伤20 羽:充能11")
        r = run_cmd("gear", ctx(uid="g1"), "充能>=11 暴击率>=10")
        check("gear search hit", "达标组合" in r["text"])
        r = run_cmd("gear", ctx(uid="g1"), "充能>=999")
        check("gear closest + gap", "最接近" in r["text"] and "还差" in r["text"])
        many = " ".join(f"{s}:充能{i % 20},暴击率{i % 15}"
                        for s in ("花", "羽", "沙", "杯", "冠")
                        for i in range(30))
        r = run_cmd("gear", ctx(uid="g2", rule_break=True),
                    "充能>=50 暴击率>=30 " + many)
        check("gear explosion capped", r["ok"] and "剪枝" in r["text"])
        r = run_cmd("gear", ctx(uid="g1", _ocr_text="", _ocr_note="无OCR"),
                    "截图导入")
        check("gear screenshot degrade", "不假装" in r["text"])
        # 收藏/环境
        run_cmd("collection", ctx(uid="c1"), "勾选 杏仁豆腐")
        r = run_cmd("collection", ctx(uid="c1"), "缺失 食谱")
        check("collection missing", "杏仁豆腐" not in r["text"]
              and "不做群排名" in r["text"])
        r = run_cmd("env", ctx(uid="e1"), "更新 深渊 当期祝福测试")
        check("env update needs admin", "管理员" in r["text"])
        run_cmd("env", ctx(uid="e2", is_owner=True), "更新 深渊 当期祝福测试")
        r = run_cmd("env", ctx(), "深渊")
        check("env card manual confirm", "人工确认" in r["text"]
              and "当期祝福测试" in r["text"])
        # 集结节点/战报
        run_cmd("rally", ctx(uid="r1"), "创建 测试集结 30")
        r = run_cmd("rally", ctx(uid="r1"), "检查")
        check("rally node hit once", "30 分钟" in r["text"])
        r = run_cmd("rally", ctx(uid="r1"), "检查")
        check("rally node not repeat", "没有到关键节点" in r["text"])
        run_cmd("rally", ctx(uid="r1", name="甲"), "战报 测试集结 100万")
        run_cmd("rally", ctx(uid="r2", name="乙"), "战报 测试集结 300万")
        r = run_cmd("rally", ctx(), "战报汇总 测试集结")
        check("rally report summary", "2 人参加" in r["text"]
              and "4,000,000" in r["text"])
        r = run_cmd("rally", ctx(uid="r3", _ocr_text="", _ocr_note="无OCR"),
                    "战报 测试集结")
        check("rally screenshot degrade", "不假装" in r["text"])
        # 寒霜每项标注估算
        for arg in ("领主装备 紫 橙", "护符 1 5", "兵种晋升 10000 9 10",
                    "疯狂乔 50000 10000", "最强领主 3", "最强领主 200000",
                    "区龄 2026-01-01", "转区 2026-01-01 300"):
            r = run_cmd("wos", ctx(group_kind="wos"), arg)
            check(f"wos {arg}", r["ok"] and "估算" in r["text"]
                  and "可能过时" in r["text"], str(r)[:150])
        # 周常
        run_cmd("weekly", ctx(uid="w1"), "勾选 深渊")
        r = run_cmd("weekly", ctx(uid="w1"), "我的")
        check("weekly check", "✅ 深渊" in r["text"] and "不排名" in r["text"])
        run_cmd("weekly", ctx(uid="w1", name="甲"), "自报 深渊满星")
        r = run_cmd("weekly", ctx(), "汇总")
        check("weekly board no rank", "深渊满星" in r["text"]
              and "第1" not in r["text"])
        # 小众：默认关/权限/本地项/网络失败与缓存
        r = run_cmd("niche", ctx(uid="n1"), "httpcat 404")
        check("niche default off", "没选装" in r["text"])
        r = run_cmd("niche", ctx(uid="n1"), "开关 httpcat 开")
        check("niche toggle needs admin", "管理员" in r["text"])
        run_cmd("niche", ctx(uid="n0", is_owner=True), "开关 httpcat 开")
        r = run_cmd("niche", ctx(uid="n1"), "httpcat 404")
        check("niche httpcat", "https://http.cat/404" in r["text"])
        run_cmd("niche", ctx(uid="n0", is_owner=True), "开关 MC 开")
        r = run_cmd("niche", ctx(uid="n1"), "MC 百科 钻石")
        check("niche mc wiki local", "钻石矿石" in r["text"])
        r = run_cmd("niche", ctx(uid="n1"), "MC 状态 127.0.0.1")
        check("niche ssrf guard", "内网" in r["text"])
        run_cmd("niche", ctx(uid="n0", is_owner=True), "开关 方舟 开")
        r = run_cmd("niche", ctx(uid="n1"), "方舟 公招 狙击 爆发")
        check("niche ark local", "能天使" in r["text"])
        run_cmd("niche", ctx(uid="n0", is_owner=True), "开关 游戏王 开")
        r = run_cmd("niche", ctx(uid="n1"), "游戏王 Blue-Eyes")
        check("niche net failure stated", "查询失败" in r["text"]
              and "不绕风控" in r["text"])
        calls = [0]
        orig_fetch = globals()["fetch_json"]
        def fake_fetch(url, payload=None, timeout=5):
            calls[0] += 1
            return {"data": [{"name": "Blue-Eyes White Dragon",
                              "type": "Normal Monster", "atk": 3000,
                              "def": 2500, "desc": "test"}]}
        globals()["fetch_json"] = fake_fetch
        try:
            # 换个群避开限频
            c2 = ctx(uid="n2", group_key="qq:g2", is_owner=True)
            run_cmd("niche", c2, "开关 游戏王 开")
            r1 = run_cmd("niche", ctx(uid="n2", group_key="qq:g2"),
                         "游戏王 Blue-Eyes White Dragon")
            r2 = run_cmd("niche", ctx(uid="n3", group_key="qq:g2"),
                         "游戏王 Blue-Eyes White Dragon")
            check("niche net ok + cache", "3000" in r1["text"]
                  and "缓存" in r2["text"] and calls[0] == 1)
        finally:
            globals()["fetch_json"] = orig_fetch
        # 提案/AMA
        r = run_cmd("proposal", ctx(uid="p1"), "申请 测试提案")
        pid = re.search(r"提案#(\d+)", r["text"]).group(1)
        r = run_cmd("proposal", ctx(uid="p2"), f"批准 {pid}")
        check("proposal approve needs admin", "管理员" in r["text"])
        r = run_cmd("proposal", ctx(uid="p0", is_admin=True), f"批准 {pid}")
        check("proposal approved", "已批准" in r["text"])
        r = run_cmd("ama", ctx(uid="a1", name="秘密提问者"), "提问 测试问题吗")
        check("ama backend visible note", "后台" in r["text"]
              and "不是真匿名" in r["text"])
        r = run_cmd("ama", ctx(uid="a2"), "列表")
        check("ama list hides asker", "秘密提问者" not in r["text"])
        r = run_cmd("ama", ctx(uid="a1"), "提问 第二个问题")
        check("ama cooldown", "太勤" in r["text"])
        r = run_cmd("ama", ctx(uid="a1", rule_break=True), "提问 规则打破问题")
        check("rule_break bypass cooldown", "已匿名投递" in r["text"])
        # 秘密搭子：排除+开奖不泄配对
        for i, nm in enumerate(["甲", "乙", "丙", "丁"]):
            run_cmd("buddy", ctx(uid=f"b{i}", name=nm, platform="tg",
                                 group_key="tg:buddy"), f"加入 愿望{i}")
        run_cmd("buddy", ctx(uid="b0", name="甲", platform="tg", group_key="tg:buddy"),
                "排除 乙")
        r = run_cmd("buddy", ctx(uid="b9", platform="tg", group_key="tg:buddy",
                                 is_owner=True), "开奖")
        msgs = (r.get("action") or {}).get("messages") or []
        check("buddy draw private only", len(msgs) == 4
              and all(nm not in r["text"] for nm in "甲乙丙丁"))
        pairs_ok = all(not (m["uid"] == "b0" and "乙" in m["text"])
                       and not (m["uid"] == "b1" and "甲" in m["text"])
                       for m in msgs)
        check("buddy exclusion respected", pairs_ok)
        # 舞台 DC 明说
        r = run_cmd("stage", ctx(uid="s1", platform="dc", menu_lang="ja",
                                 group_key="dc:g"), "开场 测试")
        check("stage dc voice note + ja", "DC" in r["text"]
              and bool(re.search(r"[ぁ-んァ-ヶ]", r["text"])))
        run_cmd("stage", ctx(uid="s2", name="提问者", group_key="dc:g"),
                "举手 问题一")
        r = run_cmd("stage", ctx(uid="s1", group_key="dc:g"), "下一位")
        check("stage next", "提问者" in r["text"])
        # AA 最少转账
        r = run_cmd("aa", ctx(), "张三付300 李四付60 参与 张三 李四 王五")
        check("aa min transfers", "最少转账结算（2 笔）" in r["text"]
              and "王五 → 张三 120.00" in r["text"]
              and "不碰支付" in r["text"], r["text"])
        # 打卡习惯/睡眠/播报
        run_cmd("checkin", ctx(uid="k1"), "加 背单词")
        r = run_cmd("checkin", ctx(uid="k1"), "打卡 背单词")
        check("checkin habit streak", "连续 1 天" in r["text"])
        run_cmd("checkin", ctx(uid="k2", name="夜猫子"), "晚安")
        def backdate(st):
            st["checkin"]["k2"]["sleep_start"] = time.time() - 7 * 3600
        with_state(backdate)
        r = run_cmd("checkin", ctx(uid="k2", name="夜猫子"), "早安")
        check("checkin sleep duration", "睡了约 7.0 小时" in r["text"])
        r = run_cmd("checkin", ctx(uid="k1"), "播报")
        check("checkin merged report", "合并播报" in r["text"]
              and "不整点" in r["text"])
        # ja 关键文案
        r = run_cmd("counter", ctx(menu_lang="ja"), "无相之雷")
        check("ja counter", bool(re.search(r"[ぁ-んァ-ヶ]", r["text"])))
        r = run_cmd("aa", ctx(menu_lang="ja"), "300 甲 乙")
        check("ja aa", bool(re.search(r"[ぁ-んァ-ヶ]", r["text"])))
        # 未知子命令/超长参数
        check("unknown sub", run_cmd("nope", ctx(), "").get("unknown") is True)
        r = run_cmd("aa", ctx(), "x" * 700)
        check("arg length cap", "太长" in r["text"])
    print(json.dumps({"selftest": "failed" if fails else "passed",
                      "failed": fails, "catalog": len(CATALOG),
                      "routes": len(HANDLERS)}, ensure_ascii=False))
    return 1 if fails else 0


def main():
    p = argparse.ArgumentParser(description="游戏工具深化+活动 batch3")
    p.add_argument("cmd", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--dump-catalog", action="store_true")
    a, _ = p.parse_known_args()
    if a.selftest:
        return _selftest()
    if a.dump_catalog:
        print(json.dumps(CATALOG, ensure_ascii=False, indent=1))
        return 0
    try:
        ctx = json.loads(a.ctx)
        if not isinstance(ctx, dict):
            raise ValueError
    except Exception:
        print(json.dumps({"ok": False, "error": "--ctx 不是合法 JSON 对象"},
                         ensure_ascii=False))
        return 0
    try:
        result = run_cmd(a.cmd, ctx, a.arg or "")
    except Exception as e:
        result = {"ok": False,
                  "error": f"游戏工具出错（{type(e).__name__}），稍后再试。"}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
