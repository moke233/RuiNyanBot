#!/usr/bin/env python3
"""MiYouShe master-cookie queries for QQ bot 锐喵 (Genshin roster/overview).

Binding is by QR scan with the MiYouShe app (passport createQRLogin), the same
flow Yunzai xiaoyao-cvs-plugin uses. The resulting stoken/cookie are stored in
data/mys_master.json (0600, like the QQ/WeChat bridge tokens), never printed,
never sent to QQ. Queries use the game_record API with DS signing as in
Miao-Yunzai's genshin plugin (read-only reference).

Rate limits (protect the master account from MiHoYo risk control):
- same UID cached 30 min; global >=20s between MiYouShe calls; <=60 calls/day
- captcha/risk retcodes trigger a 1h cooldown, no retry storm

Commands:
  mys_master.py qr-start   create login QR, print {ok,image_path}
  mys_master.py qr-wait    poll until scanned/confirmed (<=150s), save credential
  mys_master.py status     {bound, roles:[{uid,nickname,region}]} (owner-private)
  mys_master.py query <uid>  roster + overview text for a target UID (public data only)
  mys_master.py abyss <uid>  current Spiral Abyss + Imaginarium Theater text (public data only)
  mys_master.py unbind     delete stored credential
"""
import gzip, hashlib, json, os, random, string, sys, time, urllib.request, urllib.error, uuid

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.path.join(BASE, "data")
CRED = os.path.join(DATA, "mys_master.json")
STATE = os.path.join(DATA, "mys_state.json")
QR_STATE = os.path.join(DATA, "mys_qr.json")
QR_IMG = os.path.join(DATA, "mys_login_qr.png")
sys.path.insert(0, os.path.expanduser("~/workspace/wechat-bridge/vendor"))

PASS_API = "https://passport-api.mihoyo.com"
RECORD_API = "https://api-takumi-record.mihoyo.com"
TAKUMI_API = "https://api-takumi.mihoyo.com"
APP_VERSION = "2.70.1"
PASS_SALT = "JwYDpKvLj6MrMqqYU6jTKF17KNO2PXoS"
RECORD_SALT = "xV8v4Qu54lUKrEYFZkJhB8cuOh9Asafs"


def save_private(path, obj):
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        # 坏JSON fail-closed: 抛错而不是当空状态覆盖凭证/限流记录
        raise RuntimeError(f"状态文件损坏未覆盖: {os.path.basename(path)}")


def device_id(state):
    if not state.get("device_id"):
        state["device_id"] = uuid.uuid4().hex.upper()
    return state["device_id"]


def ds2(body_str, salt):
    t = int(time.time())
    r = random.randint(100001, 200000)
    sign = hashlib.md5(f"salt={salt}&t={t}&r={r}&b={body_str}&q=".encode()).hexdigest()
    return f"{t},{r},{sign}"


def http_json(url, headers, body=None, timeout=20):
    """Via curl: urllib through this machine's proxy truncates MiHoYo responses
    (IncompleteRead), curl does not. Headers (incl. cookie) go through curl's
    stdin config, never argv, so secrets don't show in process listings."""
    import subprocess
    def esc(v):
        return str(v).replace("\\", "\\\\").replace('"', '\\"')
    lines = [f'url = "{esc(url)}"', f"max-time = {timeout}", "silent", "show-error"]
    for k, v in headers.items():
        lines.append(f'header = "{esc(k)}: {esc(v)}"')
    if body is not None:
        lines.append(f'data = "{esc(body)}"')
    try:
        out = subprocess.run(["curl", "-K", "-"], input="\n".join(lines),
                             capture_output=True, text=True, timeout=timeout + 10)
        return json.loads(out.stdout)
    except Exception as e:
        return {"retcode": -998, "message": f"network: {type(e).__name__}"}


def pass_headers(state, body_str):
    return {
        "x-rpc-device_id": device_id(state),
        "x-rpc-app_id": "bll8iq97cem8",
        "x-rpc-device_name": "RuiMiao",
        "x-rpc-device_model": "Mi 10",
        "x-rpc-app_version": APP_VERSION,
        "x-rpc-game_biz": "bbs_cn",
        "x-rpc-sys_version": "11",
        "x-rpc-aigis": "",
        "Content-Type": "application/json",
        "x-rpc-client_type": "2",
        "DS": ds2(body_str, PASS_SALT),
        "x-rpc-sdk_version": "1.3.1.2",
        "User-Agent": "okhttp/4.8.0",
        "x-rpc-channel": "appstore",
    }


