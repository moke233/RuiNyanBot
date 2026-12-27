#!/usr/bin/env python3
"""Telegram 适配器（完整版，纯标准库长轮询，不用公网地址）。

流程：getUpdates 长轮询 -> 批准群白名单过滤 -> 剥指令 @BotName ->
只转发 /、# 指令或关键词 -> 调核心 core/ruimiao_plugin.py ->
sendMessage / sendPhoto / sendMediaGroup / sendVoice / sendDocument
发回（multipart 上传纯标准库实现）。

能力：
  - 指令 @BotName 剥离：/菜单@YourBot -> /菜单；@ 的是别的机器人
    时直接忽略（bot_username 配置或启动时 getMe 自动学）。
  - 引用消息：reply_to_message 的文本/图片 file_id/文件 file_id
    透传给核心（环境变量 RUIMIAO_CONTEXT JSON 的 quoted 字段），
    秒回搜图/搜番/改图等上层逻辑可认引用图。
  - 多图 album：核心回 image_paths（2-10 张）走 sendMediaGroup
    同一条 album 发，不拼图；超过 10 张分批；单图 sendPhoto。
  - 语音条 sendVoice（ogg/opus）、文件 sendDocument（工程文件等）。
  - 按钮回调 callback_query：data 当指令文本转发核心，先
    answerCallbackQuery 消转圈。
  - 批准群白名单：chat_whitelist 非空时未批准群直接丢弃。
  - 慢任务等待提示：异步指令（ASYNC_COMMANDS）先发等待提示；
    Telegram 能主动发言，提示不带回复窗口说明。
  - 投递不重不丢：发送结果记 delivery_log（JSONL，含 message_id）；
    平台明确拒绝（HTTP 错误/ok=false，含 429 带 retry_after）才
    重试；网络超时结果不明不盲目重发，先查日志确认。
  - B站链接自动解析默认关闭，显式 /B站解析 链接 才解析，失败必须
    回失败说明；按群开关主人/管理员 /B站解析 开/关/状态。
  - offset 落盘（offset_file），重启不重复处理旧消息。

用法：cp config.example.json config.json 填 bot_token 后
  python3 forward_telegram.py
  python3 forward_telegram.py --selftest   # 离线自测
"""
import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.normpath(os.path.join(HERE, "..", "..", "core", "ruimiao_plugin.py"))

# 异步指令：后台慢慢做，桥接层已处理，不触发「刚才没响应」误报。
ASYNC_COMMANDS = ("说", "说话", "语音回", "唱歌", "编曲", "唱歌编曲", "音效", "环境音", "转文字", "字幕", "压缩视频",
                  "生图", "生视频", "画图", "改图", "面板", "深渊",
                  "speak", "sing", "arrange", "sfx", "ambience", "transcribe", "subtitle", "compress-video", "歌う", "編曲", "効果音", "環境音", "文字起こし", "字幕作成", "動画圧縮")
BILIBILI_LINK_RE = re.compile(r"(bilibili\.com|b23\.tv|BV[0-9A-Za-z]{10})", re.I)

DEFAULTS = {
    "bot_token": "", "bot_username": "",   # 留空启动时 getMe 学
    "core_path": "",
    "keywords": ["运势", "签到", "菜单", "海龟汤", "抽卡"],
    "chat_whitelist": [],          # 批准群 chat id；空=全部（仅测试，生产必填）
    "admin_ids": [],               # 主人/管理员 user id（/B站解析 开关等）
    "bilibili_auto_parse": False,
    "bilibili_switch_file": "bilibili_switches.json",
    "delivery_log": "delivery_log.jsonl",
    "offset_file": "offset.json",
}


