#!/usr/bin/env python3
"""米哈游自动兑换 + 邮箱 cookie 登记（默认关、自愿登记）。
原神/星铁/绝区零/崩坏三四款正式巡查兑换（绝区零/崩坏三
2026-12-24 由预留转正式，codes_watch 同规格巡查+路由推送后自动兑）；
登记时一并查角色存登记表。签到/便签四款齐平（2026-12-24 扩
绝区零/崩坏三：有角色才签/才显示便签，没角色跳过）。

口径（2026-12-22 锐锐定）：
- cookie 登记三路：邮箱最推荐（群友发到主人邮箱，本地脚本读信登记、
  处理后删信）；私信也可以发（正常 QQ 临时会话/好友私信、官方私聊都行，
  带绑定码校验，提示平台可见风险）；群里千万别发（发了作废、提醒撤回
  换新 cookie，不登记）。
- cookie 只存本地 0600 登记表，按人隔离；绝不进群、不进仓、不打日志、
  不回显。注销即删。
- 新码推送后 codes_watch 调 `redeem --game genshin|starrail|zzz|bh3 --code X`
  逐个兑（限频间隔），结果每人一行 `昵称 ...后4: status detail`，
  codes_watch 按登记来源分组发回。失败如实报、不反复试；遇验证码/风控
  立即停整轮。
- 主人自己的账号可用已扫码绑定的米游社主 cookie（mys_master.json），
  登记表只存 master 标记不复制 cookie；stoken 换 cookie_token 自动刷新。

配置 data/mys_redeem_config.json（0600，私有，不进仓）：
  {"enabled": false,                 # 总开关，默认关
   "register_email": "",             # 留空=自动跟随实际扫信的 imap 账号
   "subject_keyword": "自动兑换登记",
   "imap": {"host": "imap.qq.com", "port": 993,
            "config_file": "data/mail_config.json"},
   "smtp": {"host": "smtp.qq.com", "port": 465},
   "smtp_reply": true,               # 登记结果回信通知（不回显 cookie）
   "interval_secs": 5}               # 逐个兑换间隔限频
imap.config_file 指向含 email/auth_code 的私有配置（0600，相对路径按
本脚本所在目录解析）；也可直接在 imap 里填 user + auth_code_env
（环境变量名）。展示给群友的登记邮箱以实际扫信账号为准：
register_email 留空自动跟随，填了但与扫信账号不一致时不展示、
check-mail 报错——免得展示一个没人扫信的普通邮箱，cookie 发过去
石沉大海。纯本地配置教程见 core/auto-redeem.md「纯本地邮箱登记」。

用法：
  mys_redeem.py redeem --game genshin --code XXX
  mys_redeem.py scan-mail          # 读登记信、登记、删信、回信通知
  mys_redeem.py check-mail [--online]  # 邮箱配置自洽自检（--online 真登录验）
  mys_redeem.py status --platform qq --uid <哈希> --raw-hash <哈希>
  mys_redeem.py unregister --platform qq --uid <哈希> --raw-hash <哈希> [--game genshin]
  mys_redeem.py enable-owner       # 主人用主 cookie 登记有角色的米哈游游戏
  mys_redeem.py check              # 只读验主 cookie 角色（脱敏输出）
  mys_redeem.py selftest           # 离线自测
"""
import argparse
import email as email_lib
import hashlib
import imaplib
import json
import os
import re
import smtplib
import socket
import ssl
import sys
import time
import urllib.parse
from email.header import decode_header
from email.message import EmailMessage

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
CONFIG = os.environ.get("MYS_REDEEM_CONFIG") or os.path.join(
    DATA, "mys_redeem_config.json")
REGISTRY = os.environ.get("MYS_REDEEM_REGISTRY") or os.path.join(
    DATA, "mys_redeem_registry.json")
WAKE_QUEUE = os.path.join(DATA, "mys_redeem_wake_queue.jsonl")

_LUNA = "https://api-takumi.mihoyo.com/event/luna"
GAMES = {
    "genshin": {"name": "原神", "biz": "hk4e_cn", "act_id": "e202311201442471", "signgame": "hk4e",
                "sign_base": _LUNA,
                "api": "https://hk4e-api.mihoyo.com/common/apicdkey/api/webExchangeCdkey"},
    "starrail": {"name": "星铁", "biz": "hkrpg_cn", "act_id": "e202304121516551", "signgame": "hkrpg",
                 "sign_base": _LUNA,
                 "api": "https://api-takumi.mihoyo.com/common/apicdkey/api/webExchangeCdkey"},
    # 绝区零签到不在 takumi 通用 luna 下: act-nap-api + /luna/zzz/,
    # signgame 是 zzz 不是 nap(2026-12-24 对照社区实现核实)。
    "zzz": {"name": "绝区零", "biz": "nap_cn", "act_id": "e202406242138391", "signgame": "zzz",
            "sign_base": "https://act-nap-api.mihoyo.com/event/luna/zzz",
            "api": "https://api-takumi.mihoyo.com/common/apicdkey/api/webExchangeCdkey",
            },
    "bh3": {"name": "崩坏三", "biz": "bh3_cn", "act_id": "e202306201626331", "signgame": "bh3",
            "sign_base": _LUNA,
            "api": "https://api-takumi.mihoyo.com/common/apicdkey/api/webExchangeCdkey",
            },
}
# 登记没查到角色时只有原神/星铁默认回报(绝区零/崩坏三没点名不报,
# 免得像登记失败); 签到/便签四款齐平, 有角色(有登记条目)才做
CORE_GAMES = ("genshin", "starrail")
SIGNIN_GAMES = tuple(GAMES)
NOTE_GAMES = tuple(GAMES)
# 正式化前登记的人可能没存绝区零/崩坏三条目, 兑这两款前先补登记
BACKFILL_GAMES = ("zzz", "bh3")
LUNA_SALT = "DlOUwIupfU6YespEUWDJmXtutuXV6owG"
PENDING = os.path.join(DATA, "mys_signin_pending.json")
GEETEST_STATE = os.path.join(DATA, "mys_geetest_link.json")
GEETEST_ADDR = os.path.join(DATA, "mys_geetest_addr.txt")
GEETEST_TTL = 1800  # 一次性链接 30 分钟过期
BIND_CODES = os.path.join(DATA, "mys_bind_codes.json")
GAME_ALIASES = {"原神": "genshin", "genshin": "genshin", "hk4e": "genshin",
                "星铁": "starrail", "崩坏星穹铁道": "starrail",
                "崩坏：星穹铁道": "starrail",
                "starrail": "starrail", "hkrpg": "starrail",
                "绝区零": "zzz", "zzz": "zzz", "nap": "zzz",
                "崩坏三": "bh3", "崩坏3": "bh3", "崩三": "bh3",
                "bh3": "bh3"}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        raise RuntimeError(f"状态文件损坏未覆盖: {os.path.basename(path)}")