def qr_start():
    state = load(STATE, {})
    body = "{}"
    res = http_json(f"{PASS_API}/account/ma-cn-passport/app/createQRLogin",
                    pass_headers(state, body), body)
    save_private(STATE, state)
    data = res.get("data") or {}
    url, ticket = data.get("url"), data.get("ticket")
    if res.get("retcode") != 0 or not url or not ticket:
        print(json.dumps({"ok": False, "error": f"生成二维码失败 retcode={res.get('retcode')} {res.get('message', '')}"},
                         ensure_ascii=False))
        return
    import segno
    segno.make(url, error="m").save(QR_IMG, scale=8, border=2)
    save_private(QR_STATE, {"ticket": ticket, "created_at": time.time()})
    print(json.dumps({"ok": True, "image_path": QR_IMG}, ensure_ascii=False))


def extract_credential(data):
    """Pull stoken/aid/mid out of queryQRLoginStatus data, shape-tolerant."""
    cred = {}
    user = data.get("user_info") or data.get("userInfo") or {}
    cred["stuid"] = str(user.get("aid") or user.get("account_id") or data.get("aid") or "")
    cred["mid"] = user.get("mid") or data.get("mid") or ""
    for tok in data.get("tokens") or []:
        if isinstance(tok, dict) and tok.get("token"):
            # token_type 1 = stoken in passport v2
            if tok.get("token_type") in (1, "1", None) or str(tok["token"]).startswith("v2_"):
                cred["stoken"] = tok["token"]
    if not cred.get("stoken"):
        cred["stoken"] = data.get("stoken") or ""
    return cred


def exchange_cookie(cred, state):
    """stoken -> cookie_token via passport exchange (dst_token_type=4).

    The legacy getCookieAccountInfoBySToken endpoint returns -464 now;
    xiaoyao-cvs-plugin's fallback exchange endpoint works (verified 2026-12-15).
    """
    body = json.dumps({"src_token": {"token": cred["stoken"], "token_type": 1},
                       "mid": cred.get("mid", ""), "dst_token_type": 4})
    res = {}
    for _ in range(3):  # passport endpoint drops connections intermittently
        res = http_json(f"{PASS_API}/account/ma-cn-session/app/exchange",
                        pass_headers(state, body), body)
        if res.get("retcode") == 0:
            break
        time.sleep(2)
    d = res.get("data") or {}
    tok = d.get("token") or {}
    token_value = tok.get("token") if isinstance(tok, dict) else tok
    if token_value:
        cred["cookie_token"] = token_value
        user = d.get("user_info") or {}
        cred["account_id"] = str(user.get("aid") or cred["stuid"])
    return cred


def qr_wait():
    qr = load(QR_STATE)
    if not qr:
        print(json.dumps({"ok": False, "error": "没有待扫码的二维码，先运行 qr-start"}, ensure_ascii=False))
        return
    state = load(STATE, {})
    deadline = time.time() + 150
    last_status = ""
    while time.time() < deadline:
        body = json.dumps({"ticket": qr["ticket"]})
        res = http_json(f"{PASS_API}/account/ma-cn-passport/app/queryQRLoginStatus",
                        pass_headers(state, body), body)
        data = res.get("data") or {}
        last_status = str(data.get("status") or "")
        if last_status in ("Confirmed", "confirmed"):
            cred = extract_credential(data)
            if not cred.get("stoken") or not cred.get("stuid"):
                print(json.dumps({"ok": False, "error": "扫码确认了但没拿到 stoken，绑定失败"}, ensure_ascii=False))
                return
            cred = exchange_cookie(cred, state)
            cred["bound_at"] = time.time()
            save_private(CRED, cred)
            save_private(STATE, state)
            try:
                os.remove(QR_STATE)
            except OSError:
                pass
            roles = fetch_roles(cred, state)
            print(json.dumps({"ok": True, "bound": True, "roles": roles,
                              "has_cookie_token": bool(cred.get("cookie_token"))}, ensure_ascii=False))
            return
        if last_status in ("Expired", "expired", "Cancelled", "canceled"):
            break
        time.sleep(2)
    print(json.dumps({"ok": False, "error": f"二维码未确认（状态 {last_status or '超时'}），请重新生成再扫"},
                     ensure_ascii=False))


