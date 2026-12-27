#!/usr/bin/env python3
"""第二批模块D-1：统一订阅中心（数据源注册表 + 按群订阅 + 四层显隐）。

协调者合并方式（与 batch1 同接口，不改共享文件）:
  python3 batch2_sub.py <sub> --ctx '<json>' --arg '<参数>'
  输出一行 JSON {ok:true,text,image_path?} / {ok:false,error|unknown}
ctx: platform(qq/tg/dc/wechat), group_key, group_kind(acg/wos/unknown/c2c),
     uid, name, is_owner, is_admin(可选), rule_break, menu_lang/trigger_lang,
     caps{push,buttons,image}(可选), tz(可选,群时区 IANA), mentions[]
建议 dispatch 路由:
  ROUTES["订阅"]=("batch2_sub.py","subs","")，本模块自己解析中/日/英/繁子动作
  (列表/一覧/list、开/オン/on、关/オフ/off、加源/追加、删源/削除、状态/状態)；
  或 FAMILIES 拆 subs_list/subs_on/subs_off/subs_add/subs_del/subs_status。
  ROUTES["Steam状态"]=("batch2_sub.py","steam","")  # 绑定/解绑/状态/公开
  ROUTES["Pixiv"]=("batch2_sub.py","pixiv","")
轮询推送见 subscription_poll.py（写 data/batch2/sub_push_queue.jsonl 待桥消费，
本模块不直接发群、不加 cron）。

口径（plugin-master-list 订阅显隐四层 + overseas-subscription-list）:
  ①群相关性 group_kind：不相关源不显示（c2c 全显，unknown 只显通用源）；
  ②源可用性：健康检查失败/缺凭证/付费未开通 -> 标灰注因，不假装能订；
    B站 412 如实降级、不绕风控、不带 cookie；不建议源(IG/TikTok/Reddit/
    Fantia/Facebook/Threads/BOOTH/DLsite)永不进注册表；
  ③渠道能力：个人类(Steam状态)只走私聊不进群菜单，Discord Follow 只在 dc，
    按钮退订 tg/dc 可用、qq/wechat 降级文本指令（文案注明）；
  ④权限：加源/删源限 owner/管理员（白名单），群友只能开关已批准源。
防吵：白名单、分开关(动态/直播/新作分开)、直播只推开播、夜间静默按群时区
  攒摘要、内容ID去重、源挂只记健康状态不在群报错（都在 poll 里执行）。
凭证：只读环境变量 TWITCH_CLIENT_ID/TWITCH_CLIENT_SECRET/STEAM_API_KEY/
  QWEATHER_API_KEY/PIXIV_REFRESH_TOKEN/X_BEARER_TOKEN，缺失标灰降级，
  不硬编码不落盘不回显。
状态：data/batch2/sub_state.json (0600, flock, 原子写)；tools 共用此文件
  的 "tools" 键。测试可用 BATCH2_STATE / BATCH2_QUEUE 覆盖路径。
"""
import argparse, fcntl, hashlib, html, ipaddress, json, os, re, sys, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.environ.get("BATCH2_STATE") or os.path.join(
    BASE, "data", "batch2", "sub_state.json")
QUEUE_PATH = os.environ.get("BATCH2_QUEUE") or os.path.join(
    BASE, "data", "batch2", "sub_push_queue.jsonl")
GALLERY_INDEX = os.path.join(BASE, "data", "gallery", "index.json")
GALLERY_DIR = os.path.join(BASE, "data", "gallery")
TIMEOUT = 6
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
SEEN_TTL = 30 * 86400
SEEN_CAP = 800

# ---------------------------------------------------------------- 注册表
# kinds: dynamic动态 live直播 video新作/投稿 news新闻 alert预警 digest摘要
# groups: 相关 group_kind（all=通用）；personal=True 只私聊；platforms 限制渠道
SOURCE_TYPES = {
    "bilibili_dynamic": dict(label="B站动态", label_ja="bilibili動態",
        kinds=["dynamic", "video"], groups=["acg"],
        target_hint="UP主UID或space主页/视频页链接", fetch="fetch_bilibili_dynamic"),
    "bilibili_live": dict(label="B站直播", label_ja="bilibili配信",
        kinds=["live"], groups=["acg"],
        target_hint="直播间号或live.bilibili.com链接", fetch="fetch_bilibili_live"),
    "bilibili_bangumi": dict(label="B站番剧", label_ja="bilibiliアニメ",
        kinds=["video"], groups=["acg"],
        target_hint="season_id或bangumi/play/ss链接", fetch="fetch_bilibili_bangumi"),
    "youtube": dict(label="YouTube频道", label_ja="YouTubeチャンネル",
        kinds=["video", "live"], groups=["all"],
        target_hint="channel_id或youtube频道/@handle链接", fetch="fetch_youtube"),
    "rss": dict(label="通用RSS/Atom", label_ja="RSS/Atom",
        kinds=["news"], groups=["all"],
        target_hint="feed URL", fetch="fetch_rss_target"),
    "note": dict(label="note作者", label_ja="note",
        kinds=["news"], groups=["all"],
        target_hint="note handle", fetch="fetch_note"),
    "misskey": dict(label="Misskey用户", label_ja="Misskey",
        kinds=["dynamic"], groups=["all"],
        target_hint="user@instance", fetch="fetch_fedi"),
    "mastodon": dict(label="Mastodon用户", label_ja="Mastodon",
        kinds=["dynamic"], groups=["all"],
        target_hint="user@instance", fetch="fetch_fedi"),
    "bluesky": dict(label="Bluesky用户", label_ja="Bluesky",
        kinds=["dynamic"], groups=["all"],
        target_hint="handle（如 xxx.bsky.social）", fetch="fetch_bluesky"),
    "github_releases": dict(label="GitHub发布", label_ja="GitHubリリース",
        kinds=["news"], groups=["all"],
        target_hint="owner/repo或github仓库链接", fetch="fetch_github"),
    "steam_news": dict(label="Steam游戏新闻", label_ja="Steamニュース",
        kinds=["news"], groups=["all"],
        target_hint="appid或Steam商店页链接", fetch="fetch_steam_news"),
    "twitch": dict(label="Twitch开播(预留)", label_ja="Twitch配信(予約)",
        kinds=["live"], groups=["all"],
        env=["TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"],
        env_grey="Twitch应用凭证未配（预留，有人点名主播再开）",
        target_hint="频道login名", fetch="fetch_twitch"),
    "discord_follow": dict(label="Discord官方公告Follow",
        label_ja="公式Discordお知らせ", kinds=["news"], groups=["wos", "all"],
        platforms=["dc"], manual=True,
        target_hint="官方公告频道名（仅确认提醒，不替管理员操作）", fetch=None),
    "bangumi_calendar": dict(label="番剧更新表", label_ja="アニメ放送表",
        kinds=["digest"], groups=["acg"], target_hint="可空（Bangumi日历）",
        fetch="fetch_bangumi_calendar"),
    "epic_free": dict(label="Epic喜加一", label_ja="Epic無料配布",
        kinds=["news"], groups=["all"], target_hint="可空（只提醒不领取）",
        fetch="fetch_epic"),
    "weather_alert": dict(label="天气预警", label_ja="気象警報",
        kinds=["alert"], groups=["all"],
        target_hint="城市名（免key走wttr.in；配QWEATHER_API_KEY时也可填LocationID）", fetch="fetch_weather_alert"),
    "quake_p2p": dict(label="地震速报", label_ja="地震速報",
        kinds=["alert"], groups=["all"],
        target_hint="震度阈值（默认4）", fetch="fetch_quake"),
    "steam_status": dict(label="Steam状态播报", label_ja="Steamステータス",
        kinds=["dynamic"], groups=["all"], personal=True,
        env=["STEAM_API_KEY"], env_grey="Steam API key未配，可先绑定ID",
        target_hint="自愿绑定：/Steam状态 绑定 <17位SteamID>", fetch=None),
    "pixiv": dict(label="Pixiv查询", label_ja="Pixiv検索",
        kinds=["video"], groups=["acg"], query_only=True,
        env=["PIXIV_REFRESH_TOKEN"],
        env_grey="Pixiv非官方接口凭证未配，查询回退本地图库",
        target_hint="查询版：/Pixiv <关键词>（不走订阅推送）", fetch=None),
    "x_api": dict(label="X官方号", label_ja="X公式",
        kinds=["dynamic"], groups=["all"], env=["X_BEARER_TOKEN"],
        env_grey="暂未开通：X按量付费接口未充值，只订官方号；不付费不申请key、不用cookie桥，未开通不进订阅菜单",
        target_hint="官方号handle（开通后）", fetch=None, menu_visible=False),
    "niconico_rss": dict(label="niconico投稿RSS", label_ja="ニコニコ投稿RSS",
        kinds=["video"], groups=["acg", "all"],
        target_hint="用户ID/tag:/mylist:或nicovideo用户页链接",
        fetch="fetch_niconico"),
    "weibo_lowfreq": dict(label="微博(低频)", label_ja="Weibo(低頻度)",
        kinds=["dynamic"], groups=["all"],
        target_hint="微博UID（数字）", fetch="fetch_weibo"),
}
# 预置选装源（白名单种子，默认全关，群里 /订阅 开 <名字> 才推）
SEED_SOURCES = [
    dict(id="bangumi-calendar", name="番剧更新表", type="bangumi_calendar",
         target="", groups=["acg"]),
    dict(id="epic-free", name="Epic喜加一", type="epic_free",
         target="", groups=["all"]),
    dict(id="quake-p2p", name="地震速报", type="quake_p2p",
         target="4", groups=["all"]),
    dict(id="discord-follow", name="Discord官方公告Follow",
         type="discord_follow", target="", groups=["wos", "all"]),
    dict(id="x-official", name="X官方号", type="x_api",
         target="", groups=["all"]),
]
KIND_LABEL = {"dynamic": "动态", "live": "直播", "video": "新作",
              "news": "新闻", "alert": "预警", "digest": "摘要"}
KIND_LABEL_JA = {"dynamic": "動態", "live": "配信", "video": "新作",
                 "news": "ニュース", "alert": "警報", "digest": "まとめ"}
EXPLICIT_TAGS = {"r-18", "r18", "r-18g", "nsfw", "explicit", "露骨",
                 "成人向", "エロ", "裸", "nude"}


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def ok(text, **kw):
    return {"ok": True, "text": text, **kw}


# ---------------------------------------------------------------- 状态
def empty_state():
    return {"sources": {}, "groups": {}, "seen": {}, "health": {},
            "steam_binds": {}, "tools": {}, "seeded": False}


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            raise ValueError("sub_state 格式异常")
    except FileNotFoundError:
        return empty_state()
    for k, v in empty_state().items():
        if not isinstance(st.get(k), type(v)):
            st[k] = v
    return st


def save_state(st):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_PATH)
    os.chmod(STATE_PATH, 0o600)


def with_state(fn, save=True):
    """flock 保护的 load-modify-save；fn(state)->result。save=False 只读(dry-run)。"""
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            st = load_state()
        except Exception:
            emit({"ok": False, "error": "订阅状态文件损坏，已停下没敢覆盖，找主人处理。"})
        seed_sources(st)
        result = fn(st)
        if save:
            save_state(st)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def seed_sources(st):
    # 空目标占位源不占标灰列表：天气/niconico/微博没配城市/用户时只在「可加」露出，
    # 管理员带目标加源后才成为可订源（旧种子占位迁移清掉，已配目标的不动）。
    for sid in ("weather-alert", "niconico-rss", "weibo-lowfreq"):
        src = st["sources"].get(sid) or {}
        if src.get("added_by") == "seed" and not str(src.get("target") or "").strip():
            st["sources"].pop(sid, None)
            st.get("health", {}).pop(sid, None)
    for s in SEED_SOURCES:  # setdefault: 新批次种子源也能补进旧状态
        st["sources"].setdefault(s["id"], dict(
            s, added_by="seed", created=int(time.time()),
            scope={"kind": "global"}))
    # 作用域迁移: 种子=全局; 旧手动源若只在一个真实群开着, 归那个群
    # (它就是在那加的), 多群开着/没开过保持全局不乱归。
    for src in st["sources"].values():
        sc0 = src.get("scope") if isinstance(src.get("scope"), dict) else {}
        if sc0.get("kind") in ("group", "c2c"):
            continue
        if sc0.get("kind") == "global" and src.get("added_by") == "seed":
            continue
        if src.get("added_by") == "seed":
            src["scope"] = {"kind": "global"}; continue
        on_groups = [(gk, g) for gk, g in known_groups(st)
                     if ((g.get("subs") or {}).get(src["id"]) or {}).get("on")]
        if len(on_groups) == 1:
            gk, g = on_groups[0]
            src["scope"] = {"kind": "group", "group_key": gk,
                            "group_name": g.get("name") or "",
                            "platform": g.get("platform") or "qq"}
        else:
            src["scope"] = {"kind": "global"}
    st["seeded"] = True


def prune_seen(st, now=None):
    """seen 按群: seen[sid][group_key][item_id]=ts。legacy 扁平格式保留待迁移。"""
    now = now or time.time()
    for sid, by_group in list(st["seen"].items()):
        if not isinstance(by_group, dict):
            st["seen"][sid] = {}
            continue
        if by_group and all(isinstance(v, (int, float)) for v in by_group.values()):
            continue  # legacy, poll 时迁移
        for gk, ids in list(by_group.items()):
            if not isinstance(ids, dict):
                by_group[gk] = {}
                continue
            kept = {k: v for k, v in ids.items()
                    if isinstance(v, (int, float)) and now - v < SEEN_TTL}
            if len(kept) > SEEN_CAP:
                kept = dict(sorted(kept.items(), key=lambda x: -x[1])[:SEEN_CAP])
            by_group[gk] = kept


# ---------------------------------------------------------------- ctx/显隐
def lang_of(ctx):
    lang = ctx.get("menu_lang") or ctx.get("trigger_lang")
    if lang in ("zh", "zh-tw", "ja", "en"):
        return lang
    return "ja" if ctx.get("platform") == "dc" else "zh"


def group_tz(ctx, gstate=None):
    name = (gstate or {}).get("tz") or ctx.get("tz") or (
        "Asia/Tokyo" if ctx.get("platform") == "dc" else "Asia/Shanghai")
    try:
        return ZoneInfo(name), name
    except Exception:
        return ZoneInfo("Asia/Shanghai"), "Asia/Shanghai"


def is_admin(ctx):
    # 加删源限 owner/管理员, rule_break 不等于管理员
    if ctx.get("is_owner") or ctx.get("is_admin"):
        return True
    return False

def admin_hint(ctx):
    if ctx.get("admin_known") is False and not ctx.get("is_owner"):
        return "这边拿不到管理员名单，只有主人能操作。"
    return "要管理员或主人来操作。"


def env_missing(spec):
    return [e for e in spec.get("env", []) if not os.environ.get(e)]


def source_grey_reason(st, src):
    """②可用性：返回标灰原因或 None（可用）。"""
    spec = SOURCE_TYPES.get(src["type"], {})
    if env_missing(spec):
        return spec.get("env_grey") or "凭证未配"
    h = (st.get("health") or {}).get(src["id"]) or {}
    if h.get("status") in ("grey", "down") and h.get("reason"):
        return h["reason"]
    if src["type"] in ("niconico_rss", "weibo_lowfreq") and not str(src.get("target") or "").strip():
        return "冷启动未配目标，标灰（管理员加源时带目标后可用）"
    if src["type"].startswith("bilibili") and h.get("status") != "ok":
        return "B站接口易风控（412），未验证通过前标灰"
    if spec.get("manual"):
        return "需管理员在官方公告频道点Follow（锐喵只提醒确认，不替操作）"
    if spec.get("query_only"):
        return "查询版，不走订阅推送"
    if not spec.get("fetch"):
        return "暂未开通"
    return None



# ---------------------------------------------------------------- 源作用域
# 源按添加地隔离: 群/频道里加的只在本群可见可开关, 私信加的只在私信;
# 种子/旧全局源各群共用(开关仍按群)。私信指定的人汇总全部并标来源。
def ctx_group_key(ctx):
    return str(ctx.get("group_key") or f"{ctx.get('platform')}:{ctx.get('uid')}")
def ctx_group_name(ctx):
    return str(ctx.get("group_name") or ctx.get("channel_name")
               or ctx.get("chat_title") or ctx.get("group_title") or "").strip()