def save_private(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def config():
    cfg = {"enabled": False, "subject_keyword": "自动兑换登记",
           "register_email": "", "smtp_reply": True, "interval_secs": 5}
    cfg.update(load_json(CONFIG, {}) or {})
    return cfg


def load_registry():
    reg = load_json(REGISTRY, [])
    return reg if isinstance(reg, list) else []


def mask(uid):
    uid = str(uid or "")
    return "****" + uid[-4:] if len(uid) > 4 else "****"


def parse_cookie(text):
    """从登记信正文提取 cookie 键值。只认已知键，避免把正文杂质存进去。"""
    known = ("cookie_token", "cookie_token_v2", "ltoken", "ltoken_v2",
             "ltuid", "ltuid_v2", "stoken", "stuid", "mid", "account_id",
             "account_mid_v2")
    out = {}
    for k in known:
        m = re.search(rf"(?:^|[;\s]){k}=([^;\s]+)", text or "")
        if m:
            out[k] = m.group(1).strip().strip(",")
    return out


def cookie_header(cred):
    parts = []
    for k in ("account_id", "ltuid", "ltuid_v2", "ltoken", "ltoken_v2",
              "cookie_token", "cookie_token_v2", "stoken", "stuid", "mid",
              "account_mid_v2"):
        if cred.get(k):
            parts.append(f"{k}={cred[k]}")
    return "; ".join(parts)


def http_json(url, headers, body=None, timeout=20):
    """curl -K stdin 传 header，cookie 不进 argv/进程列表。"""
    import subprocess

    def esc(v):
        return str(v).replace("\\", "\\\\").replace('"', '\\"')
    lines = [f'url = "{esc(url)}"', f"max-time = {timeout}",
             "silent", "show-error"]
    for k, v in headers.items():
        lines.append(f'header = "{esc(k)}: {esc(v)}"')
    if body is not None:
        lines.append(f'data = "{esc(body)}"')
    try:
        out = subprocess.run(["curl", "-K", "-"], input="\n".join(lines),
                             capture_output=True, text=True,
                             timeout=timeout + 10)
        return json.loads(out.stdout)
    except Exception as e:
        return {"retcode": -998, "message": f"network:{type(e).__name__}"}


def refresh_cookie(cred):
    """有 stoken 时换新 cookie_token（主 cookie 与登记 cookie 同路）。"""
    if not cred.get("stoken"):
        return cred
    try:
        import mys_master
        state = mys_master.load(mys_master.STATE, {})
        new = mys_master.exchange_cookie(dict(cred), state)
        if new.get("cookie_token"):
            cred = {**cred, "cookie_token": new["cookie_token"]}
            if new.get("account_id"):
                cred["account_id"] = new["account_id"]
    except Exception:
        pass
    return cred


def fetch_roles(cred, game):
    biz = GAMES[game]["biz"]
    headers = {"Cookie": cookie_header(cred),
               "User-Agent": "Mozilla/5.0 (Linux; Android 12) "
                             "AppleWebKit/537.36 Chrome/99.0 Mobile Safari/537.36",
               "Referer": "https://webstatic.mihoyo.com/"}
    res = http_json("https://api-takumi.mihoyo.com/binding/api/"
                    f"getUserGameRolesByCookie?game_biz={biz}", headers)
    roles = []
    for r in (res.get("data") or {}).get("list") or []:
        roles.append({"uid": str(r.get("game_uid") or ""),
                      "nickname": r.get("nickname") or "",
                      "region": r.get("region") or ""})
    return res.get("retcode"), roles


def classify(retcode, message):
    msg = str(message or "")
    if retcode == 0:
        return "success", ""
    if retcode == -100 or "登录" in msg and ("失效" in msg or "重新" in msg):
        return "login_expired", "cookie 已失效，需重新登记"
    if retcode in (-2017, -2018) or "已兑换" in msg or "已经兑换" in msg \
            or "使用过" in msg:
        return "already", ""
    if "过期" in msg or "失效" in msg and "兑换码" in msg:
        return "expired", msg
    if "不存在" in msg or "无效" in msg or "错误" in msg and "兑换码" in msg:
        return "bad_code", msg
    if "上限" in msg or "次数" in msg:
        return "used_up", msg
    if retcode in (-1071, -1034) or "验证码" in msg or "频繁" in msg \
            or "风控" in msg:
        return "risk", "触发验证码/风控，已停下，请手动兑换"
    if retcode == -998:
        return "failed", "网络错误"
    return "failed", msg or f"retcode={retcode}"


def redeem_one(entry, game, code):
    if entry.get("master"):
        import mys_master
        cred = mys_master.load(mys_master.CRED) or {}
        if not cred:
            return "login_expired", "主 cookie 未绑定"
    else:
        cred = dict(entry.get("cookie") or {})
    cred = refresh_cookie(cred)
    uid, region = str(entry.get("player_id") or ""), entry.get("region") or ""
    if not uid or not region:
        rc, roles = fetch_roles(cred, game)
        if rc != 0 or not roles:
            return classify(rc, "查不到角色")
        uid, region = roles[0]["uid"], roles[0]["region"]
    q = urllib.parse.urlencode({
        "uid": uid, "region": region, "lang": "zh-cn", "cdkey": code,
        "game_biz": GAMES[game]["biz"], "t": int(time.time() * 1000)})
    headers = {"Cookie": cookie_header(cred),
               "User-Agent": "Mozilla/5.0 (Linux; Android 12) "
                             "AppleWebKit/537.36 Chrome/99.0 Mobile Safari/537.36",
               "Referer": "https://webstatic.mihoyo.com/"}
    res = http_json(f"{GAMES[game]['api']}?{q}", headers)
    return classify(res.get("retcode"), res.get("message"))


def _identity_key(e):
    if e.get("master"):
        return ("master",)
    idents = tuple(sorted(
        (i.get("platform", ""), i.get("uid", ""), i.get("raw_hash", ""))
        for i in e.get("identities") or []))
    return (e.get("email_hash", ""), idents, e.get("source_group", ""))


def backfill_reserved(game):
    """绝区零/崩坏三正式化前登记的人: 用存着的 cookie 一并补这两款
    登记(查到角色才补), 不用重新登记。返回补了几条。"""
    if game not in BACKFILL_GAMES:
        return 0
    reg = load_registry()
    have = {_identity_key(e) for e in reg if e.get("game") == game}
    seen, added = set(), 0
    for e in list(reg):
        key = _identity_key(e)
        if key in have or key in seen or not e.get("enabled", True):
            continue
        seen.add(key)
        if e.get("master"):
            import mys_master
            cred = mys_master.load(mys_master.CRED) or {}
        else:
            cred = dict(e.get("cookie") or {})
        if not cred:
            continue
        rc, roles = fetch_roles(refresh_cookie(cred), game)
        if rc != 0 or not roles:
            continue
        r = roles[0]
        new = {**e, "game": game, "player_id": r["uid"],
               "region": r["region"], "game_nickname": r["nickname"],
               "signin_enabled": bool(e.get("signin_enabled")),
               "updated_at": int(time.time())}
        new.pop("claim_hash", None)
        reg.append(new)
        added += 1
    if added:
        save_private(REGISTRY, reg)
        print(f"[mys-redeem] {GAMES[game]['name']}补登记 {added} 条",
              file=sys.stderr)
    return added


def cmd_redeem(game, code):
    cfg = config()
    if not cfg.get("enabled"):
        print("[mys-redeem] 总开关关，跳过")
        return
    backfill_reserved(game)
    reg = [e for e in load_registry()
           if e.get("game") == game and e.get("enabled", True)]
    interval = max(3, int(cfg.get("interval_secs") or 5))
    for i, e in enumerate(reg):
        if i:
            time.sleep(interval)
        try:
            status, detail = redeem_one(e, game, code)
        except Exception as ex:
            status, detail = "failed", type(ex).__name__
        nick = e.get("game_nickname") or e.get("nickname") or ""
        print(f"{nick} ...{str(e.get('player_id') or '')[-4:]}: "
              f"{status} {detail}".rstrip(), flush=True)
        if status == "risk":
            print("[mys-redeem] 风控停整轮，剩余未兑", file=sys.stderr)
            break
        if status in ("expired", "bad_code", "used_up"):
            print("[mys-redeem] 码本身不可用，停整轮", file=sys.stderr)
            break


# ---------- 邮箱登记 ----------

def _tunnel_socket(host, port, timeout=30):
    """有 https_proxy 时走 CONNECT 隧道，否则直连（同 qq-mail 口径）。"""
    import base64
    proxy_url = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""
    if not proxy_url:
        return socket.create_connection((host, port), timeout=timeout)
    proxy = urllib.parse.urlparse(proxy_url)
    sock = socket.create_connection((proxy.hostname, proxy.port or 3128),
                                    timeout=timeout)
    lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
    if proxy.username:
        cred = base64.b64encode(
            f"{urllib.parse.unquote(proxy.username)}:"
            f"{urllib.parse.unquote(proxy.password or '')}".encode()).decode()
        lines.append(f"Proxy-Authorization: Basic {cred}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(4096)
        if not chunk:
            break
        resp += chunk
    if " 200" not in resp.split(b"\r\n", 1)[0].decode("latin1", "replace"):
        sock.close()
        raise ConnectionError(f"代理隧道连 {host}:{port} 失败")
    return sock


class _TunnelIMAP(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        raw = _tunnel_socket(self.host, self.port, timeout or 30)
        return self.ssl_context.wrap_socket(raw, server_hostname=self.host)


class _TunnelSMTP(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        raw = _tunnel_socket(host, port, timeout or 30)
        return self.context.wrap_socket(raw, server_hostname=host)


def _resolve_cfg_path(path):
    """相对路径按本脚本所在目录解析，不看当前工作目录——纯本地从
    哪里启动都指向同一份私有配置。"""
    path = os.path.expandvars(os.path.expanduser(str(path)))
    return path if os.path.isabs(path) else os.path.join(BASE, path)


def _mail_creds_detail(cfg):
    """返回 (imap, user, auth, problems)。problems 只写问题类别，
    绝不带账号/授权码原值。"""
    imap = cfg.get("imap") or {}
    user, auth, problems = imap.get("user"), None, []
    if imap.get("auth_code_env"):
        auth = os.environ.get(imap["auth_code_env"])
        if not auth:
            problems.append(
                f"imap.auth_code_env 指向的环境变量 "
                f"{imap['auth_code_env']} 没值")
    if imap.get("config_file"):
        path = _resolve_cfg_path(imap["config_file"])
        if not os.path.exists(path):
            problems.append(f"imap.config_file 不存在：{path}")
        else:
            try:
                mc = load_json(path, {}) or {}
            except Exception:
                mc = {}
                problems.append(f"imap.config_file 不是合法 JSON：{path}")
            if user and mc.get("email") and \
                    user.lower() != str(mc["email"]).lower():
                problems.append("imap.user 与 config_file 里的 email "
                                "不一致，到底扫哪个邮箱说不清")
            user = user or mc.get("email")
            auth = auth or mc.get("auth_code")
    return imap, user, auth, problems


def _mail_creds(cfg):
    imap, user, auth, _ = _mail_creds_detail(cfg)
    return imap, user, auth


def mask_email(addr):
    addr = str(addr or "")
    if "@" not in addr:
        return "***"
    name, domain = addr.rsplit("@", 1)
    return f"{name[:1]}***@{domain}"


def mail_config_status(cfg=None):
    """邮箱登记自洽校验：展示邮箱必须就是实际扫信的那个账号。

    ok=True 才可以把 display_email 展示给群友发 cookie。任一不满足
    （总开关关、扫信账号/授权码没配、register_email 与扫信账号
    不一致）都不展示，免得 cookie 发进没人扫的邮箱。"""
    cfg = cfg or config()
    imap, user, auth, problems = _mail_creds_detail(cfg)
    warnings = []
    if not cfg.get("enabled"):
        problems.append("总开关 enabled 还没开（scan-mail 会跳过扫信）")
    if not user:
        problems.append("扫信账号没配（imap.user 或 config_file 里的 "
                        "email）")
    if not auth:
        problems.append("邮箱授权码没配（config_file 里的 auth_code "
                        "或 auth_code_env 环境变量）")
    shown = str(cfg.get("register_email") or "").strip()
    if shown and user and shown.lower() != str(user).lower():
        problems.append(
            f"register_email（{mask_email(shown)}）与实际扫信账号"
            f"（{mask_email(user)}）不一致：展示的邮箱没人扫信，"
            "cookie 发过去没人处理。把 register_email 留空自动"
            "跟随，或改成扫信账号本身")
    if "subject_keyword" in cfg and \
            not str(cfg.get("subject_keyword") or "").strip():
        problems.append("subject_keyword 是空的，扫信没法认登记信")
    for label, conf in (("imap", imap), ("smtp", cfg.get("smtp") or {})):
        port = conf.get("port")
        if port is not None:
            try:
                if not 1 <= int(port) <= 65535:
                    raise ValueError
            except (TypeError, ValueError):
                problems.append(f"{label}.port 不是合法端口：{port!r}")
    if cfg.get("smtp_reply", True) and not auth:
        warnings.append("smtp_reply 开着但授权码没配，登记结果回不了信")
    display = user if user and not problems else ""
    return {"ok": not problems, "problems": problems,
            "warnings": warnings, "display_email": display or "",
            "imap_user": user or "", "has_auth": bool(auth)}


def effective_register_email(cfg=None):
    """能展示给群友的登记邮箱；配置不自洽时返回空串不展示。"""
    return mail_config_status(cfg)["display_email"]


def _decode(v):
    if not v:
        return ""
    parts = []
    for chunk, charset in decode_header(v):
        parts.append(chunk.decode(charset or "utf-8", "replace")
                     if isinstance(chunk, bytes) else chunk)
    return "".join(parts)


def _body_text(msg):
    texts = []
    for part in msg.walk():
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True) or b""
            texts.append(payload.decode(
                part.get_content_charset() or "utf-8", "replace"))
    return "\n".join(texts)


def parse_registration(subject, body):
    """约定格式（宽松解析）：主题「自动兑换登记」，正文写绑定码+cookie，
    一套 cookie 有角色的米哈游游戏都登记（原神/星铁/绝区零/崩坏三
    四款正式，没角色的跳过）。主题/正文明确只写某几款时只登记那几款
    （旧主题「自动兑换登记 原神」兼容）。返回 dict 或 None。"""
    def explicit_games(text):
        found = []
        for word, g in GAME_ALIASES.items():
            if word in (text or "") and g not in found:
                found.append(g)
        return [g for g in GAMES if g in found]
    explicit = explicit_games(subject) or explicit_games(body)
    games = explicit or list(GAMES)
    cookie = parse_cookie(body)
    if not (cookie.get("cookie_token") or cookie.get("ltoken")
            or cookie.get("stoken")):
        return None
    player_ids = {}
    for word, g in (("原神", "genshin"), ("星铁", "starrail"),
                    ("绝区零", "zzz"), ("崩坏三", "bh3"), ("崩三", "bh3")):
        m = re.search(rf"{word}\s*(?:UID|uid)?\s*[:：]?\s*(\d{{8,10}})",
                      body or "")
        if m:
            player_ids[g] = m.group(1)
    uid_m = re.search(r"(?:UID|uid)\s*[:：]?\s*(\d{8,10})", body or "")
    if uid_m and len(games) == 1:
        player_ids.setdefault(games[0], uid_m.group(1))
    code_m = re.search(r"绑定码\s*[:：]?\s*([A-Za-z0-9]{6})", body or "")
    nick_m = re.search(r"(?:QQ昵称|昵称)\s*[:：]\s*(.+)", body or "")
    group_m = re.search(r"(?:来源群|群)\s*[:：]\s*(.+)", body or "")
    signin = bool(re.search(r"签到\s*[:：]?\s*(开|开启|要|是)", body or ""))
    return {"games": games, "explicit_games": explicit,
            "game": games[0], "cookie": cookie,
            "player_id": player_ids.get(games[0], ""),
            "player_ids": player_ids,
            "nickname": nick_m.group(1).strip()[:32] if nick_m else "",
            "source_group_name": group_m.group(1).strip()[:64]
            if group_m else "", "signin": signin,
            "bind_code": code_m.group(1) if code_m else ""}


def register_entry(parsed, sender, source="email"):
    """登记/更新：一套 cookie 逐款只读查角色验 cookie 并补 UID/区服/
    游戏昵称，查到角色的款登记、没角色的款跳过。返回 (ok, 说明)。"""
    games = parsed.get("games") or [parsed["game"]]
    cred = refresh_cookie(dict(parsed["cookie"]))
    found, missed = [], []
    for game in games:
        rc, roles = fetch_roles(cred, game)
        if rc != 0 or not roles:
            missed.append(game)
            continue
        want = (parsed.get("player_ids") or {}).get(game, "")
        role = next((r for r in roles if not want or r["uid"] == want),
                    roles[0])
        found.append((game, role))
    if not found:
        return False, "cookie 查不到角色（可能已失效或没绑游戏），未登记"
    ident = parsed.get("identity")
    if parsed.get("bind_code") and not ident:
        ident, err = _consume_bind_code(parsed["bind_code"],
                                        parsed.get("nickname", ""))
        if ident is None:
            return False, err + "cookie 未登记、原信已删，请带新码重发。"
    import secrets as _sec
    claim = _sec.token_hex(3).upper()
    reg = load_registry()
    email_hash = hashlib.sha256(
        (sender or "").lower().encode()).hexdigest()[:16]
    for game, role in found:
        entry = {"game": game, "player_id": role["uid"],
                 "region": role["region"],
                 "game_nickname": role["nickname"],
                 "nickname": parsed.get("nickname") or role["nickname"],
                 "cookie": cred, "enabled": True, "source": source,
                 "source_group_name": parsed.get("source_group_name", ""),
                 "email_hash": email_hash, "email": sender,
                 # 四款都能签, 只登记查到角色的款=有角色才签
                 "signin_enabled": bool(parsed.get("signin"))
                 and game in SIGNIN_GAMES,
                 "identities": [],
                 "updated_at": int(time.time())}
        if ident:
            entry["identities"] = [{"platform": ident["platform"],
                                    "uid": ident["uid"],
                                    "raw_hash": ident["raw_hash"]}]
            entry["source_group"] = ident.get("source_group", "")
        else:
            entry["claim_hash"] = hashlib.sha256(
                claim.encode()).hexdigest()[:16]
        reg = [e for e in reg if not (
            e.get("email_hash") == email_hash and e.get("game") == game
            and e.get("player_id") == role["uid"])]
        reg.append(entry)
    save_private(REGISTRY, reg)
    done = "、".join(
        f"{GAMES[g]['name']}（UID {mask(r['uid'])}）" for g, r in found)
    note = f"自动兑换登记成功：{done}，新码出来自动帮你兑"
    # 没点名登记的绝区零/崩坏三没角色不报(大多数人没玩, 报了像登记
    # 失败); 原神/星铁没角色照旧报, 明确点名了的也报
    report_missed = [g for g in missed if g in CORE_GAMES
                     or g in (parsed.get("explicit_games") or [])]
    if report_missed:
        note += "；" + "、".join(GAMES[g]["name"] for g in report_missed) \
            + "没查到角色，未登记"
    if ident:
        src = str(ident.get("source_group") or "")
        if src.endswith(":c2c") or src == "c2c":
            hint = ("通知默认固定私信；想跟随发 /自动兑换 跟随"
                    "（开启后去群/频道查一次状态就跟过去）。")
        else:
            hint = ("通知默认跟随：之后在哪查自动兑换状态，结果就发哪；"
                    "想钉在登记的群发 /自动兑换 固定。")
        return True, note + "，已绑到你的账号。" + hint + \
                            "注销发 /自动兑换 注销。"
    return True, note + f"；在群里发 /自动兑换 绑定 {claim} " \
                        "把登记绑到你的账号（绑定后通知默认跟随：之后" \
                        "在哪查自动兑换状态结果就发哪，想钉在那个群发 " \
                        "/自动兑换 固定）；注销发 /自动兑换 注销。"


def _smtp_reply(cfg, to_addr, subject, body, attachment=None):
    if not cfg.get("smtp_reply", True):
        return False
    imap, user, auth = _mail_creds(cfg)
    if not user or not auth:
        return False
    msg = EmailMessage()
    msg["From"], msg["To"] = user, to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    if attachment:
        data, fname = attachment
        msg.add_attachment(data, maintype="image", subtype="png",
                           filename=fname)
    host = (cfg.get("smtp") or {}).get("host", "smtp.qq.com")
    port = int((cfg.get("smtp") or {}).get("port", 465))
    try:
        with _TunnelSMTP(host, port, timeout=30,
                              context=ssl.create_default_context()) as s:
            s.login(user, auth)
            s.send_message(msg)
        return True
    except Exception:
        return False


def cmd_scan_mail():
    cfg = config()
    if not cfg.get("enabled"):
        print("[mys-redeem] 总开关关，跳过扫信")
        return
    st = mail_config_status(cfg)
    for prob in st["problems"]:
        print(f"[mys-redeem] 邮箱配置问题：{prob}")
    imap_cfg, user, auth = _mail_creds(cfg)
    if not user or not auth:
        print("[mys-redeem] 邮箱凭证未配，跳过")
        return
    keyword = cfg.get("subject_keyword") or "自动兑换登记"
    m = _TunnelIMAP(imap_cfg.get("host", "imap.qq.com"),
                    int(imap_cfg.get("port", 993)),
                    ssl_context=ssl.create_default_context(), timeout=30)
    try:
        m.login(user, auth)
        try:  # QQ 邮箱要求先报 ID，否则 select 报 Unsafe Login
            m._simple_command("ID", '("name" "ruimiao-mys-redeem" '
                                    '"version" "1.0" "vendor" "local")')
            m._untagged_response("OK", [None], "ID")
        except Exception:
            pass
        m.select("INBOX")
        # 主题关键词含中文，IMAP SEARCH 用 UTF-8 charset
        typ, data = m.search("UTF-8", "SUBJECT", keyword.encode("utf-8"))
        uids = data[0].split() if typ == "OK" and data and data[0] else []
        done = 0
        for uid in uids:
            typ, fetched = m.fetch(uid, "(RFC822)")
            if typ != "OK" or not fetched or not fetched[0]:
                continue
            msg = email_lib.message_from_bytes(fetched[0][1])
            subject = _decode(msg.get("Subject"))
            sender = email_lib.utils.parseaddr(msg.get("From"))[1]
            body = _body_text(msg)
            if "签到验证码" in subject:
                vm = re.search(r"validate\s*[:=]\s*([A-Za-z0-9_\-]+)", body)
                if not vm:  # 看图回字符：正文里单独一串4-6位字符
                    cm2 = re.search(r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,6})"
                                    r"(?![A-Za-z0-9])", body.strip())
                    if cm2:
                        class _M:  # noqa
                            def group(self, i=1):
                                return cm2.group(1)
                        vm = _M()
                sm = re.search(r"seccode\s*[:=]\s*([A-Za-z0-9_|\-]+)", body)
                cm = re.search(r"challenge\s*[:=]\s*([A-Za-z0-9_\-]+)", body)
                pending = _pending_load()
                hit = None
                for key, item in pending.items():
                    if cm and item.get("challenge") == cm.group(1):
                        hit = key
                        break
                    if item.get("kind") == "image" and not cm:
                        hit = key
                        break
                if hit and vm:
                    game, pid = hit.split(":", 1)
                    entry = next((e for e in load_registry()
                                  if e.get("game") == game
                                  and str(e.get("player_id")) == pid), None)
                    if entry:
                        st, det = signin_one(entry, game, {
                            "challenge": cm.group(1) if cm else
                            pending[hit].get("challenge", ""),
                            "validate": vm.group(1),
                            "seccode": sm.group(1) if sm else vm.group(1) + "|jordan"})
                        ok, note = st in ("success", "already"), \
                            f"验证码回复已处理，签到结果：{st} {det}"
                        del pending[hit]
                        save_private(PENDING, pending)
                    else:
                        ok, note = False, "找不到对应登记，未签到。"
                else:
                    ok, note = False, "没对上待验证的签到，可能已超时放弃。"
                m.store(uid, "+FLAGS", "\\Deleted")
                _smtp_reply(cfg, sender, "Re: " + subject, note)
                done += 1
                continue
            parsed = parse_registration(subject, body)
            if parsed is None:
                ok, note = False, ("没解析出 cookie，未登记。格式：主题写"
                                   f"「{keyword}」，正文写绑定码和 cookie。")
            else:
                ok, note = register_entry(parsed, sender)
            # 处理后删信（cookie 不留在邮箱里），再回信通知（不回显 cookie）
            m.store(uid, "+FLAGS", "\\Deleted")
            _smtp_reply(cfg, sender, "Re: " + subject,
                        note + "\n（cookie 只存本地、只做兑换，随时可注销；"
                               "本信已删除。）")
            with open(WAKE_QUEUE, "a", encoding="utf-8") as f:
                f.write(json.dumps(
                    {"type": "mys_redeem_register", "ok": ok,
                     "game": (parsed or {}).get("game"),
                     "nickname": (parsed or {}).get("nickname", ""),
                     "at": int(time.time())}, ensure_ascii=False) + "\n")
            done += 1
        m.expunge()
        print(f"[mys-redeem] 扫信完成，处理 {done} 封登记信")
    finally:
        try:
            m.logout()
        except Exception:
            pass


# ---------- 状态/注销/主人 ----------

def _mine(reg, platform, uid, raw_hash):
    out = []
    for e in reg:
        for ident in e.get("identities") or []:
            if (uid and ident.get("uid") == uid) or (
                    raw_hash and ident.get("platform") == platform
                    and ident.get("raw_hash") == raw_hash):
                out.append(e)
                break
        else:
            if e.get("master") and platform == "owner":
                out.append(e)
    return out


def cmd_status(platform, uid, raw_hash, brief=False):
    cfg = config()
    mine = _mine(load_registry(), platform, uid, raw_hash)
    lines = [f"米哈游自动兑换（原神/星铁/绝区零/崩坏三）："
             f"总开关{'开' if cfg.get('enabled') else '关'}"]
    if mine:
        for e in mine:
            lines.append(f"· {GAMES[e['game']]['name']} UID "
                         f"{mask(e.get('player_id'))}"
                         f"{'（主人主cookie）' if e.get('master') else ''}"
                         f"{' 已开启' if e.get('enabled', True) else ' 已暂停'}")
    else:
        lines.append("你名下还没有米哈游自动兑换登记。")
    if not brief:
        lines.append(register_help(cfg))
    print("\n".join(lines))


def register_help(cfg=None):
    cfg = cfg or config()
    kw = cfg.get("subject_keyword") or "自动兑换登记"
    mail = effective_register_email(cfg)
    warn = ("⚠️ cookie 等于账号钥匙：自愿登记、只存本地只做兑换、"
            "随时 /自动兑换 注销 删除。群里千万别发 cookie，发了作废。")
    if not mail:
        # 配置不自洽（没配扫信/展示邮箱与扫信账号不一致/总开关关）
        # 就不展示任何邮箱，免得 cookie 发进没人扫的邮箱。
        return ("登记办法：先发 /自动兑换 绑定码 生成绑定码，再私信"
                "带绑定码发 cookie（私聊内容平台可见）；邮箱登记还没"
                "配好（主人跑 mys_redeem.py check-mail 自检），配好"
                "后这里会显示登记邮箱。\n" + warn)
    return (f"登记办法（邮箱最推荐）：先发 /自动兑换 绑定码 生成绑定码，"
            f"再把 cookie 发邮件到 {mail}，主题写「{kw}」，"
            "正文写绑定码和 cookie 就行，一套 cookie 有角色的都登记："
            "原神/星铁/绝区零/崩坏三四款正式兑换，没角色的跳过）；"
            "处理后原信删除、回信通知。"
            "私信带绑定码发也可以，但私聊内容平台可见。\n" + warn)


def cmd_unregister(platform, uid, raw_hash, game=None):
    reg = load_registry()
    mine = _mine(reg, platform, uid, raw_hash)
    if game:
        mine = [e for e in mine if e.get("game") == game]
    if not mine:
        print("你名下没有可注销的米哈游自动兑换登记。")
        return
    ids = {id(e) for e in mine}
    save_private(REGISTRY, [e for e in reg if id(e) not in ids])
    print("已注销并删除本地 cookie：" + "、".join(
        f"{GAMES[e['game']]['name']} {mask(e.get('player_id'))}"
        for e in mine))


def cmd_bind(platform, uid, raw_hash, nickname, source_group, claim):
    reg = load_registry()
    h = hashlib.sha256(str(claim).strip().upper().encode()).hexdigest()[:16]
    bound = [e for e in reg if e.get("claim_hash") == h]
    if bound:
        for e in bound:
            e.setdefault("identities", []).append(
                {"platform": platform, "uid": uid, "raw_hash": raw_hash})
            e["source_group"] = source_group
            if nickname:
                e["nickname"] = nickname
            e.pop("claim_hash", None)
        save_private(REGISTRY, reg)
        print("绑定成功：" + "、".join(
            f"{GAMES[e['game']]['name']}自动兑换 "
            f"UID {mask(e.get('player_id'))}" for e in bound)
            + "，新码自动兑。通知默认跟随：之后在哪查自动兑换状态，"
              "结果就发哪；想钉在本群发 /自动兑换 固定。")
        return
    print("绑定码不对或已用过，看看登记回信里的码再发一次。")


def cmd_enable_owner():
    import mys_master
    cred = mys_master.load(mys_master.CRED) or {}
    if not cred:
        print("主 cookie 未绑定，先扫码绑定。")
        return
    cred = refresh_cookie(cred)
    if cred.get("cookie_token"):
        mys_master.save_private(mys_master.CRED, cred)
    reg = [e for e in load_registry() if not e.get("master")]
    for game in GAMES:
        rc, roles = fetch_roles(cred, game)
        if rc != 0 or not roles:
            print(f"{GAMES[game]['name']}：查不到角色，未登记")
            continue
        r = roles[0]
        reg.append({"game": game, "player_id": r["uid"],
                    "region": r["region"], "game_nickname": r["nickname"],
                    "nickname": r["nickname"], "master": True,
                    "enabled": True,
                    "signin_enabled": game in SIGNIN_GAMES,
                    "email": effective_register_email(),
                    "source": "owner_dm",
                    "source_group": "qq:c2c", "identities": [],
                    "updated_at": int(time.time())})
        print(f"{GAMES[game]['name']}：主人登记 {mask(r['uid'])} "
              "已开启")
    save_private(REGISTRY, reg)


def cmd_check():
    import mys_master
    cred = mys_master.load(mys_master.CRED) or {}
    if not cred:
        print("主 cookie 未绑定")
        return
    cred = refresh_cookie(cred)
    for game in GAMES:
        rc, roles = fetch_roles(cred, game)
        print(f"{GAMES[game]['name']}: retcode={rc} roles="
              f"{[(mask(r['uid']), r['region']) for r in roles]}")



# ---------- 米游社签到 + 私人便签 ----------

def _luna_ds():
    import random, string
    t = int(time.time())
    r = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    sign = hashlib.md5(f"salt={LUNA_SALT}&t={t}&r={r}".encode()).hexdigest()
    return f"{t},{r},{sign}"


def _entry_cred(entry):
    if entry.get("master"):
        import mys_master
        cred = mys_master.load(mys_master.CRED) or {}
    else:
        cred = dict(entry.get("cookie") or {})
    return refresh_cookie(cred)


def _luna_headers(cred, extra=None, game=None):
    h = {"Cookie": cookie_header(cred), "DS": _luna_ds(),
         "x-rpc-device_id": hashlib.md5(
             str(cred.get("ltuid") or cred.get("stuid") or "x").encode()
         ).hexdigest(),
         "x-rpc-app_version": "2.70.1", "x-rpc-client_type": "5",
         "User-Agent": "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 "
                       "Chrome/99.0 Mobile Safari/537.36 miHoYoBBS/2.70.1",
         "Referer": "https://act.mihoyo.com/",
         "Origin": "https://act.mihoyo.com",
         "Content-Type": "application/json;charset=UTF-8",
         "x-rpc-signgame": GAMES[game]["signgame"] if game else "hk4e"}
    h.update(extra or {})
    return h


def signin_one(entry, game, validate=None):
    """返回 (status, detail)。status: success/already/captcha/failed/..."""
    cred = _entry_cred(entry)
    if not cred:
        return "login_expired", "cookie 未绑定"
    act = GAMES[game]["act_id"]
    base = GAMES[game]["sign_base"]
    uid, region = str(entry.get("player_id") or ""), entry.get("region") or ""
    info = http_json(f"{base}/info?"
                     + urllib.parse.urlencode(
                         {"lang": "zh-cn", "act_id": act,
                          "region": region, "uid": uid}),
                     _luna_headers(cred, game=game))
    if info.get("retcode") == 0 and (info.get("data") or {}).get("first_bind"):
        return "failed", "首次绑定米游社签到，请先去米游社手动签到一次"
    if info.get("retcode") == 0 and (info.get("data") or {}).get("is_sign"):
        return "already", f"本月已签{(info['data']).get('total_sign_day','?')}天"
    extra = {}
    if validate:
        extra = {"x-rpc-challenge": validate.get("challenge", ""),
                 "x-rpc-validate": validate.get("validate", ""),
                 "x-rpc-seccode": validate.get("seccode", "")}
    body = json.dumps({"act_id": act, "region": region, "uid": uid,
                       "lang": "zh-cn"})
    res = http_json(f"{base}/sign?lang=zh-cn",
                    _luna_headers(cred, extra, game), body)
    data = res.get("data") or {}
    if res.get("retcode") == -5003:
        return "already", ""
    if data.get("success") == 1 or res.get("retcode") in (1034, -1071):
        return "captcha", json.dumps(
            {"gt": data.get("gt", ""), "challenge": data.get("challenge", ""),
             "image_b64": data.get("image_b64", ""),
             "image_url": data.get("image_url", "")})
    if res.get("retcode") == 0:
        return "success", ""
    return classify(res.get("retcode"), res.get("message"))


def _pending_load():
    return load_json(PENDING, {}) or {}


def captcha_kind(cap):
    """字符图验证码 / 极验滑动点选 / 未知。米游社 luna 现行是极验
    gt+challenge（滑动/点选），字符图是预留的通用路径。"""
    if cap.get("image_b64") or cap.get("image_url") or cap.get("captcha_image"):
        return "image"
    if cap.get("gt") or cap.get("challenge"):
        return "geetest"
    return "unknown"


def ocr_captcha_image(data):
    """本地 OCR 字符验证码（tesseract，纯本地可跑）。认不出返回 ''。
    智能体模式可看图兜底，纯本地靠这里+邮箱。"""
    import subprocess, tempfile
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(data)).convert("L")
        im = im.resize((im.width * 3, im.height * 3))
        buf = io.BytesIO(); im.save(buf, "PNG"); data = buf.getvalue()
    except Exception:
        pass
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(data); path = f.name
        r = subprocess.run(
            ["tesseract", path, "stdout", "--psm", "7", "-c",
             "tessedit_char_whitelist="
             "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"],
            capture_output=True, text=True, timeout=20)
        os.unlink(path)
        code = re.sub(r"[^A-Za-z0-9]", "", r.stdout or "")
        return code if 4 <= len(code) <= 6 else ""
    except Exception:
        return ""