def cookie_header(cred):
    parts = []
    if cred.get("account_id"):
        parts.append(f"account_id={cred['account_id']}")
    if cred.get("stuid"):
        parts.append(f"ltuid={cred['stuid']}")
        parts.append(f"stuid={cred['stuid']}")
    if cred.get("ltoken"):
        parts.append(f"ltoken={cred['ltoken']}")
    if cred.get("cookie_token"):
        parts.append(f"cookie_token={cred['cookie_token']}")
    if cred.get("stoken"):
        parts.append(f"stoken={cred['stoken']}")
    if cred.get("mid"):
        parts.append(f"mid={cred['mid']}")
    return "; ".join(parts)


def record_headers(cred, state, query="", body=""):
    t = int(time.time())
    r = random.randint(100000, 999999)
    sign = hashlib.md5(f"salt={RECORD_SALT}&t={t}&r={r}&b={body}&q={query}".encode()).hexdigest()
    return {
        "x-rpc-app_version": "2.40.1",
        "x-rpc-client_type": "5",
        "x-rpc-device_id": device_id(state),
        "User-Agent": "Mozilla/5.0 (Linux; Android 12; RuiMiao) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/99.0.4844.73 Mobile Safari/537.36 miHoYoBBS/2.40.1",
        "Referer": "https://webstatic.mihoyo.com/",
        "DS": f"{t},{r},{sign}",
        "x-rpc-device_fp": state.get("device_fp", ""),
        "Cookie": cookie_header(cred),
        "Content-Type": "application/json;charset=UTF-8",
    }


def refresh_device_fp(state):
    """device-fp helps avoid MiHoYo captcha (1034) on game_record, as in Miao-Yunzai."""
    if state.get("device_fp") and time.time() - state.get("device_fp_at", 0) < 86400:
        return
    did = device_id(state)
    body = json.dumps({
        "seed_id": "".join(random.choice("0123456789abcdef") for _ in range(16)),
        "device_id": did, "platform": "1", "seed_time": str(int(time.time() * 1000)),
        "ext_fields": json.dumps({"proxyStatus": "0", "ramCapacity": "3746", "IDFV": did,
                                  "isJailBreak": "0", "model": "iPhone12,5", "networkType": "WIFI",
                                  "osVersion": "17.0.2", "screenSize": "414x896", "cpuCores": "6"}),
        "app_name": "bbs_cn", "device_fp": "38d7ee834d1e9",
    })
    res = http_json("https://public-data-api.mihoyo.com/device-fp/api/getFp",
                    {"Content-Type": "application/json", "User-Agent": "okhttp/4.8.0"}, body)
    fp = (res.get("data") or {}).get("device_fp")
    if fp:
        state["device_fp"] = fp
        state["device_fp_at"] = time.time()
        save_private(STATE, state)


def fetch_roles(cred, state):
    headers = record_headers(cred, state, query="game_biz=hk4e_cn")
    res = http_json(f"{TAKUMI_API}/binding/api/getUserGameRolesByCookie?game_biz=hk4e_cn", headers)
    roles = []
    for role in (res.get("data") or {}).get("list") or []:
        roles.append({"uid": role.get("game_uid"), "nickname": role.get("nickname"),
                      "region": role.get("region"), "level": role.get("level")})
    return roles


def server_of(uid):
    return {"5": "cn_qd01", "6": "os_usa", "7": "os_euro", "8": "os_asia", "9": "os_cht"}.get(uid[0], "cn_gf01")


def _mys_avatar_url(role):
    """米游社头像(面板优先级第2档): role 里的头像字段能拿到就用,
    拿不到回空跳过不报错。"""
    for k in ("game_head_icon", "head_icon", "avatar_url", "icon_url",
              "avatar", "icon"):
        v = str((role or {}).get(k) or "")
        if v.startswith("https://"):
            return v
    return ""


