#!/usr/bin/env python3
"""群管(项目口径: 复刻但默认关闭、按群开启; 踢人单独开关默认关)。

范围: /群管 总开关与状态、/禁言 @人 时长、/解禁 @人、
敏感词分级(/敏感词 加 词 [撤回|禁言|踢人] 默认撤回, 禁言默认10分钟可调 /敏感词 禁言时长, 踢人级需踢人双开关开才真踢否则只撤回明说)、刷屏监控(同人短时多条
提醒/撤回, 阈值可调)、入群审核提示、全员禁言开关(平台支持才真做)、
踢人(/踢人 开|关 单独开关, 总开关+踢人开关双开才踢 @人)。
入群欢迎不在本文件：默认关、按群开、可自定义模板，见 batch4_revive.py
的 welcome/welcome_event（与群管同为默认关口径）。
QQ/TG/DC 共用 dispatch; Discord 日文。权限限 owner/管理员/信任名单
(rule_break, 群里不点名只说主人/管理员)开启与操作。默认关, 总开关关不执行。
CLI: python3 group_admin.py <sub> --ctx '<json>' --arg '<参数>'
内部 sub(桥 ambient/入群事件): msg_check(arg=消息文本) / join_event(arg=members json)
状态 data/group_admin_state.json 0600, env GROUP_ADMIN_STATE 覆盖自测。
动作经 action 回桥执行: mute/unmute(已有) / recall(撤当前消息) /
mute_all(全员禁言, 桥按平台能力做, 不支持回明说) / kick(踢人:
TG ban+unban、DC 需 Kick Members 权限, QQ 官方无接口 dispatch 直接明说)。
"""
import argparse, fcntl, json, os, re, sys, time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("GROUP_ADMIN_STATE") or os.path.join(
    BASE, "data", "group_admin_state.json")
MAX_WORDS = 200
MUTE_MIN, MUTE_MAX = 10, 7 * 86400  # 禁言时长 10秒~7天

class Fail(Exception):
    pass

def emit(o):
    print(json.dumps(o, ensure_ascii=False)); sys.exit(0)

def ok(text, **kw):
    return {"ok": True, "text": text, **kw}

def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            st = json.load(open(STATE_PATH, encoding="utf-8"))
        except FileNotFoundError:
            st = {}
        except Exception:
            raise Fail("群管状态文件损坏，已停下没敢覆盖，找主人处理。")
        if not isinstance(st, dict):
            raise Fail("群管状态文件格式异常，已停下没敢覆盖。")
        st.setdefault("groups", {})
        r = fn(st)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.chmod(tmp, 0o600); os.replace(tmp, STATE_PATH)
        return r
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)

def norm_ctx(ctx):
    ctx = dict(ctx or {})
    ctx["platform"] = {"telegram": "tg", "discord": "dc",
                       "weixin": "wechat"}.get(
        str(ctx.get("platform", "")).lower(),
        str(ctx.get("platform", "")).lower())
    ctx["uid"] = str(ctx.get("uid") or "")
    ctx["name"] = str(ctx.get("name") or "群友")[:64]
    gk = str(ctx.get("group_key") or "")
    for p in ("tg:", "dc:", "qq:"):
        if gk.startswith(p):
            gk = gk[len(p):]; break
    ctx["group_key"] = gk
    ctx.setdefault("group_kind", "unknown")
    return ctx

def gkey(ctx):
    return f"{ctx['platform']}:{ctx['group_key']}"

def group(st, ctx):
    g = st["groups"].setdefault(gkey(ctx), {
        "platform": ctx["platform"], "group_key": ctx["group_key"],
        "enabled": False,                    # 总开关, 默认关
        "sensitive_on": False, "words": [],  # 敏感词(分级见 word_levels)
        "word_levels": {},       # word -> recall|mute|kick, 缺省 recall
        "word_mute_secs": {},    # word -> 禁言秒数(单设时)
        "sensitive_mute_secs": 600,  # 禁言级默认时长, /敏感词 禁言时长 可调
        "spam_on": False, "spam_window": 10, "spam_limit": 5,
        "spam_action": "warn",               # warn=提醒 recall=撤回
        "join_on": False, "join_pending": {},  # 入群审核提示
        "muteall_on": False,                 # 全员禁言(记录态)
        "kick_on": False,                    # 踢人单独开关, 默认关
        "recent": {}, "last_warn": {}, "last_notice": 0,
    })
    # 旧状态迁移: 分级字段补齐, 旧词默认撤回级
    g.setdefault("word_levels", {})
    g.setdefault("word_mute_secs", {})
    g.setdefault("sensitive_mute_secs", 600)
    g.setdefault("kick_on", False)
    return g

LEVELS = ("recall", "mute", "kick")
LEVEL_ALIASES = {
    "撤回": "recall", "削除": "recall", "recall": "recall",
    "禁言": "mute", "ミュート": "mute", "mute": "mute",
    "踢人": "kick", "踢": "kick", "キック": "kick", "kick": "kick",
}
LEVEL_NAME = {"recall": ("撤回", "削除"), "mute": ("禁言", "ミュート"),
              "kick": ("踢人", "キック")}

def word_level(g, w):
    lv = (g.get("word_levels") or {}).get(w, "recall")
    return lv if lv in LEVELS else "recall"

def level_counts(g):
    c = {lv: 0 for lv in LEVELS}
    for w in g["words"]:
        c[word_level(g, w)] += 1
    return c