def is_designated(ctx):
    return bool(ctx.get("is_owner") or ctx.get("rule_break"))
def src_scope(src):
    sc = src.get("scope")
    return sc if isinstance(sc, dict) and sc.get("kind") else {"kind": "global"}
def scope_label(st, src):
    sc = src_scope(src)
    if sc["kind"] == "global":
        return "全局源"
    if sc["kind"] == "c2c":
        return "私信"
    return str(sc.get("group_name") or group_label(st, sc.get("group_key"))).strip()
def scope_visible(ctx, src):
    sc = src_scope(src)
    if sc["kind"] == "global":
        return True
    if ctx.get("group_kind") == "c2c" and is_designated(ctx):
        return True  # 私信指定的人汇总全部
    return sc.get("group_key") == ctx_group_key(ctx)
def known_groups(st):
    """私信汇总/开关认的真实群(排除私信与测试键)。"""
    out = []
    for gk, g in (st.get("groups") or {}).items():
        if g.get("kind") == "c2c" or str(gk).startswith("c2c:"):
            continue
        if re.search(r"(^|[:_ -])(test|sim|unknown)([:_ -]|$)", str(gk).strip()):
            continue
        if str(gk).strip().endswith(":") or g.get("kind") == "unknown":
            continue  # 无群标识的旧测试状态不算真实群
        out.append((gk, g))
    return out
def group_label(st, gk):
    g = (st.get("groups") or {}).get(gk) or {}
    if g.get("name"):
        return str(g["name"]).strip()
    # 旧状态没存群名: 从兑换码路由表按 group_openid 补名(有才用)
    try:
        routing = json.load(open(os.path.join(BASE, "data", "codes_routing.json"),
                                 encoding="utf-8"))
        for entry in routing.get("groups") or []:
            if str(entry.get("group_openid") or "") == str(gk) and entry.get("name"):
                return str(entry["name"]).strip()
    except Exception:
        pass
    return f"{g.get('platform') or 'qq'}群"

def visible_sources(ctx, st):
    """四层显隐，返回 [(src, grey_reason|None)]。"""
    kind = ctx.get("group_kind") or "unknown"
    platform = ctx.get("platform") or "qq"
    out = []
    for src in st["sources"].values():
        spec = SOURCE_TYPES.get(src["type"])
        if not spec:
            continue
        if spec.get("menu_visible") is False:
            continue  # 未开通付费源不进订阅菜单(X按量未充值)
        groups = src.get("groups") or spec.get("groups") or ["all"]
        # ①群相关性
        if kind != "c2c" and "all" not in groups and kind not in groups:
            continue
        if kind == "unknown" and "all" not in groups:
            continue
        # ③渠道能力
        if spec.get("personal") and kind != "c2c":
            continue
        plats = spec.get("platforms")
        if plats and platform not in plats:
            continue
        if not scope_visible(ctx, src):
            continue  # 别群加的源不在本群露; 私信指定的人汇总全露
        out.append((src, source_grey_reason(st, src)))
    out.sort(key=lambda x: (x[1] is not None, x[0]["name"]))
    return out


def group_state(st, ctx):
    gk = str(ctx.get("group_key")
             or f"{ctx.get('platform')}:{ctx.get('uid')}")
    g = st["groups"].setdefault(gk, {"subs": {}, "digest": [],
                                     "daily": {}, "hourly": {}})
    g["kind"] = ctx.get("group_kind") or g.get("kind") or "unknown"
    if ctx_group_name(ctx):
        g["name"] = ctx_group_name(ctx)
    g["platform"] = ctx.get("platform") or g.get("platform") or "qq"
    g["lang"] = lang_of(ctx)
    _, tzname = group_tz(ctx, g)
    g["tz"] = tzname
    g.setdefault("quiet", [23, 8])
    return gk, g


def display_name(src):
    """备注名优先：有 alias 显示「备注名（原名）」，没有就原名。
    GitHub 源括注 owner/repo 全名：同一人多个仓库、同名仓库靠它区分。"""
    alias = str(src.get("alias") or "").strip()
    label = str(src.get("repo_label") or "").strip()
    if src.get("type") == "github_releases" and src.get("target"):
        # 人备注可省略实际 GitHub 用户名；仓库带原名：
        # 设了显示名「备注名（显示名 · 仓库原名）」，
        # 没设「备注名（仓库原名）」；都没设才露 owner/repo 全名。
        owner, repo = src["target"].split("/", 1)
        # 没设人备注用 GitHub 用户名附带显示；设了备注才省略实际用户名。
        who = alias or owner
        if label:
            return f"{who}（{label} · {repo}）"
        return f"{who}（{repo}）"
    orig = src["name"]
    if alias and label:
        return f"{alias}（{label}）"
    if alias and alias != src["name"]:
        return f"{alias}（{orig}）"
    if label and label != orig:
        return f"{label}（{orig}）"
    return orig


GH_MODES = ("releases", "push", "both")
GH_MODE_ALIASES = {
    "releases": "releases", "release": "releases", "发布": "releases",
    "發布": "releases", "リリース": "releases",
    "push": "push", "提交": "push", "推送": "push", "プッシュ": "push",
    "both": "both", "都推": "both", "全部": "both", "両方": "both",
    "两者": "both", "兩者": "both",
}


def gh_mode(src):
    """GitHub 源更新类型：默认 releases（只推发布，含 prerelease）；
    push=只推默认分支新提交；both=两边都推、各自去重。"""
    m = str(src.get("gh_mode") or "releases").lower()
    return m if m in GH_MODES else "releases"


def gh_mode_suffix(src):
    """列表标注非默认类型，默认 releases 不标不占行。"""
    if src.get("type") != "github_releases":
        return ""
    m = gh_mode(src)
    return {"releases": "", "push": "·push",
            "both": "·push+Releases"}[m]


def _norm_src_name(s):
    # 备注括号写法统一: 全/半角括号、空格都不影响认源
    return (str(s or "").replace("（", "(").replace("）", ")")
            .replace(" ", "").replace("\u3000", "").strip().lower())


def _src_cands(src):
    alias = str(src.get("alias") or "").strip()
    label = str(src.get("repo_label") or "").strip()
    cands = [src["id"], src["name"], alias, label, display_name(src),
             str(src.get("target") or "")]
    if src.get("type") == "github_releases" and "/" in str(src.get("target") or ""):
        cands.append(src["target"].split("/", 1)[1])  # 仓库原名单独也能认
    for a, b in ((alias, src["name"]), (alias, label), (label, src["name"])):
        if a and b and a != b:
            cands += [f"{a}({b})", f"{b}({a})", f"{a}（{b}）", f"{b}（{a}）"]
    return [c for c in cands if c]


def find_source(st, ctx, name):
    """按备注名/原名/owner/repo 认源；同名多仓库对上多个时不猜，返回 None
    （调用方用 ambiguous_sources 列候选让用户用备注名或 owner/repo 指定）。"""
    name = (name or "").strip()
    if not name:
        return None
    nn = _norm_src_name(name)
    exact = [src for src, _ in visible_sources(ctx, st)
             if nn in [_norm_src_name(c) for c in _src_cands(src)]]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    hits = [s for s, _ in visible_sources(ctx, st)
            if nn in _norm_src_name(s["name"]) or nn in _norm_src_name(s["id"])
            or (s.get("alias") and nn in _norm_src_name(s["alias"]))
            or (s.get("repo_label") and nn in _norm_src_name(s["repo_label"]))]
    return hits[0] if len(hits) == 1 else None


def ambiguous_sources(st, ctx, name):
    name = (name or "").strip()
    if not name:
        return []
    nn = _norm_src_name(name)
    exact = [src for src, _ in visible_sources(ctx, st)
             if nn in [_norm_src_name(c) for c in _src_cands(src)]]
    if len(exact) > 1:
        return exact
    hits = [s for s, _ in visible_sources(ctx, st)
            if nn in _norm_src_name(s["name"]) or nn in _norm_src_name(s["id"])
            or (s.get("alias") and nn in _norm_src_name(s["alias"]))
            or (s.get("repo_label") and nn in _norm_src_name(s["repo_label"]))]
    return hits if len(hits) > 1 else []


def _ambig_hint(st, ctx, name):
    amb = ambiguous_sources(st, ctx, name)
    if not amb:
        return ""
    lst = "、".join(f"{display_name(x)}（来源：{scope_label(st, x)}）" for x in amb)
    return (f"「{name}」对上多个源：{lst}。"
            "开关指定来源写 /订阅 开 <名字> @<群名>，全部群写 /订阅 开 <名字> 全部群；"
            "同群同名用 owner/repo 全名指定。")


def _not_found_hint(st, ctx, name):
    """找不到源: 给相近名建议(备注名打错一字之类), 短报错走文本。"""
    name=(name or "").strip()
    import difflib
    scored=[]
    for src,_ in visible_sources(ctx, st):
        best=0; best_name=""
        for c in _src_cands(src):
            r=difflib.SequenceMatcher(None, _norm_src_name(name), _norm_src_name(c)).ratio()
            # 中文打错一字: 共有字占比补强
            common=len(set(name)&set(c))/max(1,min(len(name),len(c)))
            score=max(r, common*0.9)
            if score>best: best, best_name=score, c
        if best>=0.55:
            scored.append((best, display_name(src)))
    scored.sort(reverse=True)
    sugg=[]
    for _,d in scored:
        if d not in sugg: sugg.append(d)
        if len(sugg)>=3: break
    if sugg:
        return f"没找到叫「{name}」的源，你是不是想找「{'」、「'.join(sugg)}」？先 /订阅 列表 看看有哪些。"
    return f"没找到叫「{name}」的源，先 /订阅 列表 看看有哪些。"

_GH_TARGET_RE = re.compile(r"^[\w-]+/[\w.-]+$")


def _github_target_of(tok):
    """各种 GitHub 写法归一成 owner/repo：简写、.git 后缀、SSH 形式都认；
    完整链接走 parse_source_link（尾斜杠/releases 等子路径剥干净）。"""
    t = (tok or "").strip().rstrip("/")
    m = re.fullmatch(r"git@github\.com:([\w-]+)/([\w.-]+?)(?:\.git)?", t)
    if not m:
        m = re.fullmatch(r"([\w-]+)/([\w.-]+?)(?:\.git)?", t)
    if not m or m.group(1).lower() in _GITHUB_RESERVED:
        return None
    return f"{m.group(1)}/{m.group(2)}"


def _is_github_target(tok):
    """owner/repo 简写（GitHub 用户名不带点，借此和链接/路径区分）。"""
    return _github_target_of(tok) is not None


# ---------------------------------------------------------------- HTTP/抓取
class FetchError(Exception):
    """抓取失败（记健康状态，不进群报错）。"""


def guard_url(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise FetchError("URL不合法")
    host = p.hostname.lower()
    if host == "localhost" or host.endswith(".local"):
        raise FetchError("拒绝内网地址")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise FetchError("拒绝内网地址")
    except ValueError:
        pass
    return url


def http_get(url, headers=None, timeout=TIMEOUT):
    guard_url(url)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "*/*", **(headers or {})})
    last = None
    for attempt in range(3):  # 断连/IncompleteRead 瞬时失败重试，不一挂就标灰
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Accept": "*/*", **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(2_000_000)
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read(200_000)
            except Exception:
                return e.code, b""
        except Exception as e:
            last = e
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    # urllib 经本机代理会被部分站点掐连接(IncompleteRead/超时, 如
    # api.bgm.tv / api.p2pquake.net / Epic 后端), curl 能正常抓, 作兜底。
    # 头(含凭证)走 curl stdin config, 不进 argv。
    import shutil, subprocess
    if shutil.which("curl"):
        def _esc(v):
            return str(v).replace("\\", "\\\\").replace('"', '\\"')
        lines = [f'url = "{_esc(url)}"', f"max-time = {timeout + 7}",
                 "silent", "show-error", "location", "compressed",
                 'write-out = "\\n%{http_code}"',
                 f'header = "User-Agent: {_esc(UA)}"',
                 'header = "Accept: */*"']
        for k, v in (headers or {}).items():
            lines.append(f'header = "{_esc(k)}: {_esc(v)}"')
        try:
            out = subprocess.run(["curl", "-K", "-"],
                                 input="\n".join(lines).encode(),
                                 capture_output=True, timeout=timeout + 12)
            body, _, code = out.stdout.rpartition(b"\n")
            if out.returncode == 0 and code.strip().isdigit():
                return int(code.strip()), body[:2_000_000]
        except Exception:
            pass
    raise FetchError(f"{type(last).__name__}: {last}")


def http_json(url, headers=None):
    status, body = http_get(url, headers)
    if status == 412:
        raise FetchError("接口返回412（请求被拦/疑似风控），降级不绕风控")
    if status != 200:
        raise FetchError(f"接口返回{status}")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except Exception:
        raise FetchError("接口返回非JSON")


def _text(el, *tags):
    for t in tags:
        for child in el.iter():
            if child.tag.rsplit("}", 1)[-1] == t and child.text:
                return html.unescape(child.text.strip())
    return ""


def parse_feed(body):
    """RSS2/Atom 通用解析 -> [{id,title,link,published}]。"""
    try:
        root = ET.fromstring(body)
    except Exception:
        raise FetchError("feed解析失败（非RSS/Atom）")
    items = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        link = _text(el, "link")
        if not link:
            for child in el:
                if child.tag.rsplit("}", 1)[-1] == "link" and child.get("href"):
                    link = child.get("href")
                    break
        title = _text(el, "title") or "(无标题)"
        cid = _text(el, "guid", "id") or link or title
        items.append({"id": hashlib.sha1(cid.encode()).hexdigest()[:20],
                      "raw_id": cid[:300], "title": title[:200],
                      "link": link[:500],
                      "published": _text(el, "pubDate", "published",
                                         "updated")[:60]})
    if not items:
        raise FetchError("feed里没有条目")
    return items


def fetch_feed_url(url, kind="news"):
    status, body = http_get(url)
    if status == 412:
        raise FetchError("接口返回412（请求被拦/疑似风控），降级不绕风控")
    if status != 200:
        raise FetchError(f"feed返回{status}")
    return [dict(it, kind=kind) for it in parse_feed(body)]


def fetch_rss_target(src):
    return fetch_feed_url(src["target"], "news")


def fetch_youtube(src):
    cid = src["target"].strip()
    if not re.fullmatch(r"UC[\w-]{20,}", cid):
        raise FetchError("YouTube源需要UC开头的channel_id（@handle订不了RSS）")
    return fetch_feed_url(
        f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}", "video")


def _fetch_gh_releases(target):
    # 主路走 GitHub REST API（免登录，JSON 稳定）；atom 偶发断连/非 feed 只作兜底。
    # releases 列表含 prerelease（标题标注），纯 tag（没发 release）不在内。
    try:
        data = http_json(f"https://api.github.com/repos/{target}/releases?per_page=10",
                         {"Accept": "application/vnd.github+json"})
        if isinstance(data, list):
            return [{"id": hashlib.sha1(("release:" + target + ":" + str(r.get("tag_name") or r.get("id"))).encode()).hexdigest()[:20],
                     "raw_id": str(r.get("id")), "gh_kind": "release",
                     "title": ((r.get("name") or r.get("tag_name") or "新发布")
                               + ("（预发布）" if r.get("prerelease") else ""))[:200],
                     "link": (r.get("html_url") or "")[:500], "kind": "news",
                     "published": r.get("published_at") or r.get("created_at") or ""}
                    for r in data if isinstance(r, dict)]
    except FetchError:
        pass
    items = fetch_feed_url(f"https://github.com/{target}/releases.atom", "news")
    for it in items:
        it["gh_kind"] = "release"
        m = re.search(r"/releases/tag/(.+)$", it.get("link") or "")
        if m:  # 与 API 路同 ID, 切换抓取路不把历史当新推
            it["id"] = hashlib.sha1(
                ("release:" + target + ":" + m.group(1)).encode()).hexdigest()[:20]
    return items