def load_cfg(path=None):
    cfg = dict(DEFAULTS)
    p = path or os.path.join(HERE, "config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["bot_token"] = os.environ.get("TELEGRAM_BOT_TOKEN") or cfg["bot_token"]
    return cfg


# ---------------------------------------------------------------- 纯逻辑
def command_head(text):
    t = (text or "").strip().replace("／", "/")
    if t[:1] in ("/", "#"):
        t = t[1:].strip()
    return t.split()[0].split("@")[0] if t.split() else ""


def is_async_command(text):
    head = command_head(text)
    return any(head == c or head.startswith(c) for c in ASYNC_COMMANDS)


def strip_bot_suffix(text, bot_username=""):
    """剥指令 @BotName。返回清洗后文本；@ 的是别的机器人返回 None。"""
    t = (text or "").strip()
    if not t:
        return t
    t = re.sub(r"^/\s+", "/", t)  # / 唱歌 斜杠后带空格也认
    first, _, rest = t.partition(" ")
    if "@" in first:
        cmd, _, who = first.partition("@")
        if bot_username and who.lower() != bot_username.lower().lstrip("@"):
            return None  # 喊的是别的机器人
        first = cmd
    return (first + (" " + rest if rest else "")).strip()


def should_forward(text, cfg):
    t = (text or "").strip()
    if not t:
        return False
    if t[:1] in ("/", "#"):
        return True
    return command_head(t) in cfg.get("keywords", [])


def wait_hint_text(can_proactive=True):
    base = "收到啦，这个要花一点时间，做好了马上发出来，稍等一下哦。"
    if can_proactive:
        return base
    return base + "要是等太久还没发出来就是回复窗口过了，再 @ 我一下就行。"


def contains_bilibili_link(text):
    return bool(BILIBILI_LINK_RE.search(text or ""))


def bilibili_action(text, group_id, cfg, switches, user_id):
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


def extract_quoted(msg):
    """引用消息（reply_to_message）整理：文本 + 图片/文件 file_id。"""
    q = (msg or {}).get("reply_to_message")
    if not q:
        return None
    out = {"message_id": q.get("message_id"),
           "text": q.get("text") or q.get("caption") or "",
           "from_id": (q.get("from") or {}).get("id")}
    photos = q.get("photo") or []
    if photos:  # photo 是多尺寸数组，取最大那张
        out["photo_file_id"] = max(photos, key=lambda p: p.get("file_size", 0)) \
            .get("file_id")
    for kind in ("document", "voice", "audio", "video", "sticker"):
        if q.get(kind):
            out[f"{kind}_file_id"] = q[kind].get("file_id")
    return out


def extract_attachments(msg):
    """本条消息自带附件 file_id（图片取最大尺寸）。"""
    out = []
    photos = (msg or {}).get("photo") or []
    if photos:
        out.append({"type": "photo", "file_id": max(
            photos, key=lambda p: p.get("file_size", 0)).get("file_id")})
    for kind in ("document", "voice", "audio", "video"):
        if (msg or {}).get(kind):
            out.append({"type": kind,
                        "file_id": msg[kind].get("file_id"),
                        "file_name": msg[kind].get("file_name", "")})
    return out


def plan_album(image_paths):
    """多图发送计划：1 张 sendPhoto，2-10 张一条 album，>10 分批。
    返回 [(method, [paths...]), ...]，不拼图。"""
    paths = list(image_paths or [])
    if not paths:
        return []
    if len(paths) == 1:
        return [("sendPhoto", paths)]
    return [("sendMediaGroup", paths[i:i + 10])
            for i in range(0, len(paths), 10)]


def build_multipart(fields, files):
    """纯标准库 multipart/form-data。fields: {name: str}；
    files: {name: (filename, bytes, content_type)}。
    返回 (body_bytes, content_type_header)。"""
    boundary = "----ruinyanbot" + uuid.uuid4().hex
    chunks = []
    for name, value in (fields or {}).items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, (filename, data, ctype) in (files or {}).items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class DeliveryLog:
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
                if line.strip():
                    d = json.loads(line)
                    if d.get("dedup_key") == dedup_key and \
                            d.get("status") == "sent":
                        return True
        return False


def classify_send_error(exc):
    """HTTP 错误/平台 ok=false = 确认没送达可重试；超时等 = 不明。"""
    if isinstance(exc, urllib.error.HTTPError):
        return "not_delivered"
    if isinstance(exc, RuntimeError) and "ok=false" in str(exc):
        return "not_delivered"
    return "unknown"


# ---------------------------------------------------------------- 平台 API
def api(cfg, method, params=None, timeout=35):
    url = f"https://api.telegram.org/bot{cfg['bot_token']}/{method}"
    body = json.dumps(params or {}).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    if not d.get("ok"):
        raise RuntimeError(f"ok=false {method}: {d.get('description')}")
    return d.get("result")


def api_multipart(cfg, method, fields, files, timeout=120):
    url = f"https://api.telegram.org/bot{cfg['bot_token']}/{method}"
    body, ctype = build_multipart(fields, files)
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    if not d.get("ok"):
        raise RuntimeError(f"ok=false {method}: {d.get('description')}")
    return d.get("result")


def _file_tuple(path):
    with open(path, "rb") as f:
        data = f.read()
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return os.path.basename(path), data, ctype


def _send(cfg, log, dedup_key, fn):
    """发送 + 投递记录 + 不重不丢重试口径。"""
    if log and log.seen(dedup_key):
        return {"skipped": "duplicate"}
    try:
        resp = fn()
    except Exception as e:
        kind = classify_send_error(e)
        if log:
            log.record(dedup_key=dedup_key, status=kind, error=str(e)[:300])
        if kind == "not_delivered":
            resp = fn()  # 确认没送达，重试一次
        else:
            raise
    mid = resp.get("message_id") if isinstance(resp, dict) else None
    if isinstance(resp, list) and resp:
        mid = resp[0].get("message_id")
    if log:
        log.record(dedup_key=dedup_key, status="sent", message_id=mid)
    return resp


def send_text(cfg, log, chat_id, text, reply_to=None):
    params = {"chat_id": chat_id, "text": text[:4000]}
    if reply_to:
        params["reply_parameters"] = {"message_id": reply_to}
    key = f"tg:{chat_id}:{reply_to}:{hash(text) & 0xffffffff:x}"
    return _send(cfg, log, key, lambda: api(cfg, "sendMessage", params))


def send_images(cfg, log, chat_id, image_paths, caption=""):
    """单图 sendPhoto，多图 album（2-10/批），不拼图。"""
    out = []
    for method, batch in plan_album(image_paths):
        if method == "sendPhoto":
            fields = {"chat_id": str(chat_id)}
            if caption:
                fields["caption"] = caption[:1024]
            files = {"photo": _file_tuple(batch[0])}
            key = f"tg-photo:{chat_id}:{batch[0]}"
            out.append(_send(cfg, log, key, lambda f=fields, fl=files:
                             api_multipart(cfg, "sendPhoto", f, fl)))
        else:
            media, files = [], {}
            for i, p in enumerate(batch):
                item = {"type": "photo", "media": f"attach://file{i}"}
                if i == 0 and caption:
                    item["caption"] = caption[:1024]
                media.append(item)
                files[f"file{i}"] = _file_tuple(p)
            fields = {"chat_id": str(chat_id),
                      "media": json.dumps(media, ensure_ascii=False)}
            key = f"tg-album:{chat_id}:{'|'.join(batch)}"
            out.append(_send(cfg, log, key, lambda f=fields, fl=files:
                             api_multipart(cfg, "sendMediaGroup", f, fl)))
        caption = ""  # 说明只带第一批
    return out


def send_voice(cfg, log, chat_id, voice_path, caption=""):
    fields = {"chat_id": str(chat_id)}
    if caption:
        fields["caption"] = caption[:1024]
    files = {"voice": _file_tuple(voice_path)}  # ogg/opus 才是真语音条
    key = f"tg-voice:{chat_id}:{voice_path}"
    return _send(cfg, log, key, lambda: api_multipart(
        cfg, "sendVoice", fields, files))


def send_document(cfg, log, chat_id, file_path, caption=""):
    fields = {"chat_id": str(chat_id)}
    if caption:
        fields["caption"] = caption[:1024]
    files = {"document": _file_tuple(file_path)}
    key = f"tg-doc:{chat_id}:{file_path}"
    return _send(cfg, log, key, lambda: api_multipart(
        cfg, "sendDocument", fields, files))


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


def parse_message(cfg, msg):
    """整理消息；未批准群丢弃、喊别的机器人丢弃，返回 None。"""
    msg = msg or {}
    chat_id = (msg.get("chat") or {}).get("id")
    if chat_id is None:
        return None
    wl = [str(c) for c in cfg.get("chat_whitelist", [])]
    is_group = (msg.get("chat") or {}).get("type") in ("group", "supergroup")
    if is_group and wl and str(chat_id) not in wl:
        return None
    raw = (msg.get("text") or msg.get("caption") or "").strip()
    text = strip_bot_suffix(raw, cfg.get("bot_username", ""))
    if text is None:
        return None
    sender = msg.get("from") or {}
    context = {"platform": "telegram", "chat_id": chat_id,
               "message_id": msg.get("message_id"),
               "quoted": extract_quoted(msg),
               "attachments": extract_attachments(msg)}
    return {"text": text, "chat_id": chat_id, "is_group": is_group,
            "user_id": sender.get("id"),
            "name": sender.get("first_name") or "群友",
            "message_id": msg.get("message_id"), "context": context}


def _reply_result(cfg, log, ev, r):
    images = r.get("image_paths") or \
        ([r["image_path"]] if r.get("image_path") else [])
    text = r.get("text") or ""
    try:
        if images and text and len(text) <= 1024:
            send_images(cfg, log, ev["chat_id"], images, caption=text)
        else:
            if text:
                send_text(cfg, log, ev["chat_id"], text)
            if images:
                send_images(cfg, log, ev["chat_id"], images)
    except Exception as e:
        # 图片发失败退文字版并说明, 不静默无回复(2026-12-25)
        print(f"telegram image send fallback: {type(e).__name__}: {e}",
              file=sys.stderr)
        fb = (r.get("text_fallback") or text or "").strip()
        send_text(cfg, log, ev["chat_id"],
                  "图片没发出去，先发文字版：\n" + fb if fb
                  else "刚才图片没发出去，再发一次试试。")
    if r.get("voice_path"):
        send_voice(cfg, log, ev["chat_id"], r["voice_path"])
    for key in ("file_path", "document_path"):
        if r.get(key):
            send_document(cfg, log, ev["chat_id"], r[key])


def handle_message(cfg, log, msg):
    ev = parse_message(cfg, msg)
    if not ev or not ev["text"]:
        return None
    switches = load_switches(cfg)
    action, reply = bilibili_action(ev["text"], ev["chat_id"], cfg, switches,
                                    ev["user_id"])
    if action in ("switch_on", "switch_off"):
        save_switches(cfg, switches)
    if reply:
        return send_text(cfg, log, ev["chat_id"], reply)
    if action in ("parse", "auto"):
        try:
            r = call_core(cfg, ev["text"], ev["name"], ev["user_id"],
                          ev["chat_id"], ev["context"])
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        if not r.get("text"):
            r = {"text": "B站链接解析失败了：这边还没接上解析功能，"
                         "链接先存着，接上后就能看了。"}
        return _reply_result(cfg, log, ev, r)
    if not should_forward(ev["text"], cfg):
        return None
    if is_async_command(ev["text"]):
        try:
            send_text(cfg, log, ev["chat_id"], wait_hint_text(True))
        except Exception as e:
            print("等待提示发送失败（继续做）：", e, file=sys.stderr)
    try:
        r = call_core(cfg, ev["text"], ev["name"], ev["user_id"],
                      ev["chat_id"], ev["context"])
    except Exception as e:
        r = {"ok": False, "text": f"这条没处理成功：{e}"}
    return _reply_result(cfg, log, ev, r)


def handle_callback(cfg, log, cq):
    """按钮回调：data 当指令文本，透传核心。"""
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    wl = [str(c) for c in cfg.get("chat_whitelist", [])]
    if chat_id is None or (wl and str(chat_id) not in wl
                           and (msg.get("chat") or {}).get("type")
                           in ("group", "supergroup")):
        return None
    try:
        api(cfg, "answerCallbackQuery", {"callback_query_id": cq.get("id")})
    except Exception:
        pass
    sender = cq.get("from") or {}
    text = (cq.get("data") or "").strip()
    if not text:
        return None
    context = {"platform": "telegram", "chat_id": chat_id,
               "callback_query_id": cq.get("id"),
               "quoted": extract_quoted(msg),
               "attachments": extract_attachments(msg)}
    ev = {"chat_id": chat_id, "user_id": sender.get("id"),
          "name": sender.get("first_name") or "群友", "context": context}
    try:
        r = call_core(cfg, text, ev["name"], ev["user_id"], chat_id, context)
    except Exception as e:
        r = {"ok": False, "text": f"这条没处理成功：{e}"}
    return _reply_result(cfg, log, ev, r)


def load_offset(cfg):
    p = cfg.get("offset_file") or "offset.json"
    p = p if os.path.isabs(p) else os.path.join(HERE, p)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f).get("offset")
    except Exception:
        return None


