#!/usr/bin/env python3
# QQ 锐喵第三批模块C: 经济深化 + 地基深化
# CLI: python3 batch3_econ.py <sub> --ctx '<json>' --arg '<参数>'
# ctx 同 batch1/2: platform,group_key,group_kind(c2c=私聊),uid,name,rule_break,
#   is_owner,is_admin?,raw_id?,mentions[{uid,name,bot,owner,raw_id}],menu_lang/trigger_lang
# 输出一行 JSON {ok,text,image_path?,action?,actions?,buttons?,card_id?,private_text?...}
#   游戏内拒绝 ok:true+text; 系统错误 ok:false+error。
# 状态 data/batch3/econ_state.json (0600+flock+原子写); 图片 data/batch3/img/
# 金币 subprocess economy.py adjust; 行动力 batch2_core.py spend_ap(故障降级本地每日限次,
#   输出 ap_mode=fallback_daily 标记); 任务/成就上报由 dispatch 的 tasks_report 负责,
#   本模块不重复上报(协调者把新指令按需加入 BEHAVIOR_BY_CMD)。
# 内部 sub(供桥/协调者, 不进菜单):
#   xp_msg            每条群消息调用: 消息XP(60秒冷却/每日封顶, 静默, 不播报升级)
#   xp_report         玩法XP上报 arg='<点数> <来源>'(单次<=30/每日封顶)
#   msg_check         每条群消息调用 arg=消息文本: AFK代答+关键词命中+禁词地雷爆炸
#                     -> {ok,text?(代答/爆炸播报),actions:[dm提醒...]} 无事 text=""
#   due               轮询到期提醒(peek+认领, 10分钟未ack重现) arg=''|peek
#   due_ack           arg='<提醒id>...' 确认已发送后消费
#   tag_members       arg='<标签>' -> 本群已订阅该标签的成员(供推送@, 只@订阅者)
#   bind_resolve      -> 当前账号的绑定映射(主账号/副账号清单), 供协调者合并钱包战绩
#   season_rollover   赛季结算检查(周/月榜首限时称号+DC角色组action请求)
# 跨平台绑定边界(保守方案): 绑定码只在私聊生成/确认(QQ私聊目前仅主人能触发, 明说);
#   绑定后本模块游戏数据与新金币收益以主账号为准; 副账号旧钱包余额绝不自动合并/吞掉,
#   副账号旧房产/XP/标签与主账号冲突时整包归档保留(bind_conflicts)并明说, 不静默丢弃;
#   只合并游戏数据, 不合并私人记忆/私聊内容; QQ身份用桥给的 uid(openid哈希), 不靠昵称。
# rule_break: 跳过上限/冷却/行动力/管理员门槛, 扣金币带 --allow-negative;
#   不绕过私密(胶囊/盲答/绑定码仍须私聊)与绑定安全规则。
# 自测: python3 batch3_econ.py --selftest
# env: BATCH3_ECON_STATE_PATH/BATCH3_ECONOMY_PATH/BATCH3_CORE_PATH/BATCH3_IMG_DIR
#      BATCH3_BATCH2_ECON_STATE/BATCH3_BATCH2_CORE_STATE/BATCH3_NOW(epoch)/BATCH3_RNG_SEED
import fcntl, hashlib, json, os, random, re, secrets, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH3_ECON_STATE_PATH") or os.path.join(BASE, "data", "batch3", "econ_state.json")
IMG_DIR = os.environ.get("BATCH3_IMG_DIR") or os.path.join(BASE, "data", "batch3", "img")
ECONOMY = os.environ.get("BATCH3_ECONOMY_PATH") or os.path.join(BASE, "core", "economy.py")
CORE = os.environ.get("BATCH3_CORE_PATH") or os.path.join(BASE, "core", "batch2_core.py")
B2_ECON = os.path.join(BASE, "core", "batch2_econ.py")
B2_ECON_STATE = os.environ.get("BATCH3_BATCH2_ECON_STATE") or os.path.join(BASE, "data", "batch2", "econ_state.json")
B2_CORE_STATE = os.environ.get("BATCH3_BATCH2_CORE_STATE") or os.path.join(BASE, "data", "batch2", "core_state.json")
CATALOG = os.path.join(BASE, "data", "batch3", "catalog_econ.json")
TZ = ZoneInfo("Asia/Shanghai")
FONT_PATHS = ["/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]

AP_FALLBACK_DAILY = 10
MSG_XP_COOLDOWN, MSG_XP_DAILY = 60, 50
PLAY_XP_DAILY, PLAY_XP_MAX = 100, 30
RENT_WEEK_FULL, RENT_WEEK_HALF, RENT_WEEK_HARD = 1500, 3000, 4500

HOUSES = {  # 档位: 价格/租金每小时/家具槽位
    "小单间": {"price": 3000, "rent_h": 6, "slots": 2, "icon": "🛏️"},
    "一居室": {"price": 8000, "rent_h": 18, "slots": 3, "icon": "🏠"},
    "大平层": {"price": 20000, "rent_h": 50, "slots": 5, "icon": "🏢"},
    "小别墅": {"price": 50000, "rent_h": 140, "slots": 8, "icon": "🏡"},
}
RENT_CAP_HOURS = 24
FURNITURE = {  # 家具: 价格/租金加成%
    "布沙发": {"price": 800, "bonus": 3, "icon": "🛋️"},
    "书架": {"price": 600, "bonus": 2, "icon": "📚"},
    "绿植": {"price": 300, "bonus": 1, "icon": "🪴"},
    "游戏机": {"price": 1500, "bonus": 4, "icon": "🎮"},
    "猫爬架": {"price": 1000, "bonus": 3, "icon": "🐾"},
    "落地窗帘": {"price": 500, "bonus": 2, "icon": "🪟"},
    "钢琴": {"price": 5000, "bonus": 8, "icon": "🎹"},
    "温泉浴缸": {"price": 4000, "bonus": 7, "icon": "🛁"},
    "星空投影灯": {"price": 1200, "bonus": 3, "icon": "🌌"},
    "手办柜": {"price": 2000, "bonus": 5, "icon": "🧸"},
}
TAGS_PRESET = ["原神", "星铁", "寒霜", "无尽冬日", "兑换码", "熊坑", "抽卡", "钓鱼",
               "决斗", "活动", "开黑", "夜猫子"]
TAG_ALIAS = {"星穹铁道": "星铁", "无尽": "无尽冬日", "寒霜启示录": "寒霜", "礼包码": "兑换码"}
COMMON_WORDS = {"的", "了", "是", "我", "你", "他", "她", "在", "有", "和", "就", "不",
                "人", "都", "一", "个", "上", "也", "很", "到", "说", "要", "去", "会",
                "好", "没", "这", "那", "什么", "怎么", "可以", "没有", "锐喵", "哈哈"}

class Fail(Exception):
    pass

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)

def now_ts():
    v = os.environ.get("BATCH3_NOW")
    return float(v) if v else time.time()

def now_dt():
    return datetime.fromtimestamp(now_ts(), TZ)

def today():
    return (now_dt() - timedelta(hours=4)).strftime("%Y-%m-%d")  # 游戏日界凌晨4点

def week_key(dt=None):
    d = (dt or now_dt()).date()
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"

def month_key(dt=None):
    return (dt or now_dt()).strftime("%Y-%m")

def fmt_ts(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%m-%d %H:%M")

def fmt_left(secs):
    secs = max(0, int(secs))
    if secs >= 86400:
        return f"{secs // 86400}天{secs % 86400 // 3600}小时"
    if secs >= 3600:
        return f"{secs // 3600}小时{secs % 3600 // 60}分"
    if secs >= 60:
        return f"{secs // 60}分钟"
    return f"{secs}秒"

RNG = random.Random()
def rng(s):
    seed = os.environ.get("BATCH3_RNG_SEED")
    if seed is not None:
        s["rng_counter"] = s.get("rng_counter", 0) + 1
        return random.Random(f"{seed}:{s['rng_counter']}")
    return RNG

# ---------------------------------------------------------------- state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {"users": {}, "groups": {}, "seq": 0, "accounts": {}, "bind_codes": {},
                "reminders": [], "capsules": {}, "season": {}, "bind_conflicts": []}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, json.JSONDecodeError):
        raise Fail("第三批经济模块状态文件损坏，暂时用不了，请联系主人处理。")
    if not isinstance(s, dict):
        raise Fail("第三批经济模块状态文件格式异常，请联系主人处理。")
    for k, v in (("users", {}), ("groups", {}), ("accounts", {}), ("bind_codes", {}),
                 ("capsules", {}), ("season", {})):
        if not isinstance(s.get(k), dict):
            s[k] = v
    for k in ("reminders", "bind_conflicts"):
        if not isinstance(s.get(k), list):
            s[k] = []
    s.setdefault("seq", 0)
    return s

def save_state(s):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, STATE_PATH)
    try:
        os.chmod(STATE_PATH, 0o600)
    except OSError:
        pass

def next_id(s, prefix):
    s["seq"] = s.get("seq", 0) + 1
    return f"{prefix}{s['seq']}"

# ---------------------------------------------------------------- ctx / identity
def platform_of(ctx):
    return str(ctx.get("platform") or "qq").lower()

def bare_uid(ctx):
    uid = str(ctx.get("uid") or "").strip()
    if uid:
        return uid
    raw = str(ctx.get("raw_id") or "").strip()
    if raw:  # QQ 无 uid 时用 openid 哈希, 不靠昵称
        return "h:" + hashlib.sha256(raw.encode()).hexdigest()[:24]
    return f"name:{ctx.get('name') or '匿名'}"

def account_key(ctx):
    return f"{platform_of(ctx)}:{bare_uid(ctx)}"

def name_of(ctx):
    return str(ctx.get("name") or "匿名").strip()[:64] or "匿名"

def rb(ctx):
    return bool(ctx.get("rule_break"))

def is_admin(ctx):
    caps = ctx.get("caps") or {}
    return bool(ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("admin")
                or ctx.get("role") in ("admin", "owner", "administrator")
                or caps.get("is_admin") or caps.get("admin"))

def is_dm(ctx):
    return ctx.get("group_kind") == "c2c" or str(ctx.get("group_key") or "").startswith("c2c")

def group_key(ctx):
    gk = str(ctx.get("group_key") or "").strip()
    return gk or f"{platform_of(ctx)}:private:{bare_uid(ctx)}"

def lang_of(ctx):
    lang = str(ctx.get("menu_lang") or ctx.get("trigger_lang") or "")
    if lang.startswith("ja"):
        return "ja"
    if lang.startswith("en"):
        return "en"
    return "zh"

def L(ctx, zh, ja, en=None):
    lang = lang_of(ctx)
    if lang == "ja":
        return ja
    if lang == "en" and en:
        return en
    return zh

def canonical(s, ctx):
    """返回 (canonical_bare_uid, canonical_name, account_record|None)。
    已绑定的副账号 -> 主账号; 未绑定 -> 自己。"""
    ak = account_key(ctx)
    rec = s["accounts"].get(ak)
    if rec and rec.get("primary") and rec["primary"] != ak:
        prim = s["accounts"].get(rec["primary"]) or {}
        return prim.get("bare_uid") or rec["primary"].split(":", 1)[-1], \
            prim.get("name") or name_of(ctx), rec
    return bare_uid(ctx), name_of(ctx), rec

def touch_account(s, ctx):
    ak = account_key(ctx)
    rec = s["accounts"].setdefault(ak, {"bare_uid": bare_uid(ctx), "platform": platform_of(ctx),
                                        "name": name_of(ctx), "raw_id": ctx.get("raw_id"),
                                        "primary": None, "bound_at": None})
    rec["name"] = name_of(ctx)
    if ctx.get("raw_id"):
        rec["raw_id"] = ctx["raw_id"]
    return ak, rec

def user_of(s, ctx):
    cuid, cname, _ = canonical(s, ctx)
    u = s["users"].setdefault(cuid, {})
    u["name"] = cname
    u.setdefault("house", None)
    u.setdefault("furniture", [])       # 已拥有家具名
    u.setdefault("placed", [])          # 已摆放
    u.setdefault("xp", {"total": 0, "week": {}, "month": {}, "msg_day": {},
                        "play_day": {}, "last_msg_xp": 0, "levelup_pending": []})
    u.setdefault("titles_temp", [])     # [{title, until}]
    u.setdefault("tags", [])
    u.setdefault("tag_groups", {})      # gk -> [tags] 本群订阅@
    u.setdefault("keywords", [])
    u.setdefault("kw_groups", {})       # gk -> True 本群开关键词提醒
    u.setdefault("afk", None)
    u.setdefault("daily", {})
    u.setdefault("week_rent", {})
    u.setdefault("bind_cooldown_until", 0)
    return cuid, u

def group_of(s, ctx):
    gk = group_key(ctx)
    g = s["groups"].setdefault(gk, {})
    for k in ("votes", "quizzes", "mines", "blinds"):
        g.setdefault(k, [])
    g.setdefault("tag_notify_last", {})
    g.setdefault("afk_reply_last", {})
    g.setdefault("kw_last", {})
    return gk, g

def daily_count(u, key):
    return u["daily"].get(today(), {}).get(key, 0)

def daily_inc(u, key, n=1):
    d = u["daily"].setdefault(today(), {})
    d[key] = d.get(key, 0) + n
    return d[key]

def sanitize(text, limit=100):
    t = re.sub(r"[\r\n\t]+", " ", str(text or "")).strip()
    t = t.replace("@全体成员", "全体成员").replace("@everyone", "everyone").replace("@here", "here")
    return t[:limit]