def _captcha_image_bytes(cap):
    import base64
    if cap.get("image_b64"):
        try:
            return base64.b64decode(cap["image_b64"])
        except Exception:
            return b""
    url = cap.get("image_url") or cap.get("captcha_image") or ""
    if url:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.read()
        except Exception:
            return b""
    return b""


def _notify_dest_of(e):
    """本人米哈游系通知地(兜底链首个); 没记录按登记来源。"""
    try:
        import redeem_notify as _rn
        chain = _rn.dest_chain(
            e.get("identities") or [], "mys",
            e.get("source_group") or "",
            _rn.account_key(e.get("game") or "mys",
                            e.get("player_id") or "",
                            f"{e.get('source_group') or ''}:"
                            f"{e.get('nickname') or ''}"))
        return chain[0] if chain else str(e.get("source_group") or "")
    except Exception:
        return str(e.get("source_group") or "")


def _captcha_remind(cfg, e, kind):
    """邮箱+群里@提醒（唤醒队列），带游戏昵称+UID后4防误绑。"""
    nick = e.get("game_nickname") or e.get("nickname") or ""
    who = f"{nick}（{GAMES[e['game']]['name']} UID {mask(e.get('player_id'))}）"
    if kind == "image":
        text = (f"给 {who} 的签到验证码图片发你登记邮箱了，"
                "看图把字符回邮件里就能继续签到。")
    elif kind == "geetest_link":
        text = (f"给 {who} 的签到遇到滑动/点选验证码，验证链接发你登记邮箱了，"
                "点开滑一下就行，滑完自动继续签到不用再提交；"
                "链接一次性、30分钟过期。")
    else:
        text = (f"给 {who} 的签到遇到滑动/点选验证码，验证链接没开起来，"
                "今天跳过签到；想签的话去米游社手动签一下。")
    with open(WAKE_QUEUE, "a", encoding="utf-8") as f:
        f.write(json.dumps(
            {"type": "mys_signin_captcha", "kind": kind, "game": e["game"],
             "nickname": nick, "uid_masked": mask(e.get("player_id")),
             "source_group": e.get("source_group", ""),
             # 验证码提醒走通知地(2026-12-24 通知跟随): 消费方按
             # notify_dest 发, 私信固定未转群前绝不进群
             "notify_dest": _notify_dest_of(e),
             "identities": e.get("identities", []), "text": text,
             "at": int(time.time())}, ensure_ascii=False) + "\n")
    return text