def save_offset(cfg, offset):
    p = cfg.get("offset_file") or "offset.json"
    p = p if os.path.isabs(p) else os.path.join(HERE, p)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"offset": offset}, f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    cfg = load_cfg(args.config)
    if not cfg["bot_token"] or cfg["bot_token"].startswith("YOUR_"):
        print("先在 config.json 填 bot_token（或设环境变量 TELEGRAM_BOT_TOKEN）")
        return 1
    if not cfg.get("bot_username"):
        try:
            cfg["bot_username"] = (api(cfg, "getMe") or {}).get("username", "")
        except Exception as e:
            print("getMe 失败（@BotName 剥离退化为全剥）：", e, file=sys.stderr)
    log = DeliveryLog(cfg.get("delivery_log") or "delivery_log.jsonl")
    offset = load_offset(cfg)
    print("Telegram 适配器长轮询中，Ctrl-C 退出")
    while True:
        try:
            params = {"timeout": 30,
                      "allowed_updates": ["message", "callback_query"]}
            if offset:
                params["offset"] = offset
            updates = api(cfg, "getUpdates", params, timeout=40) or []
        except Exception as e:
            print("getUpdates 失败，5 秒后重试：", e, file=sys.stderr)
            time.sleep(5)
            continue
        for upd in updates:
            offset = upd["update_id"] + 1
            save_offset(cfg, offset)
            try:
                if upd.get("callback_query"):
                    handle_callback(cfg, log, upd["callback_query"])
                elif upd.get("message"):
                    handle_message(cfg, log, upd["message"])
            except Exception as e:
                print("处理失败：", e, file=sys.stderr)