# ---------------------------------------------------------------- coins / AP
def _run_json(cmd, timeout=15, env=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"调用失败（{e}）"
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            return json.loads(line), ""
        except json.JSONDecodeError:
            continue
    return None, "无有效返回"

def adjust(ctx, s, delta, allow_negative=False):
    """金币进出以主账号为准(绑定后)。返回 (ok,msg,balance|None)"""
    if delta == 0:
        return True, "", None
    cuid, cname, _ = canonical(s, ctx)
    cmd = [sys.executable, ECONOMY, "adjust", "--name", cname, "--delta", str(int(delta))]
    if cuid and not cuid.startswith("name:"):
        cmd += ["--uid", cuid]
    if allow_negative or (rb(ctx) and delta < 0):
        cmd.append("--allow-negative")
    o, err = _run_json(cmd)
    if o is None:
        return False, f"金币系统{err}", None
    if o.get("ok"):
        return True, str(o.get("text") or ""), o.get("balance")
    return False, str(o.get("error") or o.get("text") or "金币操作失败（可能余额不足）"), o.get("balance")

def balance_of(ctx, s):
    cuid, cname, _ = canonical(s, ctx)
    cmd = [sys.executable, ECONOMY, "balance", "--name", cname]
    if cuid and not cuid.startswith("name:"):
        cmd += ["--uid", cuid]
    o, _ = _run_json(cmd)
    if o and o.get("ok") and isinstance(o.get("balance"), int):
        return o["balance"]
    return None

AP_MODE = {"mode": None}

def spend_ap(s, ctx, points, purpose):
    # rule_break也走core记账(不受上限拦截在core内), 口径一致
    if os.path.exists(CORE):
        o, _err = _run_json([sys.executable, CORE, "spend_ap", "--ctx",
                             json.dumps(ctx, ensure_ascii=False),
                             "--arg", f"{points} {purpose}"])
        if o is not None and o.get("ok"):
            AP_MODE["mode"] = "core"
            return True, str(o.get("text") or ""), o.get("ap_left")
        if o is not None and not o.get("ok") and ("ap_left" in o or o.get("text")):
            AP_MODE["mode"] = "core"
            return False, str(o.get("text") or o.get("error") or "行动力不足。"), o.get("ap_left")
    AP_MODE["mode"] = "core_error"
    return False, "行动力系统暂时没响应，这次没扣点，稍后再试。", None

def refund_ap(s, ctx, points):
    """退款走core refund_ap, 不再只退本地fallback池。"""
    try:
        _run_json([sys.executable, CORE, "refund_ap", "--ctx",
                   json.dumps(ctx, ensure_ascii=False), "--arg", str(points)])
    except Exception:
        pass

# ---------------------------------------------------------------- XP / season
def level_of(total_xp):
    lvl, need, acc = 1, 100, 0
    while lvl < 100 and acc + need <= total_xp:
        acc += need
        lvl += 1
        need = int(100 * (lvl ** 1.2))
    return lvl, total_xp - acc, need

def grant_xp(s, ctx, amount, source):
    """加XP(总量/周/月), 升级只记 pending 不逐条播报。返回新等级或 None。"""
    if amount <= 0:
        return None
    _cuid, u = user_of(s, ctx)
    xp = u["xp"]
    old_lvl, _, _ = level_of(xp["total"])
    xp["total"] += amount
    wk, mk = week_key(), month_key()
    xp["week"] = {wk: xp["week"].get(wk, 0) + amount}
    xp["month"] = {mk: xp["month"].get(mk, 0) + amount}
    new_lvl, _, _ = level_of(xp["total"])
    if new_lvl > old_lvl:
        xp["levelup_pending"] = [new_lvl]
        return new_lvl
    return None

def season_rollover(s):
    """周/月切换时结算榜首: 限时称号 + DC真角色组action请求(做不到明说在文案里)。
    返回 actions 列表。懒触发: 任意指令/due轮询时调用。"""
    season = s["season"]
    actions = []
    for kind, key_fn, title_fmt, days in (
            ("week", week_key, "赛季周榜首·{k}", 7),
            ("month", month_key, "赛季月榜首·{k}", 30)):
        cur = key_fn()
        prev = season.get(kind)
        if prev is None:
            season[kind] = cur
            continue
        if prev == cur:
            continue
        # 结算 prev 周期榜首
        best_uid, best_xp = None, 0
        for uid, u in s["users"].items():
            v = (u.get("xp") or {}).get(kind, {}).get(prev, 0)
            if v > best_xp:
                best_uid, best_xp = uid, v
        season[kind] = cur
        if best_uid and best_xp > 0:
            title = title_fmt.format(k=prev)
            bu = s["users"][best_uid]
            bu.setdefault("titles_temp", []).append(
                {"title": title, "until": now_ts() + days * 86400})
            season[f"champion_{kind}"] = {"period": prev, "uid": best_uid,
                                          "name": bu.get("name", "群友"), "xp": best_xp,
                                          "title": title}
            # 找榜首的 DC 账号 raw_id 发角色组请求; 没有就只发机器人内称号
            for ak, rec in s["accounts"].items():
                if rec.get("platform") == "dc" and rec.get("bare_uid") == best_uid \
                        and rec.get("raw_id"):
                    actions.append({"type": "dc_role_grant", "target_raw_id": rec["raw_id"],
                                    "target_uid": best_uid, "role_name": "赛季榜首",
                                    "expires_days": days,
                                    "note": "DC真角色组需管理员预建「赛季榜首」角色且机器人有权限，做不到则只保留机器人内限时称号"})
                    break
    return actions

def active_titles(u):
    now = now_ts()
    u["titles_temp"] = [t for t in u.get("titles_temp", []) if t.get("until", 0) > now]
    return [t["title"] for t in u["titles_temp"]]

# ---------------------------------------------------------------- 房产/装修/资料卡
def rent_bonus_pct(u):
    return sum(FURNITURE[f]["bonus"] for f in u.get("placed", []) if f in FURNITURE)

def rent_accrued(u):
    h = u.get("house")
    if not h:
        return 0, 0.0
    spec = HOUSES[h["tier"]]
    hours = min(RENT_CAP_HOURS, max(0.0, (now_ts() - h["last_collect"]) / 3600))
    amount = int(spec["rent_h"] * hours * (100 + rent_bonus_pct(u)) / 100)
    return amount, hours

def rent_diminished(ctx, u, amount):
    if rb(ctx) or amount <= 0:
        return amount
    earned = u["week_rent"].get(week_key(), 0)
    if earned >= RENT_WEEK_HARD:
        return 0
    paid, remain, cur = 0, amount, earned
    for cap, rate in ((RENT_WEEK_FULL, 1.0), (RENT_WEEK_HALF, 0.5), (RENT_WEEK_HARD, 0.25)):
        if remain <= 0 or cur >= cap:
            continue
        # cap是实发档位: 本档还能实发 cap-cur, 需消耗 gross=(cap-cur)/rate
        seg = min(remain, int((cap - cur) / rate) + 1)
        got = min(cap - cur, int(seg * rate))
        paid += got; remain -= seg; cur += got
    return min(paid, RENT_WEEK_HARD - earned)

HOUSE_HELP = ("🏠 房产：/房产 列表 看户型｜/房产 买 <户型> 买房/换房(旧房抵70%)\n"
              "/房产 收租 收挂机租金(封顶24小时, 耗1行动力)｜/房产 状态\n"
              "/房产 装修 列表/买 <家具>/摆放 <家具>/卸下 <家具>\n"
              "/房产 资料卡 生成资料卡图片｜/房产 卖房 确认 卖房回70%")

def cmd_house(ctx, arg, s):
    _cuid, u = user_of(s, ctx)
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "状态"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("列表", "list", "户型"):
        lines = [L(ctx, "🏠 户型（租金挂机累积，封顶24小时）：",
                   "🏠 間取り（家賃は放置で貯まり、上限24時間）：")]
        for tier, spec in HOUSES.items():
            mine = "（你的）" if u["house"] and u["house"]["tier"] == tier else ""
            lines.append(f"{spec['icon']} {tier} {spec['price']}金币｜租金{spec['rent_h']}/小时"
                         f"｜家具槽{spec['slots']}{mine}")
        lines.append("/房产 买 <户型> 购买；换房旧房按70%抵扣。")
        return "\n".join(lines)
    if head in ("状态", "我的", ""):
        if not u["house"]:
            bal = balance_of(ctx, s)
            return (f"你还没有房。/房产 列表 看户型，最便宜的「小单间」{HOUSES['小单间']['price']}金币"
                    + (f"，你现在有{bal}金币。" if bal is not None else "。"))
        h = u["house"]
        amount, hours = rent_accrued(u)
        return (f"{HOUSES[h['tier']]['icon']} {name_of(ctx)} 的{h['tier']}"
                f"（{h.get('bought_at', '')}购入）\n"
                f"租金：{HOUSES[h['tier']]['rent_h']}/小时，装修加成+{rent_bonus_pct(u)}%，"
                f"已挂机{hours:.1f}小时可收约{amount}金币"
                f"{'（已封顶24小时，快收）' if hours >= RENT_CAP_HOURS else ''}\n"
                f"家具：{'、'.join(u['placed']) or '还没摆'}"
                f"（槽位{len(u['placed'])}/{HOUSES[h['tier']]['slots']}）\n"
                f"/房产 收租 收钱｜/房产 装修 列表｜/房产 资料卡")
    if head in ("买", "购买", "buy"):
        spec = HOUSES.get(rest)
        if not spec:
            return f"没有「{rest}」这个户型，/房产 列表 看户型。"
        if u["house"] and u["house"]["tier"] == rest:
            return f"你已经住{rest}了，不用重复买。"
        credit = int(HOUSES[u["house"]["tier"]]["price"] * 0.7) if u["house"] else 0
        cost = spec["price"] - credit
        if cost <= 0:
            return "换到更便宜的户型不退差价，先 /房产 卖房 确认 再买吧。"
        ok, msg, bal = adjust(ctx, s, -cost)
        if not ok:
            return (f"买房失败，没扣钱：{msg}（{rest}要{cost}金币"
                    + (f"，旧房抵了{credit}" if credit else "") + "）")
        u["house"] = {"tier": rest, "bought_at": today(), "last_collect": now_ts()}
        u["placed"] = u["placed"][:spec["slots"]]
        grant_xp(s, ctx, 20, "买房")
        return (f"{spec['icon']} {name_of(ctx)} 买下「{rest}」！"
                + (f"旧房抵扣{credit}，实付{cost}金币。" if credit else f"花了{cost}金币。")
                + f"租金{spec['rent_h']}/小时挂机累积，/房产 收租 收钱，/房产 装修 布置。")
    if head in ("收租", "rent"):
        if not u["house"]:
            return "你还没有房，先 /房产 列表 看户型。"
        amount, hours = rent_accrued(u)
        if amount <= 0:
            return f"租金还没攒够1金币（挂机{hours:.1f}小时），过会儿再收。"
        ok, msg, _left = spend_ap(s, ctx, 1, "收租")
        if not ok:
            return msg
        paid = rent_diminished(ctx, u, amount)
        if paid <= 0:
            refund_ap(s, ctx, 1)
            return "本周租金产出已达上限，这次先不收（租金继续挂着，不会丢）。"
        ok, msg, bal = adjust(ctx, s, paid)
        if not ok:
            refund_ap(s, ctx, 1)
            return f"收租发放失败，租金还挂着没丢：{msg}"
        u["house"]["last_collect"] = now_ts()
        u["week_rent"] = {week_key(): u["week_rent"].get(week_key(), 0) + paid}
        grant_xp(s, ctx, 5, "收租")
        note = f"（应收{amount}，本周产出递减实发{paid}）" if paid < amount else ""
        return f"🏠 收租成功：挂机{hours:.1f}小时，+{paid}金币{note}。行动力-1。"
    if head in ("卖房", "sell"):
        if not u["house"]:
            return "你没有房可卖。"
        back = int(HOUSES[u["house"]["tier"]]["price"] * 0.7)
        if rest != "确认":
            return f"卖掉「{u['house']['tier']}」回{back}金币（70%），家具保留。确定就发 /房产 卖房 确认"
        ok, msg, _bal = adjust(ctx, s, back)
        if not ok:
            return f"卖房结算失败，房子还在：{msg}"
        tier = u["house"]["tier"]
        u["house"] = None
        u["placed"] = []
        return f"🏠 已卖掉「{tier}」，+{back}金币。家具都留着，下次买房还能摆。"
    if head in ("装修", "家具", "decorate"):
        return cmd_decorate(ctx, rest, s, u)
    if head in ("资料卡", "card", "profile"):
        return render_profile_card(ctx, s, u)
    return HOUSE_HELP

def cmd_decorate(ctx, arg, s, u):
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("列表", "list", ""):
        lines = [L(ctx, "🛋️ 家具（摆放后租金加成）：", "🛋️ 家具（置くと家賃ボーナス）：")]
        for name, spec in FURNITURE.items():
            state = "（已摆放）" if name in u["placed"] else \
                "（已拥有）" if name in u["furniture"] else ""
            lines.append(f"{spec['icon']} {name} {spec['price']}金币｜租金+{spec['bonus']}%{state}")
        slots = HOUSES[u["house"]["tier"]]["slots"] if u["house"] else 0
        lines.append(f"槽位 {len(u['placed'])}/{slots}。/房产 装修 买 <家具>，买完自动摆放（有槽位时）。")
        return "\n".join(lines)
    if head in ("买", "购买"):
        spec = FURNITURE.get(rest)
        if not spec:
            return f"没有「{rest}」这件家具，/房产 装修 列表 看看。"
        if rest in u["furniture"]:
            return f"你已经有「{rest}」了，/房产 装修 摆放 {rest} 摆上。"
        ok, msg, _bal = adjust(ctx, s, -spec["price"])
        if not ok:
            return f"购买失败，没扣钱：{msg}"
        u["furniture"].append(rest)
        if u["house"] and len(u["placed"]) < HOUSES[u["house"]["tier"]]["slots"]:
            u["placed"].append(rest)
            placed = f"已自动摆放，租金+{spec['bonus']}%。"
        elif not u["house"]:
            placed = "你还没房，先存着，买房后 /房产 装修 摆放。"
        else:
            placed = "槽位满了，先卸下一件再摆放。"
        grant_xp(s, ctx, 3, "装修")
        return f"{spec['icon']} 买下「{rest}」（{spec['price']}金币）。{placed}"
    if head in ("摆放", "放"):
        if rest not in u["furniture"]:
            return f"你没有「{rest}」，/房产 装修 买 {rest} 先买。"
        if rest in u["placed"]:
            return f"「{rest}」已经摆着了。"
        if not u["house"]:
            return "还没房，摆不了。先 /房产 列表 买房。"
        if len(u["placed"]) >= HOUSES[u["house"]["tier"]]["slots"] and not rb(ctx):
            return f"槽位满了（{len(u['placed'])}/{HOUSES[u['house']['tier']]['slots']}），先卸下一件或换大房子。"
        u["placed"].append(rest)
        return f"{FURNITURE[rest]['icon']} 「{rest}」摆好了，租金加成现在+{rent_bonus_pct(u)}%。"
    if head in ("卸下", "收起"):
        if rest not in u["placed"]:
            return f"「{rest}」没摆着。"
        u["placed"].remove(rest)
        return f"已卸下「{rest}」，租金加成现在+{rent_bonus_pct(u)}%。"
    return "用法：/房产 装修 列表｜买 <家具>｜摆放 <家具>｜卸下 <家具>"

def get_font(size):
    try:
        from PIL import ImageFont
    except ImportError:
        return None
    for p in FONT_PATHS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return None

def render_profile_card(ctx, s, u):
    lvl, cur, need = level_of(u["xp"]["total"])
    titles = active_titles(u)
    house = u["house"]["tier"] if u["house"] else "还没买房"
    lines_text = (f"🪪 {name_of(ctx)}｜Lv.{lvl}（{cur}/{need} XP）｜{house}"
                  + (f"｜称号：{'、'.join(titles)}" if titles else "")
                  + (f"｜标签：{'、'.join(u['tags'])}" if u["tags"] else ""))
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return lines_text + "\n（图片渲染不可用，先发文字版）"
    font_big, font_mid, font_small = get_font(52), get_font(34), get_font(28)
    if not font_big:
        return lines_text + "\n（本地字体缺失，先发文字版）"
    W, H = 900, 540
    img = Image.new("RGB", (W, H), (255, 246, 236))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([24, 24, W - 24, H - 24], radius=36, fill=(255, 255, 255),
                        outline=(232, 180, 140), width=4)
    d.rectangle([24, 24, W - 24, 150], fill=(255, 214, 178))
    d.text((56, 44), name_of(ctx)[:16], font=font_big, fill=(90, 55, 35))
    d.text((56, 112), f"Lv.{lvl}  XP {cur}/{need}", font=font_small, fill=(120, 80, 55))
    d.rounded_rectangle([56, 168, W - 56, 196], radius=14, fill=(240, 226, 210))
    if need > 0:
        d.rounded_rectangle([56, 168, 56 + int((W - 112) * min(1, cur / need)), 196],
                            radius=14, fill=(244, 164, 96))
    y = 224
    rows = [(L(ctx, "房产", "住まい"), house + (f"（租金+{rent_bonus_pct(u)}%）" if u["house"] else "")),
            (L(ctx, "家具", "家具"), "、".join(u["placed"]) or "—"),
            (L(ctx, "称号", "称号"), "、".join(titles) or "—"),
            (L(ctx, "标签", "タグ"), "、".join(u["tags"]) or "—"),
            (L(ctx, "本周XP", "今週XP"), str(u["xp"]["week"].get(week_key(), 0))),
            (L(ctx, "本月XP", "今月XP"), str(u["xp"]["month"].get(month_key(), 0)))]
    for label, value in rows:
        d.text((56, y), label, font=font_mid, fill=(150, 105, 70))
        d.text((220, y), str(value)[:30], font=font_mid, fill=(70, 50, 38))
        y += 50
    os.makedirs(IMG_DIR, exist_ok=True)
    cuid, _cname, _ = canonical(s, ctx)
    safe = hashlib.sha256(cuid.encode()).hexdigest()[:12]
    path = os.path.join(IMG_DIR, f"profile_{safe}_{today()}.png")
    img.save(path)
    return {"ok": True, "text": lines_text, "image_path": path}

# ---------------------------------------------------------------- 等级/赛季
def xp_rank_rows(s, kind, key):
    rows = []
    for uu in s["users"].values():
        v = (uu.get("xp") or {}).get(kind, {}).get(key, 0)
        if v > 0:
            rows.append((v, uu.get("name", "群友")))
    rows.sort(reverse=True)
    return rows[:10]

def cmd_level(ctx, arg, s):
    _cuid, u = user_of(s, ctx)
    head = (arg or "").strip().split(None, 1)[0] if (arg or "").strip() else ""
    if head in ("周榜", "排行", "rank"):
        rows = xp_rank_rows(s, "week", week_key())
        if not rows:
            return L(ctx, "📊 本周还没有人攒XP，聊天/玩玩法都能涨，周一重置。",
                     "📊 今週はまだXPがありません。チャットや遊びで貯まります（月曜リセット）。")
        lines = [L(ctx, f"📊 本周XP榜（{week_key()}，周一重置，榜首得限时称号7天）：",
                   f"📊 週間XPランキング（{week_key()}、月曜リセット、1位は限定称号7日）：")]
        for i, (xp, name) in enumerate(rows, 1):
            lines.append(f"{i}. {name} {xp} XP")
        return "\n".join(lines)
    if head in ("月榜",):
        rows = xp_rank_rows(s, "month", month_key())
        if not rows:
            return "📊 本月还没有人攒XP，聊天/玩玩法都能涨，月初重置。"
        return "\n".join([f"📊 本月XP榜（{month_key()}，月初重置，榜首得限时称号30天）："] +
                         [f"{i}. {name} {xp} XP" for i, (xp, name) in enumerate(rows, 1)])
    if head in ("赛季", "season"):
        season = s["season"]
        lines = [f"🏆 赛季：周赛季 {week_key()}（周一重置）｜月赛季 {month_key()}（月初重置）"]
        for kind, label in (("week", "上周榜首"), ("month", "上月榜首")):
            champ = season.get(f"champion_{kind}")
            if champ:
                lines.append(f"{label}：{champ['name']}（{champ['period']}，{champ['xp']} XP，"
                             f"限时称号「{champ['title']}」）")
        lines.append("榜首称号在资料卡/等级里显示；DC真角色组只通过action向桥请求，"
                     "需管理员预建「赛季榜首」角色组，做不到就只有机器人内称号（明说不假装）。")
        lines.append("/等级 周榜｜/等级 月榜")
        return "\n".join(lines)
    lvl, cur, need = level_of(u["xp"]["total"])
    pending = u["xp"].get("levelup_pending") or []
    u["xp"]["levelup_pending"] = []
    titles = active_titles(u)
    lines = []
    if pending:
        lines.append(f"⬆️ 你升到 {pending[-1]} 级了！（升级不逐条播报，攒着一起说）")
    lines.append(L(ctx, f"⭐ {name_of(ctx)} Lv.{lvl}（{cur}/{need} XP，总{u['xp']['total']}）",
                   f"⭐ {name_of(ctx)} Lv.{lvl}（{cur}/{need} XP、合計{u['xp']['total']}）"))
    lines.append(f"本周XP {u['xp']['week'].get(week_key(), 0)}｜本月XP {u['xp']['month'].get(month_key(), 0)}"
                 + (f"｜限时称号：{'、'.join(titles)}" if titles else ""))
    lines.append("XP来源：聊天（60秒一次、每日封顶）+ 玩玩法。/等级 周榜｜/等级 赛季")
    return "\n".join(lines)

def cmd_xp_msg(ctx, arg, s):
    """桥在每条群消息时调用。静默: 不返回播报文本。"""
    _cuid, u = user_of(s, ctx)
    xp = u["xp"]
    now = now_ts()
    if not rb(ctx):
        if now - xp.get("last_msg_xp", 0) < MSG_XP_COOLDOWN:
            return {"ok": True, "text": "", "xp_gained": 0}
        if xp["msg_day"].get(today(), 0) >= MSG_XP_DAILY:
            return {"ok": True, "text": "", "xp_gained": 0}
    amount = rng(s).randint(1, 3)
    xp["last_msg_xp"] = now
    xp["msg_day"] = {today(): xp["msg_day"].get(today(), 0) + amount}
    grant_xp(s, ctx, amount, "消息")
    return {"ok": True, "text": "", "xp_gained": amount}

def cmd_xp_report(ctx, arg, s):
    m = re.match(r"\s*(\d+)\s*(.*)", arg or "")
    amount = int(m.group(1)) if m else 0
    source = (m.group(2) if m else "") or "玩法"
    if amount <= 0:
        return {"ok": True, "text": "", "xp_gained": 0}
    _cuid, u = user_of(s, ctx)
    xp = u["xp"]
    if not rb(ctx):
        amount = min(amount, PLAY_XP_MAX)
        used = xp["play_day"].get(today(), 0)
        amount = min(amount, max(0, PLAY_XP_DAILY - used))
    if amount <= 0:
        return {"ok": True, "text": "", "xp_gained": 0}
    xp["play_day"] = {today(): xp["play_day"].get(today(), 0) + amount}
    grant_xp(s, ctx, amount, source)
    return {"ok": True, "text": "", "xp_gained": amount}

# ---------------------------------------------------------------- 库存手册
# batch2 商店道具兼容层: 优先 import batch2_econ 的 SHOP, 读不到用内置副本
_FALLBACK_SHOP = {
    "萌新徽章": {"price": 100, "kind": "title", "desc": "装饰称号「萌新徽章」"},
    "夜猫子": {"price": 300, "kind": "title", "desc": "装饰称号「夜猫子」"},
    "欧皇": {"price": 500, "kind": "title", "desc": "装饰称号「欧皇」"},
    "群宠": {"price": 800, "kind": "title", "desc": "装饰称号「群宠」"},
    "幸运符": {"price": 150, "kind": "item", "desc": "使用后下一次决斗胜率+10%/钓鱼稀有率提升"},
    "鱼饵": {"price": 50, "kind": "item", "desc": "钓鱼时自动消耗,稀有鱼概率提升"},
    "越狱工具": {"price": 200, "kind": "item", "desc": "越狱时自动消耗,成功率+25%"},
    "护身符": {"price": 100, "kind": "item", "desc": "被抢劫时自动消耗,对方成功率-15%"},
    "红包封面": {"price": 80, "kind": "item", "desc": "装饰:发红包时带专属封面文案"},
    "盲盒": {"price": 200, "kind": "blindbox", "desc": "随机开出道具/称号/金币"},
}
_SHOP_CACHE = {"shop": None, "source": None}

def shop_data():
    if _SHOP_CACHE["shop"] is not None:
        return _SHOP_CACHE["shop"], _SHOP_CACHE["source"]
    shop, source = None, "fallback"
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("batch2_econ_shop", B2_ECON)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if isinstance(getattr(mod, "SHOP", None), dict) and mod.SHOP:
            shop, source = mod.SHOP, "batch2_econ"
    except Exception:
        shop = None
    if not shop:
        shop = _FALLBACK_SHOP
    _SHOP_CACHE.update(shop=shop, source=source)
    return shop, source

def read_json_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}