def query(uid):
    cred = load(CRED)
    if not cred or not cred.get("stoken"):
        print(json.dumps({"ok": False, "error": "主 cookie 还没绑定，查不了米游社数据；展柜面板不受影响"},
                         ensure_ascii=False))
        return
    state = load(STATE, {})
    cache = state.setdefault("cache", {})
    now = time.time()
    hit = cache.get(uid)
    if hit and now - hit["at"] < 1800:
        print(json.dumps({"ok": True, "text": hit["text"], "cached": True,
                          "mys_avatar_url": hit.get("mys_avatar_url") or ""}, ensure_ascii=False))
        return
    if now < state.get("cooldown_until", 0):
        mins = int((state["cooldown_until"] - now) / 60) + 1
        print(json.dumps({"ok": False, "error": f"米游社接口刚触发风控，冷却中，约 {mins} 分钟后再查；展柜面板可以正常查"},
                         ensure_ascii=False))
        return
    today = time.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"], state["day_count"] = today, 0
    if state.get("day_count", 0) >= 60:
        print(json.dumps({"ok": False, "error": "今天用主 cookie 查的次数到上限了（保护账号），明天再查；展柜面板不受影响"},
                         ensure_ascii=False))
        return
    wait = 20 - (now - state.get("last_call", 0))
    if wait > 0:
        time.sleep(wait)

    refresh_device_fp(state)
    server = server_of(uid)
    q = f"role_id={uid}&server={server}"
    state["last_call"] = time.time()
    state["day_count"] = state.get("day_count", 0) + 1
    index = http_json(f"{RECORD_API}/game_record/app/genshin/api/index?{q}",
                      record_headers(cred, state, query=q))
    save_private(STATE, state)
    ret = index.get("retcode")
    if ret != 0:
        msg = {10001: "主 cookie 已失效，需要重新扫码绑定",
               -100: "主 cookie 已失效，需要重新扫码绑定",
               10101: "对方米游社战绩没公开，查不到",
               10102: "对方米游社战绩没公开，查不到",
               1034: "触发米哈游验证码风控，已进入冷却",
               5003: "查询太频繁，已进入冷却"}.get(ret, f"米游社接口返回 retcode={ret} {index.get('message', '')}")
        if ret in (1034, 5003):
            state["cooldown_until"] = time.time() + 3600
            save_private(STATE, state)
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
        return

    time.sleep(3)  # gentle spacing between the two calls
    body = json.dumps({"role_id": uid, "server": server})
    state["last_call"] = time.time()
    state["day_count"] = state.get("day_count", 0) + 1
    chars_res = http_json(f"{RECORD_API}/game_record/app/genshin/api/character/list",
                          record_headers(cred, state, body=body), body)
    save_private(STATE, state)

    d = index.get("data") or {}
    role = d.get("role") or {}
    stats = d.get("stats") or {}
    lines = [f"UID {uid} · {role.get('nickname', '')}（冒险等级{role.get('level', '?')}）"]
    bits = []
    if stats.get("active_day_number") is not None:
        bits.append(f"活跃{stats['active_day_number']}天")
    if stats.get("achievement_number") is not None:
        bits.append(f"成就{stats['achievement_number']}")
    if stats.get("avatar_number") is not None:
        bits.append(f"角色{stats['avatar_number']}个")
    if stats.get("spiral_abyss"):
        bits.append(f"深渊{stats['spiral_abyss']}")
    if bits:
        lines.append("总览：" + " · ".join(bits))
    avatars = ((chars_res.get("data") or {}).get("list") or [])
    if avatars:
        avatars.sort(key=lambda a: (-(a.get("level") or 0), -(a.get("actived_constellation_num") or 0)))
        lines.append(f"全部角色（{len(avatars)}）：")
        for a in avatars:
            w = a.get("weapon") or {}
            lines.append(f"· {a.get('name')} Lv{a.get('level')} {a.get('actived_constellation_num', 0)}命 "
                         f"好感{a.get('fetter', '?')} {w.get('name', '')} Lv{w.get('level', '?')} 精{w.get('affix_level', '?')}")
    else:
        lines.append("角色列表没查到（可能对方没公开角色详情）。")
    text = "\n".join(lines)
    cache[uid] = {"at": time.time(), "text": text,
                  "mys_avatar_url": _mys_avatar_url(role)}
    state["cache"] = {k: v for k, v in cache.items() if time.time() - v["at"] < 86400}
    save_private(STATE, state)
    print(json.dumps({"ok": True, "text": text,
                      "mys_avatar_url": _mys_avatar_url(role)}, ensure_ascii=False))


def _record_error(ret, message=""):
    return {10001: "主 cookie 已失效，需要重新扫码绑定",
            -100: "主 cookie 已失效，需要重新扫码绑定",
            10101: "对方米游社战绩没公开，查不到",
            10102: "对方米游社战绩没公开，查不到",
            1034: "触发米哈游验证码风控，已进入冷却",
            5003: "查询太频繁，已进入冷却"}.get(
                ret, f"米游社接口返回 retcode={ret} {message}")