def ja(ctx):
    return (ctx.get("menu_lang") == "ja" or (not ctx.get("menu_lang")
            and (ctx.get("trigger_lang") == "ja" or ctx.get("platform") == "dc")))

def is_admin(ctx):
    # owner/管理员/信任名单(rule_break)都有群管权限; 群里不点名
    return bool(ctx.get("is_owner") or ctx.get("from_owner")
                or ctx.get("is_admin") or ctx.get("rule_break"))

def admin_fail(ctx, what_zh, what_ja):
    if ja(ctx):
        if ctx.get("admin_known") is False and not is_admin(ctx):
            return f"{what_ja}はオーナー/管理者のみ操作できます（ここでは管理者リストを取得できないため、オーナーのみです）。"
        return f"{what_ja}はオーナー/管理者のみ操作できます。"
    if ctx.get("admin_known") is False and not is_admin(ctx):
        return f"{what_zh}只有主人/管理员能操作（这边拿不到管理员名单，只有主人能操作）。"
    return f"{what_zh}只有主人/管理员能操作。"

def need_group(ctx):
    if ctx.get("group_kind") == "c2c" or not ctx["group_key"]:
        raise Fail("モデレーションはグループ内でのみ使えます。" if ja(ctx)
                   else "群管是群里用的，私聊用不了。")

def need_admin(ctx, what_zh, what_ja):
    if not is_admin(ctx):
        raise Fail(admin_fail(ctx, what_zh, what_ja))

def fmt_dur(secs, is_ja):
    if secs < 60:
        return f"{secs}秒"
    if secs < 3600:
        m, s = secs // 60, secs % 60
        return f"{m}分{s}秒" if s else f"{m}分" if is_ja else f"{m}分钟"
    if secs < 86400:
        h, m = secs // 3600, (secs % 3600) // 60
        return f"{h}時間{m}分" if is_ja and m else f"{h}小时{m}分钟" if m \
            else f"{h}時間" if is_ja else f"{h}小时"
    d = secs // 86400
    return f"{d}日" if is_ja else f"{d}天"

def parse_dur(arg):
    """时长解析: 30秒/10分钟/2小时/1天/10m/2h; 没写默认10分钟。"""
    m = re.search(r"(\d+)\s*(秒間|分間|時間|秒|分钟|分|小时|时|天|日|s|m|h|d)",
                  arg or "", re.I)
    if not m:
        return 600
    n, unit = int(m.group(1)), m.group(2).lower()
    mult = {"秒": 1, "秒間": 1, "s": 1, "分": 60, "分钟": 60, "分間": 60,
            "m": 60, "小时": 3600, "时": 3600, "時間": 3600, "h": 3600,
            "天": 86400, "日": 86400, "d": 86400}[unit]
    return max(MUTE_MIN, min(n * mult, MUTE_MAX))

def pick_target(ctx):
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and m.get("raw_id") is not None and not m.get("bot"):
            return m
    return None

def mute_caps_hint(ctx):
    """禁言文案分层: 平台不支持 -> 机器人没权限 -> 无提示。"""
    caps = ctx.get("caps") or {}
    if caps.get("mute_supported") is False or ctx["platform"] in ("wechat",):
        return ("ここではミュートできません。" if ja(ctx)
                else "这边禁言不了。"), False
    if caps.get("mute_perm") is False or caps.get("mute") is False:
        return ("残念ながら私は管理者ではないので、実際にはミュートできません。"
                if ja(ctx) else "可惜我不是管理员，禁言不了。"), True
    return "", True

# ---------- 总开关 / 状态 ----------
def status_text(ctx, g):
    is_ja = ja(ctx)
    on = "オン" if is_ja else "开"
    off = "オフ" if is_ja else "关"
    def s(v):
        return on if v else off
    if is_ja:
        return ("🛡️ モデレーション（既定オフ、グループごとに有効化）\n"
                f"全体：{s(g['enabled'])}｜NGワード：{s(g['sensitive_on'])}"
                f"（削除{level_counts(g)['recall']}/ミュート{level_counts(g)['mute']}"
                f"/キック{level_counts(g)['kick']}語、ミュート既定"
                f"{fmt_dur(g.get('sensitive_mute_secs', 600), True)}）｜連投監視：{s(g['spam_on'])}"
                f"（{g['spam_window']}秒に{g['spam_limit']}件で"
                f"{'削除' if g['spam_action'] == 'recall' else '注意'}）｜"
                f"入室審査：{s(g['join_on'])}（審査待ち{len(g['join_pending'])}名）｜"
                f"全体ミュート：{s(g['muteall_on'])}｜キック：{s(g.get('kick_on'))}\n"
                "操作：/モデレーション オン|オフ、/ミュート @相手 10分、"
                "/ミュート解除 @相手、/ngワード 追加|削除|リスト|オン|オフ、"
                "/連投監視 オン|オフ|閾値 5件 10秒|処置 注意|削除、"
                "/入室審査 オン|オフ|リスト|承認 @相手|却下 @相手、"
                "/全体ミュート オン|オフ、/キック オン|オフ|@相手（キックは全体＋専用スイッチ両方オンの時のみ）")
    return ("🛡️ 群管（默认关，按群开启）\n"
            f"总开关：{s(g['enabled'])}｜敏感词：{s(g['sensitive_on'])}"
            f"（撤回{level_counts(g)['recall']}/禁言{level_counts(g)['mute']}"
            f"/踢人{level_counts(g)['kick']}个，禁言默认"
            f"{fmt_dur(g.get('sensitive_mute_secs', 600), False)}）｜刷屏监控：{s(g['spam_on'])}"
            f"（{g['spam_window']}秒内{g['spam_limit']}条"
            f"{'撤回' if g['spam_action'] == 'recall' else '提醒'}）｜"
            f"入群审核：{s(g['join_on'])}（待审核{len(g['join_pending'])}人）｜"
            f"全员禁言：{s(g['muteall_on'])}｜踢人：{s(g.get('kick_on'))}\n"
            "操作：/群管 开|关、/禁言 @人 10分钟、/解禁 @人、"
            "/敏感词 加 词 [撤回|禁言|踢人]|删|列表|开|关|禁言时长、/刷屏监控 开|关|阈值 5条 10秒|处置 提醒|撤回、"
            "/入群审核 开|关|列表|通过 @人|拒绝 @人、/全员禁言 开|关、"
            "/踢人 开|关|@人（总开关+踢人开关双开才能踢）")