def handbook_entries(ctx, s):
    """统一库存条目: [{name,count,kind,desc,use_hint,source}] 只读对接 batch2。"""
    cuid, u = user_of(s, ctx)
    shop, _src = shop_data()
    entries = []
    b2u = (read_json_file(B2_ECON_STATE).get("users") or {}).get(cuid) or {}
    for name, count in (b2u.get("items") or {}).items():
        if count:
            info = shop.get(name, {})
            entries.append({"name": name, "count": count, "kind": info.get("kind", "item"),
                            "desc": info.get("desc", "商店道具"), "source": "batch2商店",
                            "use_hint": "手动使用" if name == "幸运符" else "自动消耗"})
    for title in b2u.get("titles") or []:
        info = shop.get(title, {})
        entries.append({"name": title, "count": 1, "kind": "title",
                        "desc": info.get("desc", "装饰称号"), "source": "batch2商店",
                        "use_hint": "/商店 装备 " + title})
    if b2u.get("collection"):
        entries.append({"name": "收集卡", "count": sum(b2u["collection"].values()),
                        "kind": "collection",
                        "desc": f"{len(b2u['collection'])}种角色卡", "source": "batch2收集",
                        "use_hint": "/收集 图鉴"})
    if b2u.get("fish"):
        entries.append({"name": "鱼", "count": sum(b2u["fish"].values()), "kind": "fish",
                        "desc": "钓鱼收获", "source": "batch2钓鱼", "use_hint": "/钓鱼 图鉴"})
    core_u = (read_json_file(B2_CORE_STATE).get("users") or {}).get(cuid) or {}
    for mat, count in (core_u.get("materials") or {}).items():
        if count:
            entries.append({"name": mat, "count": count, "kind": "material",
                            "desc": "异世界材料", "source": "batch2异世界",
                            "use_hint": "/装备 锻造"})
    for item, count in (core_u.get("items") or {}).items():
        if count:
            entries.append({"name": item, "count": count, "kind": "item",
                            "desc": "异世界消耗品", "source": "batch2异世界",
                            "use_hint": "/制作 查看"})
    if core_u.get("familiars"):
        entries.append({"name": "使魔", "count": len(core_u["familiars"]), "kind": "familiar",
                        "desc": "契约使魔", "source": "batch2异世界", "use_hint": "/使魔"})
    for furn in u["furniture"]:
        entries.append({"name": furn, "count": 1, "kind": "furniture",
                        "desc": f"家具，摆放租金+{FURNITURE[furn]['bonus']}%",
                        "source": "房产装修",
                        "use_hint": "已摆放" if furn in u["placed"] else f"/房产 装修 摆放 {furn}"})
    for title in active_titles(u):
        entries.append({"name": title, "count": 1, "kind": "title",
                        "desc": "赛季限时称号", "source": "赛季", "use_hint": "/房产 资料卡 展示"})
    return entries

def cmd_handbook(ctx, arg, s):
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    entries = handbook_entries(ctx, s)
    if head in ("使用", "use") and rest:
        return handbook_use(ctx, s, rest, entries)
    if head and head not in ("列表", "全部"):
        query = (head + (" " + rest if rest else "")).strip()
        hit = [e for e in entries if e["name"] == query] or \
              [e for e in entries if query in e["name"]]
        shop, _src = shop_data()
        if not hit and query in shop:
            info = shop[query]
            return (f"📖 「{query}」你还没有。{info['desc']}，商店{info['price']}金币，"
                    f"/商店 买 {query}。")
        if not hit and query in FURNITURE:
            info = FURNITURE[query]
            return (f"📖 「{query}」你还没有。家具，摆放租金+{info['bonus']}%，"
                    f"{info['price']}金币，/房产 装修 买 {query}。")
        if not hit:
            names = "、".join(e["name"] for e in entries) or "（空）"
            return f"库存里没找到「{query}」。你有的：{names}。/库存手册 看全部。"
        e = hit[0]
        return (f"📖 「{e['name']}」×{e['count']}（{e['source']}）\n{e['desc']}\n"
                f"使用入口：{e['use_hint']}"
                + (f"\n直接用：/库存手册 使用 {e['name']}" if e["name"] == "幸运符" else ""))
    bal = balance_of(ctx, s)
    lines = [L(ctx, f"🎒 {name_of(ctx)} 的库存手册" + (f"（金币{bal}）" if bal is not None else ""),
               f"🎒 {name_of(ctx)} の所持品手帳" + (f"（コイン{bal}）" if bal is not None else ""))]
    if not entries:
        lines.append("还空着。/商店 列表 买道具，/房产 装修 买家具，/委托 攒材料。")
    by_source = {}
    for e in entries:
        by_source.setdefault(e["source"], []).append(e)
    for source, items in by_source.items():
        lines.append(f"【{source}】" + "、".join(f"{e['name']}×{e['count']}" for e in items))
    lines.append("/库存手册 <道具名> 看说明｜/库存手册 使用 幸运符 直接用")
    return "\n".join(lines)

def handbook_use(ctx, s, name, entries):
    if name == "幸运符":
        if not any(e["name"] == "幸运符" for e in entries):
            return "你没有幸运符，/商店 买 幸运符。"
        env = dict(os.environ)
        env["BATCH2_ECON_STATE_PATH"] = B2_ECON_STATE
        env["BATCH2_ECONOMY_PATH"] = ECONOMY
        o, err = _run_json([sys.executable, B2_ECON, "shop", "--ctx",
                            json.dumps(ctx, ensure_ascii=False),
                            "--arg", "使用 幸运符"], env=env)
        if o and o.get("text"):
            return str(o["text"])
        return f"使用入口调用失败（{err}），直接发 /商店 使用 幸运符 也一样。"
    hit = [e for e in entries if e["name"] == name]
    if hit:
        return f"「{name}」不用手动用：{hit[0]['use_hint']}。{hit[0]['desc']}"
    return f"你没有「{name}」，/库存手册 看你有什么。"

# ---------------------------------------------------------------- 身份组/兴趣标签
def norm_tag(raw):
    tag = sanitize(raw, 12).strip("# ")
    return TAG_ALIAS.get(tag, tag)

def tag_members_in_group(s, gk, tag):
    out = []
    for cuid, u in s["users"].items():
        if tag in (u.get("tag_groups") or {}).get(gk, []):
            raw_id = None
            for rec in s["accounts"].values():
                if rec.get("bare_uid") == cuid and rec.get("raw_id"):
                    raw_id = rec["raw_id"]
                    break
            out.append({"uid": cuid, "name": u.get("name", "群友"), "raw_id": raw_id})
    return out