# ---------- 极验滑动/点选：临时链接页 ----------
def geetest_page(gt, challenge, token):
    """嵌极验官方 JS 的临时页；滑完自动回调本地接口，不用再提交。"""
    cfg = json.dumps({"gt": gt, "challenge": challenge, "token": token})
    return """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>签到验证</title></head><body style="font-family:sans-serif;text-align:center;padding:40px 16px">
<h3>米游社签到验证</h3><p id="tip">点下面按钮完成滑动/点选验证，滑完自动继续签到。</p>
<button id="btn" style="font-size:18px;padding:12px 28px">开始验证</button>
<script src="https://static.geetest.com/static/tools/gt.js"></script>
<script>
var C = __CFG__;
initGeetest({gt:C.gt, challenge:C.challenge, offline:false, new_captcha:true,
  product:"bind", width:"100%"}, function(captcha){
  captcha.onReady(function(){
    document.getElementById("btn").onclick = function(){ captcha.verify(); };
  });
  captcha.onSuccess(function(){
    var v = captcha.getValidate();
    document.getElementById("tip").textContent = "验证通过，正在继续签到…";
    fetch("/c/" + C.token + "/result", {method:"POST",
      headers:{"Content-Type":"application/json"},
      body: JSON.stringify({challenge:v.geetest_challenge,
        validate:v.geetest_validate, seccode:v.geetest_seccode})})
    .then(function(r){ return r.text(); })
    .then(function(t){ document.getElementById("tip").textContent = t; })
    .catch(function(){ document.getElementById("tip").textContent =
      "回调失败，稍后看群里/邮箱结果。"; });
  });
  captcha.onError(function(){
    document.getElementById("tip").textContent = "验证组件出错，刷新页面再试。";
  });
});
</script></body></html>""".replace("__CFG__", cfg)