def _avatar_names():
    """avatar_id -> Chinese name from the cached yatta data genshin_panel.py uses."""
    try:
        items = (load(os.path.join(DATA, "genshin", "yatta-avatar.json"), {})
                 .get("data") or {}).get("items") or {}
        return {str(k): v.get("name") for k, v in items.items() if isinstance(v, dict)}
    except Exception:
        return {}


def _fmt_abyss(d, names):
    def nm(aid):
        return names.get(str(aid)) or f"角色{aid}"
    lines = []
    period = ""
    try:
        # MiHoYo periods are Asia/Shanghai; VM clock may be UTC.
        period = (time.strftime("%m-%d", time.gmtime(int(d["start_time"]) + 8 * 3600)) + " 至 " +
                  time.strftime("%m-%d", time.gmtime(int(d["end_time"]) + 8 * 3600)))
    except Exception:
        pass
    floors = d.get("floors") or []
    if not floors and not d.get("total_star"):
        lines.append(f"深渊（本期{period}）：还没打或没公开战绩（0 星）。" if period
                     else "深渊（本期）：还没打或没公开战绩（0 星）。")
        return lines
    head = f"深渊（本期{period}）" if period else "深渊（本期）"
    bits = [f"总星数 {d.get('total_star', '?')}"]
    if d.get("max_floor") and d["max_floor"] != "0-0":
        bits.append(f"最深 {d['max_floor']}")
    if d.get("total_battle_times") is not None:
        bits.append(f"战斗 {d['total_battle_times']} 次")
    lines.append(head + "：" + " · ".join(bits))
    # Floor 12 detail (fall back to deepest floor present)
    target = next((f for f in floors if f.get("index") == 12), None)
    if target is None and floors:
        target = max(floors, key=lambda f: f.get("index") or 0)
    if target:
        lines.append(f"{target.get('index')}层 {target.get('star', '?')}/{target.get('max_star', '?')} 星：")
        for lv in sorted(target.get("levels") or [], key=lambda x: x.get("index") or 0):
            halves = []
            for b in sorted(lv.get("battles") or [], key=lambda x: x.get("index") or 0):
                team = "/".join(nm(a.get("id")) for a in b.get("avatars") or [])
                halves.append(("上半 " if b.get("index") == 1 else "下半 ") + (team or "？"))
            lines.append(f"· 第{lv.get('index')}间 {lv.get('star', '?')}/{lv.get('max_star', '?')} 星"
                         + (" " + "；".join(halves) if halves else ""))
    rank_labels = [("reveal_rank", "出战"), ("defeat_rank", "击破"), ("damage_rank", "最高伤害"),
                   ("take_damage_rank", "承伤"), ("normal_skill_rank", "元素战技"),
                   ("energy_skill_rank", "元素爆发")]
    rank_bits = []
    for key, label in rank_labels:
        rank = d.get(key) or []
        if rank:
            top = rank[0]
            rank_bits.append(f"{label} {nm(top.get('avatar_id'))} {top.get('value', '?')}")
    if rank_bits:
        lines.append("之最：" + " · ".join(rank_bits))
    return lines


def _fmt_combat(d):
    entries = (d or {}).get("data") or []
    if isinstance(entries, dict):
        entries = [entries]
    cur = next((e for e in entries if (e.get("schedule") or {}).get("schedule_type") == 1),
               entries[0] if entries else None)
    if not cur or not cur.get("has_data"):
        return ["幻想真境剧诗（本期）：还没打或没公开战绩。"]
    stat = cur.get("stat") or {}
    diff = {1: "简单", 2: "普通", 3: "困难", 4: "卓越"}.get(stat.get("difficulty_id"),
                                                             f"难度{stat.get('difficulty_id', '?')}")
    bits = [diff]
    if stat.get("max_round_id"):
        bits.append(f"打到第 {stat['max_round_id']} 幕")
    if stat.get("medal_num") is not None:
        bits.append(f"星章 {stat['medal_num']}")
    if stat.get("heraldry"):
        bits.append(f"辉彩星章 {stat['heraldry']}")
    return ["幻想真境剧诗（本期）：" + " · ".join(bits)]