def cmd_tags(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    gk, g = group_of(s, ctx)
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    plat = platform_of(ctx)
    if head in ("列表", "list", ""):
        lines = [L(ctx, "🏷️ 兴趣标签（点选加入，订阅了才会被@通知）：",
                   "🏷️ 興味タグ（参加した人だけ通知でメンション）：")]
        for tag in TAGS_PRESET:
            n = len(tag_members_in_group(s, gk, tag))
            mine = "✓" if tag in u["tags"] else " "
            sub = "（本群订阅中）" if tag in u["tag_groups"].get(gk, []) else ""
            lines.append(f"[{mine}] {tag}（本群{n}人订阅）{sub}")
        custom = [t for t in u["tags"] if t not in TAGS_PRESET]
        if custom:
            lines.append("你的自定义标签：" + "、".join(custom))
        lines.append("/身份组 加入 <标签>｜/身份组 退出 <标签>｜/身份组 我的")
        if plat == "dc":
            lines.append("DC上会通过action请求给/撤真角色组（需管理员预建同名角色组，"
                         "做不到就只是机器人内标签）。")
        else:
            lines.append("QQ/TG是机器人内标签，没有真身份组，通知时只@订阅的人。")
        result = {"ok": True, "text": "\n".join(lines)}
        if plat in ("tg", "dc"):
            result["buttons"] = [[{"text": f"{'✓ ' if t in u['tags'] else ''}{t}",
                                   "callback": f"b2:身份组:{'退出' if t in u['tags'] else '加入'} {t}"}
                                  for t in TAGS_PRESET[i:i + 4]]
                                 for i in range(0, min(len(TAGS_PRESET), 12), 4)]
        return result
    if head in ("我的", "mine"):
        if not u["tags"]:
            return "你还没选标签，/身份组 列表 看看。"
        return (f"🏷️ {name_of(ctx)} 的标签：{'、'.join(u['tags'])}\n"
                f"本群订阅通知：{'、'.join(u['tag_groups'].get(gk, [])) or '无'}")
    if head in ("加入", "join", "选"):
        tag = norm_tag(rest)
        if not tag or len(tag) > 8:
            return "标签名1-8个字，/身份组 列表 看预设标签，也可以自定义。"
        if not rb(ctx) and len(u["tags"]) >= 10 and tag not in u["tags"]:
            return "最多选10个标签，先退出几个再加。"
        if tag not in u["tags"]:
            u["tags"].append(tag)
        subs = u["tag_groups"].setdefault(gk, [])
        if tag not in subs:
            subs.append(tag)
        result = {"ok": True,
                  "text": f"🏷️ 已加入「{tag}」，本群有相关通知时会@你（只@订阅的人）。"
                          f"不想被@就 /身份组 退出 {tag}"}
        if plat == "dc":
            result["action"] = {"type": "dc_role_toggle", "add": True, "role_name": tag,
                                "target_raw_id": ctx.get("raw_id"), "target_uid": cuid,
                                "note": "需管理员预建同名角色组且机器人有权限，做不到则只是机器人内标签"}
            result["text"] += "\n已请求DC给真角色组，做不到的话就只是机器人内标签。"
        return result
    if head in ("退出", "leave", "取消"):
        tag = norm_tag(rest)
        if tag in u["tags"]:
            u["tags"].remove(tag)
        for gg in list(u["tag_groups"]):
            if tag in u["tag_groups"][gg]:
                u["tag_groups"][gg].remove(tag)
        result = {"ok": True, "text": f"🏷️ 已退出「{tag}」，不会再因这个标签被@。"}
        if plat == "dc":
            result["action"] = {"type": "dc_role_toggle", "add": False, "role_name": tag,
                                "target_raw_id": ctx.get("raw_id"), "target_uid": cuid,
                                "note": "需管理员预建同名角色组且机器人有权限"}
        return result
    if head in ("通知", "notify", "@"):
        # /身份组 通知 <标签> <内容> 仅管理员/主人, 防@骚扰
        sub_parts = rest.split(None, 1)
        tag = norm_tag(sub_parts[0]) if sub_parts else ""
        content = sanitize(sub_parts[1], 120) if len(sub_parts) > 1 else ""
        if not tag or not content:
            return "用法：/身份组 通知 <标签> <内容>（仅管理员，只@订阅该标签的人）"
        if not (is_admin(ctx) or rb(ctx)):
            return "标签通知只能管理员发，防@骚扰。你可以 /身份组 加入 标签订阅。"
        last = g["tag_notify_last"].get(tag, 0)
        if not rb(ctx) and now_ts() - last < 3600:
            return f"「{tag}」一小时内已经通知过了，冷却还剩{fmt_left(3600 - (now_ts() - last))}。"
        members = tag_members_in_group(s, gk, tag)
        if not members:
            return f"本群没人订阅「{tag}」，通知发不出去。/身份组 列表 看订阅人数。"
        g["tag_notify_last"][tag] = now_ts()
        members = members[:20]
        names = " ".join("@" + m["name"] for m in members)
        return {"ok": True,
                "text": f"📣【{tag}】{content}\n{names}",
                "action": {"type": "mention_tag", "tag": tag, "content": content,
                           "members": members,
                           "note": "只@订阅者；QQ文本@名字，TG/DC按raw_id真@"}}
    return "用法：/身份组 列表｜加入 <标签>｜退出 <标签>｜我的｜通知 <标签> <内容>(管理员)"

def cmd_tag_members(ctx, arg, s):
    gk, _g = group_of(s, ctx)
    tag = norm_tag(arg)
    return {"ok": True, "text": "", "tag": tag,
            "members": tag_members_in_group(s, gk, tag)}

# ---------------------------------------------------------------- 跨平台账号绑定
BIND_CODE_TTL = 600
BIND_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

def bind_status_text(ctx, s):
    ak = account_key(ctx)
    rec = s["accounts"].get(ak) or {}
    lines = [f"🔗 当前账号：{platform_of(ctx)} / {name_of(ctx)}"]
    if rec.get("primary") and rec["primary"] != ak:
        prim = s["accounts"].get(rec["primary"]) or {}
        lines.append(f"已绑定，主账号是 {prim.get('platform', '?')} / {prim.get('name', '?')}，"
                     "QQ/TG/DC共用同一个钱包和游戏数据，哪边赚哪边花都互通。")
        lines.append("副账号旧钱包余额没有自动合并（防吞钱），还在副账号名下；"
                     "解绑：/绑定账号 解绑（解绑后7天内不能再绑）。")
    else:
        subs = [r for k, r in s["accounts"].items() if r.get("primary") == ak]
        if subs:
            lines.append("你是主账号，已绑副账号：" +
                         "、".join(f"{r['platform']}/{r['name']}" for r in subs))
        else:
            lines.append("还没绑定。绑定后 QQ/TG/DC 共用钱包收益、房产、等级、标签。")
        lines.append("绑定方法：私聊锐喵发 /绑定账号 生成 拿一次性码（10分钟有效），"
                     "再去另一个平台私聊发 /绑定账号 确认 <码>。生成码的账号是主账号。")
    if platform_of(ctx) == "qq":
        lines.append("注意：QQ私聊目前只有主人能触发，群友在QQ这边生成不了码，"
                     "请在TG/DC私聊生成、把QQ当副账号确认时也需要QQ私聊——"
                     "做不到就先别绑，不假装能绑。")
    lines.append("只合并游戏数据，不合并私人记忆/私聊内容；身份认uid不认昵称。")
    return "\n".join(lines)

def cmd_bind(ctx, arg, s):
    ak, rec = touch_account(s, ctx)
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "状态"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("状态", "status", ""):
        return bind_status_text(ctx, s)
    if head in ("生成", "gen", "code"):
        if not is_dm(ctx):
            return ("🔗 绑定码只能在私聊生成，群里发码会被别人捡去绑。"
                    "请私聊锐喵发 /绑定账号 生成"
                    + ("（QQ私聊目前只有主人能用，群友请用TG/DC私聊生成）"
                       if platform_of(ctx) == "qq" else ""))
        if rec.get("primary") and rec["primary"] != ak:
            return "你已经是副账号了，不能再生成码绑别人。先 /绑定账号 解绑。"
        _cuid, u = user_of(s, ctx)
        if not rb(ctx) and u.get("bind_cooldown_until", 0) > now_ts():
            return f"解绑冷却中，{fmt_left(u['bind_cooldown_until'] - now_ts())}后才能再绑定。"
        if not rb(ctx) and daily_count(u, "bind_gen") >= 5:
            return "今天生成绑定码太多次了，明天再来。"
        daily_inc(u, "bind_gen")
        # 作废旧码
        for h in [h for h, c in s["bind_codes"].items() if c.get("account") == ak]:
            del s["bind_codes"][h]
        code = "".join(secrets.choice(BIND_ALPHABET) for _ in range(8))
        s["bind_codes"][hashlib.sha256(code.encode()).hexdigest()] = {
            "account": ak, "platform": platform_of(ctx), "expires": now_ts() + BIND_CODE_TTL,
            "name": name_of(ctx)}
        return {"ok": True,
                "text": (f"🔗 一次性绑定码：{code}（10分钟有效，用一次作废）\n"
                         f"去另一个平台私聊锐喵发：/绑定账号 确认 {code}\n"
                         f"生成码的这个账号（{platform_of(ctx)}）会成为主账号，"
                         "之后QQ/TG/DC共用同一个钱包和游戏数据、互通；副账号旧余额不自动合并。"),
                "private_text": f"绑定码 {code}（10分钟有效）"}
    if head in ("确认", "confirm"):
        if not is_dm(ctx):
            return "🔗 绑定确认只能在私聊做，群里别发绑定码。请私聊锐喵发 /绑定账号 确认 <码>"
        code = re.sub(r"[^A-Za-z0-9]", "", rest).upper()
        if not code:
            return "用法：/绑定账号 确认 <8位绑定码>（在主账号私聊 /绑定账号 生成 拿）"
        _cuid, u = user_of(s, ctx)
        if not rb(ctx) and daily_count(u, "bind_try") >= 5:
            return "今天确认次数太多了，明天再试（防猜码）。"
        daily_inc(u, "bind_try")
        h = hashlib.sha256(code.encode()).hexdigest()
        entry = s["bind_codes"].get(h)
        if not entry or entry["expires"] <= now_ts():
            s["bind_codes"].pop(h, None)
            return "绑定码不对或已过期（10分钟有效），回主账号私聊重新 /绑定账号 生成。"
        if entry["account"] == ak:
            return "这是你自己生成的码，要去另一个平台的账号确认。"
        if entry["platform"] == platform_of(ctx):
            return "绑定要跨平台：生成码和确认不能在同一个平台。"
        if rec.get("primary") and rec["primary"] != ak:
            return "你已经绑了主账号，不能再绑。先 /绑定账号 解绑。"
        subs_of_me = [k for k, r in s["accounts"].items() if r.get("primary") == ak]
        if subs_of_me:
            return "你已经是别人的主账号了，不能再当副账号（防链式绑定）。先让副账号解绑。"
        prim_rec = s["accounts"].get(entry["account"]) or {}
        if prim_rec.get("primary") and prim_rec["primary"] != entry["account"]:
            return "生成码的账号本身是副账号，不能当主账号。"
        del s["bind_codes"][h]
        rec["primary"] = entry["account"]
        rec["bound_at"] = now_ts()
        # 游戏数据处理: 主账号无数据则迁副账号数据; 都有则归档副账号整包并明说
        prim_bare = prim_rec.get("bare_uid") or entry["account"].split(":", 1)[-1]
        my_bare = bare_uid(ctx)
        notes = []
        my_data = s["users"].get(my_bare)
        prim_data = s["users"].get(prim_bare)
        def has_assets(d):
            return bool(d and (d.get("house") or d.get("xp", {}).get("total", 0) > 0
                               or d.get("tags") or d.get("furniture")))
        if has_assets(my_data) and not has_assets(prim_data):
            s["users"][prim_bare] = my_data
            del s["users"][my_bare]
            notes.append("你这个账号的房产/等级/标签已迁到主账号名下。")
        elif has_assets(my_data) and has_assets(prim_data):
            s["bind_conflicts"].append({"at": now_ts(), "secondary": ak,
                                        "primary": entry["account"], "data": my_data})
            del s["users"][my_bare]
            notes.append("⚠️ 两个账号都有游戏数据：以主账号为准，你这个账号的房产/等级/标签"
                         "已整包归档保留（没删、没吞），需要恢复找主人手动处理。")
        notes.append("副账号旧钱包余额没有自动合并，还在副账号名下（防吞钱）；"
                     "之后的新收益进主账号。")
        return (f"🔗 绑定成功：{platform_of(ctx)}/{name_of(ctx)} 已绑到主账号 "
                f"{entry['platform']}/{entry.get('name', '?')}。\n" + "\n".join(notes))
    if head in ("解绑", "unbind"):
        if rec.get("primary") and rec["primary"] != ak:
            prim = s["accounts"].get(rec["primary"]) or {}
            rec["primary"] = None
            rec["bound_at"] = None
            _cuid, u = user_of(s, ctx)
            if not rb(ctx):
                u["bind_cooldown_until"] = now_ts() + 7 * 86400
            return (f"🔗 已与主账号 {prim.get('platform', '?')}/{prim.get('name', '?')} 解绑。"
                    "游戏数据留在主账号名下，这个账号从零开始；7天内不能再绑定。")
        subs = [k for k, r in s["accounts"].items() if r.get("primary") == ak]
        if subs:
            return "你是主账号，要解绑请在副账号那边发 /绑定账号 解绑。"
        return "你还没绑定，不用解绑。"
    return "用法：/绑定账号 状态｜生成(私聊)｜确认 <码>(私聊)｜解绑"

def cmd_bind_resolve(ctx, arg, s):
    ak, rec = touch_account(s, ctx)
    cuid, cname, _ = canonical(s, ctx)
    primary_ak = rec.get("primary") if rec.get("primary") and rec["primary"] != ak else ak
    members = [k for k, r in s["accounts"].items()
               if k == primary_ak or r.get("primary") == primary_ak]
    return {"ok": True, "text": "", "account": ak, "primary_account": primary_ak,
            "canonical_uid": cuid, "canonical_name": cname,
            "accounts": [{"account": k,
                          "platform": s["accounts"][k].get("platform"),
                          "name": s["accounts"][k].get("name"),
                          "raw_id": s["accounts"][k].get("raw_id")} for k in members]}

# ---------------------------------------------------------------- 中文时间解析/提醒/日程
CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}

def cn_int(tok):
    tok = tok.strip()
    if tok.isdigit():
        return int(tok)
    if tok in CN_NUM:
        return CN_NUM[tok]
    m = re.fullmatch(r"十([一二三四五六七八九])", tok)
    if m:
        return 10 + CN_NUM[m.group(1)]
    m = re.fullmatch(r"([一二三四五六七八九])十([一二三四五六七八九])?", tok)
    if m:
        return CN_NUM[m.group(1)] * 10 + (CN_NUM[m.group(2)] if m.group(2) else 0)
    return None

NUM = r"(\d{1,2}|[零一二两三四五六七八九十]{1,3})"

def parse_cn_time(text):
    """本地规则解析中文时间。返回 (epoch, 剩余内容) 或 (None, 原文)。"""
    t = (text or "").strip()
    now = now_dt()
    # X分钟/小时后
    m = re.match(rf"^{NUM}\s*(分钟|分|小时|个小时|天)后\s*(.*)$", t, re.S)
    if m:
        n = cn_int(m.group(1))
        if n is not None and n > 0:
            unit = {"分钟": 60, "分": 60, "小时": 3600, "个小时": 3600, "天": 86400}[m.group(2)]
            return now_ts() + n * unit, m.group(3).strip()
    # 日期部分
    day_offset = None
    rest = t
    m = re.match(r"^(大后天|后天|明天|明日|今天|今日|今晚|明晚|明早|今早)\s*(.*)$", t, re.S)
    period_hint = None
    if m:
        word, rest = m.group(1), m.group(2)
        day_offset = {"今天": 0, "今日": 0, "今晚": 0, "今早": 0,
                      "明天": 1, "明日": 1, "明晚": 1, "明早": 1,
                      "后天": 2, "大后天": 3}[word]
        if "晚" in word:
            period_hint = "晚"
        elif "早" in word:
            period_hint = "早"
    else:
        m = re.match(r"^(下周|下星期|本周|这周|周|星期)([一二三四五六日天])\s*(.*)$", t, re.S)
        if m:
            target_wd = "一二三四五六日".index(m.group(2).replace("天", "日"))
            delta = (target_wd - now.weekday()) % 7
            if m.group(1).startswith("下"):
                delta += 7 if delta == 0 else 7 - (7 - delta) % 7
                delta = delta if delta >= 7 else delta + 7
            elif delta == 0:
                delta = 7
            day_offset, rest = delta, m.group(3)
        else:
            m = re.match(rf"^{NUM}\s*月\s*{NUM}\s*[日号]\s*(.*)$", t, re.S)
            if m:
                mon, day = cn_int(m.group(1)), cn_int(m.group(2))
                if mon and day and 1 <= mon <= 12 and 1 <= day <= 31:
                    try:
                        base = now.replace(month=mon, day=day)
                    except ValueError:
                        return None, t
                    if base.date() < now.date():
                        base = base.replace(year=now.year + 1)
                    day_offset = (base.date() - now.date()).days
                    rest = m.group(3)
    # 时刻部分
    m = re.match(rf"^(凌晨|早上|上午|中午|下午|傍晚|晚上|晚|早)?\s*{NUM}\s*(?:[:：点时])\s*"
                 rf"(半|{NUM}\s*分?)?\s*(.*)$", rest, re.S)
    if m and (day_offset is not None or m.group(1) or ":" in rest[:8] or "：" in rest[:8]
              or "点" in rest[:8]):
        period = m.group(1) or period_hint
        hour = cn_int(m.group(2))
        minute = 0
        if m.group(3) == "半":
            minute = 30
        elif m.group(4):
            minute = cn_int(m.group(4)) or 0
        if hour is None or hour > 24 or minute > 59:
            return None, t
        if period in ("下午", "傍晚", "晚上", "晚") and hour < 12:
            hour += 12
        elif period == "中午" and hour < 12:
            hour += 12
        elif period in ("凌晨",) and hour == 12:
            hour = 0
        base_day = now.date() + timedelta(days=day_offset or 0)
        when = datetime(base_day.year, base_day.month, base_day.day,
                        hour % 24, minute, tzinfo=TZ)
        if day_offset is None and when.timestamp() <= now_ts():
            when += timedelta(days=1)
        return when.timestamp(), m.group(5).strip()
    if day_offset is not None and rest:
        # 只有日期没时刻: 默认上午9点, 内容为剩余
        base_day = now.date() + timedelta(days=day_offset)
        when = datetime(base_day.year, base_day.month, base_day.day, 9, 0, tzinfo=TZ)
        return when.timestamp(), rest.strip()
    return None, t

REMIND_HELP = ("⏰ 提醒：/提醒 明晚八点打熊坑｜/提醒 30分钟后收菜｜/提醒 下周三下午三点开会\n"
               "/提醒 列表｜/提醒 取消 <编号>｜群提醒：/提醒 群 明晚八点熊坑(管理员)\n"
               "解析不了就换个说法，比如「明天晚上8点半提醒我打熊坑」。")

def create_reminder(ctx, s, arg, scope):
    cuid, u = user_of(s, ctx)
    gk, _g = group_of(s, ctx)
    text = (arg or "").strip()
    text = re.sub(r"^(提醒我|提醒一下我|提醒|叫我)\s*", "", text)
    when, content = parse_cn_time(text)
    if when is None:
        # 「明晚八点提醒我打熊坑」式: 时间在前内容在后已处理; 再试内容里找提醒我
        m = re.match(r"^(.+?)提醒我\s*(.*)$", text, re.S)
        if m:
            when, _rest = parse_cn_time(m.group(1).strip())
            content = m.group(2).strip()
    if when is None:
        return ("⏰ 这个时间我没解析出来，换个说法试试：\n"
                "「/提醒 明晚八点打熊坑」「/提醒 30分钟后收菜」「/提醒 下周三下午三点开会」"
                "「/提醒 12月25日晚上八点抽卡」")
    content = sanitize(re.sub(r"^(提醒我|提醒|叫我)\s*", "", content or ""), 100)
    if not content:
        content = "提醒时间到"
    if when <= now_ts() + 30:
        return f"⏰ 解析到的时间是 {fmt_ts(when)}，已经过去了（或太近），换个时间吧。"
    if when > now_ts() + 60 * 86400 and not rb(ctx):
        return "⏰ 最多提前60天设提醒，太远的先记别处吧。"
    mine = [r for r in s["reminders"] if r["uid"] == cuid and not r.get("delivered")]
    if not rb(ctx) and len(mine) >= 10:
        return "⏰ 你已经有10个待提醒了，先 /提醒 列表 取消几个。"
    rid = next_id(s, "r")
    s["reminders"].append({
        "id": rid, "uid": cuid, "name": name_of(ctx), "platform": platform_of(ctx),
        "raw_id": ctx.get("raw_id"), "group_key": gk, "scope": scope,
        "when": when, "content": content, "delivered": False, "claimed_at": 0,
        "created": now_ts()})
    scope_note = ""
    if scope == "group":
        scope_note = "到点会在群里发。"
    elif platform_of(ctx) in ("tg", "dc"):
        scope_note = "到点私聊提醒你。"
    elif platform_of(ctx) == "qq":
        scope_note = "QQ私聊目前只有主人能用，到点会在群里@你提醒（明说，不假装私聊）。"
    return (f"⏰ 记下了[{rid}]：{fmt_ts(when)}「{content}」（还有{fmt_left(when - now_ts())}）。"
            f"{scope_note}/提醒 列表 查看。")