def parse_geetest_result(body):
    """回调解析：只认 challenge/validate/seccode 三件套齐全。"""
    try:
        d = json.loads(body or "{}")
    except Exception:
        return None
    out = {k: str(d.get(k) or "") for k in ("challenge", "validate", "seccode")}
    return out if all(out.values()) else None


def geetest_link_expired(state, now=None):
    return (now or int(time.time())) > int(state.get("expires") or 0)


def start_geetest_link(e, cap):
    """起临时服务+pinggy 隧道，返回一次性链接；失败返回 ''（调用方跳过）。
    常驻零负担：只在遇极验时拉起，滑完/过期自关。"""
    import secrets, subprocess
    token = secrets.token_urlsafe(24)
    state = {"token": token, "gt": cap.get("gt", ""),
             "challenge": cap.get("challenge", ""), "game": e["game"],
             "player_id": str(e.get("player_id") or ""),
             "expires": int(time.time()) + GEETEST_TTL, "used": False}
    save_private(GEETEST_STATE, state)
    try:
        os.unlink(GEETEST_ADDR)
    except OSError:
        pass
    subprocess.Popen([sys.executable, os.path.abspath(__file__),
                      "geetest-serve"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    for _ in range(60):  # 等隧道地址，最多约30秒
        time.sleep(0.5)
        try:
            addr = open(GEETEST_ADDR, encoding="utf-8").read().strip()
        except OSError:
            addr = ""
        if addr:
            return f"{addr}/c/{token}"
    return ""


def cmd_geetest_serve():
    """临时页服务：绑 localhost、pinggy 隧道暴露，滑完回调签到后自关。"""
    import subprocess, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    state = load_json(GEETEST_STATE, {}) or {}
    if not state.get("token") or geetest_link_expired(state):
        return
    done = threading.Event()
    result_text = [""]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, text, ctype="text/plain; charset=utf-8"):
            b = text.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path == f"/c/{state['token']}" and \
                    not state.get("used") and not geetest_link_expired(state):
                self._send(200, geetest_page(state["gt"], state["challenge"],
                                             state["token"]),
                           "text/html; charset=utf-8")
            else:
                self._send(410, "链接已过期或已使用。")

        def do_POST(self):
            if self.path != f"/c/{state['token']}/result":
                return self._send(404, "not found")
            if state.get("used") or geetest_link_expired(state):
                return self._send(410, "链接已过期或已使用，今天签到跳过。")
            body = self.rfile.read(
                int(self.headers.get("Content-Length") or 0)).decode(
                    "utf-8", "replace")
            validate = parse_geetest_result(body)
            if not validate:
                return self._send(400, "验证结果不完整，再滑一次。")
            state["used"] = True  # 一次性，先作废再签到
            save_private(GEETEST_STATE, state)
            entry = next((x for x in load_registry()
                          if x.get("game") == state["game"] and
                          str(x.get("player_id")) == state["player_id"]), None)
            if not entry:
                result_text[0] = "找不到登记，今天签到跳过。"
            else:
                try:
                    st, det = signin_one(entry, state["game"], validate)
                except Exception as ex:
                    st, det = "failed", type(ex).__name__
                result_text[0] = ("签到成功啦，可以关掉页面了。"
                                  if st in ("success", "already")
                                  else f"签到结果：{st} {det}，如实报未签。")
                with open(WAKE_QUEUE, "a", encoding="utf-8") as f:
                    f.write(json.dumps(
                        {"type": "mys_signin_geetest_result",
                         "game": state["game"],
                         "uid_masked": mask(state["player_id"]),
                         "status": st, "text": result_text[0],
                         "at": int(time.time())}, ensure_ascii=False) + "\n")
            self._send(200, result_text[0])
            done.set()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # 复用现有 pinggy 隧道方式（代理命令与夺舍那套一致）
    proxy = os.path.join(BASE, "adapters", "onebot", "tunnel",
                         "connect_proxy.py")
    cmd = ["ssh", "-tt", "-p", "443", "-o", "StrictHostKeyChecking=no",
           "-o", "UserKnownHostsFile=/tmp/pinggy_known_hosts",
           "-o", "ServerAliveInterval=30", "-o", "ConnectTimeout=15"]
    if os.path.exists(proxy):
        cmd += ["-o", f"ProxyCommand=python3 {proxy} %h %p"]
    cmd += [f"-R0:127.0.0.1:{port}", "tcp@free.pinggy.io"]
    tunnel = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)

    def read_addr():
        for line in tunnel.stdout:
            m = re.search(r"tcp://[A-Za-z0-9.-]+:\d+", line)
            if m:
                with open(GEETEST_ADDR, "w", encoding="utf-8") as f:
                    f.write("http://" + m.group(0)[6:])
                return
    threading.Thread(target=read_addr, daemon=True).start()
    # 等滑完或过期；超时未滑当天跳过（如实报在调用方提醒文案里）
    done.wait(timeout=max(1, state["expires"] - int(time.time())))
    tunnel.terminate()
    srv.shutdown()
    for f in (GEETEST_ADDR,):
        try:
            os.unlink(f)
        except OSError:
            pass


def _sync_signin_games(reg):
    """签到扩绝区零/崩坏三后, 老登记里这两款 signin_enabled 还是
    False: 同一个人已开签到(任一款开)就把他有角色的绝区零/崩坏三
    条目一并打开, 不用重新登记/重新开关。整组都没开的不动(没开
    签到的人不替他开)。返回改了几条。"""
    groups = {}
    for e in reg:
        groups.setdefault(_identity_key(e), []).append(e)
    changed = 0
    for entries in groups.values():
        if not any(e.get("enabled", True) and e.get("signin_enabled")
                   for e in entries):
            continue
        for e in entries:
            if e.get("game") in BACKFILL_GAMES and e.get("enabled", True) \
                    and not e.get("signin_enabled"):
                e["signin_enabled"] = True
                changed += 1
    return changed