def _fetch_gh_commits(target):
    # push 只跟默认分支新提交（commits API 默认分支）；免登录，断连重试在 http_get。
    try:
        data = http_json(f"https://api.github.com/repos/{target}/commits?per_page=10",
                         {"Accept": "application/vnd.github+json"})
        if isinstance(data, list):
            out = []
            for c in data:
                if not isinstance(c, dict) or not c.get("sha"):
                    continue
                msg = ((c.get("commit") or {}).get("message") or "").strip()
                summary = msg.splitlines()[0][:200] if msg else "新提交"
                out.append({
                    "id": hashlib.sha1(("commit:" + c["sha"]).encode()).hexdigest()[:20],
                    "raw_id": c["sha"], "gh_kind": "push", "title": summary,
                    "link": (c.get("html_url") or "")[:500], "kind": "news",
                    "published": ((c.get("commit") or {}).get("author") or {}).get("date") or ""})
            return out
    except FetchError as e:
        if "409" in str(e):  # 空仓库没有提交，不是故障
            return []
    items = fetch_feed_url(f"https://github.com/{target}/commits.atom", "news")
    for it in items:
        it["gh_kind"] = "push"
        m = re.search(r"/commit/([0-9a-f]{40})", it.get("link") or "")
        it["id"] = hashlib.sha1(
            ("commit:" + (m.group(1) if m else it["raw_id"])).encode()).hexdigest()[:20]
    return items


def fetch_github(src):
    target = src["target"].strip()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", target):
        raise FetchError("GitHub源格式应为 owner/repo")
    mode = gh_mode(src)
    items, errors = [], []
    # both 两边都抓、各自去重（release id 与 commit id 不撞）；一边挂不吞另一边。
    if mode in ("releases", "both"):
        try:
            items += _fetch_gh_releases(target)
        except FetchError as e:
            errors.append(e)
    if mode in ("push", "both"):
        try:
            items += _fetch_gh_commits(target)
        except FetchError as e:
            errors.append(e)
    if not items and errors:
        raise errors[0]
    if not items:
        return [{"id": "github-none", "raw_id": "none", "title": "",
                 "link": f"https://github.com/{target}/releases",
                 "kind": "news", "published": "", "empty": True}]
    return items


def fetch_note(src):
    handle = re.sub(r"[^A-Za-z0-9_-]", "", src["target"])
    return fetch_feed_url(f"https://note.com/{handle}/rss/", "news")


def fetch_fedi(src):
    m = re.fullmatch(r"@?([\w.-]+)@([\w.-]+)", src["target"].strip())
    if not m:
        raise FetchError("格式应为 user@instance")
    user, inst = m.groups()
    return fetch_feed_url(f"https://{inst}/@{user}.rss", "dynamic")


def fetch_bluesky(src):
    handle = src["target"].strip().lstrip("@")
    return fetch_feed_url(f"https://bsky.app/profile/{handle}/rss", "dynamic")


def fetch_steam_news(src):
    appid = re.sub(r"\D", "", src["target"])
    if not appid:
        raise FetchError("Steam新闻源需要数字appid")
    data = http_json("https://api.steampowered.com/ISteamNews/"
                     f"GetNewsForApp/v0002/?appid={appid}&count=10"
                     "&maxlength=200&format=json")
    news = ((data.get("appnews") or {}).get("newsitems")) or []
    if not news:
        raise FetchError("该appid暂无新闻")
    return [{"id": hashlib.sha1(str(n.get("gid")).encode()).hexdigest()[:20],
             "raw_id": str(n.get("gid")), "title": (n.get("title") or "")[:200],
             "link": (n.get("url") or "")[:500], "kind": "news",
             "published": str(n.get("date") or "")} for n in news]


def _bili_json(url):
    data = http_json(url, {"Referer": "https://www.bilibili.com/"})
    code = data.get("code")
    if code not in (0, None):
        raise FetchError(f"B站接口code={code}（{data.get('message', '')}），"
                         "降级不绕风控、不带cookie")
    return data.get("data") or {}


def fetch_bilibili_dynamic(src):
    mid = re.sub(r"\D", "", src["target"])
    if not mid:
        raise FetchError("B站动态源需要数字UID")
    data = _bili_json("https://api.bilibili.com/x/polymer/web-dynamic/v1/"
                      f"feed/space?host_mid={mid}")
    items = []
    for it in (data.get("items") or [])[:15]:
        basic = it.get("basic") or {}
        modules = it.get("modules") or {}
        dyn = modules.get("module_dynamic") or {}
        archive = (dyn.get("major") or {}).get("archive") or {}
        desc = dyn.get("desc") or {}
        title = archive.get("title") or (desc.get("text") or "新动态")[:80]
        rid = str(it.get("id_str") or basic.get("rid_str") or title)
        items.append({"id": hashlib.sha1(rid.encode()).hexdigest()[:20],
                      "raw_id": rid, "title": title[:200],
                      "link": (f"https://www.bilibili.com/video/"
                               f"{archive['bvid']}" if archive.get("bvid")
                               else f"https://t.bilibili.com/{rid}"),
                      "kind": "video" if archive else "dynamic",
                      "published": ""})
    if not items:
        raise FetchError("该UP主暂无动态或接口无数据")
    return items


def fetch_bilibili_live(src):
    room = re.sub(r"\D", "", src["target"])
    if not room:
        raise FetchError("B站直播源需要数字房间号")
    data = _bili_json("https://api.live.bilibili.com/room/v1/Room/"
                      f"get_info?room_id={room}")
    return [{"id": f"live-{room}-{data.get('live_time') or ''}",
             "raw_id": room, "title": data.get("title") or "直播间",
             "link": f"https://live.bilibili.com/{room}", "kind": "live",
             "live": data.get("live_status") == 1,
             "published": str(data.get("live_time") or "")}]


def fetch_bilibili_bangumi(src):
    sid = re.sub(r"\D", "", src["target"])
    if not sid:
        raise FetchError("B站番剧源需要数字season_id")
    data = _bili_json("https://api.bilibili.com/pgc/view/web/season"
                      f"?season_id={sid}")
    eps = data.get("episodes") or []
    if not eps:
        raise FetchError("该番剧暂无剧集数据")
    return [{"id": hashlib.sha1(str(e.get("id")).encode()).hexdigest()[:20],
             "raw_id": str(e.get("id")),
             "title": f"{data.get('title', '番剧')} {e.get('title', '')} "
                      f"{e.get('long_title', '')}".strip()[:200],
             "link": e.get("link") or e.get("share_url") or "",
             "kind": "video", "published": str(e.get("pub_time") or "")}
            for e in eps[-10:]]


def fetch_bangumi_calendar(src):
    data = http_json("https://api.bgm.tv/calendar",
                     {"User-Agent": "RuiNyanBot/1.0 (group subscription)"})
    today = datetime.now(ZoneInfo("Asia/Shanghai")).isoweekday()
    items = []
    for day in data if isinstance(data, list) else []:
        if (day.get("weekday") or {}).get("id") != today:
            continue
        for it in day.get("items") or []:
            name = it.get("name_cn") or it.get("name") or ""
            items.append({
                "id": hashlib.sha1(f"{today}-{it.get('id')}".encode()
                                   ).hexdigest()[:20],
                "raw_id": str(it.get("id")), "title": f"今日放送：{name}",
                "link": it.get("url") or "", "kind": "digest",
                "published": ""})
    if not items:
        raise FetchError("Bangumi日历今日无条目")
    return items


def fetch_epic(src):
    data = http_json("https://store-site-backend-static.ak.epicgames.com/"
                     "freeGamesPromotions?locale=zh-CN&country=CN"
                     "&allowCountries=CN")
    elements = (((data.get("data") or {}).get("Catalog") or {})
                .get("searchStore") or {}).get("elements") or []
    now = datetime.now(timezone.utc).isoformat()
    items = []
    for el in elements:
        promos = ((el.get("promotions") or {}).get("promotionalOffers")
                  or [])
        offers = [o for p in promos
                  for o in (p.get("promotionalOffers") or [])]
        free_now = any(o.get("startDate", "") <= now
                       <= o.get("endDate", "9999")
                       and ((o.get("discountSetting") or {})
                            .get("discountPercentage") == 0)
                       for o in offers)
        if not free_now:
            continue
        slug = el.get("productSlug") or el.get("urlSlug") or ""
        items.append({
            "id": hashlib.sha1(f"epic-{el.get('id')}".encode()
                               ).hexdigest()[:20],
            "raw_id": str(el.get("id")),
            "title": f"Epic喜加一：{el.get('title', '')}（只提醒，自己去领）",
            "link": f"https://store.epicgames.com/zh-CN/p/{slug}",
            "kind": "news", "published": ""})
    if not items:
        raise FetchError("Epic当前无免费领取中游戏")
    return items


def fetch_weather_alert(src):
    loc = str(src.get("target") or "").strip()
    if not loc:
        raise FetchError("天气预警源需要城市名（管理员加源时带城市）")
    key = os.environ.get("QWEATHER_API_KEY")
    if key and re.fullmatch(r"\d+", loc):
        data = http_json("https://devapi.qweather.com/v7/warning/now"
                         f"?location={urllib.parse.quote(loc)}&key={key}")
        warns = data.get("warning") or []
        if warns:
            return [{"id": hashlib.sha1(str(w.get("id")).encode()).hexdigest()[:20],
                     "raw_id": str(w.get("id")), "title": w.get("title") or "天气预警",
                     "link": w.get("fxLink") or "", "kind": "alert",
                     "published": w.get("pubTime") or ""} for w in warns]
        return [{"id": "weather-none", "raw_id": "none", "title": "", "link": "",
                 "kind": "alert", "published": "", "empty": True}]
    # 免key可行路：wttr.in 逐小时预报，按恶劣天气码/阵风/降水本地判提示，
    # 不冒充官方预警原文，标题写明是预报提示。
    data = http_json("https://wttr.in/" + urllib.parse.quote(loc) + "?format=j1")
    severe = {200:"雷雨",386:"雷雨",389:"雷雨",392:"雷雪",395:"雷雪",
              308:"大雨",311:"冻雨",314:"冻雨",359:"暴雨",338:"大雪",
              332:"大雪",230:"暴风雪",227:"暴风雪",182:"雨夹雪"}
    items = []
    for day in (data.get("weather") or [])[:2]:
        for h in day.get("hourly") or []:
            code = int(h.get("weatherCode") or 0)
            gust = float(h.get("WindGustKmph") or 0)
            precip = float(h.get("precipMM") or 0)
            label = severe.get(code) or ("大风" if gust >= 62 else
                                         "强降水" if precip >= 10 else "")
            if not label:
                continue
            when = f"{day.get('date','')} {str(h.get('time','')).zfill(4)[:2]}:00"
            rid = f"{loc}-{when}-{label}"
            items.append({"id": hashlib.sha1(rid.encode()).hexdigest()[:20],
                          "raw_id": rid,
                          "title": f"{loc}天气预报提示：{when} 可能{label}（阵风{gust:.0f}km/h，降水{precip:g}mm）",
                          "link": "https://wttr.in/" + urllib.parse.quote(loc),
                          "kind": "alert", "published": when})
    if items:
        return items[:5]
    return [{"id": "weather-none", "raw_id": "none", "title": "", "link": "",
             "kind": "alert", "published": "", "empty": True}]


SCALE_LABEL = {10: "1", 20: "2", 30: "3", 40: "4", 45: "5弱", 50: "5強",
               55: "6弱", 60: "6強", 70: "7"}


def fetch_quake(src):
    """P2P地震情報 history 轮询版（WS版留给协调者；阈值按震度）。"""
    try:
        threshold = int(float(src["target"] or 4)) * 10
    except ValueError:
        threshold = 40
    data = http_json("https://api.p2pquake.net/v2/history?codes=551&limit=10")
    items = []
    for ev in data if isinstance(data, list) else []:
        eq = ev.get("earthquake") or {}
        scale = eq.get("maxScale") or 0
        if scale < threshold:
            continue
        hypo = eq.get("hypocenter") or {}
        items.append({
            "id": hashlib.sha1(str(ev.get("id")).encode()).hexdigest()[:20],
            "raw_id": str(ev.get("id")),
            "title": (f"地震速報：{hypo.get('name', '')} 最大震度"
                      f"{SCALE_LABEL.get(scale, scale)} "
                      f"M{hypo.get('magnitude', '?')}"),
            "link": "https://www.p2pquake.net/", "kind": "alert",
            "published": ev.get("time") or "", "urgent": True})
    return items  # 无达阈值地震 = 空列表（正常，不算失败）