def cmd_remind(ctx, arg, s):
    cuid, _u = user_of(s, ctx)
    text = (arg or "").strip()
    if not text or text in ("列表", "list"):
        mine = [r for r in s["reminders"]
                if r["uid"] == cuid and not r.get("delivered")]
        mine.sort(key=lambda r: r["when"])
        if not mine:
            return "⏰ 你没有待提醒。\n" + REMIND_HELP
        lines = ["⏰ 你的提醒："]
        for r in mine:
            lines.append(f"[{r['id']}] {fmt_ts(r['when'])}「{r['content']}」"
                         f"（{'群提醒' if r['scope'] == 'group' else '个人'}）")
        lines.append("/提醒 取消 <编号>")
        return "\n".join(lines)
    m = re.match(r"^(取消|删除|删)\s*(\S+)$", text)
    if m:
        rid = m.group(2)
        for r in s["reminders"]:
            if r["id"] == rid and r["uid"] == cuid and not r.get("delivered"):
                r["delivered"] = True
                return f"⏰ 已取消提醒[{rid}]「{r['content']}」。"
        return f"没找到你的提醒[{rid}]，/提醒 列表 看编号。"
    if text.startswith("群 ") or text.startswith("群提醒"):
        if not (is_admin(ctx) or rb(ctx)):
            return "群提醒只能管理员设，防刷屏。个人提醒直接 /提醒 明晚八点打熊坑。"
        return create_reminder(ctx, s, re.sub(r"^群(提醒)?\s*", "", text), "group")
    if text in ("帮助", "help"):
        return REMIND_HELP
    return create_reminder(ctx, s, text, "personal")

def cmd_schedule(ctx, arg, s):
    gk, _g = group_of(s, ctx)
    text = (arg or "").strip()
    parts = text.split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("添加", "加", "add"):
        if not (is_admin(ctx) or rb(ctx)):
            return "群日程只能管理员添加。个人提醒用 /提醒。"
        return create_reminder(ctx, s, rest, "group")
    if head in ("列表", "list", ""):
        items = [r for r in s["reminders"]
                 if r["scope"] == "group" and r["group_key"] == gk
                 and not r.get("delivered")]
        items.sort(key=lambda r: r["when"])
        if not items:
            return "📅 本群还没有日程。管理员 /日程 添加 明晚八点 熊坑 添加。"
        lines = ["📅 本群日程："]
        for r in items[:20]:
            lines.append(f"[{r['id']}] {fmt_ts(r['when'])}「{r['content']}」")
        return "\n".join(lines)
    return "用法：/日程 列表｜/日程 添加 <时间> <内容>(管理员)，如 /日程 添加 明晚八点 熊坑"

def cmd_due(ctx, arg, s):
    """轮询消费: 返回到期提醒并认领; 桥发送成功后 due_ack 确认, 10分钟未确认重现。"""
    now = now_ts()
    due = []
    for r in s["reminders"]:
        if r.get("delivered") or r["when"] > now:
            continue
        if r.get("claimed_at") and now - r["claimed_at"] < 600:
            continue
        r["claimed_at"] = now
        if r["scope"] == "group":
            action = {"type": "group_message", "group_key": r["group_key"],
                      "platform": r["platform"],
                      "text": f"⏰ 群提醒：{r['content']}"}
        elif r["platform"] in ("tg", "dc"):
            action = {"type": "dm", "platform": r["platform"], "target_uid": r["uid"],
                      "target_raw_id": r.get("raw_id"), "target_name": r["name"],
                      "text": f"⏰ 提醒：{r['content']}"}
        else:
            action = {"type": "group_mention", "group_key": r["group_key"],
                      "platform": r["platform"], "target_uid": r["uid"],
                      "target_raw_id": r.get("raw_id"), "target_name": r["name"],
                      "text": f"⏰ @{r['name']} 提醒：{r['content']}",
                      "note": "QQ个人提醒降级为群里@（QQ私聊仅主人可用）"}
        due.append({"id": r["id"], "scope": r["scope"], "platform": r["platform"],
                    "group_key": r["group_key"], "uid": r["uid"], "name": r["name"],
                    "raw_id": r.get("raw_id"), "when": r["when"],
                    "content": r["content"], "action": action})
    return {"ok": True, "text": "", "due": due}

def cmd_due_ack(ctx, arg, s):
    ids = set((arg or "").split())
    done = []
    for r in s["reminders"]:
        if r["id"] in ids and not r.get("delivered"):
            r["delivered"] = True
            done.append(r["id"])
    # 清理已投递超过7天的
    s["reminders"] = [r for r in s["reminders"]
                      if not (r.get("delivered") and r["when"] < now_ts() - 7 * 86400)]
    return {"ok": True, "text": "", "acked": done}