ON_WORDS = ("开", "开启", "on", "オン", "有効")
OFF_WORDS = ("关", "关闭", "off", "オフ", "無効")

def cmd_overview(ctx, arg):
    need_group(ctx)
    arg = (arg or "").strip()
    def fn(st):
        g = group(st, ctx)
        if arg in ON_WORDS:
            need_admin(ctx, "群管开关", "モデレーションのオン/オフ")
            g["enabled"] = True
            return ok(("モデレーションをオンにしました。各機能は個別にオンにしてください。\n"
                       if ja(ctx) else "群管已开，子功能再逐个开。\n")
                      + status_text(ctx, g))
        if arg in OFF_WORDS:
            need_admin(ctx, "群管开关", "モデレーションのオン/オフ")
            g["enabled"] = False
            return ok(("モデレーションをオフにしました。NGワード・連投・入室審査は"
                       "すべて止まります（設定は残ります）。" if ja(ctx) else
                       "群管已关，敏感词/刷屏/入群审核/踢人全部停下（设置保留）。"))
        if arg in ("", "状态", "状態", "status", "リスト", "列表"):
            return ok(status_text(ctx, g))
        raise Fail("使い方：/モデレーション オン|オフ|状態" if ja(ctx)
                   else "用法：/群管 开|关|状态")
    return with_state(fn)

def sub_on(g, key):
    """子功能开: 顺带把总开关打开, 返回是否顺带开了总开关。"""
    auto = not g["enabled"]
    g["enabled"] = True
    g[key] = True
    return auto

def auto_note(ctx, auto):
    if not auto:
        return ""
    return "（全体も一緒にオンにしました）" if ja(ctx) else "（总开关也一起开了）"

# ---------- 禁言 / 解禁 ----------
def cmd_mute(ctx, arg, unmute=False):
    need_group(ctx)
    need_admin(ctx, "解禁" if unmute else "禁言",
               "ミュート解除" if unmute else "ミュート")
    target = pick_target(ctx)
    if not target:
        raise Fail("使い方：/ミュート解除 @相手" if unmute and ja(ctx) else
                   "使い方：/ミュート @相手 10分" if ja(ctx) else
                   "用法：/解禁 @人" if unmute else "用法：/禁言 @人 10分钟")
    if target.get("owner"):
        raise Fail("オーナーはミュートできません。" if ja(ctx)
                   else "主人不能禁言。")
    if str(target.get("raw_id")) == str(ctx.get("raw_id")):
        raise Fail("自分自身は対象にできません。" if ja(ctx)
                   else "不能禁言/解禁自己。")
    def fn(st):
        g = group(st, ctx)
        if not g["enabled"]:
            raise Fail("モデレーションはオフです。先に /モデレーション オン を。"
                       if ja(ctx) else "群管还关着，先 /群管 开 再用。")
        hint, supported = mute_caps_hint(ctx)
        name = target.get("name") or ("メンバー" if ja(ctx) else "群友")
        if unmute:
            text = (f"🔊 {name} のミュートを解除しました。" if ja(ctx)
                    else f"🔊 已解禁 {name}。")
            secs = 0
        else:
            secs = parse_dur(arg)
            text = (f"🔇 {name} を{fmt_dur(secs, True)}ミュートしました。"
                    if ja(ctx) else
                    f"🔇 已禁言 {name} {fmt_dur(secs, False)}。")
        if not supported:
            return ok(text + hint)
        return ok(text + hint, action={
            "type": "unmute" if unmute else "mute",
            "target_raw_id": target.get("raw_id"),
            "target_uid": target.get("uid"), "target_name": name,
            "secs": secs})
    return with_state(fn)

# ---------- 敏感词(分级: 撤回/禁言/踢人) ----------
DUR_RE = re.compile(r"^\d+\s*(秒間|分間|時間|秒|分钟|分|小时|时|天|日|s|m|h|d)$", re.I)

def parse_add(rest):
    """解析 加 的参数: 词 [撤回|禁言|踢人] [时长]。默认撤回级。
    例: 广告 / 广告 禁言 / 广告 禁言 30分钟 / 广告 踢人 / 語 ミュート 30分。
    返回 (word, level, secs_or_None)。"""
    tokens = (rest or "").split()
    level, secs = "recall", None
    if len(tokens) >= 2 and DUR_RE.match(tokens[-1]) \
            and LEVEL_ALIASES.get(tokens[-2].lower()) == "mute":
        secs = parse_dur(tokens[-1]); level = "mute"; tokens = tokens[:-2]
    elif len(tokens) >= 2 and tokens[-1].lower() in LEVEL_ALIASES:
        level = LEVEL_ALIASES[tokens[-1].lower()]; tokens = tokens[:-1]
    return " ".join(tokens)[:30], level, secs