def fetch_twitch(src):
    cid = os.environ.get("TWITCH_CLIENT_ID")
    secret = os.environ.get("TWITCH_CLIENT_SECRET")
    if not cid or not secret:
        raise FetchError("Twitch应用凭证未配（预留），降级标灰")
    body = urllib.parse.urlencode({
        "client_id": cid, "client_secret": secret,
        "grant_type": "client_credentials"}).encode()
    req = urllib.request.Request("https://id.twitch.tv/oauth2/token",
                                 data=body, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            token = json.loads(r.read())["access_token"]  # 不落盘
    except Exception as e:
        raise FetchError(f"Twitch取token失败（{type(e).__name__}）")
    login = urllib.parse.quote(src["target"].strip().lower())
    data = http_json(
        f"https://api.twitch.tv/helix/streams?user_login={login}",
        {"Client-Id": cid, "Authorization": f"Bearer {token}"})
    streams = data.get("data") or []
    if not streams:
        return [{"id": f"twitch-{login}-off", "raw_id": login, "title": "",
                 "link": f"https://www.twitch.tv/{login}", "kind": "live",
                 "live": False, "published": ""}]
    s = streams[0]
    return [{"id": f"twitch-{s.get('id')}", "raw_id": str(s.get("id")),
             "title": s.get("title") or "Twitch直播",
             "link": f"https://www.twitch.tv/{login}", "kind": "live",
             "live": True, "published": s.get("started_at") or ""}]


def _batch3_fetch(name, src):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "batch3_platform", os.path.join(BASE, "batch3_platform.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return getattr(mod, name)(src)

def fetch_niconico(src):
    return _batch3_fetch("fetch_niconico", src)

def fetch_weibo(src):
    return _batch3_fetch("fetch_weibo", src)

FETCHERS = {name: globals()[name] for name in list(globals())
            if name.startswith("fetch_")}


def fetch_source(src):
    spec = SOURCE_TYPES.get(src["type"]) or {}
    fn = FETCHERS.get(spec.get("fetch") or "")
    if not fn:
        raise FetchError(source_grey_reason({"health": {}}, src)
                         or "该源不可抓取")
    return fn(src)


def record_health(st, src_id, err=None):
    h = st["health"].setdefault(src_id, {"fail_count": 0})
    h["checked_at"] = int(time.time())
    if err is None:
        h.update(status="ok", reason="", fail_count=0)
    else:
        h["fail_count"] = h.get("fail_count", 0) + 1
        h["status"] = "down" if h["fail_count"] >= 3 else "grey"
        h["reason"] = str(err)[:160]
    return h


# ---------------------------------------------------------------- 指令
TXT = {
    "zh": dict(title="🔔 订阅", on="已订", grey="标灰", avail="可订",
               usage="/订阅 开 <名字>　/订阅 关 <名字>　/订阅 列表　/订阅 状态",
               add_hint="想订新UP主/频道？@锐喵说一声，管理员加白名单后就能订",
               btn_hint="（这渠道用文本指令退订：/订阅 关 <名字>）"),
    "ja": dict(title="🔔 購読", on="購読中", grey="利用不可", avail="購読可",
               usage="/購読 オン <名前>　/購読 オフ <名前>　/購読 一覧　/購読 状態",
               add_hint="新しい配信者を追加したい場合は @鋭にゃん に声を"
                        "かけてください（管理者が許可リストに追加します）",
               btn_hint=""),
    "en": dict(title="🔔 Subscriptions", on="on", grey="grey",
               avail="available",
               usage="/subscribe on <name>  /subscribe off <name>  "
                     "/subscribe list",
               add_hint="Ask an admin to whitelist a new source.",
               btn_hint=""),
    "zh-tw": dict(title="🔔 訂閱", on="已訂", grey="標灰", avail="可訂",
                  usage="/訂閱 開 <名字>　/訂閱 關 <名字>　/訂閱 清單",
                  add_hint="想訂新UP主/頻道？@銳喵說一聲，管理員加白名單後就能訂",
                  btn_hint="（這渠道用文字指令退訂：/訂閱 關 <名字>）"),
}



# 可加源类型状态注记（未配目标时在列表露出，避免群友不知道能加）
TYPE_STATUS = {
    "bilibili_dynamic": dict(zh="标灰：B站动态接口412风控，加了也可能推不了，不绕风控",
        ja="利用不可：bilibili動態APIが412制限中", en="grey: Bilibili dynamic API rate-limited (412)",
        tw="標灰：B站動態接口412風控"),
    "bilibili_live": dict(zh="可用（直播状态接口实测通，只推开播）",
        ja="利用可（配信開始のみ通知）", en="available (live-start only)",
        tw="可用（只推開播）"),
    "bilibili_bangumi": dict(zh="可加（加源后首次轮询验证，可能受412影响）",
        ja="追加可（初回確認あり）", en="addable (verified on first poll)",
        tw="可加（首次輪詢驗證）"),
    "twitch": dict(zh="预留：应用凭证未配，有人点名主播再开",
        ja="予約：認証情報未設定", en="reserved: credentials not set",
        tw="預留：憑證未配"),
    "discord_follow": dict(zh="需管理员在官方公告频道点Follow，锐喵只提醒确认",
        ja="管理者が公式チャンネルでFollowする必要あり",
        en="admin must Follow the official channel", tw="需管理員點Follow"),
}
ADDABLE_TXT = {
    "zh": dict(title="可加源类型（还没配目标，管理员加源后群友可开关）",
               target="目标", addable="可加",
               tail="【加源】\n管理员/锐锐：贴链接就行 /订阅 <链接>（「加源」可省略），直播间/番剧ss页/UP主主页/b23短链/YouTube频道/Steam商店页等自动识别；也可 /订阅 加源 <类型> <名字> <目标> [acg/wos/all]。\nGitHub：/订阅 <备注名> <owner/repo或链接> <仓库显示名>，备注名/仓库显示名按需指定，只写一段也行。\n\n【改名】\n/订阅 改名 <用户名或现备注名> <新备注名>\n/订阅 改名 <仓库原名或现仓库显示名或owner/repo> <新仓库显示名>\n同名会列候选，不乱改。\n\n【开关】\n用户名/备注名/仓库名/仓库显示名任一都行；用户名或备注名命中同人多个仓库时一起开关。同一词既是用户名/备注又是仓库名/显示名时会列候选问哪边，开关某人全部仓库写 /订阅 开 <名字> 全部。\n\n【类型】\nGitHub 默认只推 Releases（含预发布、纯 tag 不推）；可切 /订阅 类型 <用户名/备注名/仓库名/显示名/owner/repo> push|releases|both（push 只推默认分支新提交，both 两边都推各自去重，管理员）；用户名/备注名命中同人多仓且类型不一样时列候选追问，全部一起切写 /订阅 类型 <名字> 全部 push，仓库名同名多用户用 owner/repo 指定。\n\n群友只能开关已批准源，想订谁 @锐喵 说一声。"),
    "ja": dict(title="追加できる購読タイプ（管理者が追加後オン/オフ可）",
               target="対象", addable="追加可",
               tail="【追加】\n管理者：/購読 <リンク> で（追加は省略可）ページURLから自動判定（bilibili配信/アニメ/YouTubeなど）。\nGitHub：/購読 <あだ名> <owner/repoまたはリンク> <リポジトリ表示名>、あだ名/リポジトリ表示名は必要に応じて指定（片方だけでも可）。\n\n【名前変更】\n/購読 名前変更 <ユーザー名または現在のあだ名> <新しいあだ名>\n/購読 名前変更 <リポジトリ名または現在の表示名またはowner/repo> <新しいリポジトリ表示名>\n同名は候補を表示します。\n\n【オン/オフ】\nユーザー名/あだ名/リポジトリ名/表示名のどれでも可。同一人物の複数リポジトリはまとめて切替。\n\n【種類】\nGitHubは既定でReleasesのみ（prerelease含む、タグのみは除く）。/購読 種類 <ユーザー名/あだ名/リポジトリ名/表示名/owner/repo> push|releases|both で切替可（pushは既定ブランチの新コミット、bothは両方・個別に重複排除、管理者）。同一人物の複数リポジトリで種類が違う場合は候補を表示して確認し、全部まとめて切り替える場合は /購読 種類 <名前> 全部 push、同名リポジトリは owner/repo で指定。\n\nメンバーは許可済み源のオン/オフのみ。"),
    "en": dict(title="Addable source types (admin adds, members toggle)",
               target="target", addable="addable",
               tail="[Add]\nAdmin: /subscribe <link> auto-detects the source from a page URL, or /subscribe add <type> <name> <target>.\nGitHub: /subscribe <alias> <owner/repo or link> <repo label>; alias/repo label optional, either one alone works.\n\n[Rename]\n/subscribe rename <username or current alias> <new alias>\n/subscribe rename <repo or current repo label or owner/repo> <new repo label>\nSame names list candidates.\n\n[Toggle]\nUsername, alias, repo name or repo label all work; a username/alias matching several repos toggles them together.\n\n[Type]\nGitHub defaults to Releases only (incl. prereleases, plain tags excluded); switch with /subscribe type <username/alias/repo/label/owner/repo> push|releases|both (push = new commits on the default branch, both = both, deduped separately; admin); a username/alias matching several repos with different types lists candidates instead of guessing, write /subscribe type <name> all push to switch them all, same-name repos need owner/repo.\n\nMembers can only toggle approved sources."),
    "zh-tw": dict(title="可加源類型（管理員加源後群友可開關）",
               target="目標", addable="可加",
               tail="【加源】\n管理員/銳喵：/訂閱 <連結> 貼頁面連結自動識別（加源可省略），或 /訂閱 加源 <類型> <名字> <目標> [acg/wos/all]。\nGitHub：/訂閱 <備註名> <owner/repo或連結> <倉庫顯示名>，備註名/倉庫顯示名按需指定，只寫一段也行。\n\n【改名】\n/訂閱 改名 <用戶名或現備註名> <新備註名>\n/訂閱 改名 <倉庫原名或現倉庫顯示名或owner/repo> <新倉庫顯示名>\n同名會列候選，不亂改。\n\n【開關】\n用戶名/備註名/倉庫名/倉庫顯示名任一都行；用戶名或備註名命中同人多個倉庫時一起開關。\n\n【類型】\nGitHub 預設只推 Releases（含預發布、純 tag 不推）；可切 /訂閱 類型 <用戶名/備註名/倉庫名/顯示名/owner/repo> push|releases|both（push 只推預設分支新提交，both 兩邊都推各自去重，管理員）；用戶名/備註名命中同人多倉且類型不一樣時列候選追問，全部一起切寫 /訂閱 類型 <名字> 全部 push，倉庫名同名多用戶用 owner/repo 指定。\n\n群友只能開關已批准源。"),
}

def addable_types(ctx, st, lang):
    """未配目标但可加的源类型，按群相关性/渠道过滤，已配置类型不重复露。"""
    kind = ctx.get("group_kind") or "unknown"
    platform = ctx.get("platform") or "qq"
    configured = {s.get("type") for s, _ in visible_sources(ctx, st)}
    at = ADDABLE_TXT.get(lang, ADDABLE_TXT["zh"])
    out = []
    for stype, spec in SOURCE_TYPES.items():
        if stype in configured:
            continue
        if spec.get("menu_visible") is False:
            continue  # X未开通不进菜单
        if spec.get("personal") or spec.get("query_only"):
            continue  # Steam状态私聊绑定/Pixiv查询版，菜单另有条目
        groups = spec.get("groups") or ["all"]
        if kind != "c2c" and "all" not in groups and kind not in groups:
            continue
        if kind == "unknown" and "all" not in groups:
            continue
        plats = spec.get("platforms")
        if plats and platform not in plats:
            continue
        label = spec["label_ja"] if lang == "ja" else spec["label"]
        status = (TYPE_STATUS.get(stype) or {}).get(lang)
        if not status and env_missing(spec):
            status = spec.get("env_grey") or at["addable"]
        if not status:
            status = at["addable"]
        out.append(dict(type=stype, label=label, status=status,
                        hint=spec.get("target_hint", "")))
    return out


def addable_type_lines(ctx, st, lang):
    at = ADDABLE_TXT.get(lang, ADDABLE_TXT["zh"])
    return [f"· {x['label']}（{x['type']}，{at['target']}：{x['hint']}）[{x['status']}]"
            for x in addable_types(ctx, st, lang)]


GREY_SHORT = [
    ("Follow", dict(zh="需Follow", ja="Follow要", en="needs Follow", tw="需Follow")),
    ("412", dict(zh="412风控", ja="412制限", en="412 limited", tw="412風控")),
    ("key未配", dict(zh="缺key", ja="key未設定", en="no key", tw="缺key")),
    ("凭证未配", dict(zh="缺凭证", ja="認証未設定", en="no credentials", tw="缺憑證")),
    ("冷启动", dict(zh="未配目标", ja="対象未設定", en="no target", tw="未配目標")),
    ("未配目标", dict(zh="未配目标", ja="対象未設定", en="no target", tw="未配目標")),
    ("未开通", dict(zh="未开通", ja="未開通", en="not enabled", tw="未開通")),
    ("风控", dict(zh="风控", ja="制限中", en="rate-limited", tw="風控")),
    ("失败", dict(zh="抓取失败", ja="取得失敗", en="fetch failed", tw="抓取失敗")),
    ("不可用", dict(zh="不可用", ja="利用不可", en="unavailable", tw="不可用")),
]


def _grey_keyword(grey, lang="zh"):
    """标灰原因压成短词，折中版列表逐行用。"""
    for kw, shorts in GREY_SHORT:
        if kw in grey:
            return shorts.get(lang, shorts["zh"])
    return grey[:8]


# 可加类型分组短名（折中版列表：类型全列、2-3行分组，不刷屏）
ADDABLE_GROUPS = [
    ("bilibili", ["bilibili_dynamic", "bilibili_live", "bilibili_bangumi"]),
    ("video", ["youtube", "niconico_rss"]),
    ("social", ["note", "misskey", "mastodon", "bluesky", "weibo_lowfreq"]),
    ("github", ["github_releases"]),
    ("dev", ["steam_news", "rss"]),
    ("info", ["epic_free", "bangumi_calendar", "quake_p2p", "weather_alert"]),
    ("reserved", ["twitch", "discord_follow"]),
]
ADDABLE_SHORT = {
    "bilibili_dynamic": dict(zh="动态(412标灰)", ja="動態(412)", en="dynamic(412)", tw="動態(412標灰)"),
    "bilibili_live": dict(zh="直播", ja="配信", en="live", tw="直播"),
    "bilibili_bangumi": dict(zh="番剧", ja="アニメ", en="anime", tw="番劇"),
    "youtube": dict(zh="YouTube", ja="YouTube", en="YouTube", tw="YouTube"),
    "niconico_rss": dict(zh="niconico", ja="ニコニコ", en="niconico", tw="niconico"),
    "note": dict(zh="note", ja="note", en="note", tw="note"),
    "misskey": dict(zh="Misskey", ja="Misskey", en="Misskey", tw="Misskey"),
    "mastodon": dict(zh="Mastodon", ja="Mastodon", en="Mastodon", tw="Mastodon"),
    "bluesky": dict(zh="Bluesky", ja="Bluesky", en="Bluesky", tw="Bluesky"),
    "weibo_lowfreq": dict(zh="微博", ja="Weibo", en="Weibo", tw="微博"),
    "github_releases": dict(zh="owner/repo或链接，默认Releases可切push；备注名（给用户名起名）/仓库显示名（给仓库起名）按需用改名命令设",
                            ja="owner/repoかリンク、既定Releases・push切替可；あだ名（ユーザー名に付ける名前）/表示名（リポジトリに付ける名前）は名前変更コマンドで個別設定",
                            en="owner/repo or link, Releases default, push optional; alias names the username, repo label names the repo, set via the rename command",
                            tw="owner/repo或連結，預設Releases可切push；備註名（給用戶名起名）/倉庫顯示名（給倉庫起名）按需用改名命令設"),
    "steam_news": dict(zh="Steam新闻", ja="Steamニュース", en="Steam news", tw="Steam新聞"),
    "rss": dict(zh="RSS", ja="RSS", en="RSS", tw="RSS"),
    "epic_free": dict(zh="Epic喜加一", ja="Epic無料", en="Epic free", tw="Epic喜加一"),
    "bangumi_calendar": dict(zh="番剧更新表", ja="アニメ放送表", en="anime calendar", tw="番劇更新表"),
    "quake_p2p": dict(zh="地震速报", ja="地震速報", en="quake alerts", tw="地震速報"),
    "weather_alert": dict(zh="天气预警", ja="気象警報", en="weather alerts", tw="天氣預警"),
    "twitch": dict(zh="Twitch", ja="Twitch", en="Twitch", tw="Twitch"),
    "discord_follow": dict(zh="Discord公告Follow", ja="公式お知らせFollow", en="Discord Follow", tw="Discord公告Follow"),
}
ADDABLE_GROUP_LABEL = {
    "bilibili": dict(zh="B站", ja="bilibili", en="Bilibili", tw="B站"),
    "video": dict(zh="视频", ja="動画", en="Video", tw="影片"),
    "social": dict(zh="社交", ja="SNS", en="Social", tw="社交"),
    "github": dict(zh="GitHub", ja="GitHub", en="GitHub", tw="GitHub"),
    "dev": dict(zh="开发", ja="開発", en="Dev", tw="開發"),
    "info": dict(zh="资讯", ja="情報", en="Info", tw="資訊"),
    "reserved": dict(zh="预留", ja="予約", en="Reserved", tw="預留"),
}
ADDABLE_HEAD = {
    "zh": "可加", "ja": "追加可", "en": "Addable", "zh-tw": "可加",
}
ADDABLE_DETAIL = {
    "zh": "/订阅 可加 查看目标格式类型",
    "ja": "/購読 追加可能 で対象形式タイプを確認",
    "en": "/subscribe addable for target format types",
    "zh-tw": "/訂閱 可加 查看目標格式類型",
}


def addable_group_lines(ctx, st, lang):
    """可加类型全列分组，压成2-3行；按群裁剪由 addable_types 保证。"""
    types = {x["type"] for x in addable_types(ctx, st, lang)}
    types.add("github_releases")  # 已配GitHub源也露: 还能继续加仓库(2026-12-24)
    if not types:
        return []
    segs = []
    for gkey, members in ADDABLE_GROUPS:
        present = [m for m in members if m in types]
        if not present:
            continue
        _lk = "tw" if lang == "zh-tw" else lang  # 短名表繁体键是tw
        names = "/".join(ADDABLE_SHORT[m].get(_lk, ADDABLE_SHORT[m]["zh"])
                         for m in present)
        label = ADDABLE_GROUP_LABEL[gkey].get(lang, ADDABLE_GROUP_LABEL[gkey]["zh"])
        segs.append(f"{label}：{names}")
    # 未分组的兜底全列，不遗漏
    grouped = {m for _, ms in ADDABLE_GROUPS for m in ms}
    rest = [t for t in types if t not in grouped]
    if rest:
        segs.append("/".join(
            (ADDABLE_SHORT.get(t) or {}).get(lang, t) for t in sorted(rest)))
    head = ADDABLE_HEAD.get(lang, ADDABLE_HEAD["zh"])
    detail = ADDABLE_DETAIL.get(lang, ADDABLE_DETAIL["zh"])
    # 【可加】自己一行带详情指令, 类型简写在下面(有可加子菜单,
    # 这里不堆详情); GitHub 单独一行保留改名说明, 不塞详情提示
    # (2026-12-24 锐锐截图)。
    gh = [x for x in segs if x.startswith("GitHub：")]
    rest_segs = [x for x in segs if not x.startswith("GitHub：")]
    lines = [f"【{head}】{detail}"]
    for i in range(0, len(rest_segs), 2):
        lines.append("｜".join(rest_segs[i:i + 2]))
    lines.extend(gh)
    return lines


SIMPLE_TXT = {
    "zh": dict(on="✓已开", off="未开", grey="标灰",
               addable="可加：{names}等{n}类，/订阅 可加 看详情",
               tail1="开关：/订阅 开 <名字>　/订阅 关 <名字>",
               tail2="加源/改备注（管理员）：/订阅 <新名> <链接或源名>（不分前后）；想订谁 @锐喵 说一声",
               none="这个群暂时没有可订的源。"),
    "ja": dict(on="✓オン", off="オフ", grey="利用不可",
               addable="追加可：{names}など{n}種、/購読 追加可能 で詳細",
               tail1="オン/オフ：/購読 オン <名前>　/購読 オフ <名前>",
               tail2="追加/名前付け（管理者）：/購読 <新しい名前> <リンクまたは源名>（順不同）。希望は @鋭にゃん へ",
               none="このグループで購読できる源はまだありません。"),
    "en": dict(on="✓on", off="off", grey="grey",
               addable="Addable: {names} and {n} types total, /subscribe addable for details",
               tail1="Toggle: /subscribe on <name>  /subscribe off <name>",
               tail2="Add/rename (admin): /subscribe <new name> <link or source> (either order); ask @RuiMiao for new sources",
               none="No subscribable sources in this group yet."),
    "zh-tw": dict(on="✓已開", off="未開", grey="標灰",
                  addable="可加：{names}等{n}類，/訂閱 可加 看詳情",
                  tail1="開關：/訂閱 開 <名字>　/訂閱 關 <名字>",
                  tail2="加源/改備註（管理員）：/訂閱 <新名> <連結或源名>（不分前後）；想訂誰 @銳喵 說一聲",
                  none="這個群暫時沒有可訂的源。"),
}





def cmd_list(ctx, arg):
    """折中版列表：可订逐行+标灰逐行短因+可加类型全列分组2-3行+尾巴两行。"""
    def work(st):
        gk, g = group_state(st, ctx)
        lang = lang_of(ctx)
        t = TXT.get(lang, TXT["zh"])
        s = SIMPLE_TXT.get(lang, SIMPLE_TXT["zh"])
        vis = visible_sources(ctx, st)
        if ctx.get("group_kind") == "c2c" and is_designated(ctx):
            # 私信汇总: 按来源分组, 状态看来源群的开关(全局源看各群)
            lines = [t["title"] + "（私信汇总，标来源）"]
            by_origin = {}
            for src, grey in vis:
                by_origin.setdefault(scope_label(st, src), []).append((src, grey))
            for origin in sorted(by_origin, key=lambda x: (x != "全局源", x)):
                lines.append(f"【来源：{origin}】")
                for src, grey in by_origin[origin]:
                    sc = src_scope(src)
                    if grey:
                        lines.append(f"· {display_name(src)}（{_grey_keyword(grey, lang)}）")
                    elif sc["kind"] == "global":
                        on_at = [group_label(st, gk) for gk, gg in known_groups(st)
                                 if ((gg.get("subs") or {}).get(src["id"]) or {}).get("on")]
                        stat = ("已开：" + "、".join(on_at)) if on_at else s["off"]
                        lines.append(f"· {display_name(src)}{gh_mode_suffix(src)}　{stat}")
                    else:
                        og = (st["groups"].get(sc.get("group_key")) or {})
                        on = bool(((og.get("subs") or {}).get(src["id"]) or {}).get("on"))
                        lines.append(f"· {display_name(src)}{gh_mode_suffix(src)}　{s['on'] if on else s['off']}")
            lines.extend(addable_group_lines(ctx, st, lang))
            lines.append("开关：/订阅 开 <名字> @<群名> 指定来源，/订阅 开 <名字> 全部群 全部；来源唯一可不写。")
            lines.append(s["tail2"])
            return ok("\n".join(lines))
        lines, rows, greyed = [t["title"]], [], []
        for src, grey in vis:
            if grey:
                greyed.append(f"{display_name(src)}（{_grey_keyword(grey, lang)}）")
            else:
                on = bool((g["subs"].get(src["id"]) or {}).get("on"))
                rows.append(f"· {display_name(src)}{gh_mode_suffix(src)}　{s['on'] if on else s['off']}")
        if rows:
            lines.append(f"【{t['avail']}】\n" + "\n".join(rows))
        elif not greyed:
            lines.append(s["none"])
        if greyed:
            lines.append(f"【{s['grey']}】\n"
                         + "\n".join(f"· {x}" for x in greyed))
        lines.extend(addable_group_lines(ctx, st, lang))
        lines.append(s["tail1"])
        lines.append(s["tail2"])
        return ok("\n".join(lines))
    return with_state(work)


def cmd_addable(ctx, arg):
    """可加源类型详情（简版列表只汇总一行，详情在这里）。"""
    def work(st):
        lang = lang_of(ctx)
        at = ADDABLE_TXT.get(lang, ADDABLE_TXT["zh"])
        lines = addable_type_lines(ctx, st, lang)
        if not lines:
            return ok(f"【{at['title']}】\n—")
        return ok(f"【{at['title']}】\n" + "\n".join(lines)
                  + "\n" + at["tail"])
    return with_state(work)



def _person_sources(st, ctx, name):
    """用户名/备注名命中同一人全部 GitHub 仓库(开关一起动);非 GitHub 不算。"""
    nn=_norm_src_name(name)
    if not nn: return []
    out=[]
    for src,_ in visible_sources(ctx, st):
        if src.get("type")!="github_releases" or "/" not in str(src.get("target") or ""):
            continue
        owner=src["target"].split("/",1)[0]
        if nn in (_norm_src_name(owner), _norm_src_name(src.get("alias") or "")):
            out.append(src)
    return out

def _repo_sources(st, ctx, name):
    """仓库原名/仓库显示名命中的 GitHub 源(开关只动单个)。"""
    nn=_norm_src_name(name)
    if not nn: return []
    out=[]
    for src,_ in visible_sources(ctx, st):
        if src.get("type")!="github_releases" or "/" not in str(src.get("target") or ""):
            continue
        repo=src["target"].split("/",1)[1]
        if nn in (_norm_src_name(repo), _norm_src_name(src.get("repo_label") or "")):
            out.append(src)
    return out

def _name_taken(st, ctx, new):
    """新备注名/仓库显示名是否与现有任一名字撞车：源名、用户名、现备注名、
    仓库原名、现仓库显示名全算（含正在改的源自己的其他段），归一化比较。"""
    nn = _norm_src_name(new)
    if not nn:
        return False
    for other, _g in visible_sources(ctx, st):
        taken = [other.get("name"),
                 str(other.get("alias") or "").strip(),
                 str(other.get("repo_label") or "").strip()]
        if other.get("type") == "github_releases" and other.get("target"):
            taken += str(other["target"]).split("/", 1)
        if nn in [_norm_src_name(t) for t in taken if t]:
            return True
    return False


def _cross_segment_hint(st, ctx, name, on):
    """同一词既是用户名/备注又是仓库名/显示名: 列候选追问哪边,不猜。
    两边指的是同一个源时不算歧义。"""
    person=_person_sources(st, ctx, name)
    repo=_repo_sources(st, ctx, name)
    if not person or not repo:
        return ""
    if len(person)==1 and len(repo)==1 and person[0]["id"]==repo[0]["id"]:
        return ""
    verb="开" if on else "关"
    pl="、".join(display_name(x) for x in person)
    rl="、".join(display_name(x) for x in repo)
    return (f"「{name}」既是用户名/备注名（{pl}）又是仓库名/显示名（{rl}），"
            f"你要{verb}哪边？{verb}这个人的全部仓库：/订阅 {verb} {name} 全部；"
            f"只{verb}单个仓库用 owner/repo 全名指定，如 /订阅 {verb} "
            f"{repo[0].get('target') or display_name(repo[0])}。")


def _toggle(ctx, arg, on):
    whole = (arg or "").strip()

    def work(st):
        gk, g = group_state(st, ctx)
        # 私信指定的人开关指定来源: 末尾 @<群名> 或 全部群
        origin_spec, all_groups, body = None, False, whole
        if ctx.get("group_kind") == "c2c" and is_designated(ctx):
            if body.endswith(" 全部群"):
                body, all_groups = body[:-4].strip(), True
            else:
                m = re.match(r"^(.*)\s+@(.+)$", body)
                if m:
                    body, origin_spec = m.group(1).strip(), m.group(2).strip()
        def targets_for(src):
            """返回 ([(gk,g,label)], 错误文案)。群里=本群; 私信汇总=来源群,
            全局源要指定群或全部群(只有一个真实群时自动)。"""
            sc = src_scope(src)
            if ctx.get("group_kind") != "c2c" or not is_designated(ctx):
                return [(gk, g, "")], ""
            if sc["kind"] in ("group", "c2c"):
                ogk = sc.get("group_key")
                label = scope_label(st, src)
                if origin_spec and origin_spec not in (label, ogk):
                    return [], (f"「{display_name(src)}」的来源是「{label}」，"
                                f"不是「{origin_spec}」，没动。")
                og = st["groups"].setdefault(ogk, {"subs": {}, "digest": [],
                                                   "daily": {}, "hourly": {}})
                return [(ogk, og, label)], ""
            groups = known_groups(st)
            if all_groups:
                return [(k, gg, group_label(st, k)) for k, gg in groups], ""
            if origin_spec:
                hit = [(k, gg) for k, gg in groups
                       if origin_spec in (group_label(st, k), k)]
                if len(hit) == 1:
                    return [(hit[0][0], hit[0][1], group_label(st, hit[0][0]))], ""
                return [], (f"没找到叫「{origin_spec}」的群。已知群："
                            + "、".join(group_label(st, k) for k, _ in groups) + "。")
            if len(groups) == 1:
                k, gg = groups[0]
                return [(k, gg, group_label(st, k))], ""
            return [], (f"「{display_name(src)}」是全局源，各群开关分开。"
                        "指定来源：/订阅 " + ("开" if on else "关")
                        + f" {display_name(src)} @<群名>，或末尾写 全部群。已知群："
                        + "、".join(group_label(st, k) for k, _ in groups) + "。")
        # 名字带备注括号/空格时先整串认源, 认不到再拆末尾分开关词
        name, kind = body, ""
        force_person = False
        if body.endswith(" 全部") and _person_sources(st, ctx, body[:-3].strip()):
            name, force_person = body[:-3].strip(), True
        src = None if force_person else find_source(st, ctx, body)
        if not src and not force_person and " " in body:
            head, _, tail = body.rpartition(" ")
            if find_source(st, ctx, head):
                name, kind = head.strip(), tail.strip()
                src = find_source(st, ctx, name)
            else:
                name, _, kind = body.partition(" ")
                name, kind = name.strip(), kind.strip()
                src = find_source(st, ctx, name)
        if not force_person:
            hint = _cross_segment_hint(st, ctx, name, on)
            if hint:
                return ok(hint)
        if not src:
            # 用户名/备注名命中同人多仓: 一起开关并列出;仓库名/显示名只动单个(同名多仓走歧义候选)
            person=_person_sources(st, ctx, name)
            if person and ctx.get("group_kind")=="c2c" and is_designated(ctx) and not kind:
                origins={scope_label(st, x) for x in person}
                if origin_spec:
                    person=[x for x in person if scope_label(st, x)==origin_spec]
                    if not person:
                        return ok(f"「{name}」在「{origin_spec}」没有源，没动。来源："
                                  +"、".join(sorted(origins))+"。")
                elif not all_groups and len(origins)>1:
                    return ok(f"「{name}」在多个来源都有（"+"、".join(sorted(origins))
                              +"），指定来源：/订阅 "+("开" if on else "关")
                              +f" {name} @<群名>，或末尾写 全部群。")
            if len(person)==1 and not kind:
                src=person[0]  # 用户名/备注名只对上一个仓: 直接动它
            elif len(person)>1 and not kind:
                done, skipped=[],[]
                for ps in person:
                    if on and source_grey_reason(st, ps):
                        skipped.append(display_name(ps)); continue
                    tgts, err = targets_for(ps)
                    if err:
                        return ok(err)
                    for _tgk, tg, _lab in tgts:
                        sub=tg["subs"].setdefault(ps["id"], {"on": False, "kinds": {}})
                        sub["on"]=on
                        if on:
                            sub.setdefault("since", int(time.time()))
                            sub["kinds"]={k: True for k in SOURCE_TYPES[ps["type"]]["kinds"]}
                    done.append(display_name(ps)
                                + (f"（{tgts[0][2]}）" if tgts and tgts[0][2] else ""))
                verb="已订阅" if on else "已退订"
                msg=f"{verb}「{name}」的 {len(done)} 个仓库："+"、".join(done)+"。"
                if skipped: msg+="标灰没动的："+"、".join(skipped)+"。"
                return ok(msg)
            if not src:
                return ok(_ambig_hint(st, ctx, name)
                          or _not_found_hint(st, ctx, name))
        grey = source_grey_reason(st, src)
        if on and grey:
            return ok(f"「{display_name(src)}」现在订不了（标灰：{grey}），"
                      "恢复后会自动出现在可订列表里。")
        tgts, err = targets_for(src)
        if err:
            return ok(err)
        spec = SOURCE_TYPES[src["type"]]
        where = ("（" + "、".join(lab for _, _, lab in tgts if lab) + "）"
                 if any(lab for _, _, lab in tgts) else "")
        if kind:  # 分开关：/订阅 开 <名字> 直播
            kmap = {v: k for k, v in KIND_LABEL.items()}
            kmap.update({v: k for k, v in KIND_LABEL_JA.items()})
            k = kmap.get(kind, kind)
            if k not in spec["kinds"]:
                return ok(f"「{display_name(src)}」没有「{kind}」这一类，只有："
                          + "/".join(KIND_LABEL.get(x, x)
                                     for x in spec["kinds"]))
            for _tgk, tg, _lab in tgts:
                sub = tg["subs"].setdefault(src["id"], {"on": False, "kinds": {}})
                sub["kinds"][k] = on
                if on:
                    sub["on"] = True
            return ok(f"{'已开' if on else '已关'}「{display_name(src)}」的"
                      f"{KIND_LABEL.get(k, k)}提醒{where}。")
        for _tgk, tg, _lab in tgts:
            sub = tg["subs"].setdefault(src["id"], {"on": False, "kinds": {}})
            sub["on"] = on
            if on:
                sub.setdefault("since", int(time.time()))
                sub["kinds"] = {k: True for k in spec["kinds"]}
        if on:
            extra = ("直播只推开播、夜间静默攒摘要，不会刷屏。"
                     if "live" in spec["kinds"] else "有更新才推，不刷屏。")
            return ok(f"已订阅「{display_name(src)}」{where}。{extra}")
        return ok(f"已退订「{display_name(src)}」{where}，之后不再推这个源。")
    return with_state(work)



# ---------------------------------------------------------------- 链接加源
# 贴页面链接自动解析类型+目标；只解析白名单域名，短链跳转只跟白名单、
# 限跳数，不带 cookie、不绕 412。解析失败明说该贴什么格式，不假装成功。
class LinkParseError(Exception):
    """链接解析失败（回给操作者看的原因+正确格式）。"""


_BILI_HOSTS = ("bilibili.com", "live.bilibili.com", "space.bilibili.com",
               "t.bilibili.com", "api.bilibili.com", "b23.tv")
_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com",
             "music.youtube.com", "youtu.be")
_MISSKEY_HOSTS = {"misskey.io", "misskey.design", "misskey.gg",
                  "misskey.cloud", "misskey.systems", "sushi.ski",
                  "submarin.online", "mogeko.me"}
_GITHUB_RESERVED = {"settings", "explore", "notifications", "login",
                    "join", "search", "marketplace", "topics",
                    "trending", "collections", "events", "sponsors",
                    "features", "pricing", "about", "orgs", "users"}
_LINK_USAGE = ("支持贴链接：B站直播 live.bilibili.com/<房间号>、"
               "番剧 bilibili.com/bangumi/play/ss<id>、"
               "UP主 space.bilibili.com/<UID>（或视频页）、b23.tv 短链、"
               "GitHub github.com/<owner>/<repo>、"
               "YouTube youtube.com/channel/UC… 或 /@handle、"
               "Steam store.steampowered.com/app/<appid>、"
               "niconico nicovideo.jp/user/<id>、note/misskey/mastodon/"
               "bluesky 个人页、通用 RSS feed 链接。")


def _norm_url(raw):
    s = (raw or "").strip().strip("<>【】()（）\"'")
    s = s.rstrip("，。；、")
    if not s:
        raise LinkParseError("链接是空的。" + _LINK_USAGE)
    if "://" not in s:
        if re.match(r"^[\w-]+(\.[\w-]+)+(/|$)", s):
            s = "https://" + s
        else:
            raise LinkParseError(f"「{raw}」不像链接。" + _LINK_USAGE)
    p = urllib.parse.urlparse(s)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise LinkParseError(f"「{raw}」链接不合法。" + _LINK_USAGE)
    if p.username or p.password:
        raise LinkParseError("链接里带账号密码的不收，贴公开页面链接就行。")
    return s


def _is_url_token(tok):
    t = (tok or "").strip()
    if "://" in t:
        return True
    return bool(re.match(
        r"^(www\.|live\.|space\.|b23\.tv/|github\.com/|youtube\.com/|"
        r"youtu\.be/|store\.steampowered\.com/|nicovideo\.jp/|note\.com/|"
        r"bsky\.app/|misskey\.|mastodon\.|[\w-]+\.(com|jp|io|social|"
        r"app|net|org|tv|me)/)", t))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_whitelisted(url, allowed_hosts, headers=None, max_hops=5):
    """只跟白名单域名跳转的 GET；返回 (status, body, final_url)。"""
    opener = urllib.request.build_opener(_NoRedirect)
    cur = url
    for _ in range(max_hops + 1):
        p = urllib.parse.urlparse(cur)
        host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or host not in allowed_hosts:
            raise LinkParseError(
                f"跳转到了不认识的域名 {host or '?'}，停下没敢跟，"
                "贴原站页面链接试试。")
        guard_url(cur)
        req = urllib.request.Request(cur, headers={
            "User-Agent": UA, "Accept": "*/*", **(headers or {})})
        try:
            with opener.open(req, timeout=TIMEOUT) as r:
                deadline = time.time() + TIMEOUT * 2
                chunks, total = [], 0
                while total < 1_500_000:
                    if time.time() > deadline:
                        break
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                return r.status, b"".join(chunks), cur
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location") or ""
                if not loc:
                    raise LinkParseError("短链跳转没给地址，解析不了，"
                                         "贴原站页面链接或直接给目标。")
                cur = urllib.parse.urljoin(cur, loc)
                continue
            try:
                return e.code, e.read(200_000), cur
            except Exception:
                return e.code, b"", cur
        except LinkParseError:
            raise
        except Exception as e:
            raise LinkParseError(f"打开链接失败（{type(e).__name__}），"
                                 "稍后再试或直接给目标。")
    raise LinkParseError("跳转次数太多，解析不了，贴原站页面链接试试。")


def _resolve_b23(url):
    _, _, final = _get_whitelisted(url, set(_BILI_HOSTS))
    if (urllib.parse.urlparse(final).hostname or "").lower() == "b23.tv":
        raise LinkParseError("b23 短链没跳转（可能已失效），解析不了，"
                             "贴原站页面链接或直接给房间号/UID。")
    return final


def _bili_video_owner(bvid=None, aid=None):
    q = f"bvid={bvid}" if bvid else f"aid={aid}"
    status, body, _ = _get_whitelisted(
        f"https://api.bilibili.com/x/web-interface/view?{q}",
        {"api.bilibili.com"}, {"Referer": "https://www.bilibili.com/"})
    if status == 412:
        raise LinkParseError("B站接口返回412（风控），视频页解析不了UP主，"
                             "不绕风控——贴 space.bilibili.com/<UID> "
                             "主页链接就行。")
    if status != 200:
        raise LinkParseError(f"B站接口返回{status}，视频页解析不了UP主，"
                             "贴 space.bilibili.com/<UID> 主页链接就行。")
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        raise LinkParseError("B站接口返回非JSON，贴UP主主页链接试试。")
    owner = ((data.get("data") or {}).get("owner") or {})
    mid = owner.get("mid")
    if not mid:
        raise LinkParseError("没从视频页解析出UP主，贴 "
                             "space.bilibili.com/<UID> 主页链接试试。")
    return str(mid), (owner.get("name") or "").replace(" ", "")


def _youtube_channel_id(url):
    """@handle / 视频链接 -> channel_id，解析不了明说。"""
    status, body, _ = _get_whitelisted(url, set(_YT_HOSTS))
    text = body.decode("utf-8", "replace")
    if status != 200:
        raise LinkParseError(f"YouTube 页面返回{status}，解析不了频道，"
                             "贴 youtube.com/channel/UC… 链接试试。")
    for pat in (r'"channelId":"(UC[\w-]{20,})"',
                r'"externalId":"(UC[\w-]{20,})"',
                r'/channel/(UC[\w-]{20,})'):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    raise LinkParseError("没从页面解析出 channel_id，贴 "
                         "youtube.com/channel/UC… 链接试试。")


def _youtube_from_video(video_url):
    oembed = ("https://www.youtube.com/oembed?format=json&url="
              + urllib.parse.quote(video_url, safe=""))
    status, body, _ = _get_whitelisted(oembed, set(_YT_HOSTS))
    if status == 200:
        try:
            author = json.loads(body.decode("utf-8", "replace")).get(
                "author_url") or ""
        except Exception:
            author = ""
        m = re.search(r"/channel/(UC[\w-]{20,})", author)
        if m:
            return m.group(1)
        if "/@" in author:
            return _youtube_channel_id(author)
    return _youtube_channel_id(video_url)


def parse_source_link(raw):
    """链接 -> dict(type,target,name)。失败抛 LinkParseError。"""
    url = _norm_url(raw)
    p = urllib.parse.urlparse(url)
    host = (p.hostname or "").lower()
    path = urllib.parse.unquote(p.path or "/")
    segs = [s for s in path.split("/") if s]

    if host == "b23.tv":
        return parse_source_link(_resolve_b23(url))

    if host == "live.bilibili.com":
        nums = [s for s in segs if s.isdigit()]
        if nums:
            return dict(type="bilibili_live", target=nums[0],
                        name=f"B站直播{nums[0]}")
        raise LinkParseError("直播链接里没找到房间号，贴 "
                             "live.bilibili.com/<房间号> 或直接给房间号。")
    if host == "space.bilibili.com":
        if segs and segs[0].isdigit():
            return dict(type="bilibili_dynamic", target=segs[0],
                        name=f"UP主{segs[0]}")
        raise LinkParseError("UP主主页链接里没找到UID，贴 "
                             "space.bilibili.com/<UID>。")
    if host in ("bilibili.com", "www.bilibili.com", "m.bilibili.com"):
        m = re.match(r"^/bangumi/play/ss(\d+)", path)
        if m:
            return dict(type="bilibili_bangumi", target=m.group(1),
                        name=f"B站番剧ss{m.group(1)}")
        if re.match(r"^/bangumi/media/md\d+", path):
            raise LinkParseError("这是番剧 md 媒体页，转换不了 season_id，"
                                 "贴播放页链接 bilibili.com/bangumi/"
                                 "play/ss<id> 试试。")
        if re.match(r"^/bangumi/play/ep\d+", path):
            raise LinkParseError("这是单集 ep 链接，解析不了 season_id，"
                                 "贴番剧播放页 bilibili.com/bangumi/"
                                 "play/ss<id> 试试。")
        m = re.match(r"^/video/(BV[\w]+)", path)
        if m:
            mid, uname = _bili_video_owner(bvid=m.group(1))
            return dict(type="bilibili_dynamic", target=mid,
                        name=uname or f"UP主{mid}")
        m = re.match(r"^/video/av(\d+)", path)
        if m:
            mid, uname = _bili_video_owner(aid=m.group(1))
            return dict(type="bilibili_dynamic", target=mid,
                        name=uname or f"UP主{mid}")
        raise LinkParseError("这个B站链接认不出是直播/番剧/UP主，"
                             "贴直播间、番剧ss播放页或UP主主页链接。")
    if host == "t.bilibili.com":
        raise LinkParseError("动态链接解析不了UP主UID，贴 "
                             "space.bilibili.com/<UID> 主页链接。")
    if host in ("github.com", "www.github.com"):
        if (len(segs) >= 2 and segs[0].lower() not in _GITHUB_RESERVED
                and re.fullmatch(r"[\w.-]+", segs[0])
                and re.fullmatch(r"[\w.-]+", segs[1])):
            repo = segs[1][:-4] if segs[1].endswith(".git") else segs[1]
            return dict(type="github_releases",
                        target=f"{segs[0]}/{repo}", name=repo)
        raise LinkParseError("GitHub 链接要长这样：github.com/<owner>/<repo>"
                             "（带 /releases 等子路径也行）。")
    if host in _YT_HOSTS:
        m = re.match(r"^/channel/(UC[\w-]{20,})", path)
        if m:
            return dict(type="youtube", target=m.group(1),
                        name=f"YouTube{m.group(1)[:10]}")
        m = re.match(r"^/@([\w.-]+)", path)
        if m:
            cid = _youtube_channel_id(url)
            return dict(type="youtube", target=cid, name=m.group(1))
        if host == "youtu.be" and segs:
            cid = _youtube_from_video(url)
            return dict(type="youtube", target=cid,
                        name=f"YouTube{cid[:10]}")
        if path.startswith("/watch") or path.startswith("/shorts/") \
                or path.startswith("/live/"):
            cid = _youtube_from_video(url)
            return dict(type="youtube", target=cid,
                        name=f"YouTube{cid[:10]}")
        raise LinkParseError("YouTube 链接贴频道页 youtube.com/channel/UC… "
                             "或 /@handle，视频链接也尽量解析。")
    if host == "store.steampowered.com":
        m = re.match(r"^/app/(\d+)", path)
        if m:
            name = segs[2] if len(segs) > 2 else f"Steam{m.group(1)}"
            return dict(type="steam_news", target=m.group(1),
                        name=name.replace("_", "")[:40])
        raise LinkParseError("Steam 链接贴商店页 "
                             "store.steampowered.com/app/<appid>。")
    if host in ("nicovideo.jp", "www.nicovideo.jp"):
        m = re.match(r"^/user/(\d+)", path)
        if m:
            return dict(type="niconico_rss", target=m.group(1),
                        name=f"niconico{m.group(1)}")
        m = re.match(r"^/mylist/(\d+)", path)
        if m:
            return dict(type="niconico_rss", target=f"mylist:{m.group(1)}",
                        name=f"niconico列表{m.group(1)}")
        m = re.match(r"^/tag/(.+)", path)
        if m:
            tag = urllib.parse.unquote(m.group(1))
            return dict(type="niconico_rss", target=f"tag:{tag}",
                        name=f"niconico#{tag}"[:40])
        raise LinkParseError("niconico 链接贴用户页 nicovideo.jp/user/<id> "
                             "或 mylist/<id>。")
    if host == "note.com":
        if segs and re.fullmatch(r"[\w-]+", segs[0]) and segs[0] not in (
                "search", "hashtag", "info", "login", "signup"):
            return dict(type="note", target=segs[0], name=segs[0])
        raise LinkParseError("note 链接贴作者页 note.com/<handle>。")
    if host == "bsky.app":
        m = re.match(r"^/profile/([\w.-]+)", path)
        if m:
            return dict(type="bluesky", target=m.group(1), name=m.group(1))
        raise LinkParseError("Bluesky 链接贴个人页 bsky.app/profile/<handle>。")
    if host in ("twitch.tv", "www.twitch.tv"):
        if segs and re.fullmatch(r"[\w]+", segs[0]):
            return dict(type="twitch", target=segs[0].lower(),
                        name=segs[0])
        raise LinkParseError("Twitch 链接贴频道页 twitch.tv/<login>。")
    if host in ("weibo.com", "www.weibo.com", "m.weibo.cn"):
        m = re.match(r"^/u/(\d+)", path)
        if m:
            return dict(type="weibo_lowfreq", target=m.group(1),
                        name=f"微博{m.group(1)}")
        raise LinkParseError("微博链接贴 weibo.com/u/<UID>，或直接给UID。")
    if segs and segs[0].startswith("@"):
        m = re.fullmatch(r"@([\w.-]+)(?:@([\w.-]+))?", segs[0])
        if m:
            user, remote = m.groups()
            inst = remote or host
            stype = "misskey" if host in _MISSKEY_HOSTS else "mastodon"
            return dict(type=stype, target=f"{user}@{inst}", name=user)
    if host in _MISSKEY_HOSTS and segs and re.fullmatch(r"[\w.-]+", segs[0]):
        return dict(type="misskey", target=f"{segs[0]}@{host}",
                    name=segs[0])
    low = path.lower()
    if (low.endswith((".xml", ".rss", ".atom", ".rdf"))
            or "/feed" in low or "rss" in low or "atom" in low):
        guard_url(url)
        return dict(type="rss", target=url, name=host)
    raise LinkParseError(f"不认识 {host} 这个链接。" + _LINK_USAGE)


def cmd_add(ctx, arg):
    if not is_admin(ctx):
        return ok("加源" + admin_hint(ctx) + "（白名单防刷屏），群友可以开关已批准的源，想订谁 @锐喵 说一声。")
    parts = (arg or "").strip().split()
    usage = ("用法：/订阅 <链接> [名字] [acg/wos/all]（贴页面链接自动识别，「加源」可省略；"
             "GitHub 也可简写 /订阅 <owner/repo或链接> 先加源，备注名是给用户名起的名、仓库显示名是给仓库起的名，按需用改名命令设，同一个人多个仓库各加各的）\n"
             "或 /订阅 加源 <类型> <名字> <目标> [acg/wos/all]\n"
             f"类型：{'、'.join(SOURCE_TYPES)}\n" + _LINK_USAGE)
    if not parts:
        return ok(usage)
    groups = None
    if parts[-1] in ("acg", "wos", "all") and len(parts) > 1:
        groups = [parts[-1]]
        parts = parts[:-1]
    stype = name = target = None
    link_tok = None
    alias = None
    repo_label = None
    if _is_url_token(parts[0]):
        link_tok = parts[0]
        if len(parts) > 1:
            repo_label = parts[1][:20]  # 目标后一段: GitHub=仓库显示名, 其他源解析后转备注
    elif len(parts) >= 2 and _is_url_token(parts[1]) \
            and parts[0] not in SOURCE_TYPES:
        # /订阅 <备注名> <链接> [仓库显示名]
        alias, link_tok = parts[0][:20], parts[1]
        if len(parts) > 2:
            repo_label = parts[2][:20]
    elif _is_github_target(parts[0]):
        # /订阅 <owner/repo> [仓库显示名]：目标后一段按位置认显示名
        stype, target = "github_releases", _github_target_of(parts[0])
        name = target.split("/")[1]
        if len(parts) > 1:
            repo_label = parts[1][:20]
    elif len(parts) >= 2 and _is_github_target(parts[1]) \
            and parts[0] not in SOURCE_TYPES:
        # /订阅 <备注名> <owner/repo> [仓库显示名]：两段名一并指定
        alias = parts[0][:20]
        stype, target = "github_releases", _github_target_of(parts[1])
        name = target.split("/")[1]
        if len(parts) > 2:
            repo_label = parts[2][:20]
    if link_tok:
        try:
            parsed = parse_source_link(link_tok)
        except LinkParseError as e:
            return ok(f"链接没解析成：{e}")
        stype, target = parsed["type"], parsed["target"]
        name = parsed["name"].replace(" ", "")[:40]
        if stype != "github_releases" and repo_label and not alias:
            alias, repo_label = repo_label, None  # 非GitHub源目标后一段仍作备注
    elif not stype:
        if len(parts) < 3:
            return ok(usage)
        stype, name, target = parts[0], parts[1], parts[2]
        if stype not in SOURCE_TYPES:
            return ok(f"没有「{stype}」这种源类型，可选：{'、'.join(SOURCE_TYPES)}")
        if stype == "github_releases" and _github_target_of(target):
            target = _github_target_of(target)
        elif _is_url_token(target):
            try:
                parsed = parse_source_link(target)
            except LinkParseError as e:
                return ok(f"链接没解析成：{e}")
            if parsed["type"] != stype:
                return ok(f"这个链接解析出来是「{SOURCE_TYPES[parsed['type']]['label']}」"
                          f"（目标 {parsed['target']}），和你写的类型 {stype} 对不上。"
                          "直接 /订阅 加源 <链接> 自动识别就行。")
            target = parsed["target"]
    spec = SOURCE_TYPES[stype]

    def work(st):
        group_state(st, ctx)  # 记下群名, 来源标注用
        scope = ({"kind": "c2c", "group_key": ctx_group_key(ctx),
                  "platform": ctx.get("platform") or "qq"}
                 if ctx.get("group_kind") == "c2c" else
                 {"kind": "group", "group_key": ctx_group_key(ctx),
                  "group_name": ctx_group_name(ctx),
                  "platform": ctx.get("platform") or "qq"})
        sid = f"{stype}-" + hashlib.sha1(
            f"{stype}|{target}|{scope['group_key']}".encode()).hexdigest()[:10]
        # 同一目标只在同一作用域去重; 别群加过不影响本群各加各的
        for o in st["sources"].values():
            osc = src_scope(o)
            if (o.get("type") == stype
                    and str(o.get("target") or "").lower() == str(target).lower()
                    and osc.get("kind") == scope["kind"]
                    and osc.get("group_key") == scope["group_key"]):
                sid = o["id"]
                break
        if sid in st["sources"]:
            src = st["sources"][sid]
            if repo_label and stype == "github_releases" \
                    and repo_label != src.get("repo_label"):
                for other, _g in visible_sources(ctx, st):
                    if other["id"] != sid and repo_label in (other["name"], str(other.get("alias") or "").strip(), str(other.get("repo_label") or "").strip()):
                        return ok(f"仓库显示名「{repo_label}」和另一个源撞了，换一个。")
                src["repo_label"] = repo_label
                if alias and alias != src.get("alias"):
                    src["alias"] = alias
                return ok(f"源已在白名单，已设为「{display_name(src)}」，不重复添加。")
            if alias and alias != src.get("alias"):
                for other, _g in visible_sources(ctx, st):
                    if other["id"] != sid and alias in (other["name"], str(other.get("alias") or "").strip(), str(other.get("repo_label") or "").strip()):
                        return ok(f"备注名「{alias}」和另一个源撞了，换一个。")
                src["alias"] = alias
                return ok(f"源已在白名单「{src['name']}」，已备注为「{alias}」，不重复添加。推送会写「🔔 {alias} 更新了」。")
            return ok(f"这个源已经在白名单里了：{display_name(src)}")
        for _nm, _what in ((alias, "备注名"), (repo_label, "仓库显示名")):
            if _nm:
                for other, _g in visible_sources(ctx, st):
                    if _nm in (other["name"],
                               str(other.get("alias") or "").strip(),
                               str(other.get("repo_label") or "").strip()):
                        return ok(f"{_what}「{_nm}」和另一个源撞了，换一个。")
        st["sources"][sid] = {
            "id": sid, "name": name[:40], "type": stype, "target": target,
            "groups": groups or spec["groups"],
            "added_by": str(ctx.get("uid") or ""),
            "created": int(time.time()), "scope": scope,
            **({"alias": alias} if alias else {}),
            **({"repo_label": repo_label} if repo_label else {})}
        grey = source_grey_reason(st, st["sources"][sid])
        note = f"（当前标灰：{grey}）" if grey else ""
        same = [o for o, _g in visible_sources(ctx, st)
                if o["id"] != sid and o["name"] == name]
        if same:
            note += ("（已有同名源 "
                     + "、".join(display_name(o) for o in same)
                     + "，开关时用备注名或 owner/repo 区分）")
        disp = display_name(st["sources"][sid])
        where = "私信" if scope["kind"] == "c2c" else "本群"
        return ok(f"已加白名单源「{disp}」（{spec['label']}，目标 {target}，只在{where}）"
                  f"{note}。/订阅 开 {alias or name} 就开始推。")
    return with_state(work)


def cmd_del(ctx, arg):
    if not is_admin(ctx):
        return ok("删源" + admin_hint(ctx) + "不想看某个源用 /订阅 关 <名字> 就行。")

    def work(st):
        src = find_source(st, ctx, arg)
        if not src:
            return ok(_ambig_hint(st, ctx, (arg or "").strip())
                      or _not_found_hint(st, ctx, (arg or "").strip()))
        st["sources"].pop(src["id"], None)
        st["seen"].pop(src["id"], None)
        st["health"].pop(src["id"], None)
        for g in st["groups"].values():
            (g.get("subs") or {}).pop(src["id"], None)
        return ok(f"已删除源「{display_name(src)}」，各群订阅一并清掉。")
    return with_state(work)


def cmd_rename(ctx, arg):
    """改备注：/订阅 <新名> <源名>（管理员/主人）；新名写「清除」取消。
    与加源共用一种格式：第二段是链接就加源并备注，是已有源名就改备注。
    推送标题与列表用备注名，开关源时原名/备注名都能找。"""
    lang = lang_of(ctx)
    ja = lang == "ja"
    if not is_admin(ctx):
        return ok("名前付けは管理者のみです。" if ja
                  else "改备注" + admin_hint(ctx))
    parts = (arg or "").strip().split()
    usage = ("/購読 <新しい名前> <源名またはリンク>（順不同、「クリア <源名>」で解除）"
             if ja else
             "用法：/订阅 <新名> <源名或链接>（不分前后，如 /订阅 <备注名> <仓库原名>；"
             "取消备注：/订阅 清除 <源名>）")
    if len(parts) < 2:
        return ok(usage)
    alias, name = parts[0][:20], " ".join(parts[1:]).strip()

    def work(st):
        src = find_source(st, ctx, name)
        if not src:
            return ok(_ambig_hint(st, ctx, name)
                      or (f"「{name}」という源が見つかりません。/購読 リスト で確認を。"
                          if ja else
                          _not_found_hint(st, ctx, name)))
        if alias in ("清除", "删除", "无", "クリア", "clear", "none"):
            src.pop("alias", None)
            return ok(f"「{src['name']}」のあだ名を解除しました。" if ja
                      else f"已清除「{src['name']}」的备注，之后用原名。")
        # 备注名不能和现有用户名/备注名/仓库名/显示名撞车，免得开关时找错源
        if _name_taken(st, ctx, alias):
            return ok(f"「{alias}」は既存の名前と重なります。別の名前にして。"
                      if ja else
                      f"备注名「{alias}」和现有名字撞了，换一个。")
        src["alias"] = alias
        return ok(f"「{src['name']}」のあだ名を「{alias}」にしました。"
                  "通知は「🔔 " + alias + " 更新されました」で出ます。" if ja
                  else f"已把「{src['name']}」备注为「{alias}」，"
                       f"推送会写「🔔 {alias} 更新了」，列表也显示备注名。")
    return with_state(work)


def cmd_rename_alias(ctx, arg):
    """改名：/订阅 改名 <旧名> <新名>（管理员，撞名拦截），按旧名认段：
    旧名是 GitHub 用户名或现备注名 -> 改人备注名；
    旧名是仓库原名或现仓库显示名 -> 改仓库显示名；
    同名对上多个源（同名仓库/同人多仓/两段撞车）列候选不猜，
    用 owner/repo 指定改备注、/订阅 显示名 <owner/repo> 指定改显示名。
    新名写「清除」取消对应段。原 /订阅 显示名 命令保留。"""
    parts = (arg or "").strip().split()
    usage = ("订阅改名\n"
             "\n【改备注名】\n"
             "/订阅 改名 <用户名或现备注名> <新备注名>\n"
             "\n【改仓库显示名】\n"
             "/订阅 改名 <仓库原名或现仓库显示名或owner/repo> <新仓库显示名>\n"
             "\n【说明】\n"
             "同名对上多个会列候选，不乱改。\n"
             "取消对应段：新名写「清除」。")
    if len(parts) < 2:
        return ok(usage)
    if not is_admin(ctx):
        return ok("改名" + admin_hint(ctx))
    name, new = " ".join(parts[:-1]), parts[-1][:20]
    clear = new in ("清除", "删除", "无", "クリア", "clear", "none")

    def work(st):
        nn = _norm_src_name(name)
        # GitHub 源按段精确匹配：(src, "alias"|"label")
        seg = []
        for src, _ in visible_sources(ctx, st):
            if src.get("type") != "github_releases" or not src.get("target"):
                continue
            owner, repo = src["target"].split("/", 1)
            alias = str(src.get("alias") or "").strip()
            label = str(src.get("repo_label") or "").strip()
            if nn in (_norm_src_name(owner), _norm_src_name(alias)) and nn:
                seg.append((src, "alias"))
            if nn in (_norm_src_name(repo), _norm_src_name(label)) and nn:
                seg.append((src, "label"))
        # owner/repo 精准指定仓库段：改仓库显示名（备注名用用户名改）
        exact_gh = [src for src, _ in visible_sources(ctx, st)
                    if src.get("type") == "github_releases"
                    and _norm_src_name(src.get("target") or "") == nn]
        multi_alias = []
        if len(exact_gh) == 1:
            src, field = exact_gh[0], "label"
        elif len(seg) > 1 and all(k == "alias" for _, k in seg) and len(
                {s["target"].split("/", 1)[0] for s, _ in seg}) == 1:
            # 同一个人多个仓库共用备注名：改备注名一起改
            multi_alias = [s for s, _ in seg]
            src, field = multi_alias[0], "alias"
        elif len(seg) > 1:
            lst = "、".join(
                f"{display_name(s)}（{s['target']}，"
                f"{'备注名' if k == 'alias' else '仓库显示名'}）"
                for s, k in seg)
            kinds = {k for _, k in seg}
            ask = ("你要改哪边？" if len(kinds) > 1
                   else "你要改哪个？")
            return ok(f"「{name}」对上多个：{lst}。{ask}改备注名用 "
                      "/订阅 改名 <用户名> <新备注名>，改仓库显示名用 "
                      "/订阅 改名 <owner/repo> <新仓库显示名> 指定。")
        elif seg:
            src, field = seg[0]
        else:
            # 非 GitHub 源 / 完整显示名：旧口径改备注名
            src = find_source(st, ctx, name)
            if not src:
                return ok(_ambig_hint(st, ctx, name)
                          or _not_found_hint(st, ctx, name))
            field = "alias"
        seg_name = "备注名" if field == "alias" else "仓库显示名"
        key = "alias" if field == "alias" else "repo_label"
        if clear:
            for _s in (multi_alias or [src]):
                _s.pop(key, None)
            return ok(f"已清除「{display_name(src)}」的{seg_name}。")
        if _name_taken(st, ctx, new):
            return ok(f"{seg_name}「{new}」和现有名字撞了，换一个。")
        old_disp = display_name(src)
        for _s in (multi_alias or [src]):
            _s[key] = new
        return ok(f"已改{seg_name}「{old_disp}」→「{display_name(src)}」，"
                  f"开关认新{seg_name}。")
    return with_state(work)


def cmd_label(ctx, arg):
    """改仓库显示名（管理员）。精准写法：
    /订阅 改名 <仓库原名或owner/repo> <仓库显示名>；
    写用户名/备注名只在该人只有一个仓库时认，多仓列候选不猜；
    写现显示名/源名也认（兼容不收紧）。同名仓库列候选、用 owner/repo 指定。
    列表显示「备注名（显示名 · 仓库原名）」。清除：显示名写「清除」。"""
    parts = (arg or "").strip().split()
    usage = ("订阅改名\n"
             "\n【改仓库显示名】\n"
             "/订阅 改名 <仓库原名或现仓库显示名或owner/repo> <新仓库显示名>\n"
             "\n【说明】\n"
             "写用户名/备注名只在该人只有一个仓库时认，多仓列候选。\n"
             "列表显示「备注名（仓库显示名 · 仓库原名）」。\n"
             "取消：/订阅 改名 <仓库原名> 清除")
    if len(parts) < 2:
        return ok(usage)
    if not is_admin(ctx):
        return ok("改显示名" + admin_hint(ctx))
    name, label = parts[0], "".join(parts[1:])[:20]

    def work(st):
        person = _person_sources(st, ctx, name)  # 用户名/备注名命中
        repo = _repo_sources(st, ctx, name)      # 仓库原名/现显示名命中
        exact = find_source(st, ctx, name)       # owner/repo/源名等精确命中

        def cand_lst(srcs):
            return "、".join(
                f"{display_name(x)}（{x.get('target') or x['name']}）"
                for x in srcs)

        if person and repo and not (
                len(person) == 1 and len(repo) == 1
                and person[0]["id"] == repo[0]["id"]):
            return ok(f"「{name}」既是用户名/备注名（{cand_lst(person)}）"
                      f"又是仓库名/显示名（{cand_lst(repo)}），你要改哪个？"
                      "用仓库原名或 owner/repo 指定，如 "
                      f"/订阅 改名 {repo[0].get('target')} <仓库显示名>。")
        if len(person) > 1:
            return ok(f"「{name}」这个人有 {len(person)} 个仓库："
                      f"{cand_lst(person)}。改哪个仓库的显示名，"
                      "用仓库原名或 owner/repo 指定，如 "
                      f"/订阅 改名 {person[0].get('target')} <仓库显示名>。")
        if len(repo) > 1:
            return ok(f"「{name}」是多个用户的同名仓库：{cand_lst(repo)}。"
                      "用 owner/repo 指定，如 "
                      f"/订阅 改名 {repo[0].get('target')} <仓库显示名>。")
        seg = person or repo
        if seg and exact and exact["id"] != seg[0]["id"]:
            return ok(_ambig_hint(st, ctx, name)
                      or _not_found_hint(st, ctx, name))
        src = seg[0] if seg else exact
        if not src:
            return ok(_ambig_hint(st, ctx, name)
                      or _not_found_hint(st, ctx, name))
        if label in ("清除", "删除", "无", "クリア", "clear", "none"):
            src.pop("repo_label", None)
            return ok(f"已清除「{display_name(src)}」的仓库显示名。")
        if _name_taken(st, ctx, label):
            return ok(f"仓库显示名「{label}」和现有名字撞了，换一个。")
        src["repo_label"] = label
        return ok(f"已设显示名「{display_name(src)}」，"
                  "开关用备注名或显示名都行。")
    return with_state(work)


def cmd_ghtype(ctx, arg):
    """GitHub 更新类型：/订阅 类型 <用户名/备注名/仓库名/显示名/owner/repo> push|releases|both（管理员）。
    默认 releases 只推发布（含预发布）；push 只推默认分支新提交；
    both 两边都推、各自去重不互相吞。切换后新加的那边先建基线不推历史。
    用户名/备注名命中同人多仓：现在类型不一样时列候选追问不猜，
    写「全部」才一起切（/订阅 类型 <名字> 全部 push，push 全部也认）；
    类型都一样时一起切并列出。仓库名同名多用户列候选，用 owner/repo 指定。"""
    parts = (arg or "").strip().split()
    usage = ("订阅类型\n"
             "\n【切类型】\n"
             "/订阅 类型 <用户名/备注名/仓库名/仓库显示名/owner/repo> push|releases|both\n"
             "\n【三种类型】\n"
             "releases（默认）：只推发布，含预发布\n"
             "push：只推默认分支新提交\n"
             "both：两边都推，各自去重\n"
             "\n【说明】\n"
             "同一个人多个仓库类型不一样时，用仓库名/owner/repo 指定单个。\n"
             "全部一起切：/订阅 类型 <名字> 全部 push")
    if len(parts) < 2:
        return ok(usage)
    if not is_admin(ctx):
        return ok("改订阅类型" + admin_hint(ctx))
    FLAGS = ("全部", "全部仓库", "全仓", "all")
    name, mode, all_repos = "", "", False
    # 「全部」消歧位：<名字> 全部 <类型> / <名字> <类型> 全部 / <类型> <名字> 全部
    # 注意「全部」本身也是 both 的别名，只在还有另一个类型词时才当消歧位
    if len(parts) >= 3 and parts[-2] in FLAGS \
            and parts[-1].lower() in GH_MODE_ALIASES:
        name = " ".join(parts[:-2])
        mode, all_repos = GH_MODE_ALIASES[parts[-1].lower()], True
    elif len(parts) >= 3 and parts[-1] in FLAGS \
            and parts[-2].lower() in GH_MODE_ALIASES \
            and parts[-2] not in FLAGS:
        name = " ".join(parts[:-2])
        mode, all_repos = GH_MODE_ALIASES[parts[-2].lower()], True
    elif len(parts) >= 3 and parts[-1] in FLAGS \
            and parts[0].lower() in GH_MODE_ALIASES:
        name = " ".join(parts[1:-1])
        mode, all_repos = GH_MODE_ALIASES[parts[0].lower()], True
    elif parts[-1].lower() in GH_MODE_ALIASES:
        name, mode = " ".join(parts[:-1]), GH_MODE_ALIASES[parts[-1].lower()]
    elif parts[0].lower() in GH_MODE_ALIASES:
        name, mode = " ".join(parts[1:]), GH_MODE_ALIASES[parts[0].lower()]
    else:
        return ok(usage)
    if not name:
        return ok(usage)

    def work(st):
        person = _person_sources(st, ctx, name)   # 用户名/备注名命中
        repo = _repo_sources(st, ctx, name)       # 仓库名/显示名命中
        src = find_source(st, ctx, name)          # owner/repo/原名等精确命中

        def cand_lst(srcs):
            return "、".join(
                f"{display_name(x)}（{x.get('target') or x['name']}，"
                f"当前 {gh_mode(x)}）" for x in srcs)

        targets = []
        if person and repo and not all_repos and not (
                len(person) == 1 and len(repo) == 1
                and person[0]["id"] == repo[0]["id"]):
            # 同一词既是用户名/备注又是仓库名/显示名：问哪边，不猜
            return ok(f"「{name}」既是用户名/备注名（{cand_lst(person)}）"
                      f"又是仓库名/显示名（{cand_lst(repo)}），你要切哪边？"
                      f"切这个人的全部仓库：/订阅 类型 {name} 全部 {mode}；"
                      f"只切单个仓库用 owner/repo 指定，如 /订阅 类型 "
                      f"{repo[0].get('target') or display_name(repo[0])} {mode}。")
        if all_repos and person:
            targets = person
        elif len(person) > 1:
            if len({gh_mode(x) for x in person}) > 1:
                return ok(f"「{name}」对上同一个人 {len(person)} 个仓库，"
                          f"现在类型不一样：{cand_lst(person)}。"
                          "切哪个用仓库名/显示名/owner/repo 指定，如 "
                          f"/订阅 类型 {person[0].get('target')} {mode}；"
                          f"全部一起切写 /订阅 类型 {name} 全部 {mode}。")
            targets = person  # 类型都一样：一起切，回复里列出
        elif len(person) == 1:
            if src and src["id"] != person[0]["id"]:
                return ok(_ambig_hint(st, ctx, name)
                          or _not_found_hint(st, ctx, name))
            targets = person
        elif len(repo) > 1:
            return ok(f"「{name}」是多个用户的同名仓库：{cand_lst(repo)}。"
                      "用 owner/repo 指定，如 /订阅 类型 "
                      f"{repo[0].get('target')} {mode}。")
        elif repo:
            targets = repo
        elif src:
            targets = [src]
        else:
            return ok(_ambig_hint(st, ctx, name)
                      or _not_found_hint(st, ctx, name))
        for t in targets:
            if t.get("type") != "github_releases":
                return ok(f"「{display_name(t)}」不是 GitHub 源，"
                          "没有 releases/push 类型可切。")
        desc = {"releases": "只推 Releases 发布（含预发布）",
                "push": "只推默认分支新提交",
                "both": "Releases 和新提交都推，各自去重"}[mode]
        done, fresh_any = [], False
        for t in targets:
            old = gh_mode(t)
            if old == mode:
                done.append((t, old, False))
                continue
            t["gh_mode"] = mode
            # 新加的那边（旧模式没抓过的）先建基线，免得一开推一串历史
            add = {"release"} if mode in ("releases", "both") else set()
            add |= {"push"} if mode in ("push", "both") else set()
            had = {"release"} if old in ("releases", "both") else set()
            had |= {"push"} if old in ("push", "both") else set()
            fresh = sorted(add - had)
            if fresh:
                t["gh_baseline_kinds"] = fresh
                fresh_any = True
            done.append((t, old, True))
        if len(done) == 1:
            t, old, changed = done[0]
            if not changed:
                return ok(f"「{display_name(t)}」本来就是 {mode} 类型，没改。")
            return ok(f"已把「{display_name(t)}」切到 {mode}：{desc}。"
                      + ("新加的那边先建基线，只推之后的更新。"
                         if fresh_any else ""))
        if not any(c for _, _, c in done):
            return ok(f"「{name}」的 {len(done)} 个仓库本来都是 {mode} 类型，"
                      "没改：" + "、".join(display_name(t) for t, _, _ in done)
                      + "。")
        lst = "、".join(
            f"{display_name(t)}（{old}→{mode}）" if c
            else f"{display_name(t)}（本来就是 {mode}）"
            for t, old, c in done)
        return ok(f"已把「{name}」的 {len(done)} 个仓库切到 {mode}：{lst}。"
                  + ("新加的那边先建基线，只推之后的更新。" if fresh_any else ""))
    return with_state(work)


def cmd_status(ctx, arg):
    def work(st):
        gk, g = group_state(st, ctx)
        tz, tzname = group_tz(ctx, g)
        now = datetime.now(tz)
        q0, q1 = g.get("quiet", [23, 8])
        quiet = (now.hour >= q0 or now.hour < q1) if q0 > q1 else (q0 <= now.hour < q1 if q0 != q1 else False)
        lines = [f"🔔 订阅状态（{tzname} {now:%H:%M}，夜间静默 "
                 f"{q0}:00–{q1}:00{'，现在静默中' if quiet else ''}）"]
        for src, grey in visible_sources(ctx, st):
            sub = g["subs"].get(src["id"]) or {}
            h = st["health"].get(src["id"]) or {}
            health = {"ok": "源正常", "grey": "源降级",
                      "down": "源挂了"}.get(h.get("status"), "未检查")
            origin = (f"（来源：{scope_label(st, src)}）"
                      if ctx.get("group_kind") == "c2c" and is_designated(ctx) else "")
            lines.append(f"· {display_name(src)}{gh_mode_suffix(src)}{origin}：{'已订' if sub.get('on') else '未订'}"
                         f"｜{health}" + (f"（{grey}）" if grey else ""))
        digest_n = len(g.get("digest") or [])
        if digest_n:
            lines.append(f"静默摘要攒了 {digest_n} 条，早上合并发。")
        return ok("\n".join(lines))
    return with_state(work)


# ---------------------------------------------------------------- Steam/Pixiv
def cmd_steam(ctx, arg):
    parts = (arg or "").strip().split()
    head = parts[0] if parts else "状态"
    uid = str(ctx.get("uid") or "")

    def work(st):
        bind = st["steam_binds"].get(uid)
        if head in ("绑定", "bind"):
            sid = parts[1] if len(parts) > 1 else ""
            if not re.fullmatch(r"7656\d{13}", sid):
                return ok("用法：/Steam状态 绑定 <17位SteamID64>（自愿绑定，"
                          "只存ID不存密码；个人资料设为公开才能查状态）")
            st["steam_binds"][uid] = {"steamid": sid, "public": False,
                                      "name": ctx.get("name") or ""}
            note = ("" if os.environ.get("STEAM_API_KEY")
                    else "（Steam API key未配，先记下ID，配好key后能查状态）")
            return ok(f"已绑定 SteamID {sid}。默认不公开播报，"
                      f"/Steam状态 公开 后群里才看得到。{note}")
        if head in ("解绑", "unbind"):
            st["steam_binds"].pop(uid, None)
            return ok("已解绑 Steam，记录删掉了。")
        if head in ("公开", "public", "隐藏", "private"):
            if not bind:
                return ok("还没绑定，先 /Steam状态 绑定 <17位SteamID64>。")
            bind["public"] = head in ("公开", "public")
            return ok("已设为公开播报。" if bind["public"]
                      else "已设为不公开，只自己查。")
        if not bind:
            return ok("还没绑定 Steam。/Steam状态 绑定 <17位SteamID64> 自愿绑定，"
                      "不绑不查、不播报。")
        if not os.environ.get("STEAM_API_KEY"):
            return ok(f"你绑的 SteamID 是 {bind['steamid']}"
                      f"（{'公开' if bind.get('public') else '不公开'}）。"
                      "Steam API key未配，暂时查不到在线状态（降级明说）。")
        try:
            data = http_json("https://api.steampowered.com/ISteamUser/"
                             "GetPlayerSummaries/v0002/?key="
                             + os.environ["STEAM_API_KEY"]
                             + f"&steamids={bind['steamid']}")
            players = ((data.get("response") or {}).get("players")) or []
        except FetchError as e:
            return ok(f"Steam状态没查成（{e}），稍后再试。")
        if not players:
            return ok("Steam那边查不到这个ID（资料可能不公开）。")
        p = players[0]
        state_label = {0: "离线", 1: "在线", 2: "忙碌", 3: "离开",
                       4: "打盹", 5: "想交易", 6: "想玩游戏"}.get(
                           p.get("personastate"), "未知")
        game = p.get("gameextrainfo")
        return ok(f"🎮 {p.get('personaname', 'Steam玩家')}：{state_label}"
                  + (f"，正在玩 {game}" if game else ""))
    return with_state(work)


def pixiv_filter(items):
    """过滤露骨：标签黑名单 + x_restrict>0 全拦。"""
    kept = []
    for it in items:
        tags = {str(t).lower() for t in it.get("tags") or []}
        if tags & EXPLICIT_TAGS or (it.get("x_restrict") or 0) > 0:
            continue
        kept.append(it)
    return kept


def gallery_fallback(keyword):
    try:
        idx = json.load(open(GALLERY_INDEX, encoding="utf-8"))
    except Exception:
        return None
    chars = {}
    for entry in (idx.get("hashes") or {}).values():
        chars.setdefault(entry.get("char") or "", []).append(entry)
    kw = (keyword or "").strip()
    hit = None
    for char, entries in chars.items():
        if kw and kw in char:
            hit = (char, entries[0])
            break
    if not hit and chars:
        char = sorted(chars)[int(time.time()) % len(chars)]
        hit = (char, chars[char][0])
    if not hit:
        return None
    path = os.path.join(GALLERY_DIR, hit[1].get("path") or "")
    return (hit[0], path if os.path.isfile(path) else None)


def cmd_pixiv(ctx, arg):
    kw = (arg or "").strip()
    if not kw:
        return ok("用法：/Pixiv <关键词>（只查全年龄，露骨标签过滤；"
                  "非官方接口不可用时回退本地图库）")
    if any(t in kw.lower() for t in EXPLICIT_TAGS):
        return ok("这个关键词带露骨标签，不查。换个全年龄关键词吧。")
    # 非官方 App API 需 refresh_token 换 access_token，属凭证托管，
    # 本模块不做：如实降级回退本地已净化图库（见 overseas 清单 Pixiv 条）。
    reason = ("Pixiv凭证未配" if not os.environ.get("PIXIV_REFRESH_TOKEN")
              else "Pixiv非官方接口不走凭证托管")
    fb = gallery_fallback(kw)
    if fb and fb[1]:
        return ok(f"（降级：{reason}，回退本地图库）给你一张「{fb[0]}」的图，"
                  "图库已做全年龄净化。", image_path=fb[1])
    return ok(f"（降级：{reason}）本地图库里也没找到「{kw}」，换个角色名试试。")


# ---------------------------------------------------------------- 入口
SUB_ACTIONS = {
    "列表": "list", "一覧": "list", "list": "list", "清單": "list",
    "清单": "list", "": "list",
    "开": "on", "オン": "on", "on": "on", "開": "on", "开启": "on",
    "关": "off", "オフ": "off", "off": "off", "關": "off", "关闭": "off",
    "加源": "add", "追加": "add", "add": "add", "添加": "add",
    "删源": "del", "削除": "del", "del": "del", "删除": "del",
    "状态": "status", "状態": "status", "status": "status", "狀態": "status",
    "可加": "addable", "可加源": "addable", "追加可能": "addable",
    "显示名": "label", "顯示名": "label", "表示名": "label", "label": "label",
    "类型": "ghtype", "類型": "ghtype", "種類": "ghtype", "type": "ghtype",
    "改名": "rename", "名前変更": "rename", "rename": "rename",
    "タイプ": "addable", "addable": "addable", "types": "addable",
    "可加類型": "addable",
}

# 旧的「/订阅 备注 <源名> <新名>」已去掉，只留 /订阅 <新名> <源名或链接>；
# 旧写法不再执行，只回新用法，免得把「备注」误当新名改掉源。
OLD_RENAME_HEADS = {"备注", "外号", "備註", "外號", "あだ名", "alias",
                    "昵称", "别名", "暱稱", "別名", "ニックネーム", "nickname"}


def cmd_subs(ctx, arg):
    parts = (arg or "").strip().split(None, 1)
    head = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    if head in OLD_RENAME_HEADS:
        return ok("/購読 <新しい名前> <源名またはリンク> の形でどうぞ（順不同、"
                  "例：/購読 <あだ名> <リポジトリ名>）。"
                  if lang_of(ctx) == "ja" else
                  "改备注直接 /订阅 <新名> <源名或链接> 就行（不分前后，"
                  "如 /订阅 <备注名> <仓库原名>）。")
    action = SUB_ACTIONS.get(head)
    if action is None and head:
        # 开关词粘连名字: /订阅 开<备注名>、关闭<备注名>（<仓库原名>）
        for _w, _act in (("开启", "on"), ("開啟", "on"), ("关闭", "off"),
                         ("關閉", "off"), ("オン", "on"), ("オフ", "off"),
                         ("开", "on"), ("開", "on"), ("关", "off"),
                         ("關", "off"), ("on", "on"), ("off", "off")):
            if head.lower().startswith(_w) and len(head) > len(_w):
                _name = head[len(_w):]
                st = load_state(); seed_sources(st)
                if find_source(st, ctx, _name) or not find_source(st, ctx, head):
                    return _toggle(ctx, (_name + (" " + rest if rest else "")),
                                   _act == "on")
                break
    if action is None and head and (_is_url_token(head)
                                    or _is_github_target(head)
                                    or (rest and (_is_url_token(rest.split()[0])
                                                  or _is_github_target(rest.split()[0])))):
        # /订阅 <链接> [新名]、/订阅 <新名> <链接>、/订阅 <备注名> <owner/repo>：加源（并备注）
        return cmd_add(ctx, arg)
    if action is None and head and rest:
        # 改备注不分前后：/订阅 <新名> <源名> 或 /订阅 <源名> <新名>；
        # 两段都不是已有源就按旧习惯回列表，不误报改备注。
        st = load_state()
        seed_sources(st)
        if find_source(st, ctx, rest):
            return cmd_rename(ctx, arg)
        if (len(rest.split()) == 1 and rest not in SUB_ACTIONS
                and rest not in OLD_RENAME_HEADS
                and find_source(st, ctx, head)):
            return cmd_rename(ctx, f"{rest} {head}")
    if action is None:
        return cmd_list(ctx, arg)
    return {"list": cmd_list, "status": cmd_status, "add": cmd_add,
            "addable": cmd_addable, "label": cmd_label, "ghtype": cmd_ghtype,
            "rename": cmd_rename_alias,
            "del": cmd_del,
            "on": lambda c, a: _toggle(c, a, True),
            "off": lambda c, a: _toggle(c, a, False)}[action](ctx, rest)


COMMANDS = {
    "subs": cmd_subs, "subs_list": cmd_list, "subs_status": cmd_status,
    "subs_add": cmd_add, "subs_del": cmd_del,
    "subs_on": lambda c, a: _toggle(c, a, True),
    "subs_off": lambda c, a: _toggle(c, a, False),
    "steam": cmd_steam, "pixiv": cmd_pixiv,
}


def parse_ctx(raw):
    try:
        ctx = json.loads(raw) if raw else {}
    except Exception:
        emit({"ok": False, "error": "--ctx 不是合法 JSON"})
    if not isinstance(ctx, dict):
        emit({"ok": False, "error": "--ctx 必须是 JSON 对象"})
    ctx.setdefault("platform", "qq")
    ctx.setdefault("group_kind", "unknown")
    ctx.setdefault("uid", "")
    ctx.setdefault("name", "群友")
    return ctx


def main():
    p = argparse.ArgumentParser(description="统一订阅中心 batch2")
    p.add_argument("cmd", nargs="?", default="subs")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a, _ = p.parse_known_args()
    if a.cmd not in COMMANDS:
        emit({"ok": False, "unknown": True,
              "error": f"未知子命令 {a.cmd}，可用：{', '.join(COMMANDS)}"})
    ctx = parse_ctx(a.ctx)
    try:
        emit(COMMANDS[a.cmd](ctx, a.arg or ""))
    except Exception as e:
        emit({"ok": False,
              "error": f"订阅模块出错（{type(e).__name__}），稍后再试。"})


if __name__ == "__main__":
    main()