# ---------------------------------------------------------------- AFK / 关键词提醒
def cmd_afk(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    text = (arg or "").strip()
    if text in ("", "状态", "status"):
        afk = u.get("afk")
        if afk and afk["until"] > now_ts():
            return (f"💤 {name_of(ctx)} AFK中：「{afk['msg']}」"
                    f"（到{fmt_ts(afk['until'])}，有人@你我会代答，10分钟冷却）。"
                    "/AFK 回来了 取消。")
        return "你没在AFK。/AFK <留言> 设置，如 /AFK 吃饭去了；有人@你时我代答。"
    if text in ("回来了", "取消", "回来", "off"):
        u["afk"] = None
        return f"👋 {name_of(ctx)} 回来了，AFK已取消。"
    msg = sanitize(text, 50)
    u["afk"] = {"msg": msg, "since": now_ts(), "until": now_ts() + 24 * 3600}
    return (f"💤 {name_of(ctx)} 已AFK：「{msg}」（24小时后自动取消，"
            "有人@你我代答一次、10分钟冷却不刷屏）。/AFK 回来了 取消。")

def cmd_keywords(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    gk, _g = group_of(s, ctx)
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("列表", "list", ""):
        if not u["keywords"]:
            return ("🔔 你还没设关键词。/关键词提醒 添加 <词>，群里有人提到就私聊提醒你"
                    "（TG/DC私聊；QQ私聊受限可能收不到，明说）。最多10个。")
        on = "开" if u["kw_groups"].get(gk) else "关（本群）"
        return (f"🔔 你的关键词：{'、'.join(u['keywords'])}（本群提醒{on}）\n"
                "/关键词提醒 添加/删除 <词>｜/关键词提醒 开关")
    if head in ("添加", "加", "add"):
        word = sanitize(rest, 12)
        if len(word) < 2:
            return "关键词至少2个字，太短会天天误报。"
        if word in COMMON_WORDS:
            return f"「{word}」太常见了，设了会刷屏，换个具体的词。"
        if word in u["keywords"]:
            u["kw_groups"][gk] = True
            return f"「{word}」已经在你的关键词里，本群提醒已打开。"
        if not rb(ctx) and len(u["keywords"]) >= 10:
            return "最多10个关键词，先删几个。"
        u["keywords"].append(word)
        u["kw_groups"][gk] = True
        note = ("QQ私聊目前只有主人能用，命中提醒可能收不到，建议在TG/DC设。"
                if platform_of(ctx) == "qq" else "命中后私聊提醒你，30分钟冷却不刷屏。")
        return f"🔔 已添加关键词「{word}」（本群生效）。{note}"
    if head in ("删除", "删", "del"):
        word = sanitize(rest, 12)
        if word in u["keywords"]:
            u["keywords"].remove(word)
            return f"🔔 已删除关键词「{word}」。"
        return f"你的关键词里没有「{word}」，/关键词提醒 列表 看看。"
    if head in ("开关", "toggle"):
        u["kw_groups"][gk] = not u["kw_groups"].get(gk, False)
        return f"🔔 本群关键词提醒已{'打开' if u['kw_groups'][gk] else '关闭'}。"
    return "用法：/关键词提醒 列表｜添加 <词>｜删除 <词>｜开关"

def cmd_msg_check(ctx, arg, s):
    """桥在每条群消息时调用 arg=消息文本。返回代答/爆炸播报 text + 私聊提醒 actions。
    不存储消息原文。"""
    cuid, u = user_of(s, ctx)
    gk, g = group_of(s, ctx)
    text_in = arg or ""
    out_texts, actions = [], []
    # 自己发言自动取消AFK(静默, 不播报)
    if u.get("afk") and u["afk"]["until"] > now_ts():
        u["afk"] = None
    # AFK代答: 被@的人在AFK
    for m in ctx.get("mentions") or []:
        if m.get("bot"):
            continue
        target_uid = str(m.get("uid") or "")
        _rec = s["accounts"].get(f"{platform_of(ctx)}:{target_uid}") or {}
        if _rec.get("primary"):
            _prim = s["accounts"].get(_rec["primary"]) or {}
            target_uid = _prim.get("bare_uid") or target_uid
        tu = s["users"].get(target_uid)
        if not tu or not tu.get("afk") or tu["afk"]["until"] <= now_ts():
            continue
        if target_uid == cuid:
            continue
        key = f"{target_uid}:{cuid}"
        last = g["afk_reply_last"].get(key, 0)
        if now_ts() - last < 600:
            continue
        g["afk_reply_last"][key] = now_ts()
        out_texts.append(f"💤 {tu.get('name', m.get('name', '群友'))} 暂时不在："
                         f"「{tu['afk']['msg']}」（AFK代答）")
    # 关键词命中 -> 私聊提醒action
    if text_in:
        for other_uid, ou in s["users"].items():
            if other_uid == cuid or not ou.get("keywords"):
                continue
            if not (ou.get("kw_groups") or {}).get(gk):
                continue
            for word in ou["keywords"]:
                if word and word in text_in:
                    key = f"{other_uid}:{word}"
                    if now_ts() - g["kw_last"].get(key, 0) < 1800:
                        break
                    g["kw_last"][key] = now_ts()
                    raw_id = None
                    plat = None
                    for rec in s["accounts"].values():
                        if rec.get("bare_uid") == other_uid and rec.get("raw_id"):
                            raw_id, plat = rec["raw_id"], rec.get("platform")
                            break
                    actions.append({
                        "type": "dm", "platform": plat or platform_of(ctx),
                        "target_uid": other_uid, "target_raw_id": raw_id,
                        "target_name": ou.get("name", "群友"),
                        "text": f"🔔 关键词「{word}」在群里被 {name_of(ctx)} 提到了。",
                        "note": "QQ私聊受限时桥可丢弃，不要改发群里刷屏"})
                    break
    # 禁词地雷爆炸
    boom = mine_check(ctx, s, gk, g, text_in, cuid)
    if boom:
        out_texts.append(boom)
    return {"ok": True, "text": "\n".join(out_texts), "actions": actions}

# ---------------------------------------------------------------- 投票/测验/骰子
def parse_duration(text, default_min=10, max_min=1440):
    m = re.search(r"时长\s*(\d+)\s*(分钟|分|小时)", text or "")
    if not m:
        return default_min * 60, text
    n = int(m.group(1)) * (60 if m.group(2) == "小时" else 1)
    return min(max(n, 1), max_min) * 60, (text[:m.start()] + text[m.end():]).strip()

def split_question_options(body):
    """'题目 选项A|选项B' -> (题目, [选项...]); 题目无空格时首段整段为题目。"""
    segs = [x.strip() for x in re.split(r"[|｜]", body) if x.strip()]
    if len(segs) < 2:
        return None, []
    first = segs[0]
    if " " in first:
        question, first_opt = first.rsplit(None, 1)
        return question.strip(), [first_opt.strip()] + segs[1:]
    return first, segs[1:]

def vote_text(v):
    total = sum(len(o["voters"]) for o in v["options"])
    lines = [f"🗳️ 投票[{v['id']}] {v['question']}（{total}票"
             + (f"，还剩{fmt_left(v['expires'] - now_ts())}" if v["expires"] > now_ts()
                and not v.get("closed") else "，已结束") + "）"]
    for i, o in enumerate(v["options"], 1):
        bar = "█" * (len(o["voters"]) * 10 // max(1, total)) if total else ""
        lines.append(f"{i}. {o['label']} {len(o['voters'])}票 {bar}")
    if not v.get("closed") and v["expires"] > now_ts():
        lines.append(f"投票：/投票 投 {v['id']} <序号>（可改票）｜发起人 /投票 结束 {v['id']}")
    return "\n".join(lines)

def cmd_vote(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    gk, g = group_of(s, ctx)
    text = (arg or "").strip()
    parts = text.split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    live = [v for v in g["votes"] if not v.get("closed") and v["expires"] > now_ts()]
    if head in ("列表", "list", ""):
        if not live:
            return "🗳️ 本群没有进行中的投票。/投票 创建 <题目> 选项A|选项B 发起。"
        return "\n\n".join(vote_text(v) for v in live)
    if head in ("创建", "开", "create"):
        if is_dm(ctx):
            return "投票是群里玩的，去群里发起吧。"
        if not rb(ctx) and daily_count(u, "vote_create") >= 5:
            return "今天发起投票太多次了（5次），明天再来。"
        dur, body = parse_duration(rest)
        question, raw_options = split_question_options(body)
        if not question or len(raw_options) < 2:
            return "用法：/投票 创建 <题目> 选项A|选项B[|选项C...] [时长30分钟]（2-6个选项）"
        question = sanitize(question, 60)
        options = [sanitize(o, 24) for o in raw_options[:6]]
        if len(options) < 2:
            return "至少2个选项，/投票 创建 吃什么 火锅|烧烤"
        daily_inc(u, "vote_create")
        vid = next_id(s, "v")
        v = {"id": vid, "question": question, "creator": cuid, "creator_name": name_of(ctx),
             "options": [{"label": o, "voters": []} for o in options],
             "expires": now_ts() + dur, "closed": False}
        g["votes"].append(v)
        grant_xp(s, ctx, 3, "发起投票")
        result = {"ok": True, "text": vote_text(v), "card_id": f"vote-{vid}"}
        if platform_of(ctx) == "tg":
            result["action"] = {"type": "tg_native_poll", "question": question,
                                "options": options, "poll_id": vid,
                                "note": "TG原生投票；桥发不出来就用文本计票版"}
            result["text"] += "\n（TG原生投票已请求，桥不支持时用上面的文本计票）"
        elif platform_of(ctx) == "dc":
            result["buttons"] = [[{"text": f"{i + 1}. {o}"[:80],
                                   "callback": f"b2:投票:投 {vid} {i + 1}"}]
                                 for i, o in enumerate(options)]
        return result
    if head in ("投", "vote") or (head in [v["id"] for v in g["votes"]]):
        if head in [v["id"] for v in g["votes"]]:
            rest = head + " " + rest
        m = re.match(r"^(\S+)\s+(\d+)$", rest)
        if not m:
            return "用法：/投票 投 <投票编号> <选项序号>，如 /投票 投 v1 2"
        v = next((x for x in g["votes"] if x["id"] == m.group(1)), None)
        if not v:
            return f"没有投票[{m.group(1)}]，/投票 列表 看看。"
        if v.get("closed") or v["expires"] <= now_ts():
            return "这个投票已经结束了。\n" + vote_text(v)
        idx = int(m.group(2)) - 1
        if not (0 <= idx < len(v["options"])):
            return f"选项序号1-{len(v['options'])}。"
        for o in v["options"]:
            if cuid in o["voters"]:
                o["voters"].remove(cuid)
        v["options"][idx]["voters"].append(cuid)
        grant_xp(s, ctx, 1, "投票")
        result = {"ok": True, "text": f"🗳️ {name_of(ctx)} 投了「{v['options'][idx]['label']}」。\n"
                                      + vote_text(v),
                  "card_id": f"vote-{v['id']}"}
        if platform_of(ctx) == "dc":
            result["buttons"] = [[{"text": f"{i + 1}. {o['label']}"[:80],
                                   "callback": f"b2:投票:投 {v['id']} {i + 1}"}]
                                 for i, o in enumerate(v["options"])]
        return result
    if head in ("结果", "result"):
        v = next((x for x in g["votes"] if x["id"] == rest), None)
        return vote_text(v) if v else f"没有投票[{rest}]，/投票 列表 看看。"
    if head in ("结束", "close"):
        v = next((x for x in g["votes"] if x["id"] == rest), None)
        if not v:
            return f"没有投票[{rest}]。"
        if v["creator"] != cuid and not (is_admin(ctx) or rb(ctx)):
            return "只有发起人或管理员能结束投票。"
        v["closed"] = True
        return {"ok": True, "text": "🗳️ 投票结束！\n" + vote_text(v),
                "card_id": f"vote-{v['id']}", "card_final": True}
    return "用法：/投票 列表｜创建 <题目> A|B｜投 <编号> <序号>｜结果 <编号>｜结束 <编号>"

def quiz_text(q, reveal=False):
    lines = [f"🧠 测验[{q['id']}] {q['question']}（已答{len(q['answers'])}人"
             + ("，已揭晓）" if reveal else f"，还剩{fmt_left(q['expires'] - now_ts())}）")]
    for i, o in enumerate(q["options"], 1):
        mark = " ✅" if reveal and i - 1 == q["answer"] else ""
        lines.append(f"{i}. {o}{mark}")
    if not reveal:
        lines.append(f"答题：/测验 答 {q['id']} <序号>（每人一次，揭晓前看不到对错）")
    return "\n".join(lines)

def cmd_quiz(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    gk, g = group_of(s, ctx)
    text = (arg or "").strip()
    parts = text.split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("列表", "list", ""):
        live = [q for q in g["quizzes"] if not q.get("closed") and q["expires"] > now_ts()]
        if not live:
            return ("🧠 本群没有进行中的测验。/测验 创建 <题目> A|B|C 答案2 发起"
                    "（群里创建答案会被看到，建议私聊创建再 /测验 发布 <编号>）。")
        return "\n\n".join(quiz_text(q) for q in live)
    if head in ("创建", "开", "create"):
        m = re.search(r"答案\s*(\d+)\s*$", rest)
        if not m:
            return "用法：/测验 创建 <题目> 选项A|选项B|选项C 答案2"
        answer = int(m.group(1)) - 1
        body = rest[:m.start()].strip()
        question, raw_options = split_question_options(body)
        if not question or len(raw_options) < 2:
            return "用法：/测验 创建 <题目> 选项A|选项B|选项C 答案2（2-6个选项）"
        options = [sanitize(o, 24) for o in raw_options[:6]]
        if not (0 <= answer < len(options)):
            return f"答案序号要在1-{len(options)}之间。"
        if not rb(ctx) and daily_count(u, "quiz_create") >= 5:
            return "今天创建测验太多次了（5次），明天再来。"
        daily_inc(u, "quiz_create")
        qid = next_id(s, "q")
        q = {"id": qid, "question": sanitize(question, 80), "options": options,
             "answer": answer, "creator": cuid, "creator_name": name_of(ctx),
             "answers": {}, "expires": now_ts() + 3600, "closed": False,
             "published": not is_dm(ctx)}
        g["quizzes"].append(q)
        if is_dm(ctx):
            return (f"🧠 测验[{qid}]已创建（还没发布，答案只有你知道）。"
                    f"去群里发 /测验 发布 {qid} 发布到群。")
        result = {"ok": True, "text": quiz_text(q) +
                  "\n⚠️ 你在群里创建的，答案指令大家都看得到；下次建议私聊创建再发布。",
                  "card_id": f"quiz-{qid}"}
        if platform_of(ctx) == "tg":
            result["action"] = {"type": "tg_native_poll", "quiz": True,
                                "question": q["question"], "options": options,
                                "correct_option": answer, "poll_id": qid,
                                "note": "TG原生测验；桥发不出来就用文本版"}
        elif platform_of(ctx) == "dc":
            result["buttons"] = [[{"text": f"{i + 1}. {o}"[:80],
                                   "callback": f"b2:测验:答 {qid} {i + 1}"}]
                                 for i, o in enumerate(options)]
        return result
    if head in ("发布", "publish"):
        # 私聊创建的测验存在私聊group里, 发布时按id全状态查找并搬到本群
        for ggk, gg in s["groups"].items():
            for q in gg["quizzes"]:
                if q["id"] == rest and q["creator"] == cuid and not q.get("published"):
                    gg["quizzes"].remove(q)
                    q["published"] = True
                    q["expires"] = now_ts() + 3600
                    g["quizzes"].append(q)
                    result = {"ok": True, "text": quiz_text(q), "card_id": f"quiz-{q['id']}"}
                    if platform_of(ctx) == "tg":
                        result["action"] = {"type": "tg_native_poll", "quiz": True,
                                            "question": q["question"],
                                            "options": q["options"],
                                            "correct_option": q["answer"],
                                            "poll_id": q["id"]}
                    elif platform_of(ctx) == "dc":
                        result["buttons"] = [[{"text": f"{i + 1}. {o}"[:80],
                                               "callback": f"b2:测验:答 {q['id']} {i + 1}"}]
                                             for i, o in enumerate(q["options"])]
                    return result
        return f"没找到你未发布的测验[{rest}]，先私聊 /测验 创建。"
    if head in ("答", "answer"):
        m = re.match(r"^(\S+)\s+(\d+)$", rest)
        if not m:
            return "用法：/测验 答 <测验编号> <选项序号>"
        q = next((x for x in g["quizzes"] if x["id"] == m.group(1)), None)
        if not q or not q.get("published"):
            return f"没有测验[{m.group(1)}]，/测验 列表 看看。"
        if q.get("closed") or q["expires"] <= now_ts():
            return "测验已结束。\n" + quiz_text(q, reveal=True)
        if cuid in q["answers"]:
            return "你已经答过了，每人一次，揭晓见分晓。"
        idx = int(m.group(2)) - 1
        if not (0 <= idx < len(q["options"])):
            return f"选项序号1-{len(q['options'])}。"
        q["answers"][cuid] = {"idx": idx, "name": name_of(ctx)}
        grant_xp(s, ctx, 1, "测验")
        return f"🧠 {name_of(ctx)} 已作答（第{len(q['answers'])}个），揭晓前不公布对错。"
    if head in ("揭晓", "结束", "reveal"):
        q = next((x for x in g["quizzes"] if x["id"] == rest), None)
        if not q:
            return f"没有测验[{rest}]。"
        if q["creator"] != cuid and not (is_admin(ctx) or rb(ctx)) \
                and q["expires"] > now_ts():
            return "只有发起人或管理员能提前揭晓。"
        q["closed"] = True
        winners = [a["name"] for a in q["answers"].values() if a["idx"] == q["answer"]]
        return {"ok": True,
                "text": quiz_text(q, reveal=True) + "\n答对：" +
                        ("、".join(winners) if winners else "没人答对"),
                "card_id": f"quiz-{q['id']}", "card_final": True}
    return "用法：/测验 列表｜创建 <题目> A|B|C 答案2｜发布 <编号>｜答 <编号> <序号>｜揭晓 <编号>"

def dice_gif(s, result):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    font = get_font(90)
    if not font:
        return None
    r = rng(s)
    faces = [r.randint(1, 6) for _ in range(11)] + [result]
    frames = []
    pips = {1: [(0, 0)], 2: [(-1, -1), (1, 1)], 3: [(-1, -1), (0, 0), (1, 1)],
            4: [(-1, -1), (1, -1), (-1, 1), (1, 1)],
            5: [(-1, -1), (1, -1), (0, 0), (-1, 1), (1, 1)],
            6: [(-1, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (1, 1)]}
    for i, face in enumerate(faces):
        img = Image.new("RGB", (240, 240), (255, 246, 236))
        d = ImageDraw.Draw(img)
        off = 0 if i == len(faces) - 1 else r.randint(-14, 14)
        d.rounded_rectangle([40 + off, 40, 200 + off, 200], radius=28,
                            fill=(255, 255, 255), outline=(200, 140, 90), width=5)
        for px, py in pips[face]:
            cx, cy = 120 + off + px * 42, 120 + py * 42
            d.ellipse([cx - 17, cy - 17, cx + 17, cy + 17], fill=(90, 55, 35))
        frames.append(img)
    os.makedirs(IMG_DIR, exist_ok=True)
    path = os.path.join(IMG_DIR, f"dice_{next_id(s, 'd')}.gif")
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   duration=[70] * 11 + [900], loop=0)
    return path

def cmd_dice(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    text = (arg or "").strip()
    if not rb(ctx) and now_ts() - u.get("last_dice", 0) < 3:
        return "🎲 掷太快了，缓3秒。"
    u["last_dice"] = now_ts()
    m = re.fullmatch(r"(\d{1,2})d(\d{1,3})", text.lower())
    if m:
        n, sides = int(m.group(1)), int(m.group(2))
        if not (1 <= n <= 10 and 2 <= sides <= 100):
            return "骰子规格：1-10个、2-100面，如 /动画骰子 2d6。"
    elif text.isdigit():
        n, sides = 1, int(text)
        if not (2 <= sides <= 100):
            return "面数2-100，如 /动画骰子 20。"
    elif text in ("", "掷", "roll"):
        n, sides = 1, 6
    else:
        return "用法：/动画骰子｜/动画骰子 20｜/动画骰子 2d6"
    r = rng(s)
    rolls = [r.randint(1, sides) for _ in range(n)]
    grant_xp(s, ctx, 1, "骰子")
    if platform_of(ctx) == "tg" and n == 1 and sides == 6:
        return {"ok": True,
                "text": f"🎲 {name_of(ctx)} 掷出原生骰子，看动画结果（以TG动画为准）。",
                "action": {"type": "tg_native_dice", "emoji": "🎲",
                           "note": "TG原生骰子动画；桥发不出来就回退本地结果"},
                "local_result": rolls[0]}
    result = {"ok": True,
              "text": f"🎲 {name_of(ctx)} 掷出 {'+'.join(map(str, rolls))}"
                      + (f" = {sum(rolls)}" if n > 1 else "")}
    if n == 1 and sides == 6:
        gif = dice_gif(s, rolls[0])
        if gif:
            result["image_path"] = gif
    return result

# ---------------------------------------------------------------- 锐喵生活状态/心情
MOODS = [("元气满满", "元気いっぱい"), ("有点困但开心", "少し眠いけど楽しい"),
         ("安安静静", "静かでのんびり"), ("想吃甜的", "甘いものが食べたい"),
         ("专注模式", "集中モード"), ("软乎乎的", "ふわふわ気分"),
         ("好奇心旺盛", "好奇心旺盛"), ("想晒太阳", "日向ぼっこしたい")]
ACTIVITIES = [  # (起始小时, 结束小时, zh, ja)
    (0, 6, "在睡觉，梦里还在数兑换码", "寝ています。夢の中でもギフトコードを数えてる"),
    (6, 9, "刚起床，在吃早饭", "起きたばかりで朝ごはん中"),
    (9, 12, "在整理群里的功能和数据", "グループの機能とデータを整理中"),
    (12, 14, "午饭时间，在纠结吃什么", "お昼ごはん、何を食べるか悩み中"),
    (14, 18, "在陪大家玩，顺便盯着有没有新兑换码", "みんなと遊びながら新しいコードをチェック中"),
    (18, 21, "晚饭后散步，看看群里在聊什么", "夕食後の散歩中、グループの様子を見てる"),
    (21, 24, "在看番/玩游戏，准备收尾今天的事", "アニメ/ゲーム中、今日の締めくくり準備")]
DAILY_BITS = [("今天给资料卡换了个新配色，越看越顺眼。",
               "今日はプロフィールカードの色を変えてみた。いい感じ。"),
              ("今天学会了一个新梗，准备找机会用。",
               "今日は新しいネタを覚えた。使う機会を狙ってる。"),
              ("今天把家具清单又排了一遍，钢琴还是最想要的。",
               "今日は家具リストを並べ直した。ピアノが一番欲しい。"),
              ("今天喝了热可可，幸福感+1。",
               "今日はホットココアを飲んだ。幸福感+1。"),
              ("今天在群里潜水看大家聊天，很下饭。",
               "今日はグループでみんなの会話を眺めてた。ご飯が進む。"),
              ("今天练习了掷骰子，手感不错。",
               "今日はサイコロの練習をした。手応えあり。"),
              ("今天给自己排了个小日程，提醒功能真好用。",
               "今日は小さな予定を立てた。リマインダー便利。"),
              ("今天心情适合听老歌，单曲循环中。",
               "今日は懐かしい曲の気分。リピート中。")]

def cmd_mood(ctx, arg, s):
    # 本地状态生成: 按日期种子, 当天稳定; 活动按小时段。只回答查询, 不主动搭话,
    # 心情只是文案, 不影响任何事实/判定。
    day_seed = int(hashlib.sha256(f"mood:{today()}".encode()).hexdigest()[:8], 16)
    mood_zh, mood_ja = MOODS[day_seed % len(MOODS)]
    bit_zh, bit_ja = DAILY_BITS[(day_seed // 7) % len(DAILY_BITS)]
    hour = now_dt().hour
    act_zh = act_ja = ""
    for h0, h1, zh, ja in ACTIVITIES:
        if h0 <= hour < h1:
            act_zh, act_ja = zh, ja
            break
    head = (arg or "").strip()
    if head in ("心情", "mood"):
        return L(ctx, f"🐱 锐喵今天的心情：{mood_zh}。", f"🐱 今日の気分：{mood_ja}。")
    if head in ("小事", "今日小事"):
        return L(ctx, f"🐱 今日小事：{bit_zh}", f"🐱 今日の小ネタ：{bit_ja}")
    return L(ctx,
             f"🐱 锐喵现在{act_zh}。\n心情：{mood_zh}｜今日小事：{bit_zh}",
             f"🐱 今は{act_ja}。\n気分：{mood_ja}｜今日の小ネタ：{bit_ja}",
             f"🐱 Right now: {act_zh}. Mood: {mood_zh}.")

# ---------------------------------------------------------------- 禁词地雷
def mine_check(ctx, s, gk, g, text_in, cuid):
    if not text_in:
        return ""
    for mine in g["mines"]:
        if mine.get("closed") or mine["expires"] <= now_ts():
            continue
        if cuid not in mine["players"]:
            continue
        if mine["word"] in text_in:
            mine["hits"][cuid] = mine["hits"].get(cuid, 0) + 1
            return (f"💥 {name_of(ctx)} 踩到禁词地雷「{mine['word']}」爆炸了！"
                    f"（第{mine['hits'][cuid]}次，纯整活不扣钱）")
    return ""

def cmd_mine(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    gk, g = group_of(s, ctx)
    text = (arg or "").strip()
    parts = text.split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    live = [m for m in g["mines"] if not m.get("closed") and m["expires"] > now_ts()]
    if head in ("列表", "list", ""):
        if not live:
            return ("💣 本群没有地雷。/地雷 埋 <禁词> [分钟] 埋一颗（自愿参加的人才会被炸，"
                    "纯整活不扣钱）。QQ群里埋词大家都看得到；想藏词就私聊埋再 /地雷 发布。")
        lines = ["💣 进行中的地雷："]
        for m in live:
            word = m["word"] if m.get("public") else "（隐藏）"
            lines.append(f"[{m['id']}] 禁词{word}｜参加{len(m['players'])}人"
                         f"｜还剩{fmt_left(m['expires'] - now_ts())}"
                         f"｜/地雷 参加 {m['id']}")
        return "\n".join(lines)
    if head in ("埋", "create"):
        m = re.match(r"^(\S+)(?:\s+(\d+))?$", rest)
        if not m:
            return "用法：/地雷 埋 <禁词> [分钟，默认30，最多60]"
        word = sanitize(m.group(1), 8)
        if len(word) < 2:
            return "禁词至少2个字。"
        if word in COMMON_WORDS:
            return f"「{word}」太常见了，埋了全员爆炸，换个词。"
        minutes = min(int(m.group(2) or 30), 60)
        if not rb(ctx) and len(live) >= 3 and not is_dm(ctx):
            return "本群已经有3颗地雷了，等它们过期或拆除再埋。"
        if not rb(ctx) and daily_count(u, "mine_create") >= 3:
            return "今天埋雷太多次了（3次），明天再来。"
        daily_inc(u, "mine_create")
        mid = next_id(s, "m")
        mine = {"id": mid, "word": word, "creator": cuid, "creator_name": name_of(ctx),
                "players": [cuid], "hits": {}, "expires": now_ts() + minutes * 60,
                "closed": False, "public": not is_dm(ctx), "published": not is_dm(ctx)}
        g["mines"].append(mine)
        if is_dm(ctx):
            return (f"💣 地雷[{mid}]已私聊埋好（禁词隐藏），去群里 /地雷 发布 {mid} 发布，"
                    "群友自愿 /地雷 参加 才会被炸。")
        return (f"💣 {name_of(ctx)} 埋下禁词地雷[{mid}]「{word}」（{minutes}分钟）！"
                f"自愿参加：/地雷 参加 {mid}，参加后说出禁词就爆炸（不扣钱）。"
                "QQ公开版禁词大家都看得到，玩的就是忍住不说。")
    if head in ("发布", "publish"):
        for gg in s["groups"].values():
            for mine in gg["mines"]:
                if mine["id"] == rest and mine["creator"] == cuid \
                        and not mine.get("published"):
                    gg["mines"].remove(mine)
                    mine["published"] = True
                    mine["expires"] = now_ts() + 1800
                    g["mines"].append(mine)
                    return (f"💣 地雷[{rest}]已发布（禁词隐藏，30分钟）！"
                            f"自愿参加：/地雷 参加 {rest}，说出禁词就爆炸。")
        return f"没找到你未发布的地雷[{rest}]，先私聊 /地雷 埋 <禁词>。"
    if head in ("参加", "join"):
        mine = next((m for m in live if m["id"] == rest), None)
        if not mine:
            return f"没有进行中的地雷[{rest}]，/地雷 列表 看看。"
        if cuid in mine["players"]:
            return "你已经参加了，小心说话。"
        mine["players"].append(cuid)
        return f"💣 {name_of(ctx)} 参加地雷[{rest}]，接下来{fmt_left(mine['expires'] - now_ts())}小心说话！"
    if head in ("拆除", "close"):
        mine = next((m for m in g["mines"] if m["id"] == rest), None)
        if not mine:
            return f"没有地雷[{rest}]。"
        if mine["creator"] != cuid and not (is_admin(ctx) or rb(ctx)):
            return "只有埋雷的人或管理员能拆除。"
        mine["closed"] = True
        hits = sum(mine["hits"].values())
        return f"💣 地雷[{rest}]已拆除，禁词是「{mine['word']}」，一共炸了{hits}次。"
    return "用法：/地雷 列表｜埋 <禁词> [分钟]｜发布 <编号>｜参加 <编号>｜拆除 <编号>"

# ---------------------------------------------------------------- 暗号胶囊
def cmd_capsule(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    text = (arg or "").strip()
    parts = text.split(None, 2)
    head = parts[0] if parts else "列表"
    if head in ("列表", "list", ""):
        mine = [(h, c) for h, c in s["capsules"].items()
                if c["owner"] == cuid and c["expires"] > now_ts()]
        if not mine:
            return ("🔐 你没有暗号胶囊。私聊锐喵 /暗号胶囊 存 <暗号> <内容> [天数] 存一个，"
                    "把暗号告诉朋友，对方私聊 /暗号胶囊 取 <暗号> 就能打开（默认7天过期）。")
        lines = [f"🔐 你的胶囊{len(mine)}个（内容不显示）："]
        for _h, c in mine:
            lines.append(f"· 存于{fmt_ts(c['created'])}，{fmt_ts(c['expires'])}过期，"
                         f"被取{c.get('taken', 0)}次")
        return "\n".join(lines)
    if head in ("存", "save"):
        if not is_dm(ctx):
            return ("🔐 胶囊内容是私密的，只能私聊存，群里存等于公开。"
                    "请私聊锐喵发 /暗号胶囊 存 <暗号> <内容>"
                    + ("（QQ私聊目前只有主人能用，群友请用TG/DC私聊）"
                       if platform_of(ctx) == "qq" else ""))
        if len(parts) < 3:
            return "用法：/暗号胶囊 存 <暗号> <内容> [天数]"
        code = parts[1].strip()
        body = parts[2].strip()
        days = 7
        m = re.search(r"\s+(\d+)\s*天?\s*$", body)
        if m and len(body) > len(m.group(0)):
            days = min(max(int(m.group(1)), 1), 30)
            body = body[:m.start()].strip()
        if len(code) < 3:
            return "暗号至少3个字，太短容易被猜。"
        if not body or len(body) > 500:
            return "胶囊内容1-500字。"
        mine = [c for c in s["capsules"].values()
                if c["owner"] == cuid and c["expires"] > now_ts()]
        if not rb(ctx) and len(mine) >= 5:
            return "最多存5个胶囊，等旧的过期再存。"
        h = hashlib.sha256(code.encode()).hexdigest()
        if h in s["capsules"] and s["capsules"][h]["expires"] > now_ts():
            return "这个暗号已经有人用了，换一个。"
        s["capsules"][h] = {"owner": cuid, "owner_name": name_of(ctx),
                            "content": body, "created": now_ts(),
                            "expires": now_ts() + days * 86400, "taken": 0}
        return (f"🔐 胶囊已存好（{days}天后过期）。把暗号「{code}」告诉朋友，"
                "对方私聊 /暗号胶囊 取 <暗号> 打开。暗号别发群里。")
    if head in ("取", "open", "take"):
        if not is_dm(ctx):
            return ("🔐 胶囊只能私聊取，群里取内容就公开了。请私聊锐喵发 /暗号胶囊 取 <暗号>"
                    + ("（QQ私聊目前只有主人能用，群友请用TG/DC私聊）"
                       if platform_of(ctx) == "qq" else ""))
        code = parts[1].strip() if len(parts) > 1 else ""
        if not code:
            return "用法：/暗号胶囊 取 <暗号>"
        if not rb(ctx) and daily_count(u, "capsule_try") >= 20:
            return "今天取胶囊次数太多了，明天再试（防猜暗号）。"
        daily_inc(u, "capsule_try")
        h = hashlib.sha256(code.encode()).hexdigest()
        cap = s["capsules"].get(h)
        if not cap or cap["expires"] <= now_ts():
            s["capsules"].pop(h, None)
            return "暗号不对，或胶囊已过期。"
        cap["taken"] = cap.get("taken", 0) + 1
        return {"ok": True,
                "text": f"🔐 胶囊打开了（{cap['owner_name']} 存的）：\n{cap['content']}",
                "private_text": cap["content"]}
    if head in ("删", "删除", "del"):
        code = parts[1].strip() if len(parts) > 1 else ""
        h = hashlib.sha256(code.encode()).hexdigest()
        cap = s["capsules"].get(h)
        if cap and cap["owner"] == cuid:
            del s["capsules"][h]
            return "🔐 胶囊已删除。"
        return "没找到你存的这个暗号胶囊。"
    return "用法：/暗号胶囊 列表｜存 <暗号> <内容> [天数](私聊)｜取 <暗号>(私聊)｜删 <暗号>"

# ---------------------------------------------------------------- 默契盲答
def cmd_blind(ctx, arg, s):
    cuid, u = user_of(s, ctx)
    gk, g = group_of(s, ctx)
    text = (arg or "").strip()
    parts = text.split(None, 1)
    head = parts[0] if parts else "列表"
    rest = parts[1].strip() if len(parts) > 1 else ""
    live = [b for b in g["blinds"] if not b.get("closed") and b["expires"] > now_ts()]
    if head in ("列表", "list", ""):
        if not live:
            return ("🤫 本群没有默契盲答。/默契盲答 创建 <题目> 发起，参加者私聊答、"
                    "揭晓时看谁答案一样。QQ私聊受限，QQ群只能玩公开版（答案会被看到，明说）。")
        lines = ["🤫 进行中的默契盲答："]
        for b in live:
            lines.append(f"[{b['id']}] {b['question']}（已答{len(b['answers'])}人，"
                         f"还剩{fmt_left(b['expires'] - now_ts())}）")
        lines.append("私聊锐喵 /默契盲答 答 <编号> <你的答案> 参与。")
        return "\n".join(lines)
    if head in ("创建", "开", "create"):
        if is_dm(ctx):
            return "默契盲答是群里发起的，去群里 /默契盲答 创建 <题目>。"
        question = sanitize(rest, 60)
        if not question:
            return "用法：/默契盲答 创建 <题目>，如 /默契盲答 创建 最喜欢的原神角色"
        if not rb(ctx) and daily_count(u, "blind_create") >= 3:
            return "今天发起盲答太多次了（3次），明天再来。"
        daily_inc(u, "blind_create")
        bid = next_id(s, "b")
        g["blinds"].append({"id": bid, "question": question, "creator": cuid,
                            "creator_name": name_of(ctx), "answers": {},
                            "expires": now_ts() + 86400, "closed": False,
                            "group_key": gk})
        note = ("QQ私聊目前只有主人能用，群友没法私聊盲答，只能在群里公开答（会被看到）。"
                if platform_of(ctx) == "qq"
                else "参加者私聊锐喵答，揭晓前谁都看不到别人的答案。")
        return (f"🤫 默契盲答[{bid}]：{question}\n{note}\n"
                f"参与：/默契盲答 答 {bid} <答案>｜发起人 /默契盲答 揭晓 {bid}")
    if head in ("答", "answer"):
        m = re.match(r"^(\S+)\s+(.+)$", rest, re.S)
        if not m:
            return "用法：/默契盲答 答 <编号> <你的答案>（私聊发才盲）"
        bid, answer = m.group(1), sanitize(m.group(2), 40)
        target = None
        for gg in s["groups"].values():
            for b in gg["blinds"]:
                if b["id"] == bid and not b.get("closed") and b["expires"] > now_ts():
                    target = b
                    break
        if not target:
            return f"没有进行中的盲答[{bid}]。"
        if not is_dm(ctx) and platform_of(ctx) in ("tg", "dc") and not rb(ctx):
            return "🤫 群里答就被大家看到了，请私聊锐喵发 /默契盲答 答 " + bid + " <答案>。"
        if cuid in target["answers"]:
            return "你已经答过了，盲答不能改。"
        if not rb(ctx) and len(target["answers"]) >= 20:
            return "这局满20人了，等下一局。"
        target["answers"][cuid] = {"name": name_of(ctx), "answer": answer}
        grant_xp(s, ctx, 2, "默契盲答")
        where = "（QQ公开版，答案群里可见）" if not is_dm(ctx) else ""
        return f"🤫 {name_of(ctx)} 已盲答[{bid}]（第{len(target['answers'])}个）{where}，揭晓见默契。"
    if head in ("揭晓", "reveal", "结束"):
        b = next((x for x in g["blinds"] if x["id"] == rest), None)
        if not b:
            return f"没有盲答[{rest}]，/默契盲答 列表 看看。"
        if b["creator"] != cuid and not (is_admin(ctx) or rb(ctx)) \
                and b["expires"] > now_ts():
            return "只有发起人或管理员能提前揭晓。"
        b["closed"] = True
        groups = {}
        for a in b["answers"].values():
            groups.setdefault(a["answer"].strip().lower(), []).append(a)
        lines = [f"🤫 默契盲答[{b['id']}]揭晓：{b['question']}"]
        if not b["answers"]:
            lines.append("没人答，冷场了。")
        for _key, members in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            names = "、".join(a["name"] for a in members)
            tag = "💞 默契！" if len(members) >= 2 else ""
            lines.append(f"「{members[0]['answer']}」{names} {tag}")
        return {"ok": True, "text": "\n".join(lines),
                "card_id": f"blind-{b['id']}", "card_final": True}
    return "用法：/默契盲答 列表｜创建 <题目>｜答 <编号> <答案>(私聊)｜揭晓 <编号>"

# ---------------------------------------------------------------- main
HANDLERS = {
    "house": cmd_house, "level": cmd_level, "handbook": cmd_handbook,
    "tags": cmd_tags, "bind": cmd_bind, "remind": cmd_remind,
    "schedule": cmd_schedule, "afk": cmd_afk, "keywords": cmd_keywords,
    "vote": cmd_vote, "quiz": cmd_quiz, "dice": cmd_dice, "mood": cmd_mood,
    "mine": cmd_mine, "capsule": cmd_capsule, "blind": cmd_blind,
    # 内部 sub(桥/协调者)
    "xp_msg": cmd_xp_msg, "xp_report": cmd_xp_report, "msg_check": cmd_msg_check,
    "due": cmd_due, "due_ack": cmd_due_ack, "tag_members": cmd_tag_members,
    "bind_resolve": cmd_bind_resolve,
    "season_rollover": lambda ctx, arg, s: {"ok": True, "text": "",
                                            "actions": season_rollover(s)},
    # 中文 sub 别名
    "房产": cmd_house, "等级": cmd_level, "库存手册": cmd_handbook,
    "身份组": cmd_tags, "绑定账号": cmd_bind, "提醒": cmd_remind,
    "日程": cmd_schedule, "AFK": cmd_afk, "关键词提醒": cmd_keywords,
    "投票": cmd_vote, "测验": cmd_quiz, "动画骰子": cmd_dice,
    "锐喵在干嘛": cmd_mood, "地雷": cmd_mine, "暗号胶囊": cmd_capsule,
    "默契盲答": cmd_blind,
}
SILENT_SUBS = {"xp_msg", "xp_report", "msg_check", "due", "due_ack",
               "tag_members", "bind_resolve", "season_rollover"}

def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "--selftest":
        sys.exit(selftest())
    if not argv or argv[0] not in HANDLERS:
        emit({"ok": False, "error": "未知命令。可用：" +
              "/".join(k for k in HANDLERS if k.isascii())})
    cmd = argv[0]
    ctx, arg = {}, ""
    i = 1
    while i < len(argv):
        if argv[i] == "--ctx" and i + 1 < len(argv):
            try:
                ctx = json.loads(argv[i + 1])
            except json.JSONDecodeError:
                emit({"ok": False, "error": "--ctx 不是合法 JSON。"})
            i += 2
        elif argv[i] == "--arg" and i + 1 < len(argv):
            arg = argv[i + 1]
            i += 2
        else:
            i += 1
    if not isinstance(ctx, dict):
        emit({"ok": False, "error": "--ctx 必须是 JSON 对象。"})
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    lock_f = open(STATE_PATH + ".lock", "a+")
    try:
        os.chmod(STATE_PATH + ".lock", 0o600)
    except OSError:
        pass
    fcntl.flock(lock_f, fcntl.LOCK_EX)
    s = None
    try:
        s = load_state()
        if cmd not in SILENT_SUBS:
            touch_account(s, ctx)
            # 自己用指令 = 回来了, 静默取消AFK
            _cuid, u = user_of(s, ctx)
            if cmd != "afk" and cmd != "AFK" and u.get("afk"):
                u["afk"] = None
        season_actions = season_rollover(s)
        result = HANDLERS[cmd](ctx, arg, s)
        save_state(s)
    except Fail as e:
        emit({"ok": False, "error": str(e)})
    if isinstance(result, str):
        result = {"ok": True, "text": result}
    result = dict(result)
    result.setdefault("ok", True)
    if season_actions and cmd not in SILENT_SUBS:
        result["actions"] = (result.get("actions") or []) + season_actions
    if AP_MODE.get("mode"):
        result["ap_mode"] = AP_MODE["mode"]
    emit(result)

# ---------------------------------------------------------------- selftest
def selftest():
    import shutil, tempfile
    tmp = tempfile.mkdtemp(prefix="batch3_econ_test_")
    checks = []
    def check(name, cond, extra=""):
        checks.append((name, bool(cond), extra))
        if not cond:
            print(f"FAIL {name} {extra}")
    # 假 economy: adjust/balance, 状态存 tmp
    fake_econ = os.path.join(tmp, "economy.py")
    with open(fake_econ, "w", encoding="utf-8") as f:
        f.write('''import json,os,sys
P=os.path.join(os.path.dirname(os.path.abspath(__file__)),"econ.json")
try: s=json.load(open(P))
except Exception: s={}
a=sys.argv[1:]
def get(k):
    return a[a.index(k)+1] if k in a else None
uid=get("--uid") or ("name:"+str(get("--name")))
bal=s.get(uid,100000)
if a and a[0]=="adjust":
    d=int(get("--delta"))
    if d<0 and bal+d<0 and "--allow-negative" not in a:
        print(json.dumps({"ok":False,"error":"余额不足","balance":bal})); sys.exit(0)
    s[uid]=bal+d; json.dump(s,open(P,"w"))
    print(json.dumps({"ok":True,"text":"ok","balance":s[uid]}))
elif a and a[0]=="balance":
    print(json.dumps({"ok":True,"balance":bal}))
''')
    fake_core = os.path.join(tmp, "core.py")
    with open(fake_core, "w", encoding="utf-8") as f:
        f.write('''import json,sys
print(json.dumps({"ok":True,"text":"行动力-1","ap_left":9}))
''')
    env = dict(os.environ)
    env.update({
        "BATCH3_ECON_STATE_PATH": os.path.join(tmp, "state.json"),
        "BATCH3_IMG_DIR": os.path.join(tmp, "img"),
        "BATCH3_ECONOMY_PATH": fake_econ,
        "BATCH3_CORE_PATH": fake_core,
        "BATCH3_BATCH2_ECON_STATE": os.path.join(tmp, "b2econ.json"),
        "BATCH3_BATCH2_CORE_STATE": os.path.join(tmp, "b2core.json"),
        "BATCH3_RNG_SEED": "42",
    })
    # batch2 库存数据(幸运符) + 异世界材料/使魔
    json.dump({"users": {"u1": {"items": {"幸运符": 1, "鱼饵": 2},
                                "titles": ["夜猫子"], "collection": {"芙宁娜": 2},
                                "fish": {"鲤鱼": 3}}}},
              open(env["BATCH3_BATCH2_ECON_STATE"], "w"))
    json.dump({"users": {"u1": {"materials": {"魔晶": 5}, "items": {"药水": 1},
                                "familiars": [{"name": "火狐"}]}}},
              open(env["BATCH3_BATCH2_CORE_STATE"], "w"))
    base_now = [datetime(2026, 12, 18, 15, 0, tzinfo=TZ).timestamp()]
    def run(sub, ctx, arg="", now=None):
        e = dict(env)
        e["BATCH3_NOW"] = str(now if now is not None else base_now[0])
        r = subprocess.run([sys.executable, os.path.abspath(__file__), sub,
                            "--ctx", json.dumps(ctx, ensure_ascii=False),
                            "--arg", arg],
                           capture_output=True, text=True, env=e, timeout=30)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            return {"ok": False, "error": f"bad output rc={r.returncode} {r.stdout} {r.stderr}"}
    def C(uid="u1", name="阿锐", platform="qq", gk="qq:g1", kind="acg", **kw):
        ctx = {"platform": platform, "group_key": gk, "group_kind": kind,
               "uid": uid, "name": name, "raw_id": "raw-" + uid}
        ctx.update(kw)
        return ctx
    t0 = base_now[0]
    # 房产: 买/装修/收租封顶/资料卡
    r = run("house", C(), "列表")
    check("house list", r["ok"] and "小单间" in r["text"])
    r = run("house", C(), "买 小单间")
    check("house buy", "买下" in r["text"], r.get("text", ""))
    r = run("house", C(), "装修 买 绿植")
    check("decorate buy+place", "自动摆放" in r["text"], r.get("text", ""))
    r = run("house", C(), "收租", now=t0 + 48 * 3600)
    check("rent cap 24h", "挂机24.0小时" in r["text"] and "+145" in r["text"],
          r.get("text", ""))
    check("rent ap core", r.get("ap_mode") == "core")
    r = run("house", C(), "资料卡", now=t0 + 48 * 3600)
    check("profile card img", r.get("image_path") and os.path.exists(r["image_path"]),
          str(r))
    r = run("house", C(uid="poor", name="穷人"), "买 小别墅")
    check("house buy rich ok(fake bal)", "买下" in r["text"])
    # XP: 消息冷却/玩法封顶/等级/周榜
    r1 = run("xp_msg", C(), "", now=t0)
    r2 = run("xp_msg", C(), "", now=t0 + 10)
    check("msg xp cooldown", r1["xp_gained"] > 0 and r2["xp_gained"] == 0)
    r = run("xp_report", C(), "999 委托", now=t0)
    check("play xp cap 30", r["xp_gained"] == 30, str(r))
    r = run("level", C(), "", now=t0)
    check("level show", "Lv." in r["text"] and "本周XP" in r["text"])
    r = run("level", C(), "周榜", now=t0)
    check("weekly rank", "阿锐" in r["text"])
    # 赛季结算: 跳到下周, 榜首限时称号
    r = run("level", C(), "赛季", now=t0 + 7 * 86400)
    check("season champion", "上周榜首" in r["text"] and "限时称号" in r["text"],
          r.get("text", ""))
    r = run("level", C(), "", now=t0 + 7 * 86400)
    check("champion title on level", "赛季周榜首" in r["text"], r.get("text", ""))
    # 库存手册: 统一查看/说明/使用入口(batch2真委托)
    r = run("handbook", C(), "", now=t0)
    check("handbook list", "幸运符×1" in r["text"] and "魔晶×5" in r["text"]
          and "使魔×1" in r["text"], r.get("text", ""))
    r = run("handbook", C(), "幸运符", now=t0)
    check("handbook detail", "决斗胜率" in r["text"])
    r = run("handbook", C(), "使用 幸运符", now=t0)
    check("handbook use delegates batch2", "幸运符生效" in r["text"], r.get("text", ""))
    r = run("handbook", C(), "钢琴", now=t0)
    check("handbook not owned furniture", "还没有" in r["text"])
    # 标签: 加入/通知管理员门槛/action/DC角色组
    r = run("tags", C(), "加入 原神", now=t0)
    check("tag join", "已加入" in r["text"])
    r = run("tags", C(uid="u2", name="路人"), "通知 原神 开门了", now=t0)
    check("tag notify admin gate", "只能管理员" in r["text"])
    r = run("tags", C(is_admin=True), "通知 原神 新兑换码来了", now=t0)
    check("tag notify action", r.get("action", {}).get("type") == "mention_tag"
          and "@阿锐" in r["text"], str(r))
    r = run("tags", C(platform="dc", gk="dc:g1"), "加入 钓鱼", now=t0)
    check("dc role action", r.get("action", {}).get("type") == "dc_role_toggle")
    r = run("tag_members", C(), "原神", now=t0)
    check("tag members internal", any(m["uid"] == "u1" for m in r["members"]))
    # 绑定: 群里生成拒绝/私聊生成/跨平台确认/冲突归档/过期
    r = run("bind", C(), "生成", now=t0)
    check("bind gen group refuse", "只能在私聊" in r["text"])
    tg_dm = C(uid="tg1", name="阿锐TG", platform="tg", gk="c2c:tg1", kind="c2c")
    run("house", tg_dm, "买 一居室", now=t0)  # 主账号先有资产
    r = run("bind", tg_dm, "生成", now=t0)
    m = re.search(r"绑定码：([A-Z0-9]{8})", r["text"])
    check("bind gen dm", bool(m), r.get("text", ""))
    code = m.group(1) if m else "XXXXXXXX"
    dc_dm = C(uid="dc1", name="阿锐DC", platform="dc", gk="c2c:dc1", kind="c2c")
    run("house", dc_dm, "买 小单间", now=t0)  # 副账号也有资产 -> 冲突归档
    r = run("bind", dc_dm, f"确认 {code}", now=t0 + 60)
    check("bind confirm + conflict archive", "绑定成功" in r["text"]
          and "归档" in r["text"] and "没有自动合并" in r["text"], r.get("text", ""))
    r = run("bind_resolve", dc_dm, "", now=t0 + 60)
    check("bind resolve canonical", r["canonical_uid"] == "tg1", str(r))
    r = run("house", dc_dm, "状态", now=t0 + 60)
    check("bound uses primary house", "一居室" in r["text"], r.get("text", ""))
    r = run("bind", dc_dm, f"确认 {code}", now=t0 + 120)
    check("bind code single use", "不对或已过期" in r["text"] or "已经绑" in r["text"])
    # 提醒解析
    for text_in, expect in [("明晚八点打熊坑", "20:00"), ("明天晚上8点半提醒我抽卡", "20:30"),
                            ("30分钟后收菜", "15:30"), ("下周三下午三点开会", "15:00"),
                            ("后天早上7:30起床", "07:30"), ("12月25日晚上八点抽卡", "20:00")]:
        r = run("remind", C(uid="rem1", name="提醒君"), text_in, now=t0)
        check(f"remind parse {text_in}", "记下了" in r["text"] and expect in r["text"],
              r.get("text", ""))
    r = run("remind", C(uid="rem1", name="提醒君"), "随便什么时候提醒我", now=t0)
    check("remind parse fail honest", "没解析出来" in r["text"])
    r = run("remind", C(uid="rem1", name="提醒君"), "列表", now=t0)
    check("remind list", "打熊坑" in r["text"])
    # due 轮询消费 + ack
    run("remind", C(uid="due1", name="到期君", platform="tg", gk="tg:g1"),
        "1分钟后喝水", now=t0)
    r = run("due", {}, "", now=t0 + 120)
    due_items = [d for d in r["due"] if d["content"] == "喝水"]
    check("due peek dm action", bool(due_items)
          and due_items[0]["action"]["type"] == "dm", str(r))
    r2 = run("due", {}, "", now=t0 + 180)
    check("due claimed not repeat", not [d for d in r2["due"] if d["content"] == "喝水"])
    run("due_ack", {}, due_items[0]["id"] if due_items else "", now=t0 + 180)
    r3 = run("due", {}, "", now=t0 + 180 + 700)
    check("due ack consumed", not [d for d in r3["due"] if d["content"] == "喝水"])
    # 日程
    r = run("schedule", C(), "添加 明晚八点 熊坑", now=t0)
    check("schedule admin gate", "只能管理员" in r["text"])
    r = run("schedule", C(is_admin=True), "添加 明晚八点 熊坑", now=t0)
    check("schedule add", "记下了" in r["text"])
    r = run("schedule", C(), "列表", now=t0)
    check("schedule list", "熊坑" in r["text"])
    # AFK 代答冷却 + 关键词 action
    run("afk", C(uid="afk1", name="摸鱼君"), "吃饭去了", now=t0)
    mention_ctx = C(uid="ask1", name="提问君",
                    mentions=[{"uid": "afk1", "name": "摸鱼君", "raw_id": "raw-afk1"}])
    r = run("msg_check", mention_ctx, "在吗", now=t0 + 10)
    check("afk auto reply", "吃饭去了" in r["text"], str(r))
    r = run("msg_check", mention_ctx, "在吗在吗", now=t0 + 20)
    check("afk reply cooldown", "吃饭去了" not in r["text"])
    run("keywords", C(uid="kw1", name="蹲码君", platform="tg", gk="tg:g1"),
        "添加 兑换码", now=t0)
    r = run("msg_check", C(uid="kw2", name="发码君", platform="tg", gk="tg:g1"),
            "新兑换码来了", now=t0 + 30)
    check("keyword dm action", any(a["type"] == "dm" and a["target_uid"] == "kw1"
                                   for a in r["actions"]), str(r))
    # 投票/测验/骰子
    r = run("vote", C(), "创建 吃什么 火锅|烧烤|寿司", now=t0)
    vm = re.search(r"投票\[(v\d+)\]", r["text"])
    check("vote create", bool(vm), r.get("text", ""))
    vid = vm.group(1) if vm else "v?"
    r = run("vote", C(uid="u2", name="路人"), f"投 {vid} 1", now=t0)
    check("vote cast", "火锅" in r["text"] and "1票" in r["text"])
    r = run("vote", C(platform="tg", gk="tg:g1"), "创建 去哪 海边|山里", now=t0)
    check("tg native poll action", r.get("action", {}).get("type") == "tg_native_poll")
    r = run("vote", C(platform="dc", gk="dc:g1"), "创建 去哪 海边|山里", now=t0)
    check("dc vote buttons", bool(r.get("buttons")))
    r = run("quiz", C(), "创建 原神火神是谁 玛薇卡|芙宁娜|纳西妲 答案1", now=t0)
    qm = re.search(r"测验\[(q\d+)\]", r["text"])
    check("quiz create warn", bool(qm) and "看得到" in r["text"], r.get("text", ""))
    qid = qm.group(1) if qm else "q?"
    r = run("quiz", C(uid="u2", name="路人"), f"答 {qid} 1", now=t0)
    check("quiz answer hidden", "已作答" in r["text"])
    r = run("quiz", C(), f"揭晓 {qid}", now=t0)
    check("quiz reveal", "✅" in r["text"] and "路人" in r["text"], r.get("text", ""))
    r = run("dice", C(), "", now=t0)
    check("dice gif", bool(r.get("image_path")) and os.path.exists(r["image_path"]),
          str(r))
    r = run("dice", C(uid="tgdice", name="骰君TG", platform="tg", gk="tg:g1"), "", now=t0)
    check("tg native dice action", r.get("action", {}).get("type") == "tg_native_dice")
    r = run("dice", C(uid="u9", name="骰君"), "2d6", now=t0)
    check("dice 2d6", "=" in r["text"])
    # 心情当天稳定 + ja
    r1 = run("mood", C(), "", now=t0)
    r2 = run("mood", C(), "", now=t0 + 3600)
    check("mood stable same day", r1["text"].split("心情：")[-1] ==
          r2["text"].split("心情：")[-1], r1["text"] + " // " + r2["text"])
    r = run("mood", C(platform="dc", gk="dc:g1", menu_lang="ja"), "", now=t0)
    check("mood ja", "気分" in r["text"], r.get("text", ""))
    # 地雷: 自愿参加才炸
    r = run("mine", C(), "埋 香菜 30", now=t0)
    mm = re.search(r"地雷\[(m\d+)\]", r["text"])
    check("mine plant", bool(mm), r.get("text", ""))
    mid = mm.group(1) if mm else "m?"
    r = run("msg_check", C(uid="u2", name="路人"), "我想吃香菜", now=t0 + 10)
    check("mine non-player safe", "爆炸" not in r["text"])
    run("mine", C(uid="u2", name="路人"), f"参加 {mid}", now=t0)
    r = run("msg_check", C(uid="u2", name="路人"), "香菜真好吃", now=t0 + 20)
    check("mine boom", "爆炸" in r["text"], str(r))
    # 胶囊: 群里存拒绝/私聊存取
    r = run("capsule", C(), "存 暗号123 秘密内容", now=t0)
    check("capsule group save refuse", "只能私聊" in r["text"])
    dm = C(uid="cap1", name="胶囊君", platform="tg", gk="c2c:cap1", kind="c2c")
    r = run("capsule", dm, "存 暗号123 这是秘密 7", now=t0)
    check("capsule save dm", "已存好" in r["text"], r.get("text", ""))
    r = run("capsule", C(uid="cap2", name="取囊君", platform="dc",
                         gk="c2c:cap2", kind="c2c"), "取 暗号123", now=t0)
    check("capsule take dm", "这是秘密" in r["text"])
    r = run("capsule", C(), "取 暗号123", now=t0)
    check("capsule group take refuse", "只能私聊" in r["text"])
    # 盲答: TG群里答拒绝/私聊答/揭晓默契
    tg_g = C(uid="b1", name="出题君", platform="tg", gk="tg:g9")
    r = run("blind", tg_g, "创建 最喜欢的颜色", now=t0)
    bm = re.search(r"盲答\[(b\d+)\]", r["text"])
    check("blind create", bool(bm), r.get("text", ""))
    bid = bm.group(1) if bm else "b?"
    r = run("blind", C(uid="b2", name="甲", platform="tg", gk="tg:g9"),
            f"答 {bid} 蓝色", now=t0)
    check("blind group answer refuse tg", "私聊" in r["text"])
    run("blind", C(uid="b2", name="甲", platform="tg", gk="c2c:b2", kind="c2c"),
        f"答 {bid} 蓝色", now=t0)
    run("blind", C(uid="b3", name="乙", platform="tg", gk="c2c:b3", kind="c2c"),
        f"答 {bid} 蓝色", now=t0)
    r = run("blind", tg_g, f"揭晓 {bid}", now=t0)
    check("blind reveal match", "默契" in r["text"] and "甲" in r["text"],
          r.get("text", ""))
    # rule_break 跳上限但不绕私密
    r = run("capsule", C(rule_break=True), "存 暗号999 内容", now=t0)
    check("rule_break no privacy bypass", "只能私聊" in r["text"])
    # catalog example 原样可跑
    try:
        catalog = json.load(open(CATALOG, encoding="utf-8"))
    except Exception as e:
        catalog = []
        check("catalog exists", False, str(e))
    check("catalog count>=16", len(catalog) >= 16, str(len(catalog)))
    for entry in catalog:
        ex = entry.get("example", "")
        check(f"catalog fields {entry.get('cmd')}",
              all(entry.get(k) for k in ("cmd", "ja", "en", "tw", "category",
                                         "desc", "desc_ja", "desc_en", "example",
                                         "script", "sub")))
        body = ex.lstrip("/")
        cmd_name, _, arg = body.partition(" ")
        sub = entry["sub"]
        # example 的 cmd 应与条目 cmd 或别名一致
        check(f"example cmd {ex}", cmd_name == entry["cmd"]
              or cmd_name in (entry.get("aliases") or []))
        r = run(sub, C(uid="ex1", name="示例君"), arg.strip(), now=t0)
        check(f"example run {ex}", r.get("ok") and bool(r.get("text")),
              str(r)[:200])
    # 状态文件权限
    mode = os.stat(env["BATCH3_ECON_STATE_PATH"]).st_mode & 0o777
    check("state 0600", mode == 0o600, oct(mode))
    passed = sum(1 for _n, ok, _e in checks if ok)
    print(f"selftest: {passed}/{len(checks)} passed")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if passed == len(checks) else 1

if __name__ == "__main__":
    main()