def cmd_signin(game=None):
    cfg = config()
    if not cfg.get("enabled"):
        print("[mys-signin] 总开关关，跳过")
        return
    pending = _pending_load()
    now = int(time.time())
    for key, item in list(pending.items()):
        if now - item.get("at", 0) > 7200:
            print(f"[mys-signin] 验证码超时放弃 {key}")
            del pending[key]
    save_private(PENDING, pending)
    interval = max(3, int(cfg.get("interval_secs") or 5))
    reg = load_registry()
    synced = _sync_signin_games(reg)
    if synced:
        save_private(REGISTRY, reg)
        print(f"[mys-signin] 绝区零/崩坏三签到随已开签到同步开启 {synced} 条")
    entries = [e for e in reg if e.get("enabled", True)
               and e.get("signin_enabled")
               and e.get("game") in SIGNIN_GAMES
               and (not game or e.get("game") == game)]
    for i, e in enumerate(entries):
        if i:
            time.sleep(interval)
        try:
            status, detail = signin_one(e, e["game"])
        except Exception as ex:
            status, detail = "failed", type(ex).__name__
        nick = e.get("game_nickname") or e.get("nickname") or ""
        print(f"{GAMES[e['game']]['name']} {nick} "
              f"...{str(e.get('player_id') or '')[-4:]}: {status} "
              f"{'' if status == 'captcha' else detail}".rstrip(), flush=True)
        if status == "captcha":
            cap = json.loads(detail or "{}")
            kind = captcha_kind(cap)
            to = e.get("email") or cfg.get("register_email")
            if kind == "image":
                img = _captcha_image_bytes(cap)
                code = ocr_captcha_image(img) if img else ""
                if code:  # 先本地识别，认对直接过不打扰人
                    st2, det2 = signin_one(e, e["game"], {
                        "challenge": cap.get("challenge", ""),
                        "validate": code, "seccode": code})
                    print(f"[mys-signin] 本地OCR识别后签到: {st2}", flush=True)
                    if st2 in ("success", "already"):
                        continue
                # 识别不到/失败：图片发登记邮箱，看图回字符
                key = f"{e['game']}:{e.get('player_id')}"
                pending[key] = {"at": now, "kind": "image",
                                "challenge": cap.get("challenge", "")}
                save_private(PENDING, pending)
                remind = _captcha_remind(cfg, e, "image")
                if to:
                    _smtp_reply(cfg, to, "签到验证码图片",
                                remind + "\n验证码图片在附件里，看图把字符"
                                "回复本邮件（只写字符就行），我这边继续签到。"
                                "\n2小时内没回复就放弃今天签到，如实报未签。",
                                attachment=(img, "captcha.png") if img else None)
                print("[mys-signin] 验证码图片已发登记邮箱，等待回字符",
                      flush=True)
            else:
                # 滑动/点选：临时链接页嵌极验，滑完自动回调继续签到；
                # 链接只发登记邮箱，群里只@提醒不带链接。开不起来才跳过。
                url = start_geetest_link(e, cap) if cap.get("gt") else ""
                if url:
                    remind = _captcha_remind(cfg, e, "geetest_link")
                    if to:
                        _smtp_reply(cfg, to, "签到滑动验证链接",
                                    remind + f"\n验证链接（一次性，30分钟过期）：{url}"
                                    "\n滑完自动继续签到，不用再提交；"
                                    "超时没滑就放弃今天签到，如实报未签。")
                    print("[mys-signin] 滑动验证链接已发登记邮箱",
                          flush=True)
                else:
                    remind = _captcha_remind(cfg, e, "geetest")
                    if to:
                        _smtp_reply(cfg, to, "签到验证码提醒", remind)
                    print("[mys-signin] 滑动验证链接没开起来，今天跳过已提醒",
                          flush=True)


def cmd_signin_toggle(platform, uid, raw_hash, on, game=None):
    reg = load_registry()
    mine = _mine(reg, platform, uid, raw_hash)
    if game:
        mine = [e for e in mine if e.get("game") == game]
    if not mine:
        print("你名下还没有米哈游登记，先邮箱登记 cookie 再开签到"
              "（原神/星铁/绝区零/崩坏三有角色的都签，没角色跳过）。")
        return
    for e in mine:
        e["signin_enabled"] = on
    save_private(REGISTRY, reg)
    print("米游社签到已" + ("开启，每天自动签；字符验证码先本地识别，识别不到把图片发你登记邮箱看图回字符，滑动验证码发一次性链接到登记邮箱，滑完自动继续签。" if on
                            else "关闭。"))


NOTE_PATHS = {
    "genshin": "/game_record/app/genshin/api/dailyNote",
    "starrail": "/game_record/app/hkrpg/api/note",
    # 绝区零不在 game_record/app/nap 下(404), 是 event/game_record_zzz
    "zzz": "/event/game_record_zzz/api/zzz/note",
    "bh3": "/game_record/app/honkai3rd/api/note",
}


def note_path(game, player_id, region):
    return (f"{NOTE_PATHS[game]}?role_id={player_id}&server={region}")


def format_note(game, d):
    """便签一行; 关键字段接口没给就返回 None(不展示不编数据),
    次要字段缺了只少那一段。"""
    d = d or {}
    def seg(label, cur, mx):
        return f"{label} {cur}/{mx}" if cur is not None and mx is not None else None
    if game == "genshin":
        main = seg("原神树脂", d.get("current_resin"), d.get("max_resin"))
        parts = [main, seg("每日委托", d.get("finished_task_num"),
                           d.get("total_task_num")),
                 seg("洞天宝钱", d.get("current_home_coin"),
                     d.get("max_home_coin")),
                 seg("探索派遣", d.get("current_expedition_num"),
                     d.get("max_expedition_num"))]
    elif game == "starrail":
        main = seg("星铁开拓力", d.get("current_stamina"),
                   d.get("max_stamina"))
        parts = [main, seg("每日实训", d.get("current_train_score"),
                           d.get("max_train_score")),
                 seg("模拟宇宙积分", d.get("current_rogue_score"),
                     d.get("max_rogue_score"))]
    elif game == "zzz":
        prog = (d.get("energy") or {}).get("progress") or {}
        main = seg("绝区零电量", prog.get("current"), prog.get("max"))
        vit = d.get("vitality") or {}
        parts = [main, seg("活跃度", vit.get("current"), vit.get("max"))]
    elif game == "bh3":
        main = seg("崩坏三体力", d.get("current_stamina"),
                   d.get("max_stamina"))
        parts = [main, seg("每日历练", d.get("current_train_score"),
                           d.get("max_train_score"))]
    else:
        return None
    if not main:
        return None
    return "，".join(x for x in parts if x)


def cmd_note(platform, uid, raw_hash, game=None):
    """私人便签：树脂/开拓力/电量/体力。只供私聊本人
    （dispatch 层拦群聊）；有登记(有角色)才查。"""
    mine = [e for e in _mine(load_registry(), platform, uid, raw_hash)
            if e.get("game") in NOTE_GAMES]
    if game:
        mine = [e for e in mine if e.get("game") == game]
    if not mine:
        print("你名下还没有米哈游登记，先邮箱登记 cookie"
              "（原神/星铁/绝区零/崩坏三有角色的都显示便签）。")
        return
    import mys_master
    for e in mine:
        cred = _entry_cred(e)
        state = mys_master.load(mys_master.STATE, {})
        path = note_path(e["game"], e["player_id"], e["region"])
        q = path.split("?", 1)[1]
        headers = mys_master.record_headers(cred, state, query=q)
        res = mys_master.http_json(
            f"https://api-takumi-record.mihoyo.com{path}", headers)
        if res.get("retcode") != 0:
            print(f"{GAMES[e['game']]['name']}便签查不了："
                  f"{res.get('message','')}")
            continue
        line = format_note(e["game"], res.get("data"))
        if line:
            print(line)
        else:
            print(f"{GAMES[e['game']]['name']}便签接口没返回"
                  "体力/电量数据，这次不展示。")


# ---------- 绑定码（群身份 <-> 邮箱登记） ----------
# QQ邮箱推测不到群身份（openid反查不了真QQ号）：群里/私聊发
# /自动兑换 绑定码 生成一次性码绑账号标识，登记邮件带码+群昵称+UID，
# 对上才绑，防绑错冒用。30分钟过期、用过作废。

def cmd_bindcode_gen(platform, uid, raw_hash, nickname, source_group):
    import secrets as _sec
    codes = load_json(BIND_CODES, {}) or {}
    now = int(time.time())
    codes = {k: v for k, v in codes.items() if v.get("exp", 0) > now}
    code = _sec.token_hex(3).upper()
    codes[hashlib.sha256(code.encode()).hexdigest()[:16]] = {
        "platform": platform, "uid": uid, "raw_hash": raw_hash,
        "nickname": nickname, "source_group": source_group,
        "exp": now + 1800, "used": False}
    save_private(BIND_CODES, codes)
    cfg = config()
    mail = effective_register_email(cfg)
    kw = cfg.get("subject_keyword") or "自动兑换登记"
    mail_line = (f"把 cookie 发邮件到 {mail}，主题「{kw}」，"
                 if mail else
                 "邮箱登记还没配好（主人跑 mys_redeem.py check-mail "
                 "自检），先私信带这个码发 cookie，")
    print(f"绑定码 {code}（{nickname or '你'}专用、勿转发、30分钟过期作废）\n"
          f"{mail_line}"
          f"正文写绑定码 {code} 和 cookie 就行，一套 cookie 有角色的都登记"
          "（原神/星铁/绝区零/崩坏三四款正式，没角色的跳过）；"
          "过期/已用会拒绝。也可以私信带这个码发 cookie"
          "（私聊平台可见，邮箱最推荐）。群里千万别发 cookie，发了作废。")