def cmd_sensitive(ctx, arg):
    need_group(ctx)
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    is_ja = ja(ctx)
    def fn(st):
        g = group(st, ctx)
        if head in ("加", "添加", "追加", "add"):
            need_admin(ctx, "敏感词", "NGワード")
            word, level, secs = parse_add(rest)
            if not word:
                raise Fail("使い方：/ngワード 追加 <語> [削除|ミュート|キック]（既定は削除）"
                           if is_ja else
                           "用法：/敏感词 加 <词> [撤回|禁言|踢人]（默认撤回）")
            lv_name = LEVEL_NAME[level][1 if is_ja else 0]
            existed = word in g["words"]
            if not existed and len(g["words"]) >= MAX_WORDS:
                raise Fail(f"NGワードは最大{MAX_WORDS}語までです。" if is_ja
                           else f"敏感词最多{MAX_WORDS}个，先删几个。")
            if not existed:
                g["words"].append(word)
            g["word_levels"][word] = level
            if level == "mute" and secs:
                g["word_mute_secs"][word] = secs
            elif level != "mute":
                g["word_mute_secs"].pop(word, None)
            extra = ""
            if level == "mute":
                eff = g["word_mute_secs"].get(word, g["sensitive_mute_secs"])
                extra = (f"（ミュート{fmt_dur(eff, True)}）" if is_ja
                         else f"（禁言{fmt_dur(eff, False)}）")
            elif level == "kick" and not g.get("kick_on"):
                extra = ("（キックのスイッチがオフの間は削除のみ）" if is_ja
                         else "（踢人开关没开时只撤回）")
            tail = ("" if g["sensitive_on"] and g["enabled"] else
                    "有効にするには /ngワード オン を。" if is_ja else
                    "要生效记得 /敏感词 开。")
            if existed:
                return ok((f"「{word}」の処置を{lv_name}に変更しました{extra}。" + tail)
                          if is_ja else
                          (f"「{word}」已改成分级：{lv_name}{extra}。" + tail))
            return ok((f"NGワード「{word}」を追加しました（{lv_name}{extra}、"
                       f"全{len(g['words'])}語）。" + tail) if is_ja else
                      (f"已加敏感词「{word}」（{lv_name}级{extra}，"
                       f"共{len(g['words'])}个）。" + tail))
        if head in ("删", "删除", "削除", "del", "remove"):
            need_admin(ctx, "敏感词", "NGワード")
            if rest not in g["words"]:
                return ok(f"「{rest}」は登録されていません。" if is_ja
                          else f"「{rest}」不在敏感词表里。")
            g["words"].remove(rest)
            g["word_levels"].pop(rest, None)
            g["word_mute_secs"].pop(rest, None)
            return ok(f"NGワード「{rest}」を削除しました（{len(g['words'])}語）。"
                      if is_ja else
                      f"已删敏感词「{rest}」（剩{len(g['words'])}个）。")
        if head in ("列表", "リスト", "list", ""):
            need_admin(ctx, "敏感词列表", "NGワードリスト")
            if not g["words"]:
                return ok("NGワードは未登録です。/ngワード 追加 <語> [削除|ミュート|キック] で登録。"
                          if is_ja else
                          "敏感词表是空的，/敏感词 加 <词> [撤回|禁言|踢人] 添加。")
            on = g["sensitive_on"] and g["enabled"]
            lines = [(f"NGワード（{len(g['words'])}語、{'オン' if on else 'オフ'}）："
                      if is_ja else
                      f"敏感词（{len(g['words'])}个，{'已开' if on else '未开'}）：")]
            for lv in LEVELS:
                ws = [w for w in g["words"] if word_level(g, w) == lv]
                name = LEVEL_NAME[lv][1 if is_ja else 0]
                if lv == "mute":
                    name += (f"（既定{fmt_dur(g['sensitive_mute_secs'], True)}）"
                             if is_ja else
                             f"（默认{fmt_dur(g['sensitive_mute_secs'], False)}）")
                    disp = [w + (f"（{fmt_dur(g['word_mute_secs'][w], is_ja)}）"
                                 if w in g["word_mute_secs"] else "")
                            for w in ws]
                else:
                    disp = ws
                lines.append(f"・{name}（{len(ws)}）："
                             + ("、".join(disp) if disp else "—"))
            if level_counts(g)["kick"] and not g.get("kick_on"):
                lines.append("※キックのスイッチがオフの間、キック級は削除のみです。"
                             if is_ja else
                             "※踢人开关没开时，踢人级只撤回。")
            return ok("\n".join(lines))
        if head in ("禁言时长", "ミュート時間", "mute_time", "duration"):
            need_admin(ctx, "敏感词禁言时长", "NGワードのミュート時間")
            if not re.search(r"\d+", rest):
                return ok((f"NGワードのミュート既定は"
                           f"{fmt_dur(g['sensitive_mute_secs'], True)}です。"
                           "変更：/ngワード ミュート時間 30分") if is_ja else
                          (f"敏感词禁言默认时长："
                           f"{fmt_dur(g['sensitive_mute_secs'], False)}。"
                           "改：/敏感词 禁言时长 30分钟"))
            g["sensitive_mute_secs"] = parse_dur(rest)
            return ok((f"NGワードのミュート既定を"
                       f"{fmt_dur(g['sensitive_mute_secs'], True)}にしました。"
                       "（語ごとに指定した分はそのまま）") if is_ja else
                      (f"敏感词禁言默认时长已改："
                       f"{fmt_dur(g['sensitive_mute_secs'], False)}"
                       "（单个词单独设的时长不变）。"))
        if head in ON_WORDS:
            need_admin(ctx, "敏感词开关", "NGワードのオン/オフ")
            auto = sub_on(g, "sensitive_on")
            return ok(("NGワードをオンにしました。削除級は削除、ミュート級は"
                       "削除＋ミュート、キック級は削除＋キック"
                       "（キックのスイッチがオフなら削除のみ）。"
                       if is_ja else
                       "敏感词已开：撤回级撤回、禁言级撤回+禁言、"
                       "踢人级撤回+踢人（踢人开关没开时只撤回）。")
                      + auto_note(ctx, auto))
        if head in OFF_WORDS:
            need_admin(ctx, "敏感词开关", "NGワードのオン/オフ")
            g["sensitive_on"] = False
            return ok("NGワードをオフにしました。" if is_ja
                      else "敏感词已关。")
        if head in ("状态", "状態", "status"):
            return ok(status_text(ctx, g))
        raise Fail("使い方：/ngワード 追加 語 [削除|ミュート|キック]|削除|リスト|オン|オフ|ミュート時間"
                   if is_ja else
                   "用法：/敏感词 加 词 [撤回|禁言|踢人]|删|列表|开|关|禁言时长")
    return with_state(fn)