def abyss(uid):
    cred = load(CRED)
    if not cred or not cred.get("stoken"):
        print(json.dumps({"ok": False, "error": "主 cookie 还没绑定，查不了米游社数据；展柜面板不受影响"},
                         ensure_ascii=False))
        return
    state = load(STATE, {})
    cache = state.setdefault("cache", {})
    cache_key = f"abyss:{uid}"
    now = time.time()
    hit = cache.get(cache_key)
    if hit and now - hit["at"] < 1800:
        print(json.dumps({"ok": True, "text": hit["text"], "cached": True}, ensure_ascii=False))
        return
    if now < state.get("cooldown_until", 0):
        mins = int((state["cooldown_until"] - now) / 60) + 1
        print(json.dumps({"ok": False, "error": f"米游社接口刚触发风控，冷却中，约 {mins} 分钟后再查；展柜面板可以正常查"},
                         ensure_ascii=False))
        return
    today = time.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"], state["day_count"] = today, 0
    if state.get("day_count", 0) >= 60:
        print(json.dumps({"ok": False, "error": "今天用主 cookie 查的次数到上限了（保护账号），明天再查；展柜面板不受影响"},
                         ensure_ascii=False))
        return
    wait = 20 - (now - state.get("last_call", 0))
    if wait > 0:
        time.sleep(wait)

    refresh_device_fp(state)
    server = server_of(uid)

    def call(path, q):
        state["last_call"] = time.time()
        state["day_count"] = state.get("day_count", 0) + 1
        res = http_json(f"{RECORD_API}{path}?{q}", record_headers(cred, state, query=q))
        save_private(STATE, state)
        return res

    # Endpoint/param order as in Miao-Yunzai apiTool.js (read-only reference).
    abyss_res = call("/game_record/app/genshin/api/spiralAbyss",
                     f"role_id={uid}&schedule_type=1&server={server}")
    ret = abyss_res.get("retcode")
    if ret != 0:
        if ret in (1034, 5003):
            state["cooldown_until"] = time.time() + 3600
            save_private(STATE, state)
        print(json.dumps({"ok": False, "error": _record_error(ret, abyss_res.get("message", ""))},
                         ensure_ascii=False))
        return

    time.sleep(3)  # gentle spacing between the two calls, same as query
    combat_res = call("/game_record/app/genshin/api/role_combat",
                      f"role_id={uid}&need_detail=true&server={server}")

    lines = [f"UID {uid} 深渊/剧诗战绩（米游社公开数据）"]
    lines += _fmt_abyss(abyss_res.get("data") or {}, _avatar_names())
    if combat_res.get("retcode") == 0:
        lines += _fmt_combat(combat_res.get("data") or {})
    else:
        cret = combat_res.get("retcode")
        if cret in (1034, 5003):
            state["cooldown_until"] = time.time() + 3600
            save_private(STATE, state)
        lines.append("幻想真境剧诗：这次没查到（" + _record_error(cret, combat_res.get("message", "")) + "）。")
    text = "\n".join(lines)
    cache[cache_key] = {"at": time.time(), "text": text}
    state["cache"] = {k: v for k, v in cache.items() if time.time() - v["at"] < 86400}
    save_private(STATE, state)
    print(json.dumps({"ok": True, "text": text}, ensure_ascii=False))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "qr-start":
        qr_start()
    elif cmd == "qr-wait":
        qr_wait()
    elif cmd == "status":
        cred = load(CRED)
        if not cred:
            print(json.dumps({"ok": True, "bound": False}, ensure_ascii=False))
        else:
            state = load(STATE, {})
            print(json.dumps({"ok": True, "bound": True, "roles": fetch_roles(cred, state),
                              "has_cookie_token": bool(cred.get("cookie_token"))}, ensure_ascii=False))
    elif cmd == "query":
        uid = sys.argv[2] if len(sys.argv) > 2 else ""
        if not uid.isdigit() or not (9 <= len(uid) <= 10):
            print(json.dumps({"ok": False, "error": "需要 9 位数字 UID"}, ensure_ascii=False))
        else:
            query(uid)
    elif cmd == "abyss":
        uid = sys.argv[2] if len(sys.argv) > 2 else ""
        if not uid.isdigit() or not (9 <= len(uid) <= 10):
            print(json.dumps({"ok": False, "error": "需要 9 位数字 UID"}, ensure_ascii=False))
        else:
            abyss(uid)
    elif cmd == "unbind":
        for p in (CRED, QR_STATE):
            try:
                os.remove(p)
            except OSError:
                pass
        print(json.dumps({"ok": True, "bound": False}, ensure_ascii=False))
    else:
        print(json.dumps({"ok": False, "error": "用法: qr-start|qr-wait|status|query <uid>|abyss <uid>|unbind"},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
