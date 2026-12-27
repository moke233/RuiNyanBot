#!/usr/bin/env python3
"""第三批模块B：派对游戏+团本+动物园 batch3_party.py

CLI（同 batch1/batch2，协调者在 dispatch 里映射 cmd -> sub）：
  python3 batch3_party.py <sub> --ctx '<json>' --arg '<参数>'
ctx: platform(qq/tg/dc/wechat), group_key, group_kind(group/c2c), uid, name,
     raw_id, rule_break, mentions[{uid,name,bot,owner,raw_id}], caps, menu_lang
输出一行 JSON {ok,text,image_path?,action?,dm_actions?}；参数错误 ok:false+error，
冷却/上限/状态提示 ok:true+text 大白话。私密信息走 action/dm_actions 双写
（{"type":"dm","targets":[{"uid","raw_id","text"}]}），由桥私聊发送；群文本绝不含秘密。
QQ/微信私聊不了群友：明说降级（机器人出题/公开版/画布），不假装能发牌。

状态 data/batch3/party_state.json（0600，flock+原子写；env BATCH3_PARTY_STATE_PATH
覆盖供自测）。金币走 economy.py adjust、行动力走 batch2_core.py spend_ap 子进程
（产出型耗点：团本出刀1/狩猎开始1/动物园捕捉1，纯娱乐派对游戏不耗）；
env BATCH3_DRY=1 时两者都走本地假账（仅自测）。奖励每日上限递减（200封顶），
rule_break 跳过冷却/上限/行动力。长局（烟花/代号/拆弹/视觉小说/团本）约局才开、
有步时上限；短局一群一局、超时自动结束。

sub 与中文指令映射（协调者接 dispatch，catalog 见 data/batch3/catalog_party.json）：
  say_guess  你说我猜   开局|出题 <词>(主持人私聊)|描述 <话>|猜 <词>|提示|状态|结束
  draw_guess 你画我猜   开局|猜 <词>|提示|状态|结束
  song_guess 猜歌       开局[题数]|猜 <歌名>|提示|跳过|状态|结束
  hanabi     烟花       开局[@人]|加入|开始|提示 <红/数字>|出牌 <序号>|弃牌 <序号>|手牌|状态|结束
  codename   双人代号   开局[@人]|加入|开始|线索 <词> <数>|猜 <编号/词>|过|状态|结束
  bomb       拆弹       开局[@人]|加入|开始|剪线 <序号/颜色>|按钮 点按/按住|符号 <名>|手册|状态|结束
  telepathy  心灵感应   开局[@人]|加入|开始|出 <词>(私聊)|猜 <词>(QQ降级)|状态|结束
  vn         视觉小说   开局[个人][剧名]|投票 <n>|推进|选 <n>|存档|读档|状态|结束
  raid       团本       开团[定时 HH:MM][难度]|报名|开始|攻击|排行|状态|结算
  zoo        动物园     图鉴|捕捉|献祭 <名>[数量]|兑换金币|状态
  hunt       狩猎       开始[组队]|加入|状态|结算
自测：python3 batch3_party.py --selftest
"""
import argparse, fcntl, json, os, random, re, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH3_PARTY_STATE_PATH") or os.path.join(
    BASE, "data", "batch3", "party_state.json")
CORE_STATE = os.environ.get("BATCH3_CORE_STATE_PATH") or os.path.join(
    BASE, "data", "batch2", "core_state.json")
ECON_STATE = os.environ.get("BATCH2_ECON_STATE_PATH") or os.path.join(
    BASE, "data", "batch2", "econ_state.json")
ECONOMY = os.path.join(BASE, "core", "economy.py")
CORE = os.path.join(BASE, "core", "batch2_core.py")
DRY = os.environ.get("BATCH3_DRY") == "1" and bool(os.environ.get("BATCH3_PARTY_STATE_PATH"))
TZ = ZoneInfo("Asia/Shanghai")
DM_PLATFORMS = ("tg", "dc")
DAILY_REWARD_CAP = 200
WEEK_RAID_COIN_CAP = 500


def ok(text, **extra):
    return {"ok": True, "text": text, **extra}


def err(msg):
    return {"ok": False, "error": msg}


def today():
    from datetime import timedelta as _td
    return (datetime.now(TZ) - _td(hours=4)).strftime("%Y-%m-%d")  # 4点日界