# ---------- 刷屏监控 ----------
def cmd_spam(ctx, arg):
    need_group(ctx)
    arg = (arg or "").strip()
    parts = arg.split()
    head = parts[0] if parts else ""
    def fn(st):
        g = group(st, ctx)
        if head in ON_WORDS:
            need_admin(ctx, "刷屏监控开关", "連投監視のオン/オフ")
            auto = sub_on(g, "spam_on")
            return ok((f"連投監視をオンにしました（{g['spam_window']}秒に"
                       f"{g['spam_limit']}件で"
                       f"{'削除' if g['spam_action'] == 'recall' else '注意'}）。"
                       if ja(ctx) else
                       f"刷屏监控已开（{g['spam_window']}秒内{g['spam_limit']}条"
                       f"{'撤回' if g['spam_action'] == 'recall' else '提醒'}）。")
                      + auto_note(ctx, auto))
        if head in OFF_WORDS:
            need_admin(ctx, "刷屏监控开关", "連投監視のオン/オフ")
            g["spam_on"] = False
            return ok("連投監視をオフにしました。" if ja(ctx)
                      else "刷屏监控已关。")
        if head in ("阈值", "閾値", "threshold"):
            need_admin(ctx, "刷屏阈值", "連投の閾値")
            nums = [int(x) for x in re.findall(r"\d+", arg)]
            if len(nums) < 2:
                raise Fail("使い方：/連投監視 閾値 5件 10秒" if ja(ctx)
                           else "用法：/刷屏监控 阈值 5条 10秒")
            g["spam_limit"] = max(3, min(nums[0], 30))
            g["spam_window"] = max(3, min(nums[1], 120))
            return ok((f"閾値を{g['spam_window']}秒に{g['spam_limit']}件にしました。"
                       if ja(ctx) else
                       f"刷屏阈值已改：{g['spam_window']}秒内{g['spam_limit']}条。"))
        if head in ("处置", "処置", "action"):
            need_admin(ctx, "刷屏处置", "連投の処置")
            mode = parts[1] if len(parts) > 1 else ""
            if mode in ("撤回", "削除", "recall"):
                g["spam_action"] = "recall"
            elif mode in ("提醒", "注意", "warn"):
                g["spam_action"] = "warn"
            else:
                raise Fail("使い方：/連投監視 処置 注意|削除" if ja(ctx)
                           else "用法：/刷屏监控 处置 提醒|撤回")
            return ok((f"連投の処置を{'削除' if g['spam_action'] == 'recall' else '注意'}にしました。"
                       if ja(ctx) else
                       f"刷屏处置已改：{'撤回' if g['spam_action'] == 'recall' else '提醒'}。"))
        if head in ("", "状态", "状態", "status"):
            return ok(status_text(ctx, g))
        raise Fail("使い方：/連投監視 オン|オフ|閾値 5件 10秒|処置 注意|削除"
                   if ja(ctx) else
                   "用法：/刷屏监控 开|关|阈值 5条 10秒|处置 提醒|撤回")
    return with_state(fn)

# ---------- 入群审核提示 ----------
JOIN_PLAT_NOTE = {
    "qq": ("QQ官方机器人暂未确认有成员入群事件，事件到了会自动提示，拿不到不假装。",
           "QQ公式Botでは入室イベント未確認のため、届いた場合のみ通知します。"),
    "tg": ("TG走new_chat_members真实事件。", "TGはnew_chat_members実イベントです。"),
    "dc": ("DC走GUILD_MEMBER_ADD真实事件（需Server Members Intent）。",
           "DCはGUILD_MEMBER_ADD実イベントです（Server Members Intent必須）。"),
}