def _consume_bind_code(code, nickname=""):
    """校验并消费绑定码。返回 (identity_dict|None, 错误说明)。"""
    codes = load_json(BIND_CODES, {}) or {}
    h = hashlib.sha256(str(code).strip().upper().encode()).hexdigest()[:16]
    item = codes.get(h)
    if not item:
        return None, "绑定码不对（没生成过或已作废），重新发 /自动兑换 绑定码 生成。"
    if item.get("used"):
        return None, "绑定码已用过，作废。重新发 /自动兑换 绑定码 生成新码。"
    if item.get("exp", 0) <= int(time.time()):
        return None, "绑定码已过期作废，重新发 /自动兑换 绑定码 生成新码。"
    if nickname and item.get("nickname") and nickname != item["nickname"]:
        return None, "绑定码和群昵称对不上，防绑错冒用，未登记。"
    item["used"] = True
    codes[h] = item
    save_private(BIND_CODES, codes)
    return item, ""


def cmd_register_dm():
    """私聊 cookie 登记（stdin JSON，cookie 不进 argv）：带绑定码校验，
    码须是发送者本人生成的。"""
    req = json.load(sys.stdin)
    parsed = parse_registration(req.get("subject", ""), req.get("body", ""))
    if parsed is None:
        print("没解析出 cookie，未登记。格式：/自动兑换 绑定码 XXX "
              "cookie_token=...（私聊平台可见，推荐邮箱登记）")
        return
    if not parsed.get("bind_code"):
        print("私聊登记要带绑定码：先发 /自动兑换 绑定码 生成，再带码发 cookie。")
        return
    # 先核对码是不是本人生成的再消费，防冒用把别人的码烧掉
    codes = load_json(BIND_CODES, {}) or {}
    h = hashlib.sha256(
        parsed["bind_code"].upper().encode()).hexdigest()[:16]
    peek = codes.get(h) or {}
    if peek and peek.get("raw_hash") != req.get("raw_hash") and \
            peek.get("uid") != req.get("uid"):
        print("绑定码不是你生成的，防冒用，未登记。")
        return
    ident, err = _consume_bind_code(parsed["bind_code"],
                                    parsed.get("nickname", ""))
    if ident is None:
        print(err)
        return
    parsed["identity"] = ident
    parsed["bind_code"] = ""
    ok, note = register_entry(parsed, req.get("email", ""), source="dm")
    print(note)


def cmd_check_mail(online=False):
    """邮箱配置自洽自检。离线查配置对不对得上；--online 再真登录
    IMAP（只读选收件箱）+ SMTP（只登录不发信）验授权码能不能用。
    输出只露脱敏邮箱，绝不打印授权码。返回退出码。"""
    cfg = config()
    st = mail_config_status(cfg)
    imap, user, auth, _ = _mail_creds_detail(cfg)
    print(f"配置文件：{CONFIG}")
    print(f"总开关 enabled：{'开' if cfg.get('enabled') else '关'}")
    print(f"扫信账号：{mask_email(user) if user else '未配'}"
          f"（{imap.get('host', 'imap.qq.com')}:"
          f"{imap.get('port', 993)}）")
    print(f"授权码：{'已配' if auth else '未配'}")
    shown = str(cfg.get("register_email") or "").strip()
    print("展示邮箱 register_email："
          + (mask_email(shown) if shown else "留空（自动跟随扫信账号）"))
    for path in (CONFIG, _resolve_cfg_path(imap["config_file"])
                 if imap.get("config_file") else ""):
        if path and os.path.exists(path):
            mode = os.stat(path).st_mode & 0o777
            if mode & 0o077:
                st["warnings"].append(
                    f"{path} 权限 {oct(mode)} 太宽，建议 chmod 600")
    for prob in st["problems"]:
        print(f"✗ {prob}")
    for warn in st["warnings"]:
        print(f"△ {warn}")
    if st["ok"]:
        print(f"✓ 配置自洽，展示给群友的登记邮箱就是扫信账号 "
              f"{mask_email(st['display_email'])}")
    if online:
        if not user or not auth:
            print("✗ 没账号/授权码，跳过在线登录验证")
            return 1
        try:
            m = _TunnelIMAP(imap.get("host", "imap.qq.com"),
                            int(imap.get("port", 993)),
                            ssl_context=ssl.create_default_context(),
                            timeout=30)
            try:
                m.login(user, auth)
                try:
                    m._simple_command(
                        "ID", '("name" "ruimiao-mys-redeem" '
                              '"version" "1.0" "vendor" "local")')
                    m._untagged_response("OK", [None], "ID")
                except Exception:
                    pass
                typ, _ = m.select("INBOX", readonly=True)
                print(f"{'✓' if typ == 'OK' else '✗'} IMAP 登录"
                      f"{'成功、收件箱可读' if typ == 'OK' else '后选收件箱失败'}")
                if typ != "OK":
                    return 1
            finally:
                try:
                    m.logout()
                except Exception:
                    pass
        except Exception as e:
            print(f"✗ IMAP 登录失败（{type(e).__name__}）：查授权码"
                  "是不是邮箱服务商给的 IMAP 授权码、服务有没有开")
            return 1
        if cfg.get("smtp_reply", True):
            host = (cfg.get("smtp") or {}).get("host", "smtp.qq.com")
            port = int((cfg.get("smtp") or {}).get("port", 465))
            try:
                with _TunnelSMTP(host, port, timeout=30,
                                 context=ssl.create_default_context()) as sm:
                    sm.login(user, auth)
                print("✓ SMTP 登录成功（只登录没发信），回信能发")
            except Exception as e:
                print(f"✗ SMTP 登录失败（{type(e).__name__}）："
                      "登记能扫但回不了信，查 smtp 主机/端口/授权码")
                return 1
    return 0 if st["ok"] else 1