def week_key():
    d = datetime.now(TZ).date()
    return (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")


def ja(ctx):
    return str(ctx.get("menu_lang") or "").lower().startswith("ja")


def L(ctx, zh, ja_text):
    return ja_text if ja(ctx) else zh


def parse_ctx(raw):
    try:
        ctx = json.loads(raw) if raw else {}
    except Exception:
        print(json.dumps(err("--ctx 不是合法 JSON。"), ensure_ascii=False)); sys.exit(0)
    if not isinstance(ctx, dict):
        print(json.dumps(err("--ctx 必须是 JSON 对象。"), ensure_ascii=False)); sys.exit(0)
    ctx.setdefault("platform", "qq"); ctx.setdefault("group_key", "default")
    ctx.setdefault("group_kind", "unknown"); ctx.setdefault("uid", "")
    ctx.setdefault("name", "群友"); ctx.setdefault("rule_break", False)
    ctx.setdefault("mentions", []); ctx.setdefault("caps", {})
    ctx["platform"] = {"telegram": "tg", "discord": "dc", "weixin": "wechat"}.get(
        str(ctx["platform"]).lower(), str(ctx["platform"]).lower())
    ctx["uid"] = str(ctx["uid"] or ctx["name"])
    ctx["name"] = str(ctx["name"] or "群友")[:64]
    ctx["group_key"] = str(ctx["group_key"])
    ctx["rule_break"] = bool(ctx["rule_break"])
    if not isinstance(ctx["mentions"], list):
        ctx["mentions"] = []
    if not isinstance(ctx["caps"], dict):
        ctx["caps"] = {}
    return ctx


def gkey(ctx):
    return f"{ctx['platform']}:{ctx['group_key']}"


def me(ctx):
    return {"uid": ctx["uid"], "name": ctx["name"], "raw_id": ctx.get("raw_id")}


def target_of(ctx):
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and not m.get("bot"):
            return {"uid": str(m.get("uid") or m.get("name") or ""),
                    "name": str(m.get("name") or "群友"), "raw_id": m.get("raw_id")}
    return None


def can_dm(ctx):
    caps = ctx.get("caps") or {}
    if caps.get("dm") is True or caps.get("dm_supported") is True:
        return True
    if caps.get("dm") is False or caps.get("dm_supported") is False:
        return False
    return ctx["platform"] in DM_PLATFORMS


def with_dm(result, targets):
    """targets: [(player, text)]。action 与 dm_actions 双写，兼容两种桥集成方式。"""
    if not targets:
        return result
    act = {"type": "dm", "targets": [
        {"uid": p["uid"], "raw_id": p.get("raw_id"), "text": t} for p, t in targets]}
    result = dict(result)
    result["action"] = act
    result["dm_actions"] = [act]
    return result


def norm(s):
    return re.sub(r"[\s，。！？、,.!?·・\-_《》「」『』\"'：:；;（）()]+", "", str(s or "")).lower()


# ------------------------------------------------------------------ state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
    except Exception:
        print(json.dumps(err("派对游戏状态文件损坏，暂时玩不了，请联系主人处理。"),
                         ensure_ascii=False)); sys.exit(0)
    return s if isinstance(s, dict) else {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
    os.chmod(tmp, 0o600); os.replace(tmp, STATE_PATH); os.chmod(STATE_PATH, 0o600)


def sess_of(state, kind, ctx):
    s = state.setdefault("games", {}).setdefault(kind, {}).get(gkey(ctx))
    if s and time.time() > s.get("expires", 0):
        state["games"][kind].pop(gkey(ctx), None)
        return None
    return s


def set_sess(state, kind, ctx, sess, ttl):
    sess["expires"] = time.time() + ttl
    sess.setdefault("started", time.time())
    state.setdefault("games", {}).setdefault(kind, {})[gkey(ctx)] = sess
    return sess


def del_sess(state, kind, ctx):
    state.setdefault("games", {}).setdefault(kind, {}).pop(gkey(ctx), None)


def find_sess_by_uid(state, kind, uid):
    """私聊指令按 uid 找所在对局（主持人出题/心灵感应出词）。返回 (gkey, sess)。"""
    for gk, s in (state.get("games", {}).get(kind) or {}).items():
        if time.time() > s.get("expires", 0):
            continue
        players = s.get("players") or []
        if s.get("host", {}).get("uid") == uid or any(p["uid"] == uid for p in players):
            return gk, s
    return None, None


def user_of(state, ctx):
    u = state.setdefault("users", {}).setdefault(ctx["uid"], {})
    u["name"] = ctx["name"]
    u.setdefault("zoo", {}); u.setdefault("essence", 0)
    u.setdefault("econ_sacrificed", {}); u.setdefault("vn_personal", None)
    u.setdefault("vn_endings", []); u.setdefault("hunt", None)
    if u.get("daily", {}).get("date") != today():
        u["daily"] = {"date": today(), "reward_got": 0, "captures": 0,
                      "raid_hits": 0, "hunt_settles": 0}
    if u.get("weekly", {}).get("week") != week_key():
        u["weekly"] = {"week": week_key(), "raid_coins": 0}
    return u


def cooldown_left(state, ctx, kind, seconds):
    if ctx["rule_break"]:
        return 0
    last = state.setdefault("cooldowns", {}).get(f"{kind}|{gkey(ctx)}|{ctx['uid']}", 0)
    remain = seconds - (time.time() - last)
    return int(remain) + 1 if remain > 0 else 0


def stamp_cooldown(state, ctx, kind):
    state.setdefault("cooldowns", {})[f"{kind}|{gkey(ctx)}|{ctx['uid']}"] = time.time()


# ------------------------------------------------------------------ 金币/行动力
def adjust_coins(state, player, delta, rule_break=False):
    if delta == 0:
        return True, ""
    if DRY:
        bal = state.setdefault("dry_balances", {})
        bal[player["uid"]] = bal.get(player["uid"], 1000) + delta
        return True, ""
    cmd = [sys.executable, ECONOMY, "adjust", "--name", player.get("name", "群友"),
           "--uid", player["uid"], "--delta", str(int(delta))]
    if rule_break and delta < 0:
        cmd.append("--allow-negative")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        res = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except Exception:
        return False, "金币系统暂时没响应"
    if res.get("ok"):
        return True, ""
    return False, res.get("error") or res.get("text") or "金币系统出错"


def award(state, ctx, player, base):
    """每日奖励上限递减：<100全额，<160半额，<200四分之一，满200不再发。
    rule_break 且是本人时跳过上限。返回 (实得, 说明)。"""
    if base <= 0:
        return 0, ""
    u = user_of(state, {"uid": player["uid"], "name": player.get("name", "群友")})
    rb = ctx["rule_break"] and player["uid"] == ctx["uid"]
    if rb:
        amount, note = base, ""
    else:
        got = u["daily"]["reward_got"]
        if got >= DAILY_REWARD_CAP:
            return 0, "（今日派对奖励已达上限，明天再来）"
        mult = 1.0 if got < 100 else 0.5 if got < 160 else 0.25
        amount = min(max(1, int(base * mult)), DAILY_REWARD_CAP - got)
        note = "" if mult == 1.0 else f"（今日奖励递减，实得{amount}）"
    okc, e = adjust_coins(state, player, amount, rule_break=rb)
    if not okc:
        return 0, f"（金币发放失败：{e}）"
    u["daily"]["reward_got"] += amount
    return amount, note


def spend_ap(state, ctx, cost, purpose):
    """共享行动力池：调 batch2_core spend_ap。返回 (ok, 说明文案)。"""
    if cost <= 0:
        return True, ""
    if DRY:
        rec = state.setdefault("dry_ap", {})
        used = rec.get(ctx["uid"], 0)
        if not ctx["rule_break"] and used + cost > 10:
            return False, f"行动力不够了：{purpose}要{cost}点，今天只剩{10 - used}/10点，明天再来产出吧。"
        rec[ctx["uid"]] = used + cost
        return True, f"（行动力-{cost}，剩{max(0, 10 - used - cost)}/10）"
    try:
        proc = subprocess.run(
            [sys.executable, CORE, "spend_ap", "--ctx",
             json.dumps(ctx, ensure_ascii=False), "--arg", f"{cost} {purpose}"],
            capture_output=True, text=True, timeout=15)
        res = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except Exception:
        return False, "行动力系统暂时没响应，稍后再试。"
    if res.get("ok"):
        return True, f"（{res.get('text', '')}）" if res.get("text") else ""
    return False, res.get("text") or res.get("error") or "行动力不够了。"


def settle_scores(state, ctx, scores, bases=(60, 40, 25)):
    """scores: {uid:{name,pts}} -> 排行+奖励文案行。"""
    ranked = sorted(scores.items(), key=lambda kv: -kv[1]["pts"])
    lines = []
    for i, (uid, v) in enumerate(ranked[:3]):
        if v["pts"] <= 0:
            continue
        got, note = award(state, ctx, {"uid": uid, "name": v["name"]},
                          bases[i] if i < len(bases) else 10)
        lines.append(f"{i + 1}. {v['name']} {v['pts']}分，奖励{got}金币{note}")
    return lines or ["还没人得分。"]


def add_score(sess, player, pts):
    rec = sess.setdefault("scores", {}).setdefault(
        player["uid"], {"name": player["name"], "pts": 0})
    rec["name"] = player["name"]; rec["pts"] += pts
    return rec["pts"]


# ------------------------------------------------------------------ 你说我猜
# 词库：(词, 类别, 线索1, 线索2, 线索3) 本地原创线索
SAY_WORDS = [
    ("冰箱", "家电", "厨房里的大个子", "里面常年冬天", "剩菜的避难所"),
    ("月亮", "天文", "晚上才上班", "形状天天变", "潮汐跟它有关"),
    ("吉他", "乐器", "抱着弹的", "六根弦", "民谣歌手标配"),
    ("企鹅", "动物", "穿燕尾服的鸟", "不会飞但会游泳", "南极居民"),
    ("雨伞", "日用品", "下雨天撑开", "晴天收起来", "骨架加布面"),
    ("图书馆", "场所", "要保持安静", "借了要还", "书的宿舍"),
    ("火锅", "食物", "一群人围着涮", "越煮越热闹", "毛肚七上八下"),
    ("地铁", "交通", "在地下跑", "刷卡进站", "早高峰挤成沙丁鱼"),
    ("风筝", "玩具", "春天放上天", "手里拽着线", "怕没风"),
    ("牙刷", "日用品", "早晚各用一次", "配牙膏", "三个月要换"),
    ("瀑布", "自然", "水从高处跳下来", "声音很大", "李白写过它"),
    ("照相机", "电子产品", "咔嚓一声", "留住瞬间", "镜头是眼睛"),
    ("西瓜", "水果", "夏天的主角", "敲一敲听声音", "籽很多"),
    ("雪人", "冬日造物", "胡萝卜当鼻子", "太阳出来就化", "堆出来的人形"),
    ("键盘", "电子产品", "敲敲打打", "字母排排坐", "程序员的武器"),
    ("彩虹", "自然", "雨后出现", "七种颜色", "桥的形状"),
    ("饺子", "食物", "过年包的", "皮包着馅", "蘸醋吃"),
    ("灯塔", "建筑", "海边站岗", "夜里发光", "给船指路"),
    ("熊猫", "动物", "黑白配色", "爱吃竹子", "国宝"),
    ("电梯", "设施", "上下移动的房间", "按按钮等它来", "停电就爬楼"),
    ("气球", "玩具", "吹大了飘", "怕针扎", "生日派对常见"),
    ("沙漠", "自然", "到处是沙", "骆驼的家", "绿洲是希望"),
    ("钢琴", "乐器", "黑白键", "八十八个键", "坐着弹"),
    ("口罩", "日用品", "戴在脸上", "两根挂耳绳", "防尘防飞沫"),
    ("火山", "自然", "会喷发", "岩浆流出来", "山顶冒烟"),
    ("书包", "日用品", "学生背的", "装课本", "双肩带"),
    ("冰淇淋", "食物", "夏天解暑", "化得很快", "甜筒装着"),
    ("望远镜", "工具", "看远处", "天文爱好者用", "两个筒"),
    ("蜘蛛网", "自然造物", "黏黏的", "八条腿织的", "清晨挂露珠"),
    ("闹钟", "日用品", "叫人起床", "最讨厌的声音", "有贪睡按钮"),
    ("长城", "建筑", "很长很长", "在山脊上蜿蜒", "烽火台一座座"),
    ("珍珠", "宝物", "贝壳里长出来", "圆润有光泽", "项链材料"),
    ("滑板", "运动器材", "脚踩着滑", "四个小轮子", "能做招式"),
    ("蜂蜜", "食物", "蜜蜂酿的", "甜得粘牙", "配柠檬水"),
    ("影子", "现象", "光越强它越黑", "永远跟着你", "踩不到"),
    ("回声", "现象", "山谷里喊话", "它会回答你", "声音反弹"),
    ("邮票", "收藏品", "贴在信封角", "小小一张有面值", "集邮爱好者"),
    ("帐篷", "户外用品", "露营住的", "撑起来是小屋", "防风防雨"),
    ("算盘", "工具", "老式计算器", "珠子拨来拨去", "噼里啪啦响"),
    ("萤火虫", "昆虫", "夏夜发光", "尾巴是小灯笼", "田野里飞"),
]
SAY_TTL = 30 * 60
SAY_MAX_ROUNDS = 10


def _say_new_bot_round(sess):
    word = random.choice([w for w in SAY_WORDS if w[0] not in sess.get("used", [])]
                         or SAY_WORDS)
    sess["used"].append(word[0])
    sess["word"] = word[0]; sess["clues"] = list(word[1:])
    sess["clue_idx"] = 1; sess["phase"] = "guessing"; sess["descriptions"] = []
    sess["round_at"] = time.time()
    return word


def _say_clue_text(sess):
    shown = sess["clues"][:sess["clue_idx"]]
    return "；".join(f"线索{i + 1}：{c}" for i, c in enumerate(shown))


def cmd_say_guess(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    # 主持人私聊出题（c2c 时按 uid 找局）
    if head == "出题":
        if ctx.get("group_kind") != "c2c" and can_dm(ctx):
            return ok("🤫 出题要在私聊里发我，别在群里说出来呀：私聊发「/你说我猜 出题 <词>」。")
        gk, sess = find_sess_by_uid(state, "say_guess", ctx["uid"])
        if not sess or sess.get("host", {}).get("uid") != ctx["uid"]:
            return ok("🎤 你现在不是哪一局的主持人。先在群里 /你说我猜 开局。")
        if sess["phase"] != "wait_word":
            return ok("🎤 这一轮已经在猜了，等猜中或结束再出下一题。")
        word = rest or head and ""
        if not word or len(word) > 12:
            return err("出题用法：私聊发 /你说我猜 出题 <词>（12字以内）。")
        sess["word"] = word; sess["clues"] = []; sess["clue_idx"] = 0
        sess["phase"] = "guessing"; sess["descriptions"] = []
        sess["round_at"] = time.time()
        return ok(f"🎤 题目「{word}」收好了！回群里用 /你说我猜 描述 <你的描述> 给大家描述，"
                  f"别直接说出题目里的字。群友 /你说我猜 猜 <词> 抢答。")
    sess = sess_of(state, "say_guess", ctx)
    if head == "开局" or (not arg and not sess):
        if sess:
            return ok(f"🎤 已经有一局你说我猜了（主持人 {sess['host']['name']}，"
                      f"第{sess['round']}轮）。/你说我猜 状态 看进度。")
        sess = {"host": me(ctx), "scores": {}, "round": 1, "used": [],
                "word": None, "clues": [], "clue_idx": 0, "descriptions": []}
        set_sess(state, "say_guess", ctx, sess, SAY_TTL)
        if can_dm(ctx):
            sess["phase"] = "wait_word"
            return with_dm(ok(L(ctx,
                f"🎤 你说我猜开局！主持人 {ctx['name']}，我私聊你出题方法了。"
                f"群友等主持人描述后 /你说我猜 猜 <词> 抢答，首答对的人当下一任主持人，"
                f"最多{SAY_MAX_ROUNDS}轮。",
                f"🎤 言葉当てクイズ開始！司会は {ctx['name']} さん。出題方法をDMしました。"
                f"みんなは /你说我猜 猜 <言葉> で答えてね。")),
                [(me(ctx), "🎤 你是主持人：私聊发我「/你说我猜 出题 <词>」定题目，"
                           "然后回群里 /你说我猜 描述 <描述> 描述给大家猜（别说出题目里的字）。")])
        word = _say_new_bot_round(sess)
        return ok(L(ctx,
            f"🎤 你说我猜开局！这边私聊不了主持人收词，降级为机器人出题（明说一下）："
            f"我出题给线索，{ctx['name']} 当主持人负责 /你说我猜 提示 放线索。"
            f"第1轮：{_say_clue_text(sess)}。群友 /你说我猜 猜 <词> 抢答，"
            f"首答对的人当下一任主持人。",
            f"🎤 言葉当て開始！こちらではDMで出題できないので、ボットが出題します。"
            f"ヒント：{_say_clue_text(sess)}"))
    if not sess:
        return ok("🎤 还没开局。/你说我猜 开局。")
    if head in ("状态", ""):
        ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
        score_txt = "、".join(f"{v['name']} {v['pts']}分" for _u, v in ranked[:5]) or "还没人得分"
        phase = {"wait_word": "等主持人出题", "guessing": "抢答中"}.get(sess["phase"], sess["phase"])
        extra = f"\n{_say_clue_text(sess)}" if sess["clues"] else ""
        desc = ("\n主持人描述：" + "；".join(sess["descriptions"][-3:])) if sess["descriptions"] else ""
        return ok(f"🎤 你说我猜第{sess['round']}轮，主持人 {sess['host']['name']}，{phase}。{extra}{desc}\n得分：{score_txt}")
    if head in ("结束", "认输"):
        del_sess(state, "say_guess", ctx)
        reveal = f"本轮答案是「{sess['word']}」。" if sess.get("word") else ""
        return ok("🎤 你说我猜结束。" + reveal + "\n" +
                  "\n".join(settle_scores(state, ctx, sess["scores"])))
    if head == "描述":
        if sess["host"]["uid"] != ctx["uid"]:
            return ok(f"🎤 只有主持人 {sess['host']['name']} 能描述，你负责猜。")
        if sess["phase"] != "guessing":
            return ok("🎤 还没出题呢，先私聊我 /你说我猜 出题 <词>。")
        if not rest:
            return err("描述用法：/你说我猜 描述 <你的描述>。")
        if sess.get("word") and any(ch in rest for ch in sess["word"]):
            return ok("🤫 描述里混进了题目里的字，换个说法，别泄题。")
        sess["descriptions"].append(rest[:80])
        return ok(f"🎤 主持人 {ctx['name']} 描述：「{rest[:80]}」\n群友 /你说我猜 猜 <词> 抢答！")
    if head == "提示":
        if sess["phase"] != "guessing":
            return ok("🎤 还没开始猜呢。")
        if sess["clues"] and sess["clue_idx"] < len(sess["clues"]):
            sess["clue_idx"] += 1
            return ok(f"💡 {_say_clue_text(sess)}")
        if sess["clues"]:
            return ok(f"💡 线索放完了：{_say_clue_text(sess)}。答案{len(sess['word'])}个字。")
        return ok(f"🎤 主持人出题版没有机器人线索，喊 {sess['host']['name']} 再描述一句吧。"
                  f"（答案{len(sess.get('word') or '')}个字）")
    guess = rest if head == "猜" else arg
    if head not in ("猜",) and len(arg) > 12:
        return err("你说我猜用法：/你说我猜 开局|描述 <话>|猜 <词>|提示|状态|结束。")
    if sess["phase"] != "guessing":
        return ok("🎤 还在等主持人出题，稍等一下。")
    if ctx["uid"] == sess["host"]["uid"]:
        return ok("🎤 主持人不能自己猜，描述给大家听吧。")
    left = cooldown_left(state, ctx, "say_guess", 3)
    if left:
        return ok(f"⏳ 猜太快了，{left}秒后再猜。")
    stamp_cooldown(state, ctx, "say_guess")
    if norm(guess) != norm(sess["word"]):
        return ok(f"❌ {ctx['name']} 猜「{guess}」，不对。")
    # 答对：猜者+10，主持人+5（描述得好），猜者成下任主持
    add_score(sess, me(ctx), 10)
    add_score(sess, sess["host"], 5)
    old_host, answer = sess["host"], sess["word"]
    sess["host"] = me(ctx)
    if sess["round"] >= SAY_MAX_ROUNDS:
        del_sess(state, "say_guess", ctx)
        return ok(f"🎉 {ctx['name']} 答对了，就是「{answer}」！{SAY_MAX_ROUNDS}轮打满，结算：\n" +
                  "\n".join(settle_scores(state, ctx, sess["scores"])))
    sess["round"] += 1
    if can_dm(ctx):
        sess["phase"] = "wait_word"; sess["word"] = None
        sess["clues"] = []; sess["descriptions"] = []
        return with_dm(ok(f"🎉 {ctx['name']} 首答对，就是「{answer}」！+10分，"
                          f"主持人 {old_host['name']} +5分。\n"
                          f"第{sess['round']}轮主持人换 {ctx['name']}，我私聊你出题方法了。"),
                       [(me(ctx), "🎤 你是新主持人：私聊发我「/你说我猜 出题 <词>」定题目，"
                                  "然后回群里 /你说我猜 描述 <描述>。")])
    _say_new_bot_round(sess)
    return ok(f"🎉 {ctx['name']} 首答对，就是「{answer}」！+10分，主持人 {old_host['name']} +5分。\n"
              f"第{sess['round']}轮主持人换 {ctx['name']}（机器人出题降级版，"
              f"你负责 /你说我猜 提示 放线索）。{_say_clue_text(sess)}")


# ------------------------------------------------------------------ 你画我猜
# (词, 类别, 作画提示, 画布层级[emoji/符号画，QQ降级逐层放])
DRAW_WORDS = [
    ("太阳", "自然", "圆圈加放射线", ["☀️", "🟡➕〰️放射线", "🌞 笑脸在天上"]),
    ("小猫", "动物", "圆脸三角耳胡须", ["🐱", "⭕➕△△耳朵", "🐈 长尾巴爱睡觉"]),
    ("房子", "建筑", "方块加三角屋顶", ["🏠", "⬜➕🔺屋顶", "🚪🪟 门和窗"]),
    ("飞机", "交通", "长身体两边翅膀", ["✈️", "➖➕🪽🪽", "☁️ 在云里飞"]),
    ("苹果", "食物", "圆的带个把儿", ["🍎", "⭕➕🌿叶子", "红红的脆甜"]),
    ("雨伞", "日用品", "半圆加弯钩柄", ["☂️", "🌂 弯钩手柄", "🌧️ 下雨撑它"]),
    ("大树", "植物", "粗干加蓬松树冠", ["🌳", "🟫竖线➕🟢大圆", "🍎 树上结果子"]),
    ("鱼", "动物", "椭圆加三角尾", ["🐟", "⬭➕🔺尾巴", "💧 在水里游"]),
    ("汽车", "交通", "长方块加两个轮子", ["🚗", "⬜➕⚫⚫轮子", "🛣️ 在路上跑"]),
    ("月亮", "天文", "弯弯的镰刀", ["🌙", "🌜 弯钩形", "⭐ 旁边有星星"]),
    ("花朵", "植物", "花瓣围着花心", ["🌸", "🌼 五片花瓣", "🐝 蜜蜂来采蜜"]),
    ("雪人", "冬日", "两个圆叠起来", ["⛄", "⚪⚪➕🥕鼻子", "🧣 围着围巾"]),
    ("吉他", "乐器", "葫芦身长脖子", ["🎸", "🎵 六根弦", "🎤 抱着弹唱"]),
    ("蛋糕", "食物", "层层叠加插蜡烛", ["🎂", "🕯️ 蜡烛在顶上", "🎉 生日吃它"]),
    ("蝴蝶", "昆虫", "两对大翅膀", ["🦋", "🪽🪽 对称翅膀", "🌷 在花丛飞"]),
    ("火车", "交通", "一节节车厢", ["🚂", "🚃🚃🚃 长长一串", "🛤️ 沿轨道跑"]),
    ("眼镜", "日用品", "两个圈中间连着", ["👓", "⭕➖⭕", "👀 戴在眼睛上"]),
    ("气球", "玩具", "圆的下面拴线", ["🎈", "⭕➕〰️线", "🎉 派对飘着"]),
    ("螃蟹", "动物", "横着走大钳子", ["🦀", "🦞 两个大钳", "🏖️ 海边横行"]),
    ("钥匙", "工具", "圆环加齿", ["🔑", "⭕➖🦷齿", "🚪 开门用它"]),
    ("冰淇淋", "食物", "球球坐在脆筒上", ["🍦", "⚪➕🔻脆筒", "☀️ 夏天化得快"]),
    ("蜘蛛", "昆虫", "圆肚子八条腿", ["🕷️", "⚫➕八条腿", "🕸️ 织网抓虫"]),
    ("灯泡", "日用品", "圆头螺纹底", ["💡", "⭕➕螺纹", "✨ 亮了有主意"]),
    ("帆船", "交通", "船身加三角帆", ["⛵", "🔺帆➕船身", "🌊 海上航行"]),
    ("蘑菇", "植物", "伞盖加粗柄", ["🍄", "🌂伞盖➕柄", "🌧️ 雨后冒出来"]),
    ("足球", "运动", "圆球黑白格", ["⚽", "⭕黑白五边形", "🥅 踢进球门"]),
    ("蜜蜂", "昆虫", "黄黑条纹小翅膀", ["🐝", "🟡⚫条纹", "🍯 酿蜂蜜"]),
    ("城堡", "建筑", "塔楼加尖顶", ["🏰", "🗼🗼 双塔", "👑 国王住里面"]),
    ("西瓜", "水果", "大圆绿皮红瓤", ["🍉", "🟢皮🔴瓤", "☀️ 夏天切着吃"]),
    ("火箭", "交通", "尖头筒身喷火", ["🚀", "🔺➕筒身➕🔥", "🌌 飞向太空"]),
]
DRAW_TTL = 30 * 60
DRAW_MAX_ROUNDS = 8


def _draw_new_round(sess):
    w = random.choice([x for x in DRAW_WORDS if x[0] not in sess.get("used", [])]
                      or DRAW_WORDS)
    sess["used"].append(w[0])
    sess["word"], sess["category"] = w[0], w[1]
    sess["draw_hint"], sess["canvas"] = w[2], list(w[3])
    sess["canvas_idx"] = 0
    return w


def cmd_draw_guess(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    sess = sess_of(state, "draw_guess", ctx)
    if head == "开局" or (not arg and not sess):
        if sess:
            return ok(f"🎨 已经有一局你画我猜了（画手 {sess['host']['name']}，第{sess['round']}轮）。")
        sess = {"host": me(ctx), "scores": {}, "round": 1, "used": []}
        set_sess(state, "draw_guess", ctx, sess, DRAW_TTL)
        _draw_new_round(sess)
        if can_dm(ctx):
            return with_dm(ok(L(ctx,
                f"🎨 你画我猜开局！画手 {ctx['name']}，题目和作画提示私聊你了，"
                f"画好发图到群里（手绘拍照/画图软件都行），群友 /你画我猜 猜 <词> 抢答，"
                f"首答对的人当下一任画手，最多{DRAW_MAX_ROUNDS}轮。",
                f"🎨 お絵描きクイズ開始！描く人は {ctx['name']} さん。お題をDMしました。")),
                [(me(ctx), f"🎨 你的题目是「{sess['word']}」（{sess['category']}）。"
                           f"作画提示：{sess['draw_hint']}。画好把图发到群里，别写字泄题。")])
        sess["canvas_idx"] = 1
        return ok(L(ctx,
            f"🎨 你画我猜开局！这边私聊不了画手发词，降级为机器人画布版（明说一下）："
            f"我逐层放画布线索，{ctx['name']} 当主持人 /你画我猜 提示 放下一层。"
            f"类别：{sess['category']}。画布：{sess['canvas'][0]}。群友 /你画我猜 猜 <词>。",
            f"🎨 お絵描きクイズ開始！こちらではDMできないので、ボットのキャンバス版です。"
            f"カテゴリ：{sess['category']}、キャンバス：{sess['canvas'][0]}"))
    if not sess:
        return ok("🎨 还没开局。/你画我猜 开局。")
    if head in ("状态", ""):
        ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
        score_txt = "、".join(f"{v['name']} {v['pts']}分" for _u, v in ranked[:5]) or "还没人得分"
        canvas = " ".join(sess["canvas"][:sess["canvas_idx"]]) if sess["canvas_idx"] else "（等画手发图）"
        return ok(f"🎨 你画我猜第{sess['round']}轮，画手 {sess['host']['name']}，类别 {sess['category']}。\n"
                  f"画布：{canvas}\n得分：{score_txt}")
    if head in ("结束", "认输"):
        del_sess(state, "draw_guess", ctx)
        return ok(f"🎨 你画我猜结束，本轮答案是「{sess['word']}」。\n" +
                  "\n".join(settle_scores(state, ctx, sess["scores"])))
    if head == "提示":
        if sess["canvas_idx"] < len(sess["canvas"]):
            sess["canvas_idx"] += 1
            return ok(f"💡 画布：{' '.join(sess['canvas'][:sess['canvas_idx']])}"
                      f"（类别 {sess['category']}，答案{len(sess['word'])}个字）")
        return ok(f"💡 画布放完了：{' '.join(sess['canvas'])}。答案{len(sess['word'])}个字。")
    guess = rest if head == "猜" else arg
    if head not in ("猜",) and len(arg) > 12:
        return err("你画我猜用法：/你画我猜 开局|猜 <词>|提示|状态|结束。")
    if ctx["uid"] == sess["host"]["uid"] and can_dm(ctx):
        return ok("🎨 画手不能自己猜，画给大家看吧。")
    left = cooldown_left(state, ctx, "draw_guess", 3)
    if left:
        return ok(f"⏳ 猜太快了，{left}秒后再猜。")
    stamp_cooldown(state, ctx, "draw_guess")
    if norm(guess) != norm(sess["word"]):
        return ok(f"❌ {ctx['name']} 猜「{guess}」，不对。")
    add_score(sess, me(ctx), 10)
    add_score(sess, sess["host"], 5)
    old_host, answer = sess["host"], sess["word"]
    sess["host"] = me(ctx)
    if sess["round"] >= DRAW_MAX_ROUNDS:
        del_sess(state, "draw_guess", ctx)
        return ok(f"🎉 {ctx['name']} 猜对了，就是「{answer}」！{DRAW_MAX_ROUNDS}轮打满，结算：\n" +
                  "\n".join(settle_scores(state, ctx, sess["scores"])))
    sess["round"] += 1
    _draw_new_round(sess)
    if can_dm(ctx):
        return with_dm(ok(f"🎉 {ctx['name']} 猜对了，就是「{answer}」！+10分，画手 {old_host['name']} +5分。\n"
                          f"第{sess['round']}轮画手换 {ctx['name']}，题目私聊你了，画好发图。"),
                       [(me(ctx), f"🎨 你的题目是「{sess['word']}」（{sess['category']}）。"
                                  f"作画提示：{sess['draw_hint']}。")])
    sess["canvas_idx"] = 1
    return ok(f"🎉 {ctx['name']} 猜对了，就是「{answer}」！+10分，主持人 {old_host['name']} +5分。\n"
              f"第{sess['round']}轮主持人换 {ctx['name']}（机器人画布降级版）。"
              f"类别：{sess['category']}。画布：{sess['canvas'][0]}")


# ------------------------------------------------------------------ 猜歌
# 题库：歌名 + 原创描述/旋律走向描述（不放版权音频、不抄歌词原文）
SONGS = [
    ("小星星", "儿歌", "一闪一闪的夜空小灯", "旋律：do do sol sol la la sol，简单重复", "英文原名 Twinkle Twinkle"),
    ("两只老虎", "儿歌", "两只没耳朵没尾巴的动物跑得快", "旋律：do re mi do 反复两遍", "法国民谣改编"),
    ("生日快乐", "庆祝歌", "吹蜡烛前全场合唱的那首", "旋律：sol sol la sol do si 起头", "全世界都在唱"),
    ("茉莉花", "民歌", "一朵香香的小白花", "旋律婉转，五声音阶，江苏民歌", "曾在奥运会开幕式响起"),
    ("送别", "学堂乐歌", "长亭外古道边，朋友要远行", "旋律舒缓，李叔同填词", "毕业季常唱"),
    ("康定情歌", "民歌", "跑马溜溜的山上", "旋律明快，四川康定民歌", "唱的是张家大姐李家大哥"),
    ("月亮代表我的心", "情歌", "你问我爱你有多深", "旋律温柔，邓丽君经典", "情人节必点"),
    ("晴天", "流行", "故事的小黄花，校园青春回忆", "周杰伦作曲，前奏吉他扫弦", "刮风这天我试过握着你手"),
    ("七里香", "流行", "窗外的麻雀在电线杆上多嘴", "周杰伦，夏日感编曲", "歌名是一种植物"),
    ("夜曲", "流行", "为你弹奏肖邦的这首", "周杰伦，钢琴加说唱", "纪念逝去的爱情"),
    ("青花瓷", "流行", "天青色等烟雨", "周杰伦中国风，方文山词", "素胚勾勒出青花"),
    ("海阔天空", "摇滚", "粤语摇滚，不再犹豫", "Beyond 乐队，黄家驹作品", "原谅我这一生不羁放纵爱自由"),
    ("光辉岁月", "摇滚", "粤语，致敬曼德拉", "Beyond，钟声响起归家的讯号", "一生经过彷徨的挣扎"),
    ("童年", "民谣", "池塘边的榕树上，知了叫着夏天", "罗大佑，轻快吉他", "总是要等到睡觉前才知道功课只做了一点点"),
    ("外婆的澎湖湾", "民谣", "晚风轻拂澎湖湾，白浪逐沙滩", "潘安邦，台湾民谣风", "阳光沙滩海浪仙人掌"),
    ("千千阙歌", "粤语流行", "徐徐回望曾属于彼此的晚上", "陈慧娴，告别场合常唱", "改编自日本歌曲"),
    ("朋友", "流行", "这些年一个人，风也过雨也走", "周华健，聚会大合唱", "朋友一生一起走"),
    ("后来", "流行", "后来我总算学会了如何去爱", "刘若英，遗憾情歌", "栀子花白花瓣落在我蓝色百褶裙上"),
    ("小幸运", "流行", "我听见雨滴落在青青草地", "田馥甄，电影少女时代主题曲", "原来你是我最想留住的幸运"),
    ("成都", "民谣", "让我掉下眼泪的不止昨夜的酒", "赵雷，玉林路小酒馆", "和我在成都的街头走一走"),
    ("起风了", "流行", "这一路上走走停停，顺着少年漂流的痕迹", "买辣椒也用券，改编自日语歌", "我曾难自拔于世界之大"),
    ("孤勇者", "流行", "都是勇敢的，你额头的伤口", "陈奕迅，小学生接头暗号", "爱你孤身走暗巷"),
    ("大鱼", "国风", "海浪无声将夜幕深深淹没", "周深，动画电影主题曲", "看你飞远去看你离我而去"),
    ("如愿", "流行", "你是遥遥的路，山野大雾里的灯", "王菲，电影我和我的父辈主题曲", "愿不枉啊愿勇往"),
]
SONG_TTL = 20 * 60


def _song_question(sess):
    title, kind, desc, melody, _hint = SONGS[sess["order"][sess["idx"]]]
    return (f"🎵 第{sess['idx'] + 1}/{sess['total']}题（{kind}）：{desc}\n"
            f"{melody}\n/猜歌 猜 <歌名> 抢答，/猜歌 提示 要更多线索。")


def cmd_song_guess(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    sess = sess_of(state, "song_guess", ctx)
    if head == "开局" or (not arg and not sess):
        if sess:
            return ok("🎵 已经有一局猜歌了。\n" + _song_question(sess))
        m = re.search(r"\d+", arg)
        total = max(3, min(10, int(m.group(0)) if m else 5))
        order = random.sample(range(len(SONGS)), total)
        sess = {"order": order, "idx": 0, "total": total, "scores": {},
                "hint_used": False, "host": me(ctx)}
        set_sess(state, "song_guess", ctx, sess, SONG_TTL)
        return ok(L(ctx, "🎵 猜歌开局！本地题库文字描述版（不放音频片段，靠描述和旋律走向猜）。\n",
                    "🎵 曲当てクイズ開始！説明文から曲名を当ててね。\n") + _song_question(sess))
    if not sess:
        return ok("🎵 还没开局。/猜歌 开局。")
    if head in ("状态", ""):
        ranked = sorted(sess["scores"].items(), key=lambda kv: -kv[1]["pts"])
        score_txt = "、".join(f"{v['name']} {v['pts']}分" for _u, v in ranked[:5]) or "还没人得分"
        return ok(_song_question(sess) + f"\n得分：{score_txt}")
    if head in ("结束", "认输"):
        del_sess(state, "song_guess", ctx)
        return ok("🎵 猜歌结束，结算：\n" + "\n".join(settle_scores(state, ctx, sess["scores"])))
    title = SONGS[sess["order"][sess["idx"]]][0]
    if head == "提示":
        hint = SONGS[sess["order"][sess["idx"]]][4]
        sess["hint_used"] = True
        return ok(f"💡 提示：{hint}。歌名{len(title)}个字，首字「{title[0]}」。（用了提示这题分减半）")
    if head in ("跳过", "下一题"):
        sess["idx"] += 1; sess["hint_used"] = False
        if sess["idx"] >= sess["total"]:
            del_sess(state, "song_guess", ctx)
            return ok(f"🎵 上一题是「{title}」，题答完了，结算：\n" +
                      "\n".join(settle_scores(state, ctx, sess["scores"])))
        return ok(f"⏭️ 上一题是「{title}」。\n" + _song_question(sess))
    guess = rest if head == "猜" else arg
    if head not in ("猜",) and len(arg) > 20:
        return err("猜歌用法：/猜歌 开局[题数]|猜 <歌名>|提示|跳过|状态|结束。")
    left = cooldown_left(state, ctx, "song_guess", 3)
    if left:
        return ok(f"⏳ 猜太快了，{left}秒后再猜。")
    stamp_cooldown(state, ctx, "song_guess")
    if norm(guess) != norm(title):
        return ok(f"❌ {ctx['name']} 猜「{guess}」，不对。")
    pts = 5 if sess["hint_used"] else 10
    add_score(sess, me(ctx), pts)
    sess["idx"] += 1; sess["hint_used"] = False
    if sess["idx"] >= sess["total"]:
        del_sess(state, "song_guess", ctx)
        return ok(f"🎉 {ctx['name']} 猜对了，就是「{title}」+{pts}分！题答完了，结算：\n" +
                  "\n".join(settle_scores(state, ctx, sess["scores"])))
    return ok(f"🎉 {ctx['name']} 猜对了，就是「{title}」+{pts}分！\n" + _song_question(sess))


# ------------------------------------------------------------------ 双人协作通用
DUO_TTL = 2 * 3600  # 长局约局才开，2小时步时上限


def _duo_lobby(state, ctx, kind, name_zh, name_ja, min_p=2, max_p=2):
    """处理 开局[@人]/加入 大厅。返回 (sess, result)。"""
    sess = sess_of(state, kind, ctx)
    if sess and sess.get("phase") != "lobby":
        return sess, ok(f"🎲 已经有一局{name_zh}在打了。/{name_zh} 状态 看进度，/{name_zh} 结束 散局。")
    if not sess:
        sess = {"phase": "lobby", "host": me(ctx), "players": [me(ctx)], "steps": 0}
        set_sess(state, kind, ctx, sess, DUO_TTL)
    t = target_of(ctx)
    if t and t["uid"] != ctx["uid"] and all(p["uid"] != t["uid"] for p in sess["players"]):
        if len(sess["players"]) < max_p:
            sess["players"].append(t)
    if all(p["uid"] != ctx["uid"] for p in sess["players"]):
        if len(sess["players"]) >= max_p:
            return sess, ok(f"🎲 这局{name_zh}人满了（{max_p}人）。")
        sess["players"].append(me(ctx))
    names = "、".join(p["name"] for p in sess["players"])
    ready = len(sess["players"]) >= min_p
    return sess, ok(L(ctx,
        f"🎲 {name_zh}大厅：{names}（{len(sess['players'])}/{max_p}人）。"
        + (f"人齐了，房主 /{name_zh} 开始。" if ready else
           f"还差{min_p - len(sess['players'])}人，喊搭档 /{name_zh} 加入，或开局时 @他。"),
        f"🎲 {name_ja}ロビー：{names}（{len(sess['players'])}/{max_p}人）。"
        + (f"揃いました。/{name_zh} 开始 で開始。" if ready else f"あと{min_p - len(sess['players'])}人募集中。")))


def _duo_guard(state, ctx, kind, name_zh):
    sess = sess_of(state, kind, ctx)
    if not sess:
        return None, ok(f"🎲 还没开局。/{name_zh} 开局 @搭档 约局。")
    return sess, None


def _is_player(sess, ctx):
    return any(p["uid"] == ctx["uid"] for p in sess.get("players", []))


# ------------------------------------------------------------------ 烟花 Hanabi 简化版
HANABI_COLORS = ["红", "黄", "绿", "蓝", "白"]
HANABI_ICON = {"红": "🔴", "黄": "🟡", "绿": "🟢", "蓝": "🔵", "白": "⚪"}
HANABI_MAX_STEPS = 60


def _card_text(c):
    return f"{HANABI_ICON[c[0]]}{c[0]}{c[1]}"


def _hanabi_public(sess):
    stacks = " ".join(f"{HANABI_ICON[c]}{c}{sess['stacks'][c]}" for c in HANABI_COLORS)
    return (f"🎆 烟花进度：{stacks}（总分{sum(sess['stacks'].values())}/25）"
            f"｜提示币{sess['tokens']}/8｜命{sess['lives']}｜牌堆剩{len(sess['deck'])}"
            f"｜轮到 {sess['players'][sess['turn']]['name']}")


def _hanabi_hands_text(sess):
    return "\n".join(
        f"{p['name']}：" + " ".join(f"{i + 1}:{_card_text(c)}"
                                     for i, c in enumerate(sess["hands"][p["uid"]]))
        for p in sess["players"])


def _hanabi_dm_texts(sess):
    """每人私聊：看得见的别人手牌 + 自己手牌未知（只给已提示信息）。"""
    out = []
    for i, p in enumerate(sess["players"]):
        lines = ["🎆 烟花手牌（只有你能看见这条）："]
        for j, q in enumerate(sess["players"]):
            if i == j:
                known = [f"{idx + 1}号:{k or '?'}"
                         for idx, k in enumerate(sess["known"][p["uid"]])]
                lines.append(f"你的手牌（自己看不见）：{' '.join(known)}")
            else:
                hand = " ".join(f"{idx + 1}:{_card_text(c)}"
                                for idx, c in enumerate(sess["hands"][q["uid"]]))
                lines.append(f"{q['name']} 的手牌：{hand}")
        lines.append("轮到你时：/烟花 提示 <颜色/数字> 给搭档提示，/烟花 出牌 <序号>，/烟花 弃牌 <序号>。")
        out.append((p, "\n".join(lines)))
    return out


def cmd_hanabi(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    if head in ("开局", "加入") or not arg:
        sess = sess_of(state, "hanabi", ctx)
        if sess and sess.get("phase") == "playing" and head in ("加入", ""):
            return ok(_hanabi_public(sess))
        _s, r = _duo_lobby(state, ctx, "hanabi", "烟花", "花火", min_p=2, max_p=4)
        return r
    sess, bad = _duo_guard(state, ctx, "hanabi", "烟花")
    if bad:
        return bad
    if head in ("结束", "认输"):
        del_sess(state, "hanabi", ctx)
        return ok("🎆 烟花散局了。" + (_hanabi_public(sess) if sess.get("phase") == "playing" else ""))
    if head == "开始":
        if sess["phase"] == "playing":
            return ok(_hanabi_public(sess))
        if len(sess["players"]) < 2:
            return ok("🎆 烟花至少2人，先喊搭档 /烟花 加入。")
        if sess["host"]["uid"] != ctx["uid"]:
            return ok(f"🎆 只有房主 {sess['host']['name']} 能开始。")
        deck = [[c, n] for c in HANABI_COLORS
                for n, cnt in ((1, 3), (2, 2), (3, 2), (4, 2), (5, 1))
                for _ in range(cnt)]
        random.shuffle(deck)
        hand_size = 4 if len(sess["players"]) > 2 else 5
        sess.update({"phase": "playing", "deck": deck, "hands": {}, "known": {},
                     "stacks": {c: 0 for c in HANABI_COLORS}, "tokens": 8,
                     "lives": 3, "turn": 0, "steps": 0, "public": not can_dm(ctx)})
        for p in sess["players"]:
            sess["hands"][p["uid"]] = [deck.pop() for _ in range(hand_size)]
            sess["known"][p["uid"]] = [""] * hand_size
        sess["expires"] = time.time() + DUO_TTL
        if sess["public"]:
            return ok(L(ctx,
                "🎆 烟花开始！这边私聊不了群友发手牌，降级为公开版（明说一下）：手牌全公开，"
                "靠自觉不看自己的牌、只看搭档的。想玩正经私密版去 TG/DC 群。\n"
                + _hanabi_hands_text(sess) + "\n" + _hanabi_public(sess)
                + "\n/烟花 提示 <颜色/数字>｜/烟花 出牌 <序号>｜/烟花 弃牌 <序号>",
                "🎆 花火開始！こちらではDMできないので公開版です（自分の手札は見ない約束）。\n"
                + _hanabi_hands_text(sess) + "\n" + _hanabi_public(sess)))
        return with_dm(ok(L(ctx,
            "🎆 烟花开始！手牌私聊发给每个人了（只能看见搭档的牌）。\n" + _hanabi_public(sess)
            + "\n/烟花 提示 <颜色/数字>｜/烟花 出牌 <序号>｜/烟花 弃牌 <序号>",
            "🎆 花火開始！手札をDMしました。\n" + _hanabi_public(sess))),
            _hanabi_dm_texts(sess))
    if sess.get("phase") != "playing":
        return ok("🎆 还在大厅凑人，人齐后房主 /烟花 开始。")
    if head in ("状态", "手牌"):
        if head == "手牌" and not sess["public"] and _is_player(sess, ctx):
            mine = [t for p, t in _hanabi_dm_texts(sess) if p["uid"] == ctx["uid"]]
            return with_dm(ok(_hanabi_public(sess) + "\n手牌私聊你了。"),
                           [(me(ctx), mine[0])] if mine else [])
        extra = ("\n" + _hanabi_hands_text(sess)) if sess["public"] else ""
        return ok(_hanabi_public(sess) + extra)
    if head not in ("提示", "出牌", "弃牌"):
        return err("烟花用法：/烟花 开局[@人]|加入|开始|提示 <颜色/数字>|出牌 <序号>|弃牌 <序号>|手牌|状态|结束。")
    if not _is_player(sess, ctx):
        return ok("🎆 你不在这局里，旁观吧。")
    cur = sess["players"][sess["turn"]]
    if cur["uid"] != ctx["uid"]:
        return ok(f"🎆 还没轮到你，现在是 {cur['name']} 的回合。")
    sess["steps"] += 1
    if sess["steps"] > HANABI_MAX_STEPS and not ctx["rule_break"]:
        del_sess(state, "hanabi", ctx)
        return ok(f"🎆 步数到上限（{HANABI_MAX_STEPS}步），烟花结算："
                  f"总分{sum(sess['stacks'].values())}/25。")
    note = ""
    if head == "提示":
        if sess["tokens"] <= 0:
            return ok("🎆 提示币用完了，先弃一张牌换提示币。")
        target = sess["players"][(sess["turn"] + 1) % len(sess["players"])]
        color = next((c for c in HANABI_COLORS if c in rest), None)
        num_m = re.search(r"[1-5]", rest)
        if not color and not num_m:
            return err("提示用法：/烟花 提示 红（或数字，如 /烟花 提示 1）。")
        hand = sess["hands"][target["uid"]]
        hits = []
        for i, c in enumerate(hand):
            if (color and c[0] == color) or (num_m and c[1] == int(num_m.group(0))):
                hits.append(i)
                tag = color or num_m.group(0)
                known = sess["known"][target["uid"]][i]
                sess["known"][target["uid"]][i] = (known + tag) if tag not in known else known
        if not hits:
            return ok(f"🎆 {target['name']} 手里没有{color or num_m.group(0)}，提示不能落空，换一个。")
        sess["tokens"] -= 1
        note = (f"💡 {ctx['name']} 提示 {target['name']}："
                f"{'、'.join(str(i + 1) for i in hits)}号牌是{color or num_m.group(0)}。")
    else:
        m = re.search(r"\d+", rest)
        hand = sess["hands"][ctx["uid"]]
        if not m or not (1 <= int(m.group(0)) <= len(hand)):
            return err(f"{head}用法：/烟花 {head} <序号1-{len(hand)}>。")
        idx = int(m.group(0)) - 1
        card = hand.pop(idx)
        sess["known"][ctx["uid"]].pop(idx)
        if head == "弃牌":
            sess["tokens"] = min(8, sess["tokens"] + 1)
            note = f"🗑️ {ctx['name']} 弃掉 {_card_text(card)}，提示币+1。"
        elif card[1] == sess["stacks"][card[0]] + 1:
            sess["stacks"][card[0]] += 1
            if card[1] == 5:
                sess["tokens"] = min(8, sess["tokens"] + 1)
            note = f"🎆 {ctx['name']} 打出 {_card_text(card)}，烟花升空！"
        else:
            sess["lives"] -= 1
            note = (f"💥 {ctx['name']} 打出 {_card_text(card)}，接不上"
                    f"（{card[0]}色现在到{sess['stacks'][card[0]]}），命-1剩{sess['lives']}。")
        if sess["deck"]:
            hand.append(sess["deck"].pop())
            sess["known"][ctx["uid"]].append("")
    score = sum(sess["stacks"].values())
    if sess["lives"] <= 0 or score >= 25 or (not sess["deck"] and all(
            not sess["hands"][p["uid"]] for p in sess["players"])):
        del_sess(state, "hanabi", ctx)
        verdict = "满分烟花秀！🎉" if score >= 25 else \
            ("烟花炸了💥" if sess["lives"] <= 0 else "牌打完了")
        lines = []
        if score >= 10:
            for p in sess["players"]:
                got, n2 = award(state, ctx, p, score * 2)
                lines.append(f"{p['name']} 奖励{got}金币{n2}")
        return ok(f"{note}\n{verdict}总分{score}/25。\n" + "\n".join(lines))
    sess["turn"] = (sess["turn"] + 1) % len(sess["players"])
    result = ok(note + "\n" + _hanabi_public(sess))
    if not sess["public"]:
        result = with_dm(result, _hanabi_dm_texts(sess))
    else:
        result["text"] += "\n" + _hanabi_hands_text(sess)
    return result


# ------------------------------------------------------------------ 双人代号 Codenames Duet 简化
CODENAME_WORDS = ("苹果 河流 桥 影子 钥匙 星星 沙漠 钟楼 猫 雪山 镜子 火车 花园 岛屿 "
                  "灯塔 棋盘 蜂蜜 峡谷 羽毛 港口 森林 宝石 风车 剧场 雪人 帆船 "
                  "图书馆 火山 月亮 街道 城堡 溪流 鹰 帐篷 珍珠 滑板 邮票 冰川 "
                  "瀑布 篝火 风筝 算盘 梯子 喷泉 迷宫 铃铛 画布 棋子 望远镜 "
                  "蜘蛛网 闹钟 长城 回声 邮局 农场 矿井 寺庙").split()
CODE_MAX_TURNS = 9


def _code_board_text(sess):
    lines = []
    for r in range(4):
        cells = []
        for c in range(4):
            i = r * 4 + c
            mark = "✅" if sess["found"][i] else ""
            cells.append(f"{i + 1}.{sess['words'][i]}{mark}")
        lines.append("　".join(cells))
    return "\n".join(lines)


def _code_key_text(sess, player):
    key = sess["keys"][player["uid"]]
    agents = [sess["words"][i] for i, v in enumerate(key) if v == "agent"]
    assassins = [sess["words"][i] for i, v in enumerate(key) if v == "assassin"]
    return (f"🕵️ 双人代号你的密钥（只有你能看）：你要让搭档猜中的特工词：{'、'.join(agents)}；"
            f"刺客词（猜中就输）：{'、'.join(assassins)}；其余是路人。"
            f"轮到你给线索时 /双人代号 线索 <词> <数>，线索不能是板上的词。")


def cmd_codename(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    if head in ("开局", "加入") or not arg:
        sess = sess_of(state, "codename", ctx)
        if sess and sess.get("phase") == "playing" and head in ("加入", ""):
            return ok("🕵️ 双人代号进行中：\n" + _code_board_text(sess))
        _s, r = _duo_lobby(state, ctx, "codename", "双人代号", "コードネーム・デュエット")
        return r
    sess, bad = _duo_guard(state, ctx, "codename", "双人代号")
    if bad:
        return bad
    if head in ("结束", "认输"):
        del_sess(state, "codename", ctx)
        return ok("🕵️ 双人代号散局了。")
    if head == "开始":
        if sess["phase"] == "playing":
            return ok("🕵️ 已经开始了：\n" + _code_board_text(sess))
        if len(sess["players"]) < 2:
            return ok("🕵️ 双人代号要2人，先喊搭档 /双人代号 加入。")
        if sess["host"]["uid"] != ctx["uid"]:
            return ok(f"🕵️ 只有房主 {sess['host']['name']} 能开始。")
        words = random.sample(CODENAME_WORDS, 16)
        idx = list(range(16))
        random.shuffle(idx)
        shared, only_a, only_b = idx[:3], idx[3:9], idx[9:15]
        keys = {}
        a, b = sess["players"][0], sess["players"][1]
        for player, mine in ((a, shared + only_a), (b, shared + only_b)):
            key = ["neutral"] * 16
            for i in mine:
                key[i] = "agent"
            others = [i for i in range(16) if key[i] == "neutral"]
            for i in random.sample(others, 3):
                key[i] = "assassin"
            keys[player["uid"]] = key
        sess.update({"phase": "playing", "words": words, "keys": keys,
                     "found": [False] * 16, "turn": 0, "clue": None,
                     "guesses_left": 0, "turns_left": CODE_MAX_TURNS,
                     "public": not can_dm(ctx), "steps": 0})
        sess["expires"] = time.time() + DUO_TTL
        board = _code_board_text(sess)
        giver = sess["players"][0]
        if sess["public"]:
            keys_txt = "\n".join(_code_key_text(sess, p) for p in sess["players"])
            return ok(L(ctx,
                "🕵️ 双人代号开始！这边私聊不了群友发密钥，降级为公开版（明说一下）："
                "密钥全公开，靠自觉只看自己那份。想玩正经私密版去 TG/DC 群。\n"
                + board + "\n" + keys_txt
                + f"\n先由 {giver['name']} 给线索：/双人代号 线索 <词> <数>（共{CODE_MAX_TURNS}回合）。",
                "🕵️ コードネーム開始！こちらではDMできないので公開版です。\n" + board))
        return with_dm(ok(L(ctx,
            "🕵️ 双人代号开始！密钥私聊发给两个人了（各看各的）。\n" + board
            + f"\n先由 {giver['name']} 给线索：/双人代号 线索 <词> <数>，"
              f"搭档 /双人代号 猜 <编号>，共{CODE_MAX_TURNS}回合，找齐全部特工获胜。",
            "🕵️ コードネーム開始！鍵をDMしました。\n" + board)),
            [(p, _code_key_text(sess, p)) for p in sess["players"]])
    if sess.get("phase") != "playing":
        return ok("🕵️ 还在大厅凑人，人齐后房主 /双人代号 开始。")
    if head in ("状态", ""):
        giver = sess["players"][sess["turn"]]
        found_n = sum(sess["found"])
        clue_txt = f"线索「{sess['clue']}」还可猜{sess['guesses_left']}次" if sess["clue"] else \
            f"等 {giver['name']} 给线索"
        return ok(f"🕵️ 双人代号：已找到特工{found_n}/12，剩{sess['turns_left']}回合，{clue_txt}。\n"
                  + _code_board_text(sess))
    if not _is_player(sess, ctx):
        return ok("🕵️ 你不在这局里，旁观吧。")
    giver = sess["players"][sess["turn"]]
    guesser = sess["players"][1 - sess["turn"]]
    if head == "线索":
        if ctx["uid"] != giver["uid"]:
            return ok(f"🕵️ 这回合是 {giver['name']} 给线索，你负责猜。")
        parts = rest.split()
        if len(parts) < 2 or not parts[-1].isdigit():
            return err("线索用法：/双人代号 线索 <词> <数>，比如 /双人代号 线索 水果 2。")
        clue, num = " ".join(parts[:-1]), max(1, min(4, int(parts[-1])))
        if any(norm(clue) == norm(w) for w in sess["words"]):
            return ok("🕵️ 线索不能是板上的词，换一个。")
        sess["clue"] = f"{clue} {num}"
        sess["guesses_left"] = num + 1
        sess["steps"] += 1
        return ok(f"🕵️ {ctx['name']} 给出线索：「{clue}」×{num}。"
                  f"{guesser['name']} /双人代号 猜 <编号>（最多猜{num + 1}次），/双人代号 过 结束回合。\n"
                  + _code_board_text(sess))
    if head == "过":
        if ctx["uid"] != guesser["uid"]:
            return ok("🕵️ 猜的人才能喊过。")
        sess["clue"] = None
        sess["guesses_left"] = 0
        sess["turn"] = 1 - sess["turn"]
        sess["turns_left"] -= 1
        if sess["turns_left"] <= 0:
            del_sess(state, "codename", ctx)
            return ok("🕵️ 回合用完了，特工没找齐，这局输了。/双人代号 开局 再来。")
        return ok(f"🕵️ 过。换 {sess['players'][sess['turn']]['name']} 给线索"
                  f"（剩{sess['turns_left']}回合）。\n" + _code_board_text(sess))
    if head == "猜":
        if ctx["uid"] != guesser["uid"]:
            return ok(f"🕵️ 这回合是 {guesser['name']} 猜，你给了线索就别抢答。")
        if not sess["clue"]:
            return ok(f"🕵️ 还没线索，等 {giver['name']} /双人代号 线索 <词> <数>。")
        idx = None
        if rest.isdigit() and 1 <= int(rest) <= 16:
            idx = int(rest) - 1
        else:
            for i, w in enumerate(sess["words"]):
                if norm(rest) == norm(w):
                    idx = i
        if idx is None:
            return err("猜用法：/双人代号 猜 <编号1-16或词>。")
        if sess["found"][idx]:
            return ok(f"🕵️ 「{sess['words'][idx]}」已经找到了，换一个。")
        verdict = sess["keys"][giver["uid"]][idx]
        word = sess["words"][idx]
        sess["steps"] += 1
        if verdict == "assassin":
            del_sess(state, "codename", ctx)
            return ok(f"💀 {ctx['name']} 猜中刺客词「{word}」，任务失败！/双人代号 开局 再来。")
        if verdict == "agent":
            sess["found"][idx] = True
            sess["guesses_left"] -= 1
            found_n = sum(sess["found"])
            all_agents = {i for k in sess["keys"].values()
                          for i, v in enumerate(k) if v == "agent"}
            if all(sess["found"][i] for i in all_agents):
                del_sess(state, "codename", ctx)
                lines = []
                for p in sess["players"]:
                    got, n2 = award(state, ctx, p, 80)
                    lines.append(f"{p['name']} 奖励{got}金币{n2}")
                return ok(f"🎉 {ctx['name']} 猜中特工「{word}」，全部特工找齐，任务完成！\n"
                          + "\n".join(lines))
            if sess["guesses_left"] <= 0:
                sess["clue"] = None
                sess["turn"] = 1 - sess["turn"]
                sess["turns_left"] -= 1
                if sess["turns_left"] <= 0:
                    del_sess(state, "codename", ctx)
                    return ok(f"✅ 猜中特工「{word}」（{found_n}/12），但回合用完了，这局输了。")
                return ok(f"✅ 猜中特工「{word}」（{found_n}/12），猜测次数用完，"
                          f"换 {sess['players'][sess['turn']]['name']} 给线索（剩{sess['turns_left']}回合）。\n"
                          + _code_board_text(sess))
            return ok(f"✅ 猜中特工「{word}」（{found_n}/12），还能猜{sess['guesses_left']}次，"
                      f"或 /双人代号 过。\n" + _code_board_text(sess))
        sess["clue"] = None
        sess["guesses_left"] = 0
        sess["turn"] = 1 - sess["turn"]
        sess["turns_left"] -= 1
        if sess["turns_left"] <= 0:
            del_sess(state, "codename", ctx)
            return ok(f"👤 「{word}」是路人，回合用完了，这局输了。")
        return ok(f"👤 「{word}」是路人，回合结束。换 {sess['players'][sess['turn']]['name']} "
                  f"给线索（剩{sess['turns_left']}回合）。\n" + _code_board_text(sess))
    return err("双人代号用法：/双人代号 开局[@人]|加入|开始|线索 <词> <数>|猜 <编号>|过|状态|结束。")


# ------------------------------------------------------------------ 拆弹（手册规则本地）
BOMB_WIRE_COLORS = ["红", "蓝", "黄", "白", "黑"]
BOMB_SYMBOLS = ["星", "月", "波浪", "闪电", "叶子", "眼睛"]
BOMB_SECONDS = 300
BOMB_MANUAL = (
    "📖 拆弹手册（本地规则）：\n"
    "【电线】3-5根。①没有红线→剪最后一根；②最后一根是白线→剪第一根；"
    "③蓝线多于1根→剪最后一根蓝线；④其他→剪第二根。\n"
    "【按钮】颜色+文字。①红色且写着「按住」→点按；②蓝色或写着「引爆」→按住；"
    "③其他→点按。\n"
    "【符号】4个符号，按手册顺序依次按：星→月→闪电→波浪→叶子→眼睛（只按出现的）。\n"
    "剪错/按错记1次失误，3次失误或倒计时归零就爆炸。三个模块全解完拆弹成功。")


def _bomb_solution(bomb):
    wires = bomb["wires"]
    if "红" not in wires:
        wire_idx = len(wires) - 1
    elif wires[-1] == "白":
        wire_idx = 0
    elif wires.count("蓝") > 1:
        wire_idx = max(i for i, c in enumerate(wires) if c == "蓝")
    else:
        wire_idx = 1
    btn = bomb["button"]
    if btn["color"] == "红" and btn["text"] == "按住":
        btn_action = "点按"
    elif btn["color"] == "蓝" or btn["text"] == "引爆":
        btn_action = "按住"
    else:
        btn_action = "点按"
    order = ["星", "月", "闪电", "波浪", "叶子", "眼睛"]
    sym_order = [s for s in order if s in bomb["symbols"]]
    return {"wire_idx": wire_idx, "button": btn_action, "symbols": sym_order}


def _bomb_text(bomb):
    wires = " ".join(f"{i + 1}:{c}线" for i, c in enumerate(bomb["wires"]))
    return (f"💣 炸弹模块：\n电线：{wires}\n"
            f"按钮：{bomb['button']['color']}色，写着「{bomb['button']['text']}」\n"
            f"符号：{'、'.join(bomb['symbols'])}\n"
            f"操作：/拆弹 剪线 <序号>｜/拆弹 按钮 点按/按住｜/拆弹 符号 <名>")


def cmd_bomb(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    if head == "手册":
        return ok(BOMB_MANUAL)
    if head in ("开局", "加入") or not arg:
        sess = sess_of(state, "bomb", ctx)
        if sess and sess.get("phase") == "playing" and head in ("加入", ""):
            return ok("💣 拆弹进行中。/拆弹 状态 看倒计时。")
        _s, r = _duo_lobby(state, ctx, "bomb", "拆弹", "爆弾解除")
        return r
    sess, bad = _duo_guard(state, ctx, "bomb", "拆弹")
    if bad:
        return bad
    if head in ("结束", "认输"):
        del_sess(state, "bomb", ctx)
        return ok("💣 拆弹散局，炸弹被拖走了。")
    if head == "开始":
        if sess["phase"] == "playing":
            return ok("💣 已经开始了。/拆弹 状态 看倒计时。")
        if len(sess["players"]) < 2:
            return ok("💣 拆弹要2人（一人看炸弹一人读手册），先喊搭档 /拆弹 加入。")
        if sess["host"]["uid"] != ctx["uid"]:
            return ok(f"💣 只有房主 {sess['host']['name']} 能开始。")
        bomb = {"wires": [random.choice(BOMB_WIRE_COLORS)
                          for _ in range(random.randint(3, 5))],
                "button": {"color": random.choice(["红", "蓝", "黄", "白"]),
                           "text": random.choice(["按住", "引爆", "中止", "点我"])},
                "symbols": random.sample(BOMB_SYMBOLS, 4)}
        sess.update({"phase": "playing", "bomb": bomb,
                     "solution": _bomb_solution(bomb),
                     "done": {"wire": False, "button": False, "symbols": 0},
                     "strikes": 0, "deadline": time.time() + BOMB_SECONDS,
                     "public": not can_dm(ctx), "steps": 0})
        sess["expires"] = time.time() + DUO_TTL
        defuser, expert = sess["players"][0], sess["players"][1]
        sess["defuser"], sess["expert"] = defuser, expert
        if sess["public"]:
            return ok(L(ctx,
                f"💣 拆弹开始！倒计时{BOMB_SECONDS // 60}分钟。这边私聊不了，降级为公开版（明说一下）："
                f"炸弹和手册都公开，靠自觉分工——{defuser['name']} 只看炸弹操作，"
                f"{expert['name']} 只读手册指挥。想玩正经版去 TG/DC 群。\n"
                + _bomb_text(bomb) + "\n" + BOMB_MANUAL,
                f"💣 爆弾解除開始！制限時間{BOMB_SECONDS // 60}分。こちらでは公開版です。\n"
                + _bomb_text(bomb)))
        return with_dm(ok(L(ctx,
            f"💣 拆弹开始！倒计时{BOMB_SECONDS // 60}分钟。{defuser['name']} 看炸弹（私聊发了），"
            f"{expert['name']} 读手册（私聊发了），靠语音/打字配合，3次失误就炸。",
            f"💣 爆弾解除開始！制限時間{BOMB_SECONDS // 60}分。爆弾とマニュアルをDMしました。")),
            [(defuser, "💣 你是拆弹手，只能你看炸弹：\n" + _bomb_text(bomb)
              + "\n把看到的告诉专家，等他指挥再操作。"),
             (expert, "📖 你是专家，只能你看手册：\n" + BOMB_MANUAL
              + "\n问拆弹手炸弹长什么样，指挥他操作。")])
    if sess.get("phase") != "playing":
        return ok("💣 还在大厅凑人，人齐后房主 /拆弹 开始。")
    remain = int(sess["deadline"] - time.time())
    if remain <= 0 and not ctx["rule_break"]:
        del_sess(state, "bomb", ctx)
        return ok("💥 倒计时归零，炸弹爆炸了！/拆弹 开局 再来。")
    if head in ("状态", ""):
        done = sess["done"]
        prog = (f"电线{'✅' if done['wire'] else '⬜'} 按钮{'✅' if done['button'] else '⬜'} "
                f"符号{done['symbols']}/4")
        extra = ("\n" + _bomb_text(sess["bomb"])) if sess["public"] else ""
        return ok(f"💣 拆弹进行中：倒计时剩{max(0, remain) // 60}分{max(0, remain) % 60}秒，"
                  f"失误{sess['strikes']}/3，进度 {prog}。{extra}")
    if head not in ("剪线", "按钮", "符号"):
        return err("拆弹用法：/拆弹 开局[@人]|加入|开始|剪线 <序号>|按钮 点按/按住|符号 <名>|手册|状态|结束。")
    if ctx["uid"] != sess["defuser"]["uid"]:
        return ok(f"💣 只有拆弹手 {sess['defuser']['name']} 能操作，专家负责指挥。")
    sess["steps"] += 1
    sol, done = sess["solution"], sess["done"]
    correct, what = None, ""
    if head == "剪线":
        if done["wire"]:
            return ok("💣 电线模块已经解完了。")
        m = re.search(r"\d+", rest)
        color = next((c for c in BOMB_WIRE_COLORS if c in rest), None)
        if m:
            idx = int(m.group(0)) - 1
        elif color:
            idx = next((i for i, c in enumerate(sess["bomb"]["wires"]) if c == color), -1)
        else:
            return err("剪线用法：/拆弹 剪线 <序号>，比如 /拆弹 剪线 2。")
        if not (0 <= idx < len(sess["bomb"]["wires"])):
            return err(f"电线序号要在1-{len(sess['bomb']['wires'])}之间。")
        correct = idx == sol["wire_idx"]
        what = f"剪了第{idx + 1}根（{sess['bomb']['wires'][idx]}线）"
        if correct:
            done["wire"] = True
    elif head == "按钮":
        if done["button"]:
            return ok("💣 按钮模块已经解完了。")
        action = "按住" if "按住" in rest else "点按" if ("点按" in rest or "点" in rest) else None
        if not action:
            return err("按钮用法：/拆弹 按钮 点按 或 /拆弹 按钮 按住。")
        correct = action == sol["button"]
        what = f"对按钮{action}"
        if correct:
            done["button"] = True
    else:
        if done["symbols"] >= 4:
            return ok("💣 符号模块已经解完了。")
        sym = next((s for s in BOMB_SYMBOLS if s in rest), None)
        if not sym:
            return err("符号用法：/拆弹 符号 <名>，比如 /拆弹 符号 星。")
        correct = sym == sol["symbols"][done["symbols"]]
        what = f"按了符号「{sym}」"
        if correct:
            done["symbols"] += 1
    if not correct:
        sess["strikes"] += 1
        if sess["strikes"] >= 3 and not ctx["rule_break"]:
            del_sess(state, "bomb", ctx)
            return ok(f"💥 {what}，错了！失误满3次，炸弹爆炸了。/拆弹 开局 再来。")
        return ok(f"⚠️ {what}，不对！失误{sess['strikes']}/3，倒计时剩{max(0, remain)}秒，"
                  f"专家再核对手册。")
    if done["wire"] and done["button"] and done["symbols"] >= 4:
        del_sess(state, "bomb", ctx)
        lines = []
        for p in sess["players"]:
            got, n2 = award(state, ctx, p, 80)
            lines.append(f"{p['name']} 奖励{got}金币{n2}")
        return ok(f"🎉 {what}，正确！三个模块全解完，拆弹成功！"
                  f"（剩{max(0, remain)}秒，失误{sess['strikes']}次）\n" + "\n".join(lines))
    prog = (f"电线{'✅' if done['wire'] else '⬜'} 按钮{'✅' if done['button'] else '⬜'} "
            f"符号{done['symbols']}/4")
    return ok(f"✅ {what}，正确！进度 {prog}，倒计时剩{max(0, remain)}秒。")


# ------------------------------------------------------------------ 心灵感应
TELEPATHY_CATS = [
    ("一种水果", {"苹果", "香蕉", "西瓜", "葡萄", "橙子", "草莓", "桃子", "梨"}),
    ("一种颜色", {"红色", "蓝色", "绿色", "黄色", "紫色", "粉色", "黑色", "白色", "红", "蓝", "绿", "黄"}),
    ("一种动物", {"猫", "狗", "兔子", "熊猫", "老虎", "大象", "企鹅", "狐狸"}),
    ("一种饮料", {"奶茶", "可乐", "咖啡", "果汁", "啤酒", "牛奶", "柠檬水"}),
    ("一个季节", {"春天", "夏天", "秋天", "冬天", "春", "夏", "秋", "冬"}),
    ("一种乐器", {"钢琴", "吉他", "小提琴", "架子鼓", "笛子", "二胡"}),
    ("一个数字", {"一", "二", "三", "五", "七", "八", "九", "十", "1", "2", "3", "7", "8"}),
    ("一种天气", {"晴天", "雨天", "雪天", "多云", "大风", "雷阵雨"}),
]
TELE_MAX_ROUNDS = 5


def cmd_telepathy(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    if head == "出":
        gk, sess = find_sess_by_uid(state, "telepathy", ctx["uid"])
        if ctx.get("group_kind") == "c2c" or not sess:
            if not sess or sess.get("phase") != "playing":
                return ok("🔮 你现在不在心灵感应对局里。先在群里 /心灵感应 开局 @搭档。")
            if sess.get("public"):
                return ok("🔮 这局是公开降级版，在群里 /心灵感应 猜 <词> 猜机器人的词。")
            if not rest:
                return err("出词用法：私聊发 /心灵感应 出 <词>。")
            sess["submissions"][ctx["uid"]] = rest
            if len(sess["submissions"]) < 2:
                return ok(f"🔮 收到你的词「{rest}」，等搭档也出词后一起揭晓。")
            return _telepathy_reveal(state, ctx, gk, sess)
        return ok("🤫 出词要在私聊里发我，别在群里说出来：私聊发「/心灵感应 出 <词>」。")
    if head in ("开局", "加入") or not arg:
        sess = sess_of(state, "telepathy", ctx)
        if sess and sess.get("phase") == "playing" and head in ("加入", ""):
            return ok(f"🔮 心灵感应进行中：第{sess['round']}轮，题目「{sess['category']}」，得分{sess['score']}。")
        _s, r = _duo_lobby(state, ctx, "telepathy", "心灵感应", "テレパシー")
        return r
    sess, bad = _duo_guard(state, ctx, "telepathy", "心灵感应")
    if bad:
        return bad
    if head in ("结束", "认输"):
        del_sess(state, "telepathy", ctx)
        return ok(f"🔮 心灵感应结束。得分{sess.get('score', 0)}。")
    if head == "开始":
        if sess["phase"] == "playing":
            return ok(f"🔮 已经开始了：第{sess['round']}轮，题目「{sess['category']}」。")
        if len(sess["players"]) < 2:
            return ok("🔮 心灵感应要2人，先喊搭档 /心灵感应 加入。")
        if sess["host"]["uid"] != ctx["uid"]:
            return ok(f"🔮 只有房主 {sess['host']['name']} 能开始。")
        cat, words = random.choice(TELEPATHY_CATS)
        sess.update({"phase": "playing", "round": 1, "score": 0,
                     "category": cat, "words": sorted(words),
                     "submissions": {}, "public": not can_dm(ctx),
                     "secret": random.choice(sorted(words)), "guessed": {}})
        sess["expires"] = time.time() + DUO_TTL
        names = "、".join(p["name"] for p in sess["players"])
        if sess["public"]:
            return ok(L(ctx,
                f"🔮 心灵感应开始！这边私聊不了两个人秘密出词，降级为机器人出题版（明说一下）："
                f"我心里想了一个「{cat}」，{names} 轮流 /心灵感应 猜 <词>，"
                f"两个人猜到同一个词有默契加分。共{TELE_MAX_ROUNDS}轮。",
                f"🔮 テレパシー開始！こちらではDMできないのでボット出題版です。お題：{cat}"))
        return with_dm(ok(L(ctx,
            f"🔮 心灵感应开始！共{TELE_MAX_ROUNDS}轮，每轮我私聊两个人同一道题，"
            f"各自私聊我出词，撞词得分。第1轮题目私聊发了。",
            "🔮 テレパシー開始！お題をDMしました。")),
            [(p, f"🔮 第1轮题目：{cat}。私聊发我「/心灵感应 出 <词>」，"
                 f"想想搭档会出什么，撞词得分！") for p in sess["players"]])
    if sess.get("phase") != "playing":
        return ok("🔮 还在大厅凑人，人齐后房主 /心灵感应 开始。")
    if head in ("状态", ""):
        return ok(f"🔮 心灵感应第{sess['round']}/{TELE_MAX_ROUNDS}轮，题目「{sess['category']}」，"
                  f"得分{sess['score']}。")
    if head == "猜" and sess.get("public"):
        if not _is_player(sess, ctx):
            return ok("🔮 你不在这局里，旁观吧。")
        guess = rest
        if not guess:
            return err("猜用法：/心灵感应 猜 <词>。")
        sess["guessed"][ctx["uid"]] = guess
        if norm(guess) == norm(sess["secret"]):
            sess["score"] += 10
            both_same = len(set(norm(v) for v in sess["guessed"].values())) == 1 \
                and len(sess["guessed"]) == 2
            if both_same:
                sess["score"] += 10
            return _telepathy_next_public(state, ctx, sess,
                                          f"🎉 {ctx['name']} 猜中了，就是「{sess['secret']}」！"
                                          + ("两人撞词，默契加分！" if both_same else ""))
        return ok(f"❌ {ctx['name']} 猜「{guess}」，不是我心里那个。再想想「{sess['category']}」。")
    return err("心灵感应用法：/心灵感应 开局[@人]|加入|开始|出 <词>(私聊)|猜 <词>(公开版)|状态|结束。")


def _telepathy_next_public(state, ctx, sess, note):
    if sess["round"] >= TELE_MAX_ROUNDS:
        score = sess["score"]
        players = sess["players"]
        del_sess(state, "telepathy", ctx)
        lines = []
        if score > 0:
            for p in players:
                got, n2 = award(state, ctx, p, score)
                lines.append(f"{p['name']} 奖励{got}金币{n2}")
        return ok(f"{note}\n🔮 {TELE_MAX_ROUNDS}轮打完，总分{score}。\n" + "\n".join(lines))
    sess["round"] += 1
    cat, words = random.choice(TELEPATHY_CATS)
    sess["category"] = cat
    sess["words"] = sorted(words)
    sess["secret"] = random.choice(sorted(words))
    sess["guessed"] = {}
    return ok(f"{note}\n🔮 第{sess['round']}轮：我心里想了一个「{cat}」，/心灵感应 猜 <词>。")


def _telepathy_reveal(state, ctx, gk, sess):
    a, b = sess["players"][0], sess["players"][1]
    wa, wb = sess["submissions"].get(a["uid"], ""), sess["submissions"].get(b["uid"], "")
    match = norm(wa) == norm(wb)
    in_cat = norm(wa) in [norm(w) for w in sess["words"]] and \
        norm(wb) in [norm(w) for w in sess["words"]]
    pts = 20 if match else (5 if in_cat else 0)
    sess["score"] += pts
    verdict = "💞 撞词了！心有灵犀！" if match else \
        ("都在题目范围内，有点默契。" if in_cat else "完全没对上，哈哈。")
    text = (f"🔮 第{sess['round']}轮揭晓（{sess['category']}）："
            f"{a['name']} 出「{wa}」，{b['name']} 出「{wb}」。{verdict}+{pts}分，总分{sess['score']}。")
    sess["submissions"] = {}
    if sess["round"] >= TELE_MAX_ROUNDS:
        score, players = sess["score"], sess["players"]
        state.get("games", {}).get("telepathy", {}).pop(gk, None)
        lines = []
        if score > 0:
            for p in players:
                got, n2 = award(state, ctx, p, score)
                lines.append(f"{p['name']} 奖励{got}金币{n2}")
        text += f"\n🔮 {TELE_MAX_ROUNDS}轮打完，总分{score}。\n" + "\n".join(lines)
        return with_dm(ok(text), [(p, text) for p in players])
    sess["round"] += 1
    cat, words = random.choice(TELEPATHY_CATS)
    sess["category"] = cat
    sess["words"] = sorted(words)
    return with_dm(ok(text + "\n下一轮题目私聊发了。"),
                   [(p, text + f"\n🔮 第{sess['round']}轮题目：{cat}。"
                               f"私聊发我「/心灵感应 出 <词>」。")
                    for p in sess["players"]])


# ------------------------------------------------------------------ 视觉小说（原创短篇）
# 节点: id -> (文本, [(选项, 下一节点)])；choices 为空 = 结局
VN_STORIES = {
    "雨夜便利店": {
        "start": "s1",
        "nodes": {
            "s1": ("凌晨一点，暴雨。你躲进一家没见过的便利店，店员是个戴猫耳发箍的少女，"
                   "她说：「今晚的商品，只收回忆付款。」货架上摆着：热牛奶、旧车票、和一封没寄出的信。",
                   [("拿热牛奶", "s2a"), ("拿旧车票", "s2b"), ("拿那封信", "s2c")]),
            "s2a": ("牛奶是温的，杯壁上浮现一行字：「你小时候怕打雷，总躲在奶奶怀里。」"
                    "店员问：「这段回忆，卖吗？卖了以后雷雨天你就不会想起她了。」",
                    [("不卖，付现金", "s3a"), ("卖掉它", "s3b")]),
            "s2b": ("车票的目的地写着你十年前没去成的那座城市。检票口的广播响起："
                    "「开往遗憾的列车即将发车。」店员看着你：「上车，还是留下？」",
                    [("上车", "s3c"), ("把票退回去", "s3a")]),
            "s2c": ("信封上是你的字迹，收件人是多年前的自己。店员提醒："
                    "「拆开它，今晚的你会和过去的你交换一小时。」",
                    [("拆开", "s3d"), ("不拆，买别的", "s3a")]),
            "s3a": ("你付了现金。店员愣了一下，笑了：「好久没人用钱买东西了。」"
                    "她多送你一把伞：「雨停之前，别回头。」你走出店门，雨小了，"
                    "身后只剩一面普通的墙。伞柄上刻着：下次见。", []),
            "s3b": ("你喝完牛奶，心里空了一块，又好像轻了一块。走出店门时雷声滚滚，"
                    "你一点都不怕了，只是站在雨里，突然很想给谁打个电话，却想不起号码。", []),
            "s3c": ("列车穿过十年的雨。窗外闪过你错过的大学、没说出口的话、走散的人。"
                    "终点站的站牌写着你的名字。广播说：「遗憾到站了，请带好随身物品，继续生活。」"
                    "你下车时，天晴了。", []),
            "s3d": ("信里只有一句话：「别怕，你后来过得还不错。」你抬头，"
                    "玻璃倒影里站着十年前的自己，他朝你挥挥手，转身跑进雨里。"
                    "店员说：「一小时到了。他的勇气，借你了。」", []),
        },
    },
    "星尘邮局": {
        "start": "s1",
        "nodes": {
            "s1": ("你收到一封没有邮票的信，落款是「星尘邮局」。信里说："
                   "「您有一封寄往十年后的信待投递，请于今晚到天台确认。」"
                   "你爬上天台，邮筒旁边站着一位白发邮差，脚边卧着一只发光的猫。",
                   [("问邮差这是什么", "s2a"), ("直接把信投进去", "s2b"), ("摸摸那只猫", "s2c")]),
            "s2a": ("邮差说：「每个人一生能给未来的自己寄一封信。但邮资是今晚的一个梦，"
                    "做梦的那晚，你会睡得很沉，什么都不记得。」他递来信纸：「写吧，或者放弃。」",
                    [("写信", "s2b"), ("放弃，回家睡觉", "s3a")]),
            "s2b": ("信纸是空白的，笔尖落下时浮现出你心里最想说的话。"
                    "邮差问：「要不要附一张照片？照片里的人，十年后会先想起你。」",
                    [("附上全家福", "s3b"), ("附上自己的照片", "s3c"), ("什么都不附", "s3d")]),
            "s2c": ("发光的猫蹭了蹭你的手，你脑海里闪过许多画面：没去过的海、没见过的人、"
                    "一场还没发生的相遇。邮差说：「它叫星尘，专门收集人类的『以后再说』。」",
                    [("问它我的以后是什么", "s3e"), ("去写信", "s2b")]),
            "s3a": ("你回家睡了个好觉。第二天枕头边有一张星尘邮局的明信片："
                    "「您的信件已由梦境代投。十年后见。」你想不起昨晚梦了什么，"
                    "只觉得心里很踏实。", []),
            "s3b": ("十年后，你收到一封旧信。照片里的家人都年轻着，"
                    "你读着当年的字迹，笑着笑着哭了。当晚你给爸妈打了个很长的电话。", []),
            "s3c": ("十年后，信准时送达。照片里的你意气风发，信里写着：「别把自己弄丢了。」"
                    "你把照片放进钱包，决定今年去做那件拖了很久的事。", []),
            "s3d": ("十年后，空白信封送达，里面只有一粒发光的星尘。"
                    "你握着它，突然想起天台上的夜晚。原来有些话，不用写也记得。", []),
            "s3e": ("星尘猫打了个哈欠，画面定格在一片海边：未来的你笑着朝镜头挥手，"
                    "身边站着看不清脸的人。邮差说：「以后再说的事情，要一件件去做哦。」"
                    "你决定明天就订去海边的票。", []),
        },
    },
    "最后一班电车": {
        "start": "s1",
        "nodes": {
            "s1": ("末班电车上只剩你和一位抱着纸箱的老人。纸箱里传出小猫的叫声。"
                   "老人说：「下一站我要下车了，这孩子……能拜托你吗？」"
                   "车窗外，城市的灯一盏盏熄灭。",
                   [("接过纸箱", "s2a"), ("问老人为什么", "s2b"), ("装睡", "s2c")]),
            "s2a": ("纸箱里是一只橘猫，脖子上挂着小牌子：「我叫年糕，会带来好运，"
                    "但每天要听一个故事。」电车到站，老人消失在夜色里，年糕看着你：喵。",
                    [("带回家讲故事", "s3a"), ("先去便利店买猫粮", "s3b")]),
            "s2b": ("老人说他要去很远的地方，猫带不走。「它听了一辈子故事，"
                    "谁给它讲故事，谁就会想起自己最重要的事。」他把纸箱往你这边推了推。",
                    [("接过纸箱", "s2a"), ("帮老人找下一位乘客", "s3c")]),
            "s2c": ("你闭上眼睛，听见纸箱被轻轻放在你脚边，脚步声远去。"
                    "电车到终点站，乘务员叫醒你。纸箱还在，年糕探出头：喵。"
                    "有些相遇，躲是躲不掉的。",
                    [("带它回家", "s3a"), ("送去车站失物招领", "s3d")]),
            "s3a": ("从那天起，你每天给年糕讲一个故事。讲着讲着，你想起了小时候的梦想、"
                    "走散的朋友、没说完的话。半年后，你辞职去做了真正想做的事。"
                    "年糕在窗台上晒太阳，深藏功与名。", []),
            "s3b": ("便利店店员一见年糕就笑了：「又是它！上个月它还跟着一位画家呢。」"
                    "她免费送你一罐猫粮：「听它故事的人，后来都过得不错。」"
                    "你抱着年糕回家，决定今晚就讲第一个故事。", []),
            "s3c": ("下一站上来一位背着吉他的女孩，年糕自己爬进了她的琴包。"
                    "老人笑着下车，背影轻快。你看着电车远去，"
                    "决定明天也去做那件一直拖着的事。", []),
            "s3d": ("失物招领处的工作人员说，这只猫每个月都会被送来一次，"
                    "每次都自己找回去找送它来的人。当晚，你家门口传来猫叫声。"
                    "你打开门，年糕蹲在那里：喵。看来故事要开始了。", []),
        },
    },
}
VN_TTL = 2 * 3600
VN_MAX_STEPS = 30


def _vn_node_text(story_name, node_id, head=""):
    story = VN_STORIES[story_name]
    text, choices = story["nodes"][node_id]
    lines = [head, f"📖《{story_name}》", text] if head else [f"📖《{story_name}》", text]
    if choices:
        lines.append("选项：" + "　".join(f"{i + 1}.{c[0]}" for i, c in enumerate(choices)))
    else:
        lines.append("—— 完 ——")
    return "\n".join(lines)


def _vn_record_ending(state, ctx, story_name, node_id):
    u = user_of(state, ctx)
    tag = f"{story_name}:{node_id}"
    if tag not in u["vn_endings"]:
        u["vn_endings"].append(tag)
    return len([e for e in u["vn_endings"] if e.startswith(story_name + ":")])


def cmd_vn(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    if head in ("选", "存档", "读档") or (head == "开局" and "个人" in arg):
        u = user_of(state, ctx)
        if head == "开局":
            story_name = next((s for s in VN_STORIES if s in arg),
                              random.choice(list(VN_STORIES)))
            u["vn_personal"] = {"story": story_name,
                                "node": VN_STORIES[story_name]["start"], "steps": 0}
            return ok(L(ctx, "📖 个人模式开启（存档自动保存）。/视觉小说 选 <n> 做选择。\n",
                        "📖 個人モード開始。/视觉小说 选 <n> で選択。\n")
                      + _vn_node_text(story_name, u["vn_personal"]["node"]))
        save = u.get("vn_personal")
        if head == "读档":
            if not save:
                return ok("📖 你还没有个人存档。/视觉小说 开局 个人 开始一篇。")
            return ok("📖 读档成功。\n" + _vn_node_text(save["story"], save["node"]))
        if not save:
            return ok("📖 你还没有个人存档。/视觉小说 开局 个人 开始一篇。")
        if head == "存档":
            return ok(f"📖 已存档：《{save['story']}》当前节点，"
                      f"已收集结局{len(u['vn_endings'])}个。/视觉小说 读档 继续。")
        m = re.search(r"\d+", rest or arg)
        story = VN_STORIES[save["story"]]
        _text, choices = story["nodes"][save["node"]]
        if not choices:
            return ok("📖 这篇已经完结了。/视觉小说 开局 个人 再开一篇。")
        if not m or not (1 <= int(m.group(0)) <= len(choices)):
            return err(f"选用法：/视觉小说 选 <1-{len(choices)}>。")
        save["node"] = choices[int(m.group(0)) - 1][1]
        save["steps"] += 1
        _t, next_choices = story["nodes"][save["node"]]
        if not next_choices:
            n_end = _vn_record_ending(state, ctx, save["story"], save["node"])
            got, note = award(state, ctx, me(ctx), 30)
            return ok(_vn_node_text(save["story"], save["node"],
                                    f"🎉 到达结局！《{save['story']}》已收集{n_end}个结局，"
                                    f"奖励{got}金币{note}。/视觉小说 开局 个人 再开一篇。"))
        return ok(_vn_node_text(save["story"], save["node"]))
    sess = sess_of(state, "vn", ctx)
    if head == "开局" or (not arg and not sess):
        if sess:
            return ok("📖 群里已经在读一篇了。/视觉小说 状态 看进度。")
        story_name = next((s for s in VN_STORIES if s in arg),
                          random.choice(list(VN_STORIES)))
        sess = {"host": me(ctx), "story": story_name,
                "node": VN_STORIES[story_name]["start"],
                "votes": {}, "steps": 0, "readers": {}}
        set_sess(state, "vn", ctx, sess, VN_TTL)
        return ok(L(ctx,
            "📖 群投票视觉小说开局！大家 /视觉小说 投票 <n> 选分支，"
            "票够了谁都可以 /视觉小说 推进。想自己玩 /视觉小说 开局 个人。\n",
            "📖 みんなで投票するビジュアルノベル開始！/视觉小说 投票 <n> で選んでね。\n")
            + _vn_node_text(story_name, sess["node"]))
    if not sess:
        stories = "、".join(VN_STORIES)
        return ok(f"📖 还没开局。/视觉小说 开局 [剧名] 群投票玩，或 /视觉小说 开局 个人 自己玩。"
                  f"剧目：{stories}。")
    story = VN_STORIES[sess["story"]]
    _text, choices = story["nodes"][sess["node"]]
    if head in ("状态", ""):
        tally = {}
        for v in sess["votes"].values():
            tally[v] = tally.get(v, 0) + 1
        vote_txt = "、".join(f"{i + 1}号{tally.get(i, 0)}票" for i in range(len(choices))) \
            if choices else "已完结"
        return ok(_vn_node_text(sess["story"], sess["node"]) + f"\n投票：{vote_txt}")
    if head in ("结束", "认输"):
        del_sess(state, "vn", ctx)
        return ok(f"📖 《{sess['story']}》群读结束。/视觉小说 开局 再开一篇。")
    if head == "投票":
        if not choices:
            return ok("📖 这篇已经完结了。")
        m = re.search(r"\d+", rest)
        if not m or not (1 <= int(m.group(0)) <= len(choices)):
            return err(f"投票用法：/视觉小说 投票 <1-{len(choices)}>。")
        sess["votes"][ctx["uid"]] = int(m.group(0)) - 1
        sess["readers"][ctx["uid"]] = ctx["name"]
        tally = {}
        for v in sess["votes"].values():
            tally[v] = tally.get(v, 0) + 1
        vote_txt = "、".join(f"{i + 1}.{choices[i][0]} {tally.get(i, 0)}票"
                              for i in range(len(choices)))
        return ok(f"🗳️ {ctx['name']} 投了{int(m.group(0))}号。当前：{vote_txt}。"
                  f"差不多了就 /视觉小说 推进。")
    if head == "推进":
        if not choices:
            return ok("📖 这篇已经完结了。/视觉小说 结束 散场。")
        if not sess["votes"]:
            return ok("📖 还没人投票，先 /视觉小说 投票 <n>。")
        sess["steps"] += 1
        if sess["steps"] > VN_MAX_STEPS and not ctx["rule_break"]:
            del_sess(state, "vn", ctx)
            return ok(f"📖 步数到上限（{VN_MAX_STEPS}步），这篇先读到这里。")
        tally = {}
        for v in sess["votes"].values():
            tally[v] = tally.get(v, 0) + 1
        top = max(tally.values())
        winners = [i for i, c in tally.items() if c == top]
        pick = winners[0] if len(winners) == 1 else \
            sess["votes"].get(sess["host"]["uid"], winners[0])
        sess["node"] = choices[pick][1]
        sess["votes"] = {}
        sess["readers"][ctx["uid"]] = ctx["name"]
        _t, next_choices = story["nodes"][sess["node"]]
        if not next_choices:
            readers = sess["readers"]
            story_name, node = sess["story"], sess["node"]
            del_sess(state, "vn", ctx)
            lines = []
            for uid, name in list(readers.items())[:10]:
                got, note = award(state, ctx, {"uid": uid, "name": name}, 20)
                lines.append(f"{name} 奖励{got}金币{note}")
            return ok(_vn_node_text(story_name, node,
                                    f"🎉 群投票到达结局！（{choices[pick][0]}）")
                      + "\n" + "\n".join(lines))
        return ok(_vn_node_text(sess["story"], sess["node"],
                                f"➡️ 投票结果：{choices[pick][0]}（{top}票）"))
    return err("视觉小说用法：/视觉小说 开局[个人][剧名]|投票 <n>|推进|选 <n>|存档|读档|状态|结束。")


# ------------------------------------------------------------------ 团本 raid
RAID_BOSSES = ["深渊魔龙·卡奥斯", "熔火巨像·伊格尼斯", "寒霜女王·艾尔莎",
               "虚空吞噬者·诺克斯", "雷霆泰坦·托尔"]
RAID_TTL = 3 * 3600
RAID_DAILY_HITS = 3


def _raid_power(uid):
    """读 batch2 异世界战力（只读 core_state）；读不到返回 (基础值, False)。"""
    try:
        with open(CORE_STATE, encoding="utf-8") as f:
            core = json.load(f)
        u = (core.get("users") or {}).get(uid)
        if not u:
            return 120, False
        p = 100 + u.get("level", 1) * 12 + u.get("rank_idx", 0) * 90
        p += sum(g.get("power", 0) for g in (u.get("equip") or {}).values()
                 if isinstance(g, dict))
        if u.get("class"):
            p += 30
        p = int(p * (1 + 0.10 * u.get("prestige", 0)))
        return max(120, p), True
    except Exception:
        return 120, False


def _hp_bar(hp, hp_max, width=20):
    filled = max(0, min(width, round(width * hp / max(1, hp_max))))
    return "█" * filled + "░" * (width - filled)


def _raid_status_text(sess):
    if sess["phase"] == "signup":
        names = "、".join(p["name"] for p in sess["players"]) or "还没人"
        when = f"（定时 {sess['scheduled']} 开打，到了房主 /团本 开始）" \
            if sess.get("scheduled") else ""
        return (f"⚔️ 团本报名中：Boss「{sess['boss']}」{when}\n"
                f"已报名{len(sess['players'])}人：{names}\n/团本 报名 加入，房主 /团本 开始 开打。")
    ranked = sorted(sess["damage"].items(), key=lambda kv: -kv[1]["dmg"])
    rank_txt = "、".join(f"{v['name']} {v['dmg']}" for _u, v in ranked[:5]) or "还没人出刀"
    return (f"⚔️ Boss「{sess['boss']}」血量 {sess['hp']}/{sess['hp_max']}\n"
            f"{_hp_bar(sess['hp'], sess['hp_max'])}\n"
            f"输出排行：{rank_txt}\n/团本 攻击 出刀（耗1行动力，每天{RAID_DAILY_HITS}刀）。")


def jail_block_party(ctx):
    """监狱拦截产出/博弈: 读 batch2 econ jail 状态(rule_break 跳过)。"""
    if ctx.get("rule_break"):
        return None
    try:
        with open(ECON_STATE, encoding="utf-8") as f:
            econ = json.load(f)
    except FileNotFoundError:
        return None
    except Exception:
        return "⛓️ 监狱状态暂时读不了，这次先不产出，稍后再试。"
    u = (econ.get("users") or {}).get(ctx["uid"]) or {}
    j = u.get("jail") or {}
    left = int(j.get("until", 0) - time.time())
    if left > 0:
        return (f"⛓️ 你还在监狱里（{j.get('reason','')}），还剩{left//60}分{left%60}秒。"
                "/监狱 越狱 或 /监狱 保释。")
    return None

def cmd_raid(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    sess = sess_of(state, "raid", ctx)
    if head in ("开团", "开局", "报名", "加入", "攻击", "出刀") or (not arg and not sess):
        blocked = jail_block_party(ctx)
        if blocked:
            return ok(blocked)
    if head in ("开团", "开局") or (not arg and not sess):
        if sess:
            return ok("⚔️ 已经有一个团了。\n" + _raid_status_text(sess))
        scheduled = None
        m = re.search(r"定时\s*(\d{1,2}):(\d{2})", arg)
        if m:
            scheduled = f"{int(m.group(1)):02d}:{m.group(2)}"
        hard = "困难" in arg
        sess = {"phase": "signup", "host": me(ctx), "players": [me(ctx)],
                "boss": random.choice(RAID_BOSSES), "hard": hard,
                "scheduled": scheduled, "damage": {}, "phase_marks": []}
        set_sess(state, "raid", ctx, sess, RAID_TTL)
        return ok(L(ctx,
            f"⚔️ {ctx['name']} 开团了！Boss「{sess['boss']}」"
            f"{'（困难）' if hard else ''}"
            f"{f'，定时 {scheduled} 开打' if scheduled else ''}。\n"
            "大家 /团本 报名，人齐房主 /团本 开始。出刀耗1行动力，"
            "战力按异世界冒险者算（没建档用基础值）。",
            f"⚔️ レイド募集開始！ボス「{sess['boss']}」。/团本 报名 で参加してね。"))
    if not sess:
        return ok("⚔️ 还没开团。/团本 开团（可加 定时 20:00 / 困难）。")
    if head in ("报名", "加入"):
        if sess["phase"] != "signup":
            return ok("⚔️ 已经开打了，下次早点报名。\n" + _raid_status_text(sess))
        if any(p["uid"] == ctx["uid"] for p in sess["players"]):
            return ok(f"⚔️ {ctx['name']} 已经报名了。")
        if len(sess["players"]) >= 20:
            return ok("⚔️ 团满了（20人）。")
        sess["players"].append(me(ctx))
        return ok(f"⚔️ {ctx['name']} 报名成功！现在{len(sess['players'])}人："
                  + "、".join(p["name"] for p in sess["players"]))
    if head in ("状态", "排行", ""):
        return ok(_raid_status_text(sess))
    if head == "开始":
        if sess["phase"] != "signup":
            return ok(_raid_status_text(sess))
        if sess["host"]["uid"] != ctx["uid"]:
            return ok(f"⚔️ 只有团长 {sess['host']['name']} 能开始。")
        if sess.get("scheduled") and not ctx["rule_break"]:
            now_hm = datetime.now(TZ).strftime("%H:%M")
            if now_hm < sess["scheduled"]:
                return ok(f"⚔️ 定的是 {sess['scheduled']} 开打，现在{now_hm}，"
                          "先报名凑人，到点再 /团本 开始。")
        n = len(sess["players"])
        sess["hp_max"] = int((500 + 400 * n) * (1.6 if sess["hard"] else 1.0))
        sess["hp"] = sess["hp_max"]
        sess["phase"] = "fighting"
        sess["expires"] = time.time() + RAID_TTL
        return ok(f"⚔️ 开打！Boss「{sess['boss']}」血量{sess['hp_max']}，参战{n}人。\n"
                  + _raid_status_text(sess))
    if head in ("攻击", "出刀"):
        if sess["phase"] != "fighting":
            return ok("⚔️ 还没开打，先报名等团长开始。")
        if not any(p["uid"] == ctx["uid"] for p in sess["players"]):
            return ok("⚔️ 你没报名这个团，旁观吧。")
        u = user_of(state, ctx)
        if not ctx["rule_break"] and u["daily"]["raid_hits"] >= RAID_DAILY_HITS:
            return ok(f"⚔️ 你今天已经出过{RAID_DAILY_HITS}刀了，明天再来。")
        ok_ap, ap_note = spend_ap(state, ctx, 1, "团本出刀")
        if not ok_ap:
            return ok(f"⚔️ {ap_note}")
        u["daily"]["raid_hits"] += 1
        power, linked = _raid_power(ctx["uid"])
        crit = random.random() < 0.15
        dmg = int(power * random.uniform(0.8, 1.3) * (1.8 if crit else 1.0))
        sess["hp"] = max(0, sess["hp"] - dmg)
        rec = sess["damage"].setdefault(ctx["uid"], {"name": ctx["name"], "dmg": 0, "hits": 0})
        rec["name"] = ctx["name"]
        rec["dmg"] += dmg
        rec["hits"] += 1
        link_note = "" if linked else "（没读到异世界战力，用基础值120）"
        phase_note = ""
        for mark in (75, 50, 25):
            if sess["hp"] * 100 <= sess["hp_max"] * mark and mark not in sess["phase_marks"]:
                sess["phase_marks"].append(mark)
                ranked = sorted(sess["damage"].items(), key=lambda kv: -kv[1]["dmg"])
                rank_txt = "、".join(f"{v['name']} {v['dmg']}" for _u2, v in ranked[:5])
                phase_note = (f"\n📣 阶段汇总：Boss 血量降到{mark}%以下！"
                              f"当前输出排行：{rank_txt}。")
        if sess["hp"] <= 0:
            return _raid_settle(state, ctx, sess,
                                f"⚔️ {ctx['name']} 一刀{dmg}{'暴击！' if crit else ''}"
                                f"{link_note}，Boss 倒下了！{ap_note}")
        return ok(f"⚔️ {ctx['name']} 出刀造成{dmg}伤害{'（暴击！）' if crit else ''}{link_note}。"
                  f"Boss 剩{sess['hp']}/{sess['hp_max']}。{ap_note}{phase_note}")
    if head in ("结算", "结束"):
        if sess["host"]["uid"] != ctx["uid"] and not ctx["rule_break"]:
            return ok(f"⚔️ 只有团长 {sess['host']['name']} 能结算散团。")
        if sess["phase"] == "signup":
            del_sess(state, "raid", ctx)
            return ok("⚔️ 团解散了，还没开打。")
        return _raid_settle(state, ctx, sess, "⚔️ 团长结算散团。")
    return err("团本用法：/团本 开团[定时 HH:MM][困难]|报名|开始|攻击|排行|状态|结算。")


def _raid_settle(state, ctx, sess, head_text):
    total_dmg = sum(v["dmg"] for v in sess["damage"].values())
    killed = sess["hp"] <= 0
    pool = int((600 if sess["hard"] else 400) * (1.0 if killed else 0.3))
    ranked = sorted(sess["damage"].items(), key=lambda kv: -kv[1]["dmg"])
    lines = [head_text,
             f"{'🎉 讨伐成功' if killed else '💨 没打死'}！Boss「{sess['boss']}」"
             f"总输出{total_dmg}，奖池{pool}金币按输出占比分（周上限{WEEK_RAID_COIN_CAP}，递减）。"]
    if "settle_payouts" not in sess:
        payouts = []
        for uid, v in ranked:
            share = int(pool * v["dmg"] / total_dmg) if total_dmg else 0
            if share <= 0:
                continue
            pu = user_of(state, {"uid": uid, "name": v["name"]})
            rb = ctx["rule_break"] and uid == ctx["uid"]
            if rb:
                amount, note = share, ""
            else:
                got_week = pu["weekly"]["raid_coins"]
                if got_week >= WEEK_RAID_COIN_CAP:
                    amount, note = 0, "（本周团本大奖已达上限）"
                else:
                    mult = 1.0 if got_week < 300 else 0.5
                    amount = min(max(1, int(share * mult)), WEEK_RAID_COIN_CAP - got_week)
                    note = "" if mult == 1.0 else f"（周奖励递减，实得{amount}）"
            payouts.append({"uid": uid, "name": v["name"], "dmg": v["dmg"],
                            "hits": v["hits"], "amount": amount, "note": note,
                            "paid": amount <= 0, "rb": rb})
        sess["settle_payouts"] = payouts
        sess["phase"] = "settling"
        save_state(state)  # 待付清单先落盘, 发奖失败可重试不重复付款
    failed = 0
    for i, p in enumerate(sess["settle_payouts"]):
        amount, note = p["amount"], p["note"]
        if not p["paid"]:
            okc, e = adjust_coins(state, {"uid": p["uid"], "name": p["name"]},
                                  amount, rule_break=p.get("rb"))
            if not okc:
                failed += 1
                note = f"（金币发放失败：{e}，待重试）"
                amount = 0
            else:
                p["paid"] = True
                pu = user_of(state, {"uid": p["uid"], "name": p["name"]})
                pu["weekly"]["raid_coins"] += amount
        lines.append(f"{i + 1}. {p['name']} 输出{p['dmg']}（{p['hits']}刀），奖励{amount}金币{note}")
    if not sess["settle_payouts"]:
        lines.append("还没人出刀。")
    if failed:
        lines.append(f"⚠️ {failed}笔奖金没发出去，记录保留，团长 /团本 结算 重试（已付的不重复付）。")
    else:
        del_sess(state, "raid", ctx)
    return ok("\n".join(lines))


# ------------------------------------------------------------------ 动物园 + 狩猎
ANIMALS = [  # (名字, 稀有度, 权重, 精华值)
    ("小仓鼠", "普通", 20, 1), ("麻雀", "普通", 20, 1), ("小乌龟", "普通", 16, 1),
    ("橘猫", "普通", 16, 2), ("柴犬", "普通", 14, 2), ("小兔子", "普通", 14, 2),
    ("刺猬", "稀有", 8, 4), ("猫头鹰", "稀有", 8, 4), ("小狐狸", "稀有", 7, 5),
    ("企鹅", "稀有", 6, 5), ("水獭", "稀有", 6, 5), ("羊驼", "稀有", 5, 6),
    ("熊猫", "史诗", 3, 10), ("雪豹", "史诗", 2, 12), ("白鹿", "史诗", 2, 12),
    ("九尾狐", "传说", 1, 25), ("麒麟", "传说", 1, 30),
]
ANIMAL_MAP = {a[0]: a for a in ANIMALS}
ZOO_DAILY_CAPTURES = 3


def _roll_animal():
    return random.choices(ANIMALS, weights=[a[2] for a in ANIMALS])[0]


def _econ_collection(uid):
    """只读 batch2 收集数据（econ_state collection）；读不到返回 None。"""
    try:
        with open(ECON_STATE, encoding="utf-8") as f:
            econ = json.load(f)
        u = (econ.get("users") or {}).get(uid)
        if not u:
            return None
        coll = u.get("collection")
        return coll if isinstance(coll, dict) else None
    except Exception:
        return None


def _econ_deduct_cards(uid, name, count, legacy):
    """带锁扣 batch2 collection 本体(至少留1张), 并迁移 legacy econ_sacrificed。
    返回实际为本次献祭扣掉的张数, 失败返回 None。"""
    import fcntl
    os.makedirs(os.path.dirname(ECON_STATE), exist_ok=True)
    fd = os.open(ECON_STATE + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with open(ECON_STATE, encoding="utf-8") as f:
                econ = json.load(f)
        except FileNotFoundError:
            return 0
        except Exception:
            return None  # 坏JSON fail-closed, 不覆盖
        u = (econ.get("users") or {}).get(uid)
        if not u or not isinstance(u.get("collection"), dict):
            return 0
        coll = u["collection"]
        have = coll.get(name, 0)
        # legacy: 以前只记数没扣本体, 先从本体扣掉(留1张), 历史已双变现部分无法追回
        legacy_deduct = min(legacy, max(0, have - 1))
        have -= legacy_deduct
        use = min(count, max(0, have - 1))
        have -= use
        if have > 0:
            coll[name] = have
        else:
            coll.pop(name, None)
        tmp = f"{ECON_STATE}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(econ, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, ECON_STATE)
        return use
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

def cmd_zoo(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    u = user_of(state, ctx)
    if head in ("图鉴", "收藏", "状态", ""):
        lines = [L(ctx, f"🦁 {ctx['name']} 的动物园：精华{u['essence']}。",
                   f"🦁 {ctx['name']} の動物園：精華{u['essence']}。")]
        if u["zoo"]:
            items = sorted(u["zoo"].items(), key=lambda kv: -kv[1])
            lines.append("动物：" + "、".join(
                f"{name}×{n}（{ANIMAL_MAP.get(name, ('', '普通'))[1]}）"
                for name, n in items))
            dups = sum(n - 1 for n in u["zoo"].values() if n > 1)
            if dups:
                lines.append(f"其中重复{dups}只可献祭：/动物园 献祭 <名字> [数量]。")
        else:
            lines.append("还没有动物。/动物园 捕捉（耗1行动力）或 /狩猎 开始 挂机抓。")
        econ = _econ_collection(ctx["uid"])
        if econ:
            econ_dups = {k: v - 1 - u["econ_sacrificed"].get(k, 0)
                         for k, v in econ.items()
                         if v - 1 - u["econ_sacrificed"].get(k, 0) > 0}
            if econ_dups:
                lines.append("收集图鉴里可献祭的重复卡：" +
                             "、".join(f"{k}×{v}" for k, v in list(econ_dups.items())[:8])
                             + "（/动物园 献祭 <名字>，每张换2精华，会扣掉重复卡本体、留1张）。")
        lines.append("/动物园 捕捉｜/动物园 献祭 <名>｜/动物园 兑换金币（10精华=50金币）")
        return ok("\n".join(lines))
    if head == "捕捉":
        blocked = jail_block_party(ctx)
        if blocked:
            return ok(blocked)
        if not ctx["rule_break"] and u["daily"]["captures"] >= ZOO_DAILY_CAPTURES:
            return ok(f"🦁 今天已经捕捉{ZOO_DAILY_CAPTURES}次了，明天再来（狩猎挂机也能抓）。")
        ok_ap, ap_note = spend_ap(state, ctx, 1, "动物园捕捉")
        if not ok_ap:
            return ok(f"🦁 {ap_note}")
        u["daily"]["captures"] += 1
        name, rarity, _w, essence = _roll_animal()
        u["zoo"][name] = u["zoo"].get(name, 0) + 1
        dup_note = f"（第{u['zoo'][name]}只，重复的可以献祭换{essence}精华）" \
            if u["zoo"][name] > 1 else "（新伙伴！）"
        return ok(f"🦁 {ctx['name']} 捕捉到「{name}」（{rarity}）{dup_note}。{ap_note}")
    if head == "献祭":
        blocked = jail_block_party(ctx)
        if blocked:
            return ok(blocked)
        parts = rest.split()
        if not parts:
            return err("献祭用法：/动物园 献祭 <名字> [数量]。")
        name = parts[0]
        count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
        count = max(1, min(count, 99))
        own_dup = max(0, u["zoo"].get(name, 0) - 1)
        use_own = min(count, own_dup)
        gained = 0
        if use_own:
            u["zoo"][name] -= use_own
            gained += use_own * ANIMAL_MAP.get(name, ("", "", 0, 2))[3]
        left = count - use_own
        use_econ = 0
        if left > 0:
            econ = _econ_collection(ctx["uid"]) or {}
            legacy = u["econ_sacrificed"].get(name, 0)
            econ_dup = max(0, econ.get(name, 0) - 1 - legacy)
            want = min(left, econ_dup)
            if want:
                deducted = _econ_deduct_cards(ctx["uid"], name, want, legacy)
                if deducted is None:
                    if use_own:
                        u["zoo"][name] += use_own  # 回滚动物扣除
                    return ok("收集数据暂时读不了，这次没献祭、没扣东西，稍后再试。")
                use_econ = deducted
                u["econ_sacrificed"].pop(name, None)  # legacy已迁移扣本体
                gained += use_econ * 2
        if use_own + use_econ == 0:
            return ok(f"🦁 「{name}」没有可献祭的重复（动物园里{u['zoo'].get(name, 0)}只，"
                      "至少留1只；收集图鉴重复卡也可献祭）。")
        u["essence"] += gained
        src = []
        if use_own:
            src.append(f"动物{use_own}只")
        if use_econ:
            src.append(f"收集卡{use_econ}张")
        return ok(f"✨ 献祭{'、'.join(src)}「{name}」，获得精华{gained}（现有{u['essence']}）。"
                  "/动物园 兑换金币 换金币。")
    if head in ("兑换金币", "兑换"):
        blocked = jail_block_party(ctx)
        if blocked:
            return ok(blocked)
        if u["essence"] < 10:
            return ok(f"🦁 精华不够：10精华换50金币，你现在{u['essence']}精华。")
        max_times = u["essence"] // 10
        def amount_for(times):
            if ctx["rule_break"]:
                return times * 50
            got = u["daily"]["reward_got"]
            if got >= DAILY_REWARD_CAP:
                return 0
            mult = 1.0 if got < 100 else 0.5 if got < 160 else 0.25
            return min(max(1, int(times * 50 * mult)), DAILY_REWARD_CAP - got)
        best = amount_for(max_times)
        if best <= 0:
            return ok(f"🦁 今日派对奖励已达上限，精华先留着（{u['essence']}精华没扣），明天再换。")
        times = next(t for t in range(1, max_times + 1) if amount_for(t) >= best)
        u["essence"] -= times * 10
        got, note = award(state, ctx, me(ctx), times * 50)
        if got <= 0:
            u["essence"] += times * 10  # 发放失败退回精华
            return ok(f"💰 兑换没成功，精华已退回（{u['essence']}精华）{note}。")
        return ok(f"💰 用{times * 10}精华兑换{got}金币{note}（剩精华{u['essence']}）。")
    return err("动物园用法：/动物园 图鉴|捕捉|献祭 <名>[数量]|兑换金币。")


HUNT_CAP_HOURS = 24


def _hunt_loot(hours):
    """挂机收益：每小时约1次遭遇，合并战报。返回 (animals, essence, report)。"""
    encounters = max(1, int(hours * random.uniform(0.8, 1.4)))
    animals, essence, wins = {}, 0, 0
    for _ in range(encounters):
        if random.random() < 0.75:
            wins += 1
            name, _r, _w, ess = _roll_animal()
            if random.random() < 0.55:
                animals[name] = animals.get(name, 0) + 1
            else:
                essence += max(1, ess // 2)
        else:
            essence += 1
    report = [f"遭遇{encounters}次，胜{wins}次"]
    if animals:
        report.append("抓到：" + "、".join(f"{k}×{v}" for k, v in animals.items()))
    if essence:
        report.append(f"精华+{essence}")
    return animals, essence, report


def cmd_hunt(state, ctx, arg):
    arg = (arg or "").strip()
    head, _, rest = arg.partition(" ")
    rest = rest.strip()
    u = user_of(state, ctx)
    party = sess_of(state, "hunt_party", ctx)
    if head in ("开始", "出发", "加入", "结算", "回来"):
        blocked = jail_block_party(ctx)
        if blocked:
            return ok(blocked)
    if head in ("开始", "出发"):
        if u.get("hunt"):
            hrs = min(HUNT_CAP_HOURS, (time.time() - u["hunt"]["since"]) / 3600)
            return ok(f"🏹 你已经在狩猎了（已挂{hrs:.1f}小时，封顶{HUNT_CAP_HOURS}h）。"
                      "/狩猎 结算 领收益。")
        ok_ap, ap_note = spend_ap(state, ctx, 1, "挂机狩猎")
        if not ok_ap:
            return ok(f"🏹 {ap_note}")
        group_hunt = "组队" in arg
        u["hunt"] = {"since": time.time(), "party": group_hunt}
        if group_hunt:
            if party and party.get("phase") == "hunting":
                return ok("🏹 群里已经有组队狩猎了，你改为单人狩猎。/狩猎 结算 领收益。")
            party = {"phase": "hunting", "host": me(ctx), "players": [me(ctx)],
                     "since": time.time()}
            set_sess(state, "hunt_party", ctx, party, 48 * 3600)
            return ok(L(ctx,
                f"🏹 {ctx['name']} 发起组队狩猎！队友 /狩猎 加入 一起挂机，"
                f"离线也算、封顶{HUNT_CAP_HOURS}小时，队长 /狩猎 结算 合并战报一起发。{ap_note}",
                f"🏹 {ctx['name']} がチーム狩猟を開始！/狩猎 加入 で参加。"))
        return ok(f"🏹 {ctx['name']} 出发挂机狩猎了，离线也算、封顶{HUNT_CAP_HOURS}小时。"
                  f"回来 /狩猎 结算 领动物和精华。{ap_note}")
    if head == "加入":
        if not party or party.get("phase") != "hunting":
            return ok("🏹 群里没有组队狩猎。/狩猎 开始 组队 发起，或 /狩猎 开始 单人挂。")
        if any(p["uid"] == ctx["uid"] for p in party["players"]):
            return ok("🏹 你已经在队里了。")
        if len(party["players"]) >= 4:
            return ok("🏹 队伍满了（4人）。")
        if u.get("hunt"):
            return ok("🏹 你已经在单人狩猎了，先 /狩猎 结算 再加入。")
        ok_ap, ap_note = spend_ap(state, ctx, 1, "组队狩猎")
        if not ok_ap:
            return ok(f"🏹 {ap_note}")
        party["players"].append(me(ctx))
        u["hunt"] = {"since": party["since"], "party": True}
        return ok(f"🏹 {ctx['name']} 加入狩猎队（{len(party['players'])}/4人："
                  + "、".join(p["name"] for p in party["players"]) + f"）。{ap_note}")
    if head in ("状态", ""):
        if party and party.get("phase") == "hunting":
            hrs = min(HUNT_CAP_HOURS, (time.time() - party["since"]) / 3600)
            return ok(f"🏹 组队狩猎中：{'、'.join(p['name'] for p in party['players'])}，"
                      f"已挂{hrs:.1f}/{HUNT_CAP_HOURS}小时，队长 {party['host']['name']} /狩猎 结算。")
        if u.get("hunt"):
            hrs = min(HUNT_CAP_HOURS, (time.time() - u["hunt"]["since"]) / 3600)
            return ok(f"🏹 {ctx['name']} 狩猎挂机中，已挂{hrs:.1f}/{HUNT_CAP_HOURS}小时。"
                      "/狩猎 结算 领收益。")
        return ok(f"🏹 还没出发。/狩猎 开始 单人挂机（耗1行动力，封顶{HUNT_CAP_HOURS}h），"
                  "或 /狩猎 开始 组队 拉人一起。")
    if head in ("结算", "回来"):
        if party and party.get("phase") == "hunting" and \
                any(p["uid"] == ctx["uid"] for p in party["players"]):
            if party["host"]["uid"] != ctx["uid"]:
                return ok(f"🏹 组队狩猎由队长 {party['host']['name']} 结算。")
            hours = min(HUNT_CAP_HOURS, max(0.0, (time.time() - party["since"]) / 3600))
            if hours < 0.05 and not ctx["rule_break"]:
                return ok("🏹 刚出发没多久，再挂一会儿（至少几分钟）再结算。")
            lines = [f"🏹 组队狩猎战报（挂机{hours:.1f}小时，封顶{HUNT_CAP_HOURS}h）："]
            for p in party["players"]:
                pu = user_of(state, {"uid": p["uid"], "name": p["name"]})
                animals, essence, report = _hunt_loot(hours)
                for name, n in animals.items():
                    pu["zoo"][name] = pu["zoo"].get(name, 0) + n
                pu["essence"] += essence
                pu["hunt"] = None
                lines.append(f"· {p['name']}：{'，'.join(report)}")
            del_sess(state, "hunt_party", ctx)
            lines.append("动物进了各自的动物园，/动物园 图鉴 查看。")
            return ok("\n".join(lines))
        if not u.get("hunt"):
            return ok("🏹 你没在狩猎。/狩猎 开始 出发。")
        hours = min(HUNT_CAP_HOURS, max(0.0, (time.time() - u["hunt"]["since"]) / 3600))
        if hours < 0.05 and not ctx["rule_break"]:
            return ok("🏹 刚出发没多久，再挂一会儿（至少几分钟）再结算。")
        if not ctx["rule_break"] and u["daily"]["hunt_settles"] >= 3:
            return ok("🏹 今天狩猎结算次数到上限了，明天再来。")
        u["daily"]["hunt_settles"] += 1
        animals, essence, report = _hunt_loot(hours)
        for name, n in animals.items():
            u["zoo"][name] = u["zoo"].get(name, 0) + n
        u["essence"] += essence
        u["hunt"] = None
        return ok(f"🏹 {ctx['name']} 狩猎结算（挂机{hours:.1f}小时，封顶{HUNT_CAP_HOURS}h）："
                  + "，".join(report) + "。动物进了动物园，/动物园 图鉴 查看。")
    return err("狩猎用法：/狩猎 开始[组队]|加入|状态|结算。")


HANDLERS = {
    "say_guess": cmd_say_guess, "draw_guess": cmd_draw_guess,
    "song_guess": cmd_song_guess, "hanabi": cmd_hanabi,
    "codename": cmd_codename, "bomb": cmd_bomb,
    "telepathy": cmd_telepathy, "vn": cmd_vn,
    "raid": cmd_raid, "zoo": cmd_zoo, "hunt": cmd_hunt,
    "你说我猜": cmd_say_guess, "你画我猜": cmd_draw_guess, "猜歌": cmd_song_guess,
    "烟花": cmd_hanabi, "双人代号": cmd_codename, "拆弹": cmd_bomb,
    "心灵感应": cmd_telepathy, "视觉小说": cmd_vn, "团本": cmd_raid,
    "动物园": cmd_zoo, "狩猎": cmd_hunt,
}


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "--selftest":
        run_selftest()
        return
    if not argv or argv[0] not in HANDLERS:
        print(json.dumps(err("未知命令。可用：" + "/".join(
            k for k in HANDLERS if k.isascii())), ensure_ascii=False))
        return
    sub = argv[0]
    ctx_raw, arg = "{}", ""
    i = 1
    while i < len(argv):
        if argv[i] == "--ctx" and i + 1 < len(argv):
            ctx_raw = argv[i + 1]
            i += 2
        elif argv[i] == "--arg" and i + 1 < len(argv):
            arg = argv[i + 1]
            i += 2
        else:
            i += 1
    ctx = parse_ctx(ctx_raw)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        state = load_state()
        result = HANDLERS[sub](state, ctx, arg)
        save_state(state)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    print(json.dumps(result, ensure_ascii=False))


# ------------------------------------------------------------------ 自测
def run_selftest():
    global DRY
    DRY = True
    random.seed(20261218)
    checks = []

    def check(name, cond, extra=""):
        checks.append((name, bool(cond), extra))
        if not cond:
            print(f"FAIL {name} {extra}")

    def C(uid, name, platform="tg", group="g1", kind="group", rb=False,
          mentions=None, lang="zh"):
        return {"platform": platform, "group_key": group, "group_kind": kind,
                "uid": uid, "name": name, "raw_id": f"raw-{uid}",
                "rule_break": rb, "mentions": mentions or [], "caps": {},
                "menu_lang": lang}

    A, B = C("a", "甲"), C("b", "乙")
    Aqq, Bqq = C("a", "甲", "qq"), C("b", "乙", "qq")
    Adc = C("a", "甲", "dc", lang="ja")

    # 你说我猜 TG：主持人私聊收词 -> 描述 -> 抢答 -> 换主持
    st = {}
    r = cmd_say_guess(st, A, "开局")
    check("say开局dm", r["ok"] and r.get("dm_actions"), str(r))
    r = cmd_say_guess(st, C("a", "甲", kind="c2c", group="dm-a"), "出题 冰箱")
    check("say出题", r["ok"] and "收好了" in r["text"], str(r))
    r = cmd_say_guess(st, A, "描述 厨房里的大个子")
    check("say描述", r["ok"] and "描述" in r["text"], str(r))
    r = cmd_say_guess(st, A, "猜 冰箱")
    check("say主持不能猜", "不能自己猜" in r["text"], str(r))
    r = cmd_say_guess(st, B, "猜 冰箱")
    check("say答对换主持", "首答对" in r["text"] and r.get("dm_actions")
          and st["games"]["say_guess"]["tg:g1"]["host"]["uid"] == "b", str(r))
    # 你说我猜 QQ 降级机器人出题
    st = {}
    r = cmd_say_guess(st, Aqq, "开局")
    check("sayQQ降级明说", "降级为机器人出题" in r["text"] and "线索" in r["text"], str(r))
    word = st["games"]["say_guess"]["qq:g1"]["word"]
    r = cmd_say_guess(st, Bqq, f"猜 {word}")
    check("sayQQ答对", "首答对" in r["text"], str(r))
    r = cmd_say_guess(st, Bqq, "结束")
    check("say结算", "结束" in r["text"], str(r))

    # 你画我猜 TG dm 题目 / QQ 画布降级
    st = {}
    r = cmd_draw_guess(st, A, "开局")
    word = st["games"]["draw_guess"]["tg:g1"]["word"]
    check("draw开局dm含词", r.get("dm_actions")
          and word in r["dm_actions"][0]["targets"][0]["text"]
          and word not in r["text"], str(r))
    r = cmd_draw_guess(st, B, f"猜 {word}")
    check("draw答对换画手", "猜对了" in r["text"] and r.get("dm_actions"), str(r))
    st = {}
    r = cmd_draw_guess(st, Aqq, "开局")
    check("drawQQ画布降级", "机器人画布" in r["text"] and "画布" in r["text"], str(r))
    r = cmd_draw_guess(st, Aqq, "提示")
    check("draw提示放层", "画布" in r["text"], str(r))

    # 猜歌
    st = {}
    r = cmd_song_guess(st, A, "开局 3")
    check("song开局", "猜歌开局" in r["text"] and "不放音频" in r["text"], str(r))
    sess = st["games"]["song_guess"]["tg:g1"]
    title = SONGS[sess["order"][sess["idx"]]][0]
    r = cmd_song_guess(st, B, "提示")
    check("song提示", "提示" in r["text"], str(r))
    r = cmd_song_guess(st, B, f"猜 {title}")
    check("song答对减半", "猜对了" in r["text"] and "+5分" in r["text"], str(r))
    r = cmd_song_guess(st, A, "跳过")
    check("song跳过", "上一题是" in r["text"], str(r))
    r = cmd_song_guess(st, A, "结束")
    check("song结算", "结算" in r["text"], str(r))

    # 烟花双人
    st = {}
    r = cmd_hanabi(st, C("a", "甲", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    check("hanabi大厅@人", "2/4" in r["text"], str(r))
    r = cmd_hanabi(st, A, "开始")
    sess = st["games"]["hanabi"]["tg:g1"]
    check("hanabi开始dm", r.get("dm_actions") and len(r["dm_actions"][0]["targets"]) == 2, str(r))
    check("hanabi手牌不进群文本", all(
        _card_text(c) not in r["text"] for h in sess["hands"].values() for c in h), str(r))
    partner_card = sess["hands"]["b"][0]
    r = cmd_hanabi(st, A, f"提示 {partner_card[0]}")
    check("hanabi提示", "提示" in r["text"] and sess["tokens"] == 7, str(r))
    r = cmd_hanabi(st, B, "弃牌 1")
    check("hanabi弃牌回币", "弃掉" in r["text"] and sess["tokens"] == 8, str(r))
    sess["hands"]["a"][0] = ["红", 1]
    r = cmd_hanabi(st, A, "出牌 1")
    check("hanabi出牌成功", "升空" in r["text"] and sess["stacks"]["红"] == 1, str(r))
    r = cmd_hanabi(st, B, "状态")
    check("hanabi状态", "烟花进度" in r["text"], str(r))
    st = {}
    cmd_hanabi(st, C("a", "甲", "qq", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_hanabi(st, Aqq, "开始")
    check("hanabiQQ公开降级", "公开版" in r["text"] and "自觉" in r["text"], str(r))

    # 双人代号
    st = {}
    cmd_codename(st, C("a", "甲", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_codename(st, A, "开始")
    sess = st["games"]["codename"]["tg:g1"]
    check("code开始dm密钥", r.get("dm_actions")
          and len(r["dm_actions"][0]["targets"]) == 2, str(r))
    r = cmd_codename(st, A, "线索 水果 2")
    check("code线索", "线索" in r["text"], str(r))
    agent_idx = next(i for i, v in enumerate(sess["keys"]["a"]) if v == "agent")
    r = cmd_codename(st, B, f"猜 {agent_idx + 1}")
    check("code猜中特工", "猜中特工" in r["text"], str(r))
    neutral_idx = next(i for i, v in enumerate(sess["keys"]["a"])
                       if v == "neutral" and not sess["found"][i])
    r = cmd_codename(st, B, f"猜 {neutral_idx + 1}")
    check("code路人换回合", "路人" in r["text"] and sess["turn"] == 1, str(r))
    st = {}
    cmd_codename(st, C("a", "甲", "qq", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_codename(st, Aqq, "开始")
    check("codeQQ公开降级", "公开版" in r["text"], str(r))

    # 拆弹
    st = {}
    cmd_bomb(st, C("a", "甲", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_bomb(st, A, "开始")
    sess = st["games"]["bomb"]["tg:g1"]
    check("bomb开始dm分工", r.get("dm_actions")
          and "拆弹手" in r["dm_actions"][0]["targets"][0]["text"]
          and "手册" in r["dm_actions"][0]["targets"][1]["text"], str(r))
    check("bomb群文本不泄炸弹", "电线：" not in r["text"], str(r))
    sol = sess["solution"]
    wrong_wire = next(i for i in range(len(sess["bomb"]["wires"]))
                      if i != sol["wire_idx"])
    r = cmd_bomb(st, A, f"剪线 {wrong_wire + 1}")
    check("bomb剪错失误", "不对" in r["text"] and sess["strikes"] == 1, str(r))
    r = cmd_bomb(st, B, f"剪线 {sol['wire_idx'] + 1}")
    check("bomb专家不能操作", "只有拆弹手" in r["text"], str(r))
    r = cmd_bomb(st, A, f"剪线 {sol['wire_idx'] + 1}")
    check("bomb剪对", "正确" in r["text"], str(r))
    r = cmd_bomb(st, A, f"按钮 {sol['button']}")
    check("bomb按钮对", "正确" in r["text"], str(r))
    for sym in sol["symbols"]:
        r = cmd_bomb(st, A, f"符号 {sym}")
    check("bomb拆弹成功", "拆弹成功" in r["text"], str(r))
    r = cmd_bomb(st, A, "手册")
    check("bomb手册本地", "拆弹手册" in r["text"], str(r))
    st = {}
    cmd_bomb(st, C("a", "甲", "qq", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_bomb(st, Aqq, "开始")
    check("bombQQ公开降级", "公开版" in r["text"] and "倒计时" in r["text"], str(r))

    # 心灵感应
    st = {}
    cmd_telepathy(st, C("a", "甲", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_telepathy(st, A, "开始")
    check("tele开始dm题目", r.get("dm_actions"), str(r))
    r = cmd_telepathy(st, A, "出 苹果")
    check("tele群里出词被拦", "私聊" in r["text"], str(r))
    r = cmd_telepathy(st, C("a", "甲", kind="c2c", group="dm-a"), "出 苹果")
    check("tele出词等待", "等搭档" in r["text"], str(r))
    r = cmd_telepathy(st, C("b", "乙", kind="c2c", group="dm-b"), "出 苹果")
    check("tele撞词揭晓", "撞词" in r["text"] and r.get("dm_actions"), str(r))
    st = {}
    cmd_telepathy(st, C("a", "甲", "qq", mentions=[{"uid": "b", "name": "乙"}]), "开局")
    r = cmd_telepathy(st, Aqq, "开始")
    check("teleQQ降级明说", "机器人出题版" in r["text"], str(r))
    secret = st["games"]["telepathy"]["qq:g1"]["secret"]
    r = cmd_telepathy(st, Aqq, f"猜 {secret}")
    check("teleQQ猜中推进", "猜中" in r["text"], str(r))

    # 视觉小说
    st = {}
    r = cmd_vn(st, A, "开局 雨夜便利店")
    check("vn群开局", "雨夜便利店" in r["text"] and "选项" in r["text"], str(r))
    cmd_vn(st, A, "投票 1")
    cmd_vn(st, B, "投票 1")
    r = cmd_vn(st, A, "推进")
    check("vn投票推进", "投票结果" in r["text"], str(r))
    cmd_vn(st, A, "投票 1")
    cmd_vn(st, B, "投票 2")
    r = cmd_vn(st, A, "推进")
    check("vn到达结局", "结局" in r["text"] and "完" in r["text"], str(r))
    r = cmd_vn(st, A, "开局 个人 星尘邮局")
    check("vn个人开局", "个人模式" in r["text"], str(r))
    r = cmd_vn(st, A, "选 1")
    check("vn个人选", "邮差说" in r["text"], str(r))
    r = cmd_vn(st, A, "存档")
    check("vn存档", "已存档" in r["text"], str(r))
    r = cmd_vn(st, A, "读档")
    check("vn读档", "读档成功" in r["text"], str(r))
    check("vn三剧本", len(VN_STORIES) == 3 and all(
        any(not c for _t, c in s["nodes"].values()) for s in VN_STORIES.values()))

    # 团本
    st = {}
    r = cmd_raid(st, A, "开团 定时 23:59")
    check("raid定时开团", "定时 23:59" in r["text"], str(r))
    r = cmd_raid(st, B, "报名")
    check("raid报名", "报名成功" in r["text"], str(r))
    r = cmd_raid(st, A, "开始")
    check("raid定时未到拦截", "先报名凑人" in r["text"], str(r))
    st = {}
    cmd_raid(st, A, "开团")
    cmd_raid(st, B, "报名")
    r = cmd_raid(st, A, "开始")
    sess = st["games"]["raid"]["tg:g1"]
    check("raid开始血条", "开打" in r["text"] and "█" in r["text"], str(r))
    r = cmd_raid(st, B, "攻击")
    check("raid攻击耗AP", "出刀造成" in r["text"] and "行动力-1" in r["text"], str(r))
    sess["hp"] = int(sess["hp_max"] * 0.7)
    r = cmd_raid(st, A, "攻击")
    check("raid阶段汇总", "阶段汇总" in r["text"], str(r))
    sess["hp"] = 1
    r = cmd_raid(st, C("b", "乙", rb=True), "攻击")
    check("raid击杀结算", "讨伐成功" in r["text"] and "输出" in r["text"], str(r))
    check("raid周上限记录", st["users"]["b"]["weekly"]["raid_coins"] > 0,
          str(st["users"]["b"]))

    # 动物园
    st = {}
    r = cmd_zoo(st, A, "捕捉")
    check("zoo捕捉", "捕捉到" in r["text"] and "行动力-1" in r["text"], str(r))
    u = user_of(st, A)
    u["zoo"]["橘猫"] = 3
    r = cmd_zoo(st, A, "献祭 橘猫 2")
    check("zoo献祭重复", "精华4" in r["text"] and u["zoo"]["橘猫"] == 1, str(r))
    r = cmd_zoo(st, A, "献祭 橘猫")
    check("zoo留一只", "没有可献祭" in r["text"], str(r))
    u["essence"] = 25
    r = cmd_zoo(st, A, "兑换金币")
    check("zoo精华兑换", "兑换" in r["text"] and u["essence"] == 5, str(r))
    r = cmd_zoo(st, A, "图鉴")
    check("zoo图鉴", "动物园" in r["text"], str(r))

    # 狩猎
    st = {}
    r = cmd_hunt(st, A, "开始")
    check("hunt开始", "出发" in r["text"] and "行动力-1" in r["text"], str(r))
    u = user_of(st, A)
    u["hunt"]["since"] = time.time() - 100 * 3600
    r = cmd_hunt(st, A, "结算")
    check("hunt结算封顶24h", "24.0小时" in r["text"] and u["hunt"] is None, str(r))
    st = {}
    r = cmd_hunt(st, A, "开始 组队")
    check("hunt组队发起", "组队狩猎" in r["text"], str(r))
    r = cmd_hunt(st, B, "加入")
    check("hunt组队加入", "加入狩猎队" in r["text"], str(r))
    st["games"]["hunt_party"]["tg:g1"]["since"] = time.time() - 5 * 3600
    r = cmd_hunt(st, B, "结算")
    check("hunt非队长不能结算", "队长" in r["text"], str(r))
    r = cmd_hunt(st, A, "结算")
    check("hunt合并战报", "组队狩猎战报" in r["text"] and "甲" in r["text"]
          and "乙" in r["text"], str(r))

    # 奖励递减与 rule_break
    st = {}
    u = user_of(st, A)
    u["daily"]["reward_got"] = DAILY_REWARD_CAP
    got, note = award(st, A, me(A), 50)
    check("reward日上限", got == 0 and "上限" in note, f"{got} {note}")
    got, _n = award(st, C("a", "甲", rb=True), me(A), 50)
    check("reward指定的人跳过", got == 50, str(got))
    st = {}
    cmd_song_guess(st, A, "开局")
    sess = st["games"]["song_guess"]["tg:g1"]
    title = SONGS[sess["order"][sess["idx"]]][0]
    cmd_song_guess(st, B, "猜 不对的歌")
    r = cmd_song_guess(st, B, f"猜 {title}")
    check("cooldown拦截", "太快" in r["text"], str(r))
    r = cmd_song_guess(st, C("b", "乙", rb=True), f"猜 {title}")
    check("cooldown指定的人跳过", "猜对了" in r["text"], str(r))

    # 日文关键文案
    st = {}
    r = cmd_say_guess(st, Adc, "开局")
    check("ja文案", "言葉当て" in r["text"], str(r))
    st = {}
    r = cmd_raid(st, Adc, "开团")
    check("ja团本文案", "レイド" in r["text"], str(r))

    # catalog 示例原样可跑
    catalog_path = os.path.join(BASE, "data", "batch3", "catalog_party.json")
    if os.path.exists(catalog_path):
        catalog = json.load(open(catalog_path, encoding="utf-8"))
        check("catalog条数", len(catalog) == 11, str(len(catalog)))
        sub_by_cmd = {"你说我猜": "say_guess", "你画我猜": "draw_guess",
                      "猜歌": "song_guess", "烟花": "hanabi", "双人代号": "codename",
                      "拆弹": "bomb", "心灵感应": "telepathy", "视觉小说": "vn",
                      "团本": "raid", "动物园": "zoo", "狩猎": "hunt"}
        for entry in catalog:
            for field in ("cmd", "aliases", "ja", "en", "tw", "category", "desc",
                          "desc_ja", "desc_en", "example", "groups", "platforms",
                          "reserved"):
                if field not in entry:
                    check(f"catalog字段{entry.get('cmd')}.{field}", False)
            example = entry["example"].lstrip("/")
            cmd_name, _, ex_arg = example.partition(" ")
            sub = sub_by_cmd.get(entry["cmd"])
            check(f"example映射{entry['cmd']}", sub is not None
                  and cmd_name == entry["cmd"], example)
            r = HANDLERS[sub]({}, C("a", "甲"), ex_arg.strip())
            check(f"example可跑{entry['example']}", r.get("ok") and r.get("text"), str(r))
    else:
        check("catalog存在", False, catalog_path)

    failed = [c for c in checks if not c[1]]
    print(f"selftest: {len(checks) - len(failed)}/{len(checks)} passed")
    if failed:
        for name, _ok, extra in failed:
            print(f"  FAIL {name}: {extra[:200]}")
        sys.exit(1)
    print("selftest OK")


if __name__ == "__main__":
    main()