def cmd_join(ctx, arg):
    need_group(ctx)
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    def fn(st):
        g = group(st, ctx)
        if head in ON_WORDS:
            need_admin(ctx, "入群审核开关", "入室審査のオン/オフ")
            auto = sub_on(g, "join_on")
            note = JOIN_PLAT_NOTE.get(ctx["platform"], ("", ""))[1 if ja(ctx) else 0]
            return ok(("入室審査をオンにしました。新メンバーが来たら管理者に"
                       "通知します（却下しても自動キックはしません）。" + note if ja(ctx) else
                       "入群审核提示已开，新人入群会提示管理员审核（拒绝不自动踢人）。" + note)
                      + auto_note(ctx, auto))
        if head in OFF_WORDS:
            need_admin(ctx, "入群审核开关", "入室審査のオン/オフ")
            g["join_on"] = False
            return ok("入室審査をオフにしました。" if ja(ctx)
                      else "入群审核提示已关。")
        if head in ("列表", "リスト", "list", "待审核", "審査待ち"):
            need_admin(ctx, "待审核列表", "審査待ちリスト")
            pend = g["join_pending"]
            if not pend:
                return ok("審査待ちはいません。" if ja(ctx) else "没有待审核的新人。")
            lines = [f"・{v.get('name', '?')}" for v in pend.values()]
            return ok(("審査待ち（" + str(len(pend)) + "名）：\n"
                       + "\n".join(lines)
                       + "\n/入室審査 承認 @相手 / 却下 @相手") if ja(ctx) else
                      ("待审核（" + str(len(pend)) + "人）：\n"
                       + "\n".join(lines) + "\n/入群审核 通过 @人 / 拒绝 @人"))
        if head in ("通过", "承認", "approve", "拒绝", "却下", "reject"):
            need_admin(ctx, "入群审核", "入室審査")
            target = pick_target(ctx)
            pend = g["join_pending"]
            key = None
            if target:
                for k, v in pend.items():
                    if str(v.get("raw_id")) == str(target.get("raw_id")) \
                            or k == str(target.get("uid")):
                        key = k; break
            if key is None and len(pend) == 1:
                key = next(iter(pend))
            if key is None:
                raise Fail("審査待ちにその人がいません。@で指定してください。"
                           if ja(ctx) else
                           "待审核里没这个人，@一下要审核的新人。")
            name = pend.pop(key).get("name") or "新朋友"
            if head in ("通过", "承認", "approve"):
                return ok(f"✅ {name} さん、ようこそ！審査通過です。" if ja(ctx)
                          else f"✅ {name} 审核通过，欢迎加入！")
            return ok((f"{name} さんの入室は却下されました（自動キックはしません。"
                       "必要なら /キック オン の上で /キック @相手、または管理者が手動で）。") if ja(ctx) else
                      (f"{name} 入群审核未通过（不自动踢人；要踢先 /踢人 开 再 /踢人 @人，或管理员手动处理）。"))
        if head in ("", "状态", "状態", "status"):
            return ok(status_text(ctx, g))
        raise Fail("使い方：/入室審査 オン|オフ|リスト|承認 @相手|却下 @相手"
                   if ja(ctx) else
                   "用法：/入群审核 开|关|列表|通过 @人|拒绝 @人")
    return with_state(fn)

def cmd_join_event(ctx, arg):
    """桥内部: arg=json [{uid,name,raw_id}] 新成员。开着才登记+提示。"""
    try:
        members = json.loads(arg or "[]")
    except Exception:
        members = []
    def fn(st):
        g = group(st, ctx)
        if not (g["enabled"] and g["join_on"]):
            return ok("")
        names = []
        for m in members:
            uid = str(m.get("uid") or m.get("raw_id") or "")
            if not uid or m.get("bot"):
                continue
            name = str(m.get("name") or "新朋友")[:64]
            g["join_pending"][uid] = {"name": name,
                                      "raw_id": m.get("raw_id") or uid,
                                      "at": int(time.time())}
            names.append(name)
        if not names:
            return ok("")
        who = "、".join(names[:10])
        if ja(ctx):
            return ok(f"🛡️ 新メンバー {who} が入室しました。管理者は確認して"
                      f"/入室審査 承認 @相手 か 却下 @相手 をどうぞ"
                      f"（審査待ち{len(g['join_pending'])}名）。")
        return ok(f"🛡️ 新人 {who} 入群，请管理员审核：/入群审核 通过 @人 "
                  f"或 /入群审核 拒绝 @人（待审核{len(g['join_pending'])}人）。")
    return with_state(fn)

# ---------- 全员禁言 ----------
def cmd_muteall(ctx, arg):
    need_group(ctx)
    need_admin(ctx, "全员禁言", "全体ミュート")
    arg = (arg or "").strip()
    def fn(st):
        g = group(st, ctx)
        if arg in ON_WORDS + OFF_WORDS:
            turning_on = arg in ON_WORDS
            if turning_on and not g["enabled"]:
                raise Fail("モデレーションはオフです。先に /モデレーション オン を。"
                           if ja(ctx) else "群管还关着，先 /群管 开 再用。")
            g["muteall_on"] = turning_on
            if ctx["platform"] == "tg":
                text = ("🔇 全体ミュートをオンにしました（管理者は発言できます）。"
                        if turning_on and ja(ctx) else
                        "🔊 全体ミュートをオフにしました。" if ja(ctx) else
                        "🔇 全员禁言已开（管理员还能说话）。" if turning_on else
                        "🔊 全员禁言已关。")
                return ok(text, action={"type": "mute_all", "on": turning_on})
            if ctx["platform"] == "dc":
                # Discord 无全员禁言原生开关: 需改频道权限, 机器人无管理频道权限时做不了
                g["muteall_on"] = False
                return ok("Discordには全体ミュートの標準スイッチがありません"
                          "（チャンネル権限の変更が必要で、私にはその権限が"
                          "ないため実行できません）。個別の /ミュート をどうぞ。"
                          if ja(ctx) else
                          "Discord没有全员禁言原生开关（要改频道权限，我没这个"
                          "权限，做不了）。用 /禁言 @人 逐个来。")
            # QQ 官方机器人无全员禁言接口
            g["muteall_on"] = False
            return ok("QQ公式Botには全体ミュートのAPIがありません。個別の"
                      "/ミュート をどうぞ。" if ja(ctx) else
                      "QQ官方机器人没有全员禁言接口，做不了。用 /禁言 @人 逐个来。")
        if arg in ("", "状态", "状態", "status"):
            return ok(status_text(ctx, g))
        raise Fail("使い方：/全体ミュート オン|オフ" if ja(ctx)
                   else "用法：/全员禁言 开|关")
    return with_state(fn)