def cmd_selftest():
    assert parse_cookie("x; cookie_token=abc; ltuid=123; y") == {
        "cookie_token": "abc", "ltuid": "123"}
    p = parse_registration("自动兑换登记 原神",
                           "绑定码 ABC123\ncookie_token=tok; ltuid=1")
    assert p and p["games"] == ["genshin"] and p["bind_code"] == "ABC123"
    p = parse_registration("自动兑换登记",
                           "绑定码 ABC123\ncookie_token=tok; ltuid=1")
    # 不带游戏名: 四款全兼顾, 有角色才登记
    assert p and p["games"] == ["genshin", "starrail", "zzz", "bh3"], p
    assert p["explicit_games"] == []
    for subj, want in (("自动兑换登记 绝区零", ["zzz"]),
                       ("自动兑换登记 崩坏三", ["bh3"]),
                       ("自动兑换登记 崩三", ["bh3"]),
                       ("自动兑换登记 崩坏星穹铁道", ["starrail"])):
        q = parse_registration(subj, "绑定码 ABC123\ncookie_token=tok")
        assert q and q["games"] == want, (subj, q)
    assert parse_registration("hi", "no cookie") is None
    # 一套 cookie 双登记：临时登记表+假查角色，不碰真实数据/网络
    import tempfile
    global REGISTRY, BIND_CODES, fetch_roles
    _reg, _bind, _fetch = REGISTRY, BIND_CODES, fetch_roles
    try:
        with tempfile.TemporaryDirectory() as td:
            REGISTRY = os.path.join(td, "reg.json")
            BIND_CODES = os.path.join(td, "bind.json")
            _uids = {"genshin": "100000001", "starrail": "100000002",
                     "zzz": "100000003", "bh3": "100000004"}
            fetch_roles = lambda cred, game: (0, [{
                "uid": _uids[game], "nickname": "测试",
                "region": "cn_gf01"}])
            p = {**p, "bind_code": "", "signin": True}
            ok, note = register_entry(p, "a@example.com")
            assert ok and "原神" in note and "星铁" in note, note
            assert "绝区零" in note and "崩坏三" in note, note
            assert "预留" not in note, note
            assert [e["game"] for e in load_registry()] == \
                ["genshin", "starrail", "zzz", "bh3"]
            # 四款齐平签到: 开了签到, 有角色的四款都开
            assert [e["signin_enabled"] for e in load_registry()] == \
                [True, True, True, True]
            fetch_roles = lambda cred, game: (
                (0, [{"uid": "100000001", "nickname": "测试",
                      "region": "cn_gf01"}])
                if game == "genshin" else (-100, []))
            ok, note = register_entry(p, "b@example.com")
            assert ok and "星铁没查到角色" in note, note
            # 没点名的绝区零/崩坏三没角色不报, 免得像登记失败
            assert "绝区零没查到" not in note and "崩坏三没查到" not in note, note
            # 正式化前登记的人兑绝区零前自动补登记, 不用重登记
            fetch_roles = lambda cred, game: (0, [{
                "uid": "100000003", "nickname": "测试",
                "region": "cn_gf01"}])
            save_private(REGISTRY, [{
                "game": "genshin", "player_id": "100000001",
                "region": "cn_gf01", "game_nickname": "测试",
                "nickname": "测试", "cookie": {"cookie_token": "tok"},
                "enabled": True, "email_hash": "abc",
                "signin_enabled": True,
                "identities": [], "source_group": "qq:1"}])
            assert backfill_reserved("zzz") == 1
            # 补登记继承已开的签到, 不用重开
            assert load_registry()[1]["signin_enabled"] is True
            assert backfill_reserved("zzz") == 0  # 已补不重复
            assert backfill_reserved("genshin") == 0  # 原铁不走补登记
            assert [e["game"] for e in load_registry()] == ["genshin", "zzz"]
            fetch_roles = lambda cred, game: (-100, [])
            # 明确点名绝区零却没角色要报
            q = parse_registration("自动兑换登记 绝区零",
                                   "cookie_token=tok; ltuid=1")
            ok, note = register_entry(q, "c@example.com")
            assert not ok and "查不到角色" in note, note
            # 邮箱自洽：展示邮箱自动跟随扫信账号，对不上就不展示
            os.environ["MYS_TEST_AUTH"] = "test-auth"
            good = {"enabled": True, "register_email": "",
                    "imap": {"user": "x@example.com",
                             "auth_code_env": "MYS_TEST_AUTH"}}
            assert mail_config_status(good)["ok"]
            assert effective_register_email(good) == "x@example.com"
            assert "不用写" not in register_help(good)
            assert "主题写「自动兑换登记」" in register_help(good)
            assert "x@example.com" in register_help(good)
            assert "四款正式兑换" in register_help(good)
            assert "预留" not in register_help(good)
            # 手填了个没人扫的普通邮箱：不展示、校验报错
            bad = {**good, "register_email": "other@example.com"}
            assert not mail_config_status(bad)["ok"]
            assert effective_register_email(bad) == ""
            assert "other@example.com" not in register_help(bad)
            assert "x@example.com" not in register_help(bad)
            # 没配扫信账号/总开关关：同样不展示邮箱
            assert effective_register_email(
                {"enabled": True, "register_email": "x@example.com"}) == ""
            assert effective_register_email(
                {**good, "enabled": False}) == ""
            del os.environ["MYS_TEST_AUTH"]
    finally:
        REGISTRY, BIND_CODES, fetch_roles = _reg, _bind, _fetch
    assert classify(0, "OK")[0] == "success"
    assert classify(-100, "登录状态失效")[0] == "login_expired"
    assert classify(-1071, "验证码")[0] == "risk"
    assert mask("123456789") == "****6789"
    assert captcha_kind({"gt": "x", "challenge": "y"}) == "geetest"
    assert captcha_kind({"image_b64": "AA=="}) == "image"
    assert captcha_kind({}) == "unknown"
    try:
        from PIL import Image, ImageDraw, ImageFont
        import io as _io
        im = Image.new("RGB", (320, 100), "white")
        d = ImageDraw.Draw(im)
        f = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 56)
        d.text((30, 20), "Ab3K9", font=f, fill="black")
        buf = _io.BytesIO(); im.save(buf, "PNG")
        got = ocr_captcha_image(buf.getvalue())
        assert got == "Ab3K9", f"ocr got {got!r}"
    except ImportError:
        pass
    page = geetest_page("gt123", "ch456", "tok789")
    assert "gt123" in page and "ch456" in page and "tok789" in page and "/result" in page
    assert "static.geetest.com" in page
    assert parse_geetest_result(
        '{"challenge":"a","validate":"b","seccode":"c"}') == {
        "challenge": "a", "validate": "b", "seccode": "c"}
    assert parse_geetest_result('{"challenge":"a"}') is None
    assert parse_geetest_result("junk") is None
    assert geetest_link_expired({"expires": 100}, now=101)
    assert not geetest_link_expired({"expires": 100}, now=99)
    # --- 签到/便签扩绝区零+崩坏三(假响应, 不碰网络/真实 cookie) ---
    assert GAMES["zzz"]["act_id"] == "e202406242138391"
    assert GAMES["zzz"]["signgame"] == "zzz"
    assert GAMES["bh3"]["act_id"] == "e202306201626331"
    assert set(SIGNIN_GAMES) == set(NOTE_GAMES) == set(GAMES)
    global http_json
    _http = http_json
    calls = []
    try:
        def fake_http(url, headers, body=None, timeout=20):
            calls.append((url, headers, body))
            if "/info?" in url:
                return {"retcode": 0, "data": {"is_sign": False,
                                               "first_bind": False,
                                               "total_sign_day": 3}}
            return {"retcode": 0, "data": {"success": 0}}
        http_json = fake_http
        entry = {"game": "zzz", "player_id": "100000003",
                 "region": "prod_gf_cn", "cookie": {"cookie_token": "tok"}}
        st, _ = signin_one(entry, "zzz")
        assert st == "success", st
        assert calls[0][0].startswith(
            "https://act-nap-api.mihoyo.com/event/luna/zzz/info?")
        assert "act_id=e202406242138391" in calls[0][0]
        assert calls[0][1]["x-rpc-signgame"] == "zzz"
        assert calls[1][0].startswith(
            "https://act-nap-api.mihoyo.com/event/luna/zzz/sign")
        assert json.loads(calls[1][2])["act_id"] == "e202406242138391"
        assert "tok" not in calls[0][0] and "tok" not in (calls[1][2] or "")
        # 崩坏三已签: info is_sign 直接 already, 不发 sign
        calls.clear()
        http_json = lambda url, headers, body=None, timeout=20: (
            calls.append((url, headers, body)) or
            {"retcode": 0, "data": {"is_sign": True, "total_sign_day": 5}})
        bh3_entry = {**entry, "game": "bh3", "region": "android01"}
        st, det = signin_one(bh3_entry, "bh3")
        assert st == "already" and "5" in det and len(calls) == 1, (st, det)
        assert calls[0][0].startswith(
            "https://api-takumi.mihoyo.com/event/luna/info?")
        assert "act_id=e202306201626331" in calls[0][0]
        assert calls[0][1]["x-rpc-signgame"] == "bh3"
        # 崩坏三验证码: 同现有口径回 captcha 带 gt/challenge
        def fake_captcha(url, headers, body=None, timeout=20):
            if "/info?" in url:
                return {"retcode": 0, "data": {"is_sign": False}}
            return {"retcode": 1034, "message": "验证码",
                    "data": {"success": 1, "gt": "gtx", "challenge": "chx"}}
        http_json = fake_captcha
        st, det = signin_one(bh3_entry, "bh3")
        assert st == "captcha" and json.loads(det)["gt"] == "gtx", (st, det)
        assert captcha_kind(json.loads(det)) == "geetest"
        # 首次绑定: 如实报手动签一次, 不硬签
        http_json = lambda url, headers, body=None, timeout=20: {
            "retcode": 0, "data": {"first_bind": True, "is_sign": False}}
        st, det = signin_one(entry, "zzz")
        assert st == "failed" and "手动签到" in det, (st, det)
    finally:
        http_json = _http
    # 老登记同步: 已开签到的人绝区零/崩坏三一并开, 没开的不替开
    reg = [{"game": "genshin", "player_id": "1", "enabled": True,
            "signin_enabled": True, "email_hash": "a", "identities": []},
           {"game": "zzz", "player_id": "3", "enabled": True,
            "signin_enabled": False, "email_hash": "a", "identities": []},
           {"game": "bh3", "player_id": "4", "enabled": True,
            "signin_enabled": False, "email_hash": "a", "identities": []},
           {"game": "zzz", "player_id": "5", "enabled": True,
            "signin_enabled": False, "email_hash": "b", "identities": []}]
    assert _sync_signin_games(reg) == 2
    assert [e["signin_enabled"] for e in reg] == [True, True, True, False]
    assert _sync_signin_games(reg) == 0  # 幂等
    # 便签路径与展示/缺失
    assert note_path("zzz", "100000003", "prod_gf_cn") == \
        "/event/game_record_zzz/api/zzz/note?role_id=100000003&server=prod_gf_cn"
    assert note_path("bh3", "100000004", "android01") == \
        "/game_record/app/honkai3rd/api/note?role_id=100000004&server=android01"
    assert format_note("zzz", {"energy": {"progress": {"current": 123,
        "max": 240}}, "vitality": {"current": 400, "max": 400}}) == \
        "绝区零电量 123/240，活跃度 400/400"
    assert format_note("zzz", {"energy": {"progress": {"current": 0,
        "max": 240}}}) == "绝区零电量 0/240"  # 0 是真数据, 次要段缺了只少一段
    assert format_note("zzz", {"vitality": {"current": 1, "max": 400}}) is None
    assert format_note("zzz", {}) is None and format_note("zzz", None) is None
    assert format_note("bh3", {"current_stamina": 88, "max_stamina": 200,
        "current_train_score": 500, "max_train_score": 500}) == \
        "崩坏三体力 88/200，每日历练 500/500"
    assert format_note("bh3", {"current_train_score": 1}) is None
    assert format_note("genshin", {"current_resin": 10, "max_resin": 200}) == \
        "原神树脂 10/200"
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("redeem")
    r.add_argument("--game", required=True, choices=list(GAMES))
    r.add_argument("--code", required=True)
    sub.add_parser("scan-mail")
    cm = sub.add_parser("check-mail")
    cm.add_argument("--online", action="store_true")
    for name in ("status", "unregister"):
        s = sub.add_parser(name)
        s.add_argument("--platform", default="qq")
        s.add_argument("--uid", default="")
        s.add_argument("--raw-hash", default="")
        if name == "unregister":
            s.add_argument("--game", choices=list(GAMES))
        if name == "status":
            s.add_argument("--brief", action="store_true")
    b = sub.add_parser("bind")
    b.add_argument("--platform", default="qq")
    b.add_argument("--uid", default="")
    b.add_argument("--raw-hash", default="")
    b.add_argument("--nickname", default="")
    b.add_argument("--source-group", default="")
    b.add_argument("--claim", required=True)
    si = sub.add_parser("signin")
    si.add_argument("--game", choices=list(GAMES))
    for name in ("signin-on", "signin-off", "note"):
        s2 = sub.add_parser(name)
        s2.add_argument("--platform", default="qq")
        s2.add_argument("--uid", default="")
        s2.add_argument("--raw-hash", default="")
        s2.add_argument("--game", choices=list(GAMES))
    bg = sub.add_parser("bindcode-gen")
    bg.add_argument("--platform", default="qq")
    bg.add_argument("--uid", default="")
    bg.add_argument("--raw-hash", default="")
    bg.add_argument("--nickname", default="")
    bg.add_argument("--source-group", default="")
    sub.add_parser("register-dm")
    sub.add_parser("enable-owner")
    sub.add_parser("check")
    sub.add_parser("geetest-serve")
    sub.add_parser("selftest")
    a = ap.parse_args()
    if a.cmd == "redeem":
        cmd_redeem(a.game, a.code)
    elif a.cmd == "scan-mail":
        cmd_scan_mail()
    elif a.cmd == "check-mail":
        raise SystemExit(cmd_check_mail(online=a.online))
    elif a.cmd == "status":
        cmd_status(a.platform, a.uid, a.raw_hash, brief=getattr(a, "brief", False))
    elif a.cmd == "unregister":
        cmd_unregister(a.platform, a.uid, a.raw_hash, a.game)
    elif a.cmd == "bind":
        cmd_bind(a.platform, a.uid, a.raw_hash, a.nickname,
                 a.source_group, a.claim)
    elif a.cmd == "signin":
        cmd_signin(a.game)
    elif a.cmd in ("signin-on", "signin-off"):
        cmd_signin_toggle(a.platform, a.uid, a.raw_hash,
                          a.cmd == "signin-on", a.game)
    elif a.cmd == "note":
        cmd_note(a.platform, a.uid, a.raw_hash, a.game)
    elif a.cmd == "bindcode-gen":
        cmd_bindcode_gen(a.platform, a.uid, a.raw_hash, a.nickname,
                         a.source_group)
    elif a.cmd == "register-dm":
        cmd_register_dm()
    elif a.cmd == "enable-owner":
        cmd_enable_owner()
    elif a.cmd == "check":
        cmd_check()
    elif a.cmd == "geetest-serve":
        cmd_geetest_serve()
    elif a.cmd == "selftest":
        cmd_selftest()


if __name__ == "__main__":
    main()
