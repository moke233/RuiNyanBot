#!/usr/bin/env python3
"""QQ 官方机器人适配器（完整版：webhook / WebSocket 网关双收事件）。

流程：收事件 -> 批准群白名单过滤 -> @ 占位符改昵称显示 -> 只转发
/、# 指令或关键词 -> 调核心 core/ruimiao_plugin.py -> 被动回复
（msg_id + msg_seq 去重）/ 主动发言 / 发图回复。

两种收事件方式（config.json 的 mode 选）：
  webhook    纯标准库起 HTTP 服务，等开放平台回调（需公网 HTTPS）。
             回调地址校验（op=13）与事件签名都按官方口径做 Ed25519
             （种子 = app_secret 重复填充/截断到 32 字节），本文件
             内置纯 Python 实现，不装包。
  websocket  连官方网关（GET /gateway/bot 拿地址，Identify/心跳/
             Resume 都处理），不需要公网地址；依赖 websockets 库，
             缺失时如实报错并提示安装，不假装能跑。

发送能力：
  - 群被动回复：POST /v2/groups/{group_openid}/messages，带 msg_id
    与递增 msg_seq（同 msg_id+msg_seq 重复会被平台拒，正好去重）。
  - 群发图回复（send-group-image-reply 等价）：先 POST .../files
    上传媒体拿 file_info，再 msg_type=7 带 media 发出，仍带
    msg_id+msg_seq；等待提示先发掉队列条目后也能这样发图。
  - 私聊（C2C）回复：/v2/users/{openid}/messages、.../files。
  - 主动发言：同群消息接口不带 msg_id（需群主在机器人资料卡开启
    主动发言权限且受频次限制；被拒时如实报错，不反复试）。
  - 撤回自己发的消息：DELETE 同路径 /messages/{message_id}
    （官方限约 2 分钟内；投递日志里记了 message_id 可查）。

投递不重不丢：每次发送结果记 delivery_log（JSONL，含 message_id）；
发送异常分两类——平台明确回了错误（确认没送达）才可重试；网络超时
等结果不明的不盲目重发，先查日志/停泊记录，确认没送达再发。

慢任务等待提示：异步指令（ASYNC_COMMANDS）先发等待提示再做；
不能/不确定能主动发言的群，提示多一句回复窗口说明（见
wait_hint_text），不写夸张时长。

B站链接：自动解析默认关闭（bilibili_auto_parse=false），只有显式
/B站解析 链接 才解析；解析失败必须回失败说明，不许只发等待提示
没下文；按群开关由主人/管理员用 /B站解析 开/关/状态 控制
（开关状态存 bilibili_switch_file）。本适配器只做开关与触发判断，
真正的解析由核心/上层实现，未接时回明确说明而不是装成功。

引用/附件：QQ 官方群事件的引用正文在 msg_elements 的
message_type=103 元素里、ref_msg_idx 在 message_scene.ext（没有
message_reference.content 这种字段）。适配器解析出
quoted_text/quoted_name/has_quote/quoted_ref_idx 连同 attachments
透传给核心（RUIMIAO_CONTEXT）；上层拼给大脑时把
「[引用 某人：原文]」放在本条问题前面先认引用再答，has_quote
为真但 quoted_text 为空时明说看不到被引原文、不装懂。秒回指令
不依赖它。

用法：cp config.example.json config.json 填好后
  python3 forward_qq_official.py            # 按 mode 启动
  python3 forward_qq_official.py --selftest # 离线自测（不连平台）
官方文档：https://bot.q.qq.com/wiki/ 字段以最新文档为准。
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.normpath(os.path.join(HERE, "..", "..", "core", "ruimiao_plugin.py"))
API_BASE = "https://api.sgroup.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"

# 异步指令：受理后在后台慢慢做（唱歌/生图/朗读等），桥接层已处理，
# 不触发「这个功能刚才没响应」类超时误报；等待/超时逻辑查这张表。
ASYNC_COMMANDS = ("说", "说话", "语音回", "唱歌", "编曲", "唱歌编曲", "音效", "环境音", "转文字", "字幕", "压缩视频",
                  "生图", "生视频", "画图", "改图", "面板", "深渊",
                  "speak", "sing", "arrange", "sfx", "ambience", "transcribe", "subtitle", "compress-video", "歌う", "編曲", "効果音", "環境音", "文字起こし", "字幕作成", "動画圧縮")
BILIBILI_LINK_RE = re.compile(r"(bilibili\.com|b23\.tv|BV[0-9A-Za-z]{10})", re.I)

DEFAULTS = {
    "app_id": "", "app_secret": "",
    "mode": "webhook",               # webhook | websocket
    "listen_host": "127.0.0.1", "listen_port": 5703,
    "core_path": "",
    "keywords": ["运势", "签到", "菜单", "海龟汤", "抽卡"],
    "group_whitelist": [],           # 批准群 group_openid；空=全部（仅测试，生产必填）
    "private_whitelist": [],         # 批准私聊 openid；空=全部
    "bot_openid": "",                # 机器人自己的 openid（@ 替换时删掉自己）
    "nickname_map": {},              # openid -> 昵称（@ 占位符改昵称显示）
    "proactive_groups": [],          # 已确认能主动发言的群 group_openid
    "admin_ids": [],                 # 主人/管理员 openid（/B站解析 开关等）
    "bilibili_auto_parse": False,    # B站链接自动解析，默认关闭
    "bilibili_switch_file": "bilibili_switches.json",
    "delivery_log": "delivery_log.jsonl",
    "intents": 1 << 25,              # GROUP_AND_C2C_EVENT
}


def load_cfg(path=None):
    cfg = dict(DEFAULTS)
    p = path or os.path.join(HERE, "config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["app_id"] = os.environ.get("QQ_BOT_APP_ID") or cfg["app_id"]
    cfg["app_secret"] = os.environ.get("QQ_BOT_APP_SECRET") or cfg["app_secret"]
    return cfg


# ---------------------------------------------------------------- 纯逻辑
def command_head(text):
    t = (text or "").strip().replace("／", "/")
    if t[:1] in ("/", "#"):
        t = t[1:].strip()
    return t.split()[0] if t.split() else ""


def is_async_command(text):
    head = command_head(text)
    return any(head == c or head.startswith(c) for c in ASYNC_COMMANDS)


# 明显要机器人做事没@也要接：发 MIDI/mp3 等音乐文件+唱歌相关话、或
# 「发工程/伴奏也发/唱这个/帮我找歌」入队转发；普通闲聊/分享歌曲/
# 自述「我来找一个」/@别人做事不接。完整版桥另有 45 秒 ambient
# 冷却攒批与「刚聊过唱歌才接单独文件」的上下文判定，这里是精简版。
_MUSIC_FILE_RE = re.compile(
    r"\.(mid|midi|mp3|wav|flac|m4a|ogg|opus|aac|ustx|ust|vsqx|vpr|vprx|svp|s5p|ccs|ccst|ds|musicxml|mxl|acep)$", re.I)


def task_trigger(text, attachments=None):
    t = (text or "").strip()
    if re.match(r"@[^\s@]{1,20}\s", t):
        return None
    atts = attachments or []
    music = any(_MUSIC_FILE_RE.search(a.get("filename") or "")
                or str(a.get("content_type") or "").lower().startswith("audio/")
                or "midi" in str(a.get("content_type") or "").lower()
                for a in atts if isinstance(a, dict))
    if music:
        if re.search(r"(照着|唱|扒谱|扒一下|原曲|伴奏|工程|精准|识别|轨道"
                     r"|mainline|主旋律|试试|能唱|会唱|不会|没救|来一首|处理)", t, re.I):
            return "task-sing-file"
        return None
    if not t or len(t) > 80 or re.match(r"我(来|去|要|想|自己)", t):
        return None
    if re.match(r"(把)?(工程文件|工程|伴奏|音频文件|音频|干声|混音|MIDI|mid)"
                r"(也)?(发|发一下|发来|发出来|给我|出来)?[。！!~～]*$", t, re.I) \
            or re.match(r"(发|发下|发一下)(工程文件|工程|伴奏|音频文件|音频|干声|混音)"
                        r"[。！!~～]*$", t):
        return "task-file-request"
    if re.search(r"(照着(这个|它|原曲|上面)?唱|唱(这个|这首|一下这个|出来)"
                 r"|把这个唱|扒谱|扒(一下|个)谱|^(来一首|唱一首|唱首))", t):
        return "task-sing"
    if re.match(r"(帮我|帮忙|能不能|能帮|你|找(一首|个)?歌|搜(一首|个)?歌)", t) \
            and re.match(r"(帮我|帮忙|能不能|能帮|你)?(找|搜)(一首|个|一下|下)?"
                         r"[^，。]{0,16}(歌|MIDI|mid|谱子|伴奏)", t, re.I):
        return "task-sing"
    return None


def should_forward(text, cfg, attachments=None):
    t = (text or "").strip()
    if t[:1] in ("/", "#"):
        return True
    if task_trigger(t, attachments):
        return True
    if not t:
        return False
    return command_head(t) in cfg.get("keywords", [])


def replace_mentions(content, self_openid="", nickname_map=None, mentions=None):
    """<@openid> 改昵称显示：自己的删掉，已知换 @昵称，未知 @某人。"""
    nickname_map = dict(nickname_map or {})
    for m in mentions or []:
        oid = str(m.get("member_openid") or m.get("id") or "")
        nick = m.get("username") or m.get("nickname") or m.get("nick")
        if oid and nick:
            nickname_map.setdefault(oid, nick)

    def sub(mo):
        oid = mo.group(1)
        if self_openid and oid == str(self_openid):
            return ""
        nick = nickname_map.get(oid)
        return f"@{nick} " if nick else "@某人 "

    out = re.sub(r"<@!?([A-Za-z0-9_-]+)>", sub, content or "")
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def at_tag(openid):
    """发送时 @ 某人用的 markdown 标签（msg_type=2 时可用）。"""
    return f'<qqbot-at-user id="{openid}" />'


def wait_hint_text(can_proactive):
    """慢任务等待提示。can_proactive True=已确认能主动发言；
    False/None=不能或不确定，多一句回复窗口说明。"""
    base = "收到啦，这个要花一点时间，做好了马上发出来，稍等一下哦。"
    if can_proactive:
        return base
    return base + "要是等太久还没发出来就是回复窗口过了，再 @ 我一下就行。"


# 出站确定性拦截: 上层/AI 手写等待提示可能照模板误带窗口句进能主动
# 发言的群 (只靠提示词口径拦不住)。send_group_text 发送前统一剥掉
# 模板句; 不能/不确定能主动发言的群保留。只命中模板句式 (等太久/
# 超时 + 回复窗口 + 再@), 讨论机制本身的正常句子不动。
WAIT_WINDOW_NOTE_RE = re.compile(
    r"[^。！？\n]*(?:等太久|超過一小時|超过一小时|1時間たっても|"
    r"after an hour)[^。！？\n]*(?:回复窗口|回覆窗口|返信期限|"
    r"reply window)[^。！？\n]*(?:再\s*@|もう一度@|@ me again)"
    r"[^。！？\n]*[。！？]?", re.I)


def strip_wait_window_note(text, can_proactive):
    """已确认能主动发言的群剥掉回复窗口模板句, 其余原样。"""
    t = str(text or "")
    if not t or not can_proactive:
        return t
    out = WAIT_WINDOW_NOTE_RE.sub("", t)
    out = re.sub(r"[ \t]+\n", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def contains_bilibili_link(text):
    return bool(BILIBILI_LINK_RE.search(text or ""))


def bilibili_action(text, group_id, cfg, switches, user_id):
    """返回 (action, reply)：None 不相关 / parse 显式解析 / auto 自动
    解析 / switch_on|switch_off|status / denied 无权限。"""
    if command_head(text) == "B站解析":
        arg = (text or "").strip().lstrip("/#").strip()[len("B站解析"):].strip()
        if arg in ("开", "关", "状态"):
            if str(user_id) not in [str(a) for a in cfg.get("admin_ids", [])]:
                return "denied", "这个开关只有主人/管理员能改哦。"
            if arg == "状态":
                on = switches.get(str(group_id), bool(cfg.get("bilibili_auto_parse")))
                return "status", f"本群 B站链接自动解析：{'开' if on else '关'}（默认关）。"
            switches[str(group_id)] = arg == "开"
            return ("switch_on" if arg == "开" else "switch_off"), \
                f"本群 B站链接自动解析已{'开启' if arg == '开' else '关闭'}。"
        return "parse", None
    if contains_bilibili_link(text):
        on = switches.get(str(group_id), bool(cfg.get("bilibili_auto_parse")))
        if on:
            return "auto", None
    return None, None


class MsgSeqAllocator:
    """被动回复 msg_seq：同一 msg_id 多次回复递增，防去重误杀。"""

    def __init__(self):
        self._seq = {}
        self._lock = threading.Lock()

    def next(self, msg_id):
        with self._lock:
            n = self._seq.get(str(msg_id), 0) + 1
            self._seq[str(msg_id)] = n
            if len(self._seq) > 5000:
                for k in list(self._seq)[:-1000]:
                    del self._seq[k]
            return n


class DeliveryLog:
    """投递记录（JSONL）：记 message_id 与结果，供撤重复/核查送达。"""

    def __init__(self, path):
        self.path = path if os.path.isabs(path) else os.path.join(HERE, path)
        self._lock = threading.Lock()

    def record(self, **kw):
        kw.setdefault("ts", int(time.time()))
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(kw, ensure_ascii=False) + "\n")
            except OSError as e:
                print("投递日志写失败：", e, file=sys.stderr)

    def seen(self, dedup_key):
        if not os.path.exists(self.path):
            return False
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("dedup_key") == dedup_key and d.get("status") == "sent":
                    return True
        return False


def classify_send_error(exc):
    """'not_delivered' 平台明确拒绝可重试；'unknown' 结果不明不盲发。"""
    return "not_delivered" if isinstance(exc, urllib.error.HTTPError) else "unknown"


# ------------------------------------------------- Ed25519（纯 Python）
_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _ed_xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = x * _I % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_B = (_ed_xrecover(_BY), _BY)


def _ed_add(Pt, Qt):
    x1, y1 = Pt
    x2, y2 = Qt
    t = _D * x1 * x2 * y1 * y2 % _P
    return ((x1 * y2 + x2 * y1) * pow(1 + t, _P - 2, _P) % _P,
            (y1 * y2 + x1 * x2) * pow(1 - t, _P - 2, _P) % _P)


def _ed_mul(Pt, e):
    if e == 0:
        return (0, 1)
    Qt = _ed_mul(Pt, e // 2)
    Qt = _ed_add(Qt, Qt)
    return _ed_add(Qt, Pt) if e & 1 else Qt


def _ed_encode_point(Pt):
    x, y = Pt
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(32))


def _ed_decode_point(s):
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    sign = (s[31] >> 7) & 1
    x = _ed_xrecover(y)
    if x & 1 != sign:
        x = _P - x
    return (x, y)


def _ed_hint(m):
    return int.from_bytes(hashlib.sha512(m).digest(), "little")


def ed25519_sign(seed32, msg):
    h = hashlib.sha512(seed32).digest()
    a = 2 ** 254 + sum(2 ** i * ((h[i // 8] >> (i % 8)) & 1)
                       for i in range(3, 254))
    pub = _ed_encode_point(_ed_mul(_B, a))
    r = _ed_hint(h[32:] + msg) % _Q
    R = _ed_encode_point(_ed_mul(_B, r))
    S = (r + _ed_hint(R + pub + msg) * a) % _Q
    return R + S.to_bytes(32, "little"), pub


def ed25519_verify(pub, msg, sig):
    if len(sig) != 64 or len(pub) != 32:
        return False
    try:
        R = _ed_decode_point(sig[:32])
        A = _ed_decode_point(pub)
        S = int.from_bytes(sig[32:], "little")
        if S >= _Q:
            return False
        h = _ed_hint(sig[:32] + pub + msg) % _Q
        return _ed_mul(_B, S) == _ed_add(R, _ed_mul(A, h))
    except Exception:
        return False


def bot_seed(app_secret):
    s = (app_secret or "").encode()
    if not s:
        return b"\0" * 32
    while len(s) < 32:
        s += s
    return s[:32]


def webhook_validation_reply(app_secret, event_ts, plain_token):
    sig, _ = ed25519_sign(bot_seed(app_secret),
                          (str(event_ts) + str(plain_token)).encode())
    return {"plain_token": plain_token, "signature": sig.hex()}


def verify_webhook_signature(app_secret, timestamp, body_bytes, sig_hex):
    _, pub = ed25519_sign(bot_seed(app_secret), b"")
    try:
        sig = bytes.fromhex(sig_hex or "")
    except ValueError:
        return False
    return ed25519_verify(pub, str(timestamp).encode() + body_bytes, sig)


# ---------------------------------------------------------------- 平台 API
_token_cache = {"value": "", "expires_at": 0}
_token_lock = threading.Lock()
_seq = MsgSeqAllocator()


def access_token(cfg, force=False):
    with _token_lock:
        if not force and _token_cache["value"] and \
                time.time() < _token_cache["expires_at"] - 60:
            return _token_cache["value"]
        body = json.dumps({"appId": cfg["app_id"],
                           "clientSecret": cfg["app_secret"]}).encode()
        req = urllib.request.Request(
            TOKEN_URL, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.load(r)
        _token_cache["value"] = d["access_token"]
        _token_cache["expires_at"] = time.time() + int(d.get("expires_in", 7200))
        return _token_cache["value"]


def api(cfg, method, path, body=None, timeout=20):
    def do(token):
        req = urllib.request.Request(
            API_BASE + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     "Authorization": f"QQBot {token}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    try:
        return do(access_token(cfg))
    except urllib.error.HTTPError as e:
        if e.code == 401:  # token 失效刷新重试一次（确认没送达）
            return do(access_token(cfg, force=True))
        raise


def _send(cfg, log, path, body, dedup_key):
    if log and log.seen(dedup_key):
        return {"skipped": "duplicate", "dedup_key": dedup_key}
    try:
        resp = api(cfg, "POST", path, body)
    except Exception as e:
        kind = classify_send_error(e)
        if log:
            log.record(dedup_key=dedup_key, status=kind, error=str(e)[:300])
        if kind == "not_delivered":
            resp = api(cfg, "POST", path, body)
        else:
            raise
    if log:
        log.record(dedup_key=dedup_key, status="sent",
                   message_id=resp.get("id", ""), path=path)
    return resp


def send_group_text(cfg, group_openid, content, msg_id=None, log=None):
    """带 msg_id=被动回复（msg_seq 递增）；不带=主动发言。
    已确认能主动发言的群 (proactive_groups) 出站剥回复窗口模板句。"""
    content = strip_wait_window_note(
        content, group_openid in cfg.get("proactive_groups", []))
    body = {"content": content[:4000], "msg_type": 0}
    if msg_id:
        body["msg_id"] = msg_id
        body["msg_seq"] = _seq.next(msg_id)
    key = (f"group:{group_openid}:{msg_id or 'proactive'}:"
           f"{body.get('msg_seq', 0)}:{hash(content) & 0xffffffff:x}")
    return _send(cfg, log, f"/v2/groups/{group_openid}/messages", body, key)


def send_private_text(cfg, user_openid, content, msg_id=None, log=None):
    body = {"content": content[:4000], "msg_type": 0}
    if msg_id:
        body["msg_id"] = msg_id
        body["msg_seq"] = _seq.next(msg_id)
    key = (f"c2c:{user_openid}:{msg_id or 'proactive'}:"
           f"{body.get('msg_seq', 0)}:{hash(content) & 0xffffffff:x}")
    return _send(cfg, log, f"/v2/users/{user_openid}/messages", body, key)


_FILE_TYPES = {"image": 1, "video": 2, "voice": 3, "file": 4}


def upload_media(cfg, scope, target_openid, file_path=None, url=None,
                 kind="image"):
    """上传媒体拿 file_info。scope: groups|users。本地文件 base64
    file_data，公网直链 url；srv_send_msg=false 只上传不直发。"""
    body = {"file_type": _FILE_TYPES[kind], "srv_send_msg": False}
    if url:
        body["url"] = url
    else:
        with open(file_path, "rb") as f:
            body["file_data"] = base64.b64encode(f.read()).decode()
        if kind == "file":
            # 不带 file_name 群文件列表里显示未命名
            body["file_name"] = os.path.basename(file_path)
    resp = api(cfg, "POST", f"/v2/{scope}/{target_openid}/files", body,
               timeout=60)
    if not resp.get("file_info"):
        raise RuntimeError(f"媒体上传没拿到 file_info：{resp}")
    return resp["file_info"]


def send_group_image_reply(cfg, group_openid, image_path=None, image_url=None,
                           msg_id=None, log=None):
    """send-group-image-reply 等价：原 msg_id 回复发图，先上传拿
    file_info 再 msg_type=7 发，msg_seq 去重。"""
    file_info = upload_media(cfg, "groups", group_openid,
                             file_path=image_path, url=image_url)
    body = {"msg_type": 7, "media": {"file_info": file_info}, "content": ""}
    if msg_id:
        body["msg_id"] = msg_id
        body["msg_seq"] = _seq.next(msg_id)
    key = (f"group-img:{group_openid}:{msg_id or 'proactive'}:"
           f"{body.get('msg_seq', 0)}:{image_path or image_url}")
    return _send(cfg, log, f"/v2/groups/{group_openid}/messages", body, key)


def send_private_image_reply(cfg, user_openid, image_path=None, image_url=None,
                             msg_id=None, log=None):
    file_info = upload_media(cfg, "users", user_openid,
                             file_path=image_path, url=image_url)
    body = {"msg_type": 7, "media": {"file_info": file_info}, "content": ""}
    if msg_id:
        body["msg_id"] = msg_id
        body["msg_seq"] = _seq.next(msg_id)
    key = (f"c2c-img:{user_openid}:{msg_id or 'proactive'}:"
           f"{body.get('msg_seq', 0)}:{image_path or image_url}")
    return _send(cfg, log, f"/v2/users/{user_openid}/messages", body, key)


def recall_group_message(cfg, group_openid, message_id):
    """撤回自己发的群消息（官方限约 2 分钟内）。"""
    return api(cfg, "DELETE", f"/v2/groups/{group_openid}/messages/{message_id}")


# ---------------------------------------------------------------- 核心调用
def call_core(cfg, text, name, user_id, group, context=None):
    core = cfg.get("core_path") or CORE
    env = dict(os.environ)
    if context is not None:
        env["RUIMIAO_CONTEXT"] = json.dumps(context, ensure_ascii=False)
    p = subprocess.run([sys.executable, core, text, "--name", str(name),
                        "--user-id", str(user_id), "--group", str(group or "")],
                       capture_output=True, text=True, timeout=120, env=env)
    lines = (p.stdout or "").strip().splitlines()
    return json.loads(lines[-1]) if lines else {"ok": False, "error": "核心无输出"}


def _switch_path(cfg):
    p = cfg.get("bilibili_switch_file") or "bilibili_switches.json"
    return p if os.path.isabs(p) else os.path.join(HERE, p)


def load_switches(cfg):
    try:
        with open(_switch_path(cfg), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_switches(cfg, switches):
    with open(_switch_path(cfg), "w", encoding="utf-8") as f:
        json.dump(switches, f, ensure_ascii=False)


def extract_quote(d):
    """QQ官方引用解析: 103元素带被引正文, message_scene.ext 带
    ref_msg_idx; 旧 message_reference/quote 形状兼容。普通聊天
    记录(102)/并行消息(101)无 ref 时不误当引用。"""
    d = d or {}
    ext = {}
    for kv in (d.get("message_scene") or {}).get("ext") or []:
        if "=" in str(kv):
            k, v = str(kv).split("=", 1)
            ext[k] = v
    def flat(els):
        out = []
        for e in els or []:
            if isinstance(e, dict):
                out.append(e)
                out += flat(e.get("msg_elements"))
        return out
    els = flat(d.get("msg_elements"))
    qels = [e for e in els if e.get("message_type") == 103]
    ref = d.get("message_reference") or d.get("quote") or {}
    ref_idx = ext.get("ref_msg_idx") or next(
        (e.get("msg_idx") for e in qels if e.get("msg_idx")), None)
    text = "\n".join(
        re.sub(r"\[消息内容\]\s*", "",
               re.sub(r"===\s*消息\s*\d+\s*===", "\n",
                      str(e.get("content") or ""))).strip()
        for e in qels if str(e.get("content") or "").strip())
    if not text and isinstance(ref, dict):
        text = str(ref.get("content") or "").strip()
    author = ref.get("author") or {} if isinstance(ref, dict) else {}
    return {"has_quote": bool(ref_idx or qels or ref),
            "quoted_text": text[:500],
            "quoted_name": (author.get("member_nickname")
                            or author.get("nickname")
                            or author.get("username")),
            "quoted_ref_idx": ref_idx}


def parse_event(cfg, event_type, d):
    """整理事件；未批准群直接丢弃（白名单非空时）返回 None。"""
    d = d or {}
    author = d.get("author") or {}
    user_id = author.get("member_openid") or author.get("user_openid") \
        or author.get("id") or ""
    group_openid = d.get("group_openid") or ""
    is_group = bool(group_openid)
    if is_group:
        wl = [str(g) for g in cfg.get("group_whitelist", [])]
        if wl and str(group_openid) not in wl:
            return None
    else:
        wl = [str(u) for u in cfg.get("private_whitelist", [])]
        if wl and str(user_id) not in wl:
            return None
    text = replace_mentions(d.get("content") or "", cfg.get("bot_openid", ""),
                            cfg.get("nickname_map"), d.get("mentions"))
    context = {
        "platform": "qq-official", "event_type": event_type,
        "message_id": d.get("id", ""), "group_openid": group_openid,
        "user_id": user_id,
        "attachments": d.get("attachments") or [],
        "quoted": d.get("message_reference") or d.get("quoted_message"),
        **extract_quote(d),
        "mentions": d.get("mentions") or [],
    }
    return {"text": text, "user_id": user_id, "group_openid": group_openid,
            "is_group": is_group, "msg_id": d.get("id", ""),
            "name": author.get("username") or "群友", "context": context}


def handle_event(cfg, log, event_type, d):
    ev = parse_event(cfg, event_type, d)
    if not ev:
        return None
    if not ev["text"]:
        # 单独发音乐文件带做事话才有文本；纯文件精简版不接（完整版
        # 靠近10分钟唱歌上下文判定），避免分享歌曲被误接
        return None
    switches = load_switches(cfg)
    action, reply = bilibili_action(
        ev["text"], ev["group_openid"] or ev["user_id"], cfg, switches,
        ev["user_id"])
    if action in ("switch_on", "switch_off"):
        save_switches(cfg, switches)
    if reply:
        return _reply_text(cfg, log, ev, reply)
    if action in ("parse", "auto"):
        try:
            r = call_core(cfg, ev["text"], ev["name"], ev["user_id"],
                          ev["group_openid"], ev["context"])
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        if not r.get("text"):  # 失败必须回说明，不许没下文
            r = {"text": "B站链接解析失败了：这边还没接上解析功能，"
                         "链接先存着，接上后就能看了。"}
        return _reply_result(cfg, log, ev, r)
    if not should_forward(ev["text"], cfg, ev["context"].get("attachments")):
        return None
    if is_async_command(ev["text"]):
        can = ev["group_openid"] in cfg.get("proactive_groups", []) \
            if ev["is_group"] else True
        try:
            _reply_text(cfg, log, ev, wait_hint_text(can))
        except Exception as e:
            print("等待提示发送失败（继续做）：", e, file=sys.stderr)
    try:
        r = call_core(cfg, ev["text"], ev["name"], ev["user_id"],
                      ev["group_openid"], ev["context"])
    except Exception as e:
        r = {"ok": False, "text": f"这条没处理成功：{e}"}
    return _reply_result(cfg, log, ev, r)


def _reply_text(cfg, log, ev, text):
    if ev["is_group"]:
        return send_group_text(cfg, ev["group_openid"], text,
                               msg_id=ev["msg_id"] or None, log=log)
    return send_private_text(cfg, ev["user_id"], text,
                             msg_id=ev["msg_id"] or None, log=log)


def _reply_result(cfg, log, ev, r):
    out = []
    images = r.get("image_paths") or \
        ([r["image_path"]] if r.get("image_path") else [])
    if r.get("text"):
        out.append(_reply_text(cfg, log, ev, r["text"]))
    for img in images:
        if ev["is_group"]:
            out.append(send_group_image_reply(
                cfg, ev["group_openid"], image_path=img,
                msg_id=ev["msg_id"] or None, log=log))
        else:
            out.append(send_private_image_reply(
                cfg, ev["user_id"], image_path=img,
                msg_id=ev["msg_id"] or None, log=log))
    # 核心回 file_path（文档转换/OCR 表格/背单词卡包等）：file_type=4
    for key in ("file_path", "document_path"):
        fp = r.get(key)
        if fp and os.path.exists(fp):
            scope = "groups" if ev["is_group"] else "users"
            target = ev["group_openid"] if ev["is_group"] else ev["user_id"]
            file_info = upload_media(cfg, scope, target, file_path=fp,
                                     kind="file")
            body = {"msg_type": 7, "media": {"file_info": file_info},
                    "content": ""}
            if ev["msg_id"]:
                body["msg_id"] = ev["msg_id"]
                body["msg_seq"] = _seq.next(ev["msg_id"])
            out.append(_send(cfg, log, f"/v2/{scope}/{target}/messages",
                             body, f"{scope}-file:{target}:"
                                   f"{ev['msg_id'] or 'proactive'}:{fp}"))
    return out


# ---------------------------------------------------------------- webhook
def make_handler(cfg, log):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                payload = json.loads(raw or b"{}")
            except Exception:
                payload = {}
            if payload.get("op") == 13:  # 回调地址校验
                d = payload.get("d") or {}
                return self._reply(webhook_validation_reply(
                    cfg["app_secret"], d.get("event_ts", ""),
                    d.get("plain_token", "")))
            sig = self.headers.get("X-Signature-Ed25519", "")
            ts = self.headers.get("X-Signature-Timestamp", "")
            if sig and not verify_webhook_signature(
                    cfg["app_secret"], ts, raw, sig):
                return self._reply({"op": 12, "error": "bad signature"}, 401)
            try:
                handle_event(cfg, log, payload.get("t", ""), payload.get("d"))
            except Exception as e:
                print("处理失败：", e, file=sys.stderr)
            self._reply({"op": 12})

        def _reply(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return Handler


def serve_webhook(cfg, log):
    srv = ThreadingHTTPServer((cfg["listen_host"], int(cfg["listen_port"])),
                              make_handler(cfg, log))
    print(f"QQ 官方机器人 webhook 监听 {cfg['listen_host']}:{cfg['listen_port']}")
    srv.serve_forever()


# ------------------------------------------------------------- WS 网关
def serve_websocket(cfg, log):
    try:
        import websockets  # noqa: F401
    except ImportError:
        print("WebSocket 网关模式需要 websockets 库：pip install websockets\n"
              "（不想装包就把 config.json 的 mode 改回 webhook）",
              file=sys.stderr)
        return 1
    import asyncio
    import websockets

    async def run():
        session_id, last_seq = None, None
        while True:
            heartbeat = None
            try:
                url = api(cfg, "GET", "/gateway/bot")["url"]
                async with websockets.connect(url) as ws:
                    async for raw in ws:
                        p = json.loads(raw)
                        op, d, s, t = p.get("op"), p.get("d"), p.get("s"), p.get("t")
                        if s is not None:
                            last_seq = s
                        if op == 10:  # Hello
                            interval = (d or {}).get(
                                "heartbeat_interval", 45000) / 1000
                            if session_id:
                                await ws.send(json.dumps({"op": 6, "d": {
                                    "token": f"QQBot {access_token(cfg)}",
                                    "session_id": session_id, "seq": last_seq}}))
                            else:
                                await ws.send(json.dumps({"op": 2, "d": {
                                    "token": f"QQBot {access_token(cfg)}",
                                    "intents": int(cfg.get("intents", 1 << 25)),
                                    "shard": [0, 1],
                                    "properties": {"$os": "linux",
                                                   "$browser": "ruinyanbot",
                                                   "$device": "ruinyanbot"}}}))

                            async def beat():
                                while True:
                                    await asyncio.sleep(interval)
                                    await ws.send(json.dumps(
                                        {"op": 1, "d": last_seq}))
                            heartbeat = asyncio.ensure_future(beat())
                        elif op == 0:
                            if t == "READY":
                                session_id = (d or {}).get("session_id")
                                print("QQ 网关 READY")
                            elif t in ("GROUP_AT_MESSAGE_CREATE",
                                       "GROUP_MESSAGE_CREATE",
                                       "C2C_MESSAGE_CREATE",
                                       "AT_MESSAGE_CREATE",
                                       "DIRECT_MESSAGE_CREATE"):
                                await asyncio.to_thread(
                                    handle_event, cfg, log, t, d)
                        elif op in (7, 9):
                            if op == 9:
                                session_id = None
                            break
            except Exception as e:
                print("网关断开，5 秒后重连：", e, file=sys.stderr)
                await asyncio.sleep(5)
            finally:
                if heartbeat:
                    heartbeat.cancel()

    asyncio.run(run())
    return 0


# ---------------------------------------------------------------- 自测
def selftest():
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name)

    cfg = dict(DEFAULTS, bot_openid="BOTID",
               nickname_map={"U1": "阿明"}, group_whitelist=["G1"],
               admin_ids=["ADMIN"])
    check("@自己删掉+已知昵称+未知某人",
          replace_mentions("<@BOTID> /敲 <@U1> 和 <@U2>", "BOTID",
                           {"U1": "阿明"}) == "/敲 @阿明 和 @某人")
    check("mentions 字段昵称优先",
          replace_mentions("<@U9> hi", "", {},
                           [{"member_openid": "U9", "username": "阿珍"}])
          == "@阿珍 hi")
    check("指令识别 / 与关键词与闲聊",
          should_forward("/菜单", cfg) and should_forward("运势", cfg)
          and not should_forward("今天天气不错", cfg))
    check("明显做事没@也接、闲聊不接",
          task_trigger("照着唱都不会", [{"filename": "x.mp3"}]) == "task-sing-file"
          and task_trigger("发工程文件") == "task-file-request"
          and task_trigger("伴奏也发") == "task-file-request"
          and task_trigger("唱这个") == "task-sing"
          and task_trigger("帮我找一首歌的MIDI") == "task-sing"
          and task_trigger("我来找一个") is None
          and task_trigger("这首歌真好听", [{"filename": "x.mp3"}]) is None
          and task_trigger("有mainline", [{"filename": "song_mainline.mid"}]) == "task-sing-file"
          and task_trigger("今天天气不错") is None
          and should_forward("唱这个", cfg))
    check("异步指令名单（唱歌/说/编曲）",
          is_async_command("/唱歌 主题") and is_async_command("/ 唱歌") and is_async_command("/ 唱歌 江南") and is_async_command("/说 你好")
          and is_async_command("/编曲") and not is_async_command("/菜单"))
    check("等待提示：不确定主动发言多一句窗口说明、不写一小时",
          "再 @ 我一下" in wait_hint_text(None)
          and "一小时" not in wait_hint_text(False)
          and "回复窗口" not in wait_hint_text(True))
    _shot = ("在唱了，稍等一下，好了发语音条~\n"
             "要是等太久还没发出来，就是回复窗口过了，再 @ 我一下就行。")
    check("出站剥窗口句：能主动发言剥掉、不能/不确定保留、讨论句不动",
          "回复窗口" not in strip_wait_window_note(_shot, True)
          and strip_wait_window_note(_shot, False) == _shot
          and strip_wait_window_note(_shot, None) == _shot
          and strip_wait_window_note("回复窗口是60分钟。", True)
          == "回复窗口是60分钟。")
    alloc = MsgSeqAllocator()
    check("msg_seq 同 msg_id 递增、不同 msg_id 独立",
          [alloc.next("m1"), alloc.next("m1"), alloc.next("m2")] == [1, 2, 1])
    ev = parse_event(cfg, "GROUP_AT_MESSAGE_CREATE",
                     {"id": "m1", "group_openid": "G1",
                      "content": "<@BOTID> /菜单",
                      "author": {"member_openid": "U1"},
                      "attachments": [{"url": "https://example.invalid/a.png"}]})
    check("批准群事件解析+附件透传",
          ev and ev["text"] == "/菜单"
          and ev["context"]["attachments"][0]["url"].endswith("a.png"))
    qev = parse_event(cfg, "GROUP_MESSAGE_CREATE",
                      {"id": "m3", "group_openid": "G1",
                       "content": "<@BOTID> 能用吗？",
                       "author": {"member_openid": "U1"},
                       "msg_elements": [{"message_type": 103,
                                         "msg_idx": "REFIDX_aaa==",
                                         "content": "如果能用微调就好了。"}],
                       "message_scene": {"ext": [
                           "msg_idx=REFIDX_bbb==",
                           "ref_msg_idx=REFIDX_aaa=="]}})
    check("引用103元素解析出被引原文",
          qev and qev["context"]["has_quote"]
          and "微调" in qev["context"]["quoted_text"]
          and qev["context"]["quoted_ref_idx"] == "REFIDX_aaa==")
    check("聊天记录102不误当引用",
          not extract_quote({"msg_elements": [
              {"message_type": 102, "content": "聊天记录"}]})["has_quote"])
    check("未批准群直接丢弃",
          parse_event(cfg, "GROUP_AT_MESSAGE_CREATE",
                      {"id": "m2", "group_openid": "G_OTHER",
                       "content": "/菜单",
                       "author": {"member_openid": "U1"}}) is None)
    # 任意 32 字节种子（实现已与 openssl Ed25519 逐字节对过）
    seed = bytes(range(32))
    sig, pub = ed25519_sign(seed, b"")
    check("Ed25519 签名可验、改消息不可验",
          ed25519_verify(pub, b"", sig)
          and not ed25519_verify(pub, b"x", sig))
    vr = webhook_validation_reply("YOUR_APP_SECRET", "1700000000", "tok")
    check("op=13 校验回复结构",
          vr["plain_token"] == "tok" and len(vr["signature"]) == 128)
    body = b'{"op":0}'
    s2, _ = ed25519_sign(bot_seed("YOUR_APP_SECRET"), b"1700000000" + body)
    check("webhook 事件签名校验",
          verify_webhook_signature("YOUR_APP_SECRET", "1700000000", body,
                                   s2.hex())
          and not verify_webhook_signature("YOUR_APP_SECRET", "1700000000",
                                           b"{}", s2.hex()))
    sw = {}
    check("B站默认不自动解析、显式才解析",
          bilibili_action("看 https://b23.tv/xxxx", "G1", cfg, sw, "U1")[0] is None
          and bilibili_action("/B站解析 https://b23.tv/xxxx", "G1", cfg, sw,
                              "U1")[0] == "parse")
    a, _ = bilibili_action("/B站解析 开", "G1", cfg, sw, "U1")
    check("B站开关非管理员拒绝", a == "denied")
    a, _ = bilibili_action("/B站解析 开", "G1", cfg, sw, "ADMIN")
    check("B站开关管理员可开、开后自动解析",
          a == "switch_on" and bilibili_action(
              "https://www.bilibili.com/video/BV1xx411c7mD", "G1", cfg, sw,
              "U1")[0] == "auto")
    check("发送异常分类：HTTP 错误=没送达、超时=不明",
          classify_send_error(urllib.error.HTTPError(
              "u", 500, "e", None, None)) == "not_delivered"
          and classify_send_error(TimeoutError()) == "unknown")
    print(f"selftest: {sum(ok)}/{len(ok)} passed")
    return 0 if all(ok) else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--selftest", action="store_true", help="离线自测")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    cfg = load_cfg(args.config)
    if not cfg["app_id"] or cfg["app_id"].startswith("YOUR_"):
        print("先在 config.json 填 app_id / app_secret"
              "（或设环境变量 QQ_BOT_APP_ID / QQ_BOT_APP_SECRET）")
        return 1
    log = DeliveryLog(cfg.get("delivery_log") or "delivery_log.jsonl")
    if cfg.get("mode") == "websocket":
        return serve_websocket(cfg, log)
    serve_webhook(cfg, log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