# ---------- 踢人(单独开关, 默认关) ----------
def cmd_kick(ctx, arg):
    """踢人: /踢人 开|关|状态 管单独开关; /踢人 @人 [理由] 执行。
    双保险: 群管总开关 + 踢人开关都开才踢; 限 owner/管理员/信任名单;
    不能踢主人/管理员/自己/机器人。QQ 官方无踢人接口直接明说不假装;
    TG/DC 经 action kick 回桥真执行, 没权限桥回明说。"""
    need_group(ctx)
    need_admin(ctx, "踢人", "キック")
    arg = (arg or "").strip()
    target = pick_target(ctx)
    def fn(st):
        g = group(st, ctx)
        g.setdefault("kick_on", False)
        # 开/关/状态优先当开关(哪怕带了@), 防想开开关误踢人
        if arg in ON_WORDS + OFF_WORDS:
            turning_on = arg in ON_WORDS
            if turning_on:
                # 踢人双保险: 不顺带开总开关, 两个开关分别开
                g["kick_on"] = True
                if not g["enabled"]:
                    return ok("キックの専用スイッチをオンにしました。実行には"
                              "/モデレーション オン も必要です。" if ja(ctx) else
                              "踢人开关已开，但群管总开关还关着，还要 /群管 开 才能踢。")
                return ok("キックをオンにしました。使う時は /キック @相手。"
                          if ja(ctx) else
                          "踢人开关已开，总开关也开着。用 /踢人 @人 执行。")
            g["kick_on"] = False
            return ok("キックをオフにしました。" if ja(ctx) else "踢人开关已关。")
        if arg in ("状态", "状態", "status"):
            return ok(status_text(ctx, g))
        if not target:
            # @了机器人时 pick_target 跳过 bot, 明说
            if any(isinstance(m, dict) and m.get("bot")
                   for m in ctx.get("mentions") or []):
                raise Fail("Botはキックできません。" if ja(ctx)
                           else "机器人踢不了，换个人。")
            if arg == "":
                return ok(status_text(ctx, g))
            raise Fail("使い方：/キック オン|オフ|@相手 [理由]" if ja(ctx)
                       else "用法：/踢人 开|关|@人 [理由]")
        if not g["enabled"]:
            raise Fail("モデレーションはオフです。先に /モデレーション オン と "
                       "/キック オン を。" if ja(ctx) else
                       "群管总开关还关着，先 /群管 开 并 /踢人 开 再踢。")
        if not g["kick_on"]:
            raise Fail("キックはオフです。先に /キック オン を（既定オフの"
                       "専用スイッチです）。" if ja(ctx) else
                       "踢人开关还关着，先 /踢人 开 再踢（默认关的单独开关）。")
        if target.get("owner"):
            raise Fail("オーナーはキックできません。" if ja(ctx)
                       else "主人不能踢。")
        if target.get("admin") or target.get("is_admin"):
            raise Fail("管理者はキックできません。" if ja(ctx)
                       else "管理员不能踢。")
        if str(target.get("raw_id")) == str(ctx.get("raw_id")):
            raise Fail("自分自身はキックできません。" if ja(ctx)
                       else "不能踢自己。")
        name = target.get("name") or ("メンバー" if ja(ctx) else "群友")
        if ctx["platform"] not in ("tg", "dc"):
            return ok("QQ公式BotにはキックのAPIがありません。管理者が手動で"
                      "対応してください。" if ja(ctx) else
                      "QQ官方机器人没有踢人接口，我踢不了，管理员手动处理吧。")
        reason = arg[:100]
        text = (f"👢 {name} をキックしました。" if ja(ctx)
                else f"👢 已踢出 {name}。")
        if reason:
            text += f"（{reason}）"
        return ok(text, action={
            "type": "kick", "target_raw_id": target.get("raw_id"),
            "target_uid": target.get("uid"), "target_name": name,
            "reason": reason})
    return with_state(fn)