# ---------------------------------------------------------------- 自测
def selftest():
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name)

    cfg = dict(DEFAULTS, bot_username="YourBot", chat_whitelist=[-1001],
               admin_ids=[42])
    check("@BotName 剥离", strip_bot_suffix("/菜单@YourBot", "YourBot") == "/菜单"
          and strip_bot_suffix("/sing@YourBot 主题", "yourbot") == "/sing 主题")
    check("@别的机器人忽略",
          strip_bot_suffix("/菜单@OtherBot", "YourBot") is None)
    check("指令识别", should_forward("/菜单", cfg)
          and should_forward("运势", cfg)
          and not should_forward("闲聊一句", cfg))
    check("异步指令名单", is_async_command("/唱歌 主题") and is_async_command("/ 唱歌 江南") and strip_bot_suffix("/ 唱歌@YourBot 江南", "YourBot") == "/唱歌 江南"
          and is_async_command("/语音回 你好")
          and not is_async_command("/菜单"))
    check("等待提示无回复窗口句（TG 能主动发言）",
          "回复窗口" not in wait_hint_text(True))
    msg = {"message_id": 7, "chat": {"id": -1001, "type": "supergroup"},
           "from": {"id": 9, "first_name": "阿明"}, "text": "/菜单@YourBot",
           "reply_to_message": {"message_id": 5, "text": "引用文字",
                                "photo": [{"file_id": "small", "file_size": 10},
                                          {"file_id": "big", "file_size": 99}]}}
    ev = parse_message(cfg, msg)
    check("引用消息透传（最大图 file_id）",
          ev and ev["text"] == "/菜单"
          and ev["context"]["quoted"]["photo_file_id"] == "big"
          and ev["context"]["quoted"]["text"] == "引用文字")
    check("未批准群丢弃", parse_message(
        cfg, dict(msg, chat={"id": -2002, "type": "group"})) is None)
    check("album 计划 1/5/12 张",
          plan_album(["a"]) == [("sendPhoto", ["a"])]
          and plan_album(list("abcde"))[0][0] == "sendMediaGroup"
          and [len(b) for _, b in plan_album([str(i) for i in range(12)])]
          == [10, 2])
    body, ctype = build_multipart({"chat_id": "-1001"},
                                  {"photo": ("a.png", b"\x89PNG", "image/png")})
    check("multipart 构建", b'name="chat_id"' in body
          and b'filename="a.png"' in body and b"\x89PNG" in body
          and ctype.startswith("multipart/form-data; boundary="))
    sw = {}
    check("B站默认不自动解析、显式才解析",
          bilibili_action("https://b23.tv/xxxx", -1001, cfg, sw, 9)[0] is None
          and bilibili_action("/B站解析 https://b23.tv/xxxx", -1001, cfg, sw,
                              9)[0] == "parse")
    check("B站开关权限",
          bilibili_action("/B站解析 开", -1001, cfg, sw, 9)[0] == "denied"
          and bilibili_action("/B站解析 开", -1001, cfg, sw, 42)[0]
          == "switch_on")
    check("发送异常分类",
          classify_send_error(RuntimeError("ok=false sendMessage: x"))
          == "not_delivered"
          and classify_send_error(TimeoutError()) == "unknown")
    print(f"selftest: {sum(ok)}/{len(ok)} passed")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