# ---------- ambient 消息检查(敏感词 + 刷屏) ----------
def cmd_msg_check(ctx, arg):
    """桥 ambient 钩子: 普通消息进来时查。默认关时零动作零文本。
    owner/管理员豁免。撤回经 action recall 回桥删当前消息。"""
    text = arg or ""
    if not text or text.startswith("/") or ctx.get("group_kind") == "c2c":
        return ok("")
    if is_admin(ctx):
        return ok("")
    now = time.time()
    def fn(st):
        g = group(st, ctx)
        if not g["enabled"]:
            return ok("")
        # 敏感词优先(分级: 多词命中取最高级 踢人>禁言>撤回)
        if g["sensitive_on"] and g["words"]:
            hits = [w for w in g["words"] if w and w in text]
            if hits:
                hit = max(hits, key=lambda w: LEVELS.index(word_level(g, w)))
                level = word_level(g, hit)
                actions = [{"type": "recall", "msg_id": ctx.get("msg_id")}]
                is_ja = ja(ctx)
                if level == "mute":
                    secs = int(g["word_mute_secs"].get(
                        hit, g.get("sensitive_mute_secs", 600)))
                    actions.append({
                        "type": "mute", "target_raw_id": ctx.get("raw_id"),
                        "target_uid": ctx.get("uid"),
                        "target_name": ctx["name"], "secs": secs})
                    notice = (f"🛡️ {ctx['name']} さんのメッセージはNGワードを"
                              f"含むため削除し、{fmt_dur(secs, True)}ミュートしました。"
                              if is_ja else
                              f"🛡️ {ctx['name']} 的消息含敏感词，已撤回并禁言"
                              f"{fmt_dur(secs, False)}。")
                elif level == "kick":
                    # 踢人双保险: 总开关(已开)+踢人开关; QQ 无踢人接口
                    if g.get("kick_on") and ctx["platform"] in ("tg", "dc"):
                        actions.append({
                            "type": "kick", "target_raw_id": ctx.get("raw_id"),
                            "target_uid": ctx.get("uid"),
                            "target_name": ctx["name"],
                            "reason": "NGワード" if is_ja else "敏感词"})
                        notice = (f"🛡️ {ctx['name']} さんのメッセージはNGワードを"
                                  "含むため削除し、キックしました。" if is_ja else
                                  f"🛡️ {ctx['name']} 的消息含敏感词，已撤回并踢出。")
                    elif ctx["platform"] not in ("tg", "dc"):
                        notice = (f"🛡️ {ctx['name']} さんのメッセージはNGワードを"
                                  "含むため削除しました（キック級ですが、ここには"
                                  "キックAPIがないため削除のみです）。" if is_ja else
                                  f"🛡️ {ctx['name']} 的消息含敏感词，已撤回"
                                  "（踢人级，但这边没有踢人接口，只撤回）。")
                    else:
                        notice = (f"🛡️ {ctx['name']} さんのメッセージはNGワードを"
                                  "含むため削除しました（キック級ですが、キックの"
                                  "スイッチがオフのため削除のみです）。" if is_ja else
                                  f"🛡️ {ctx['name']} 的消息含敏感词，已撤回"
                                  "（踢人级，但踢人开关没开，只撤回）。")
                else:
                    notice = (f"🛡️ {ctx['name']} さんのメッセージはNGワードを"
                              "含むため削除しました。" if is_ja else
                              f"🛡️ {ctx['name']} 的消息含敏感词，已撤回。")
                if now - (g.get("last_notice") or 0) <= 60:
                    notice = ""
                else:
                    g["last_notice"] = now
                return ok(notice, action=actions[0], actions=actions)
        # 刷屏
        if g["spam_on"]:
            uid = ctx["uid"] or str(ctx.get("raw_id") or ctx["name"])
            rec = [t for t in g["recent"].get(uid, [])
                   if now - t < g["spam_window"]]
            rec.append(now)
            g["recent"][uid] = rec[-50:]
            # 顺手清过期用户, 防状态膨胀
            if len(g["recent"]) > 200:
                g["recent"] = {k: v for k, v in g["recent"].items()
                               if v and now - v[-1] < 3600}
            if len(rec) >= g["spam_limit"]:
                if g["spam_action"] == "recall":
                    notice = ""
                    if now - (g["last_warn"].get(uid) or 0) > 60:
                        g["last_warn"][uid] = now
                        notice = (f"🛡️ {ctx['name']} さん、連投が多すぎます。"
                                  "少し落ち着いてください。" if ja(ctx) else
                                  f"🛡️ {ctx['name']} 发太快了，刷屏消息已撤回，慢点发。")
                    act = {"type": "recall", "msg_id": ctx.get("msg_id")}
                    return ok(notice, action=act, actions=[act])
                if now - (g["last_warn"].get(uid) or 0) > 60:
                    g["last_warn"][uid] = now
                    return ok(f"🛡️ {ctx['name']} さん、{g['spam_window']}秒に"
                              f"{len(rec)}件は連投しすぎです。少し間を空けてください。"
                              if ja(ctx) else
                              f"🛡️ {ctx['name']} {g['spam_window']}秒发了{len(rec)}条，"
                              "有点刷屏，慢点发。")
        return ok("")
    return with_state(fn)

SUBS = {
    "overview": cmd_overview,
    "mute": lambda ctx, arg: cmd_mute(ctx, arg, unmute=False),
    "unmute": lambda ctx, arg: cmd_mute(ctx, arg, unmute=True),
    "sensitive": cmd_sensitive,
    "spam": cmd_spam,
    "join": cmd_join,
    "join_event": cmd_join_event,
    "muteall": cmd_muteall,
    "kick": cmd_kick,
    "msg_check": cmd_msg_check,
}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    try:
        ctx = norm_ctx(json.loads(a.ctx))
    except Exception:
        emit({"ok": False, "error": "ctx 不是合法 JSON"})
    fn = SUBS.get(a.sub)
    if not fn:
        emit({"ok": False, "error": f"未知群管子指令 {a.sub}"})
    try:
        emit(fn(ctx, a.arg))
    except Fail as e:
        emit({"ok": True, "text": str(e)})

if __name__ == "__main__":
    main()
