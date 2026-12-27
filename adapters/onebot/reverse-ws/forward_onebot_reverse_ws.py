#!/usr/bin/env python3
"""OneBot v11 反向 WebSocket 转发适配器（go-cqhttp / NapCat 反向连入）。

真寻 ZhenxunBot（基于 NoneBot2）常用反向 WS：机器人框架在本机起
WS 服务端，go-cqhttp/NapCat 主动连进来，事件与 API 调用走同一条
连接。本适配器就是这个模式：

  本机起 WS 服务端（默认 ws://127.0.0.1:6700/onebot/v11/ws）
  -> go-cqhttp/NapCat 反向连入（带 access_token 校验）
  -> 收 OneBot v11 事件，只转发批准群的 /、# 指令或关键词
  -> 调核心 core/ruimiao_plugin.py
  -> API 调用（send_group_msg 等）走同一连接，echo 配对响应

能力：
  - access_token 校验：Authorization: Bearer 头或 ?access_token=
    查询参数，配了 token 时不一致直接拒绝连接（close 1008）。
  - echo 配对：每次 API 调用带唯一 echo，响应按 echo 唤醒等待者；
    超时如实报错。断线时未决调用全部以断线错误收尾，不悬挂。
  - 断线重连等待：服务端常驻，客户端断了就等它重连（go-cqhttp
    reconnect-interval / NapCat 自动重连），不退出进程。
  - @ 改昵称：at 段按段内 name / nickname_map 换 @昵称，机器人
    自己的删掉，未知显示 @QQ号（OneBot 的 QQ 号可读，不装某人）。
  - 引用回复段：reply 段 id 透传核心（RUIMIAO_CONTEXT quoted），
    image/record/file 段附件一并透传。
  - 批准群白名单：group_whitelist 非空时未批准群直接丢弃。
  - 慢任务等待提示 + 异步指令名单（ASYNC_COMMANDS，不触发
    「刚才没响应」误报）；投递记录 delivery_log（message_id）。
  - B站链接自动解析默认关闭，显式 /B站解析 链接 才解析，失败
    必须回失败说明；按群开关主人/管理员 /B站解析 开/关/状态。

依赖 websockets 库，缺失时如实报错提示安装（--selftest 不需要）。

用法：cp config.example.json config.json 改好后
  pip install websockets
  python3 forward_onebot_reverse_ws.py
  python3 forward_onebot_reverse_ws.py --selftest
go-cqhttp / NapCat 两边配置示例见同目录 README。
"""
import argparse
import asyncio
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.normpath(os.path.join(
    HERE, "..", "..", "..", "core", "ruimiao_plugin.py"))

# 异步指令：后台慢慢做，桥接层已处理，不触发「刚才没响应」误报。
ASYNC_COMMANDS = ("说", "说话", "语音回", "唱歌", "编曲", "唱歌编曲",
                  "生图", "生视频", "画图", "改图", "面板", "深渊",
                  "speak", "sing", "arrange", "歌う", "編曲")
BILIBILI_LINK_RE = re.compile(r"(bilibili\.com|b23\.tv|BV[0-9A-Za-z]{10})", re.I)

DEFAULTS = {
    "listen_host": "127.0.0.1", "listen_port": 6700,
    "path": "/onebot/v11/ws",
    "access_token": "",            # 与 go-cqhttp/NapCat 两边一致；空=不校验（仅本机测试）
    "self_id": "",
    "group_whitelist": [],         # 批准群号；空=全部（仅测试，生产必填）
    "private_whitelist": [],
    "keywords": ["运势", "签到", "菜单", "海龟汤", "抽卡"],
    "trigger_prefix": "/",
    "nickname_map": {},            # QQ号 -> 昵称
    "admin_ids": [],
    "bilibili_auto_parse": False,
    "bilibili_switch_file": "bilibili_switches.json",
    "delivery_log": "delivery_log.jsonl",
    "core_path": "",
    "api_timeout": 30,
}


def load_cfg(path=None):
    cfg = dict(DEFAULTS)
    p = path or os.path.join(HERE, "config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["access_token"] = os.environ.get("ONEBOT_ACCESS_TOKEN") \
        or cfg["access_token"]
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


def should_forward(text, cfg):
    if not text:
        return False
    prefix = cfg.get("trigger_prefix", "/")
    if prefix and (text.startswith(prefix) or text.startswith("#")):
        return True
    return command_head(text) in cfg.get("keywords", [])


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


def parse_message_segments(event, self_id="", nickname_map=None):
    """OneBot 消息段/CQ 码 -> (纯文本, quoted, attachments)。
    @ 改昵称：自己的删掉，已知 @昵称，未知 @QQ号。"""
    nickname_map = {str(k): v for k, v in (nickname_map or {}).items()}
    msg = event.get("message", "")
    parts, quoted, attachments = [], None, []
    if isinstance(msg, list):
        for seg in msg:
            t = seg.get("type")
            data = seg.get("data") or {}
            if t == "text":
                parts.append(data.get("text", ""))
            elif t == "at":
                qq = str(data.get("qq", ""))
                if self_id and qq == str(self_id):
                    continue
                if qq == "all":
                    parts.append("@全体成员 ")
                else:
                    nick = data.get("name") or nickname_map.get(qq)
                    parts.append(f"@{nick} " if nick else f"@{qq} ")
            elif t == "reply":
                quoted = {"message_id": data.get("id")}
            elif t in ("image", "record", "video", "file"):
                attachments.append({"type": t, "file": data.get("file", ""),
                                    "url": data.get("url", "")})
    else:
        text = str(msg)
        m = re.search(r"\[CQ:reply,id=(\d+)\]", text)
        if m:
            quoted = {"message_id": m.group(1)}

        def at_sub(mo):
            qq = mo.group(1)
            if self_id and qq == str(self_id):
                return ""
            nick = nickname_map.get(qq)
            return f"@{nick} " if nick else f"@{qq} "

        text = re.sub(r"\[CQ:at,qq=(\d+|all)[^\]]*\]", at_sub, text)
        for mo in re.finditer(r"\[CQ:(image|record|video|file),"
                              r"file=([^,\]]+)", text):
            attachments.append({"type": mo.group(1), "file": mo.group(2)})
        parts.append(re.sub(r"\[CQ:[^\]]+\]", "", text))
    return "".join(parts).strip(), quoted, attachments


def check_access_token(cfg, headers, path):
    """校验反向连入的 token：Authorization Bearer 或 ?access_token=。
    配置没设 token 时放行（仅本机测试，README 有警告）。"""
    want = cfg.get("access_token") or ""
    if not want:
        return True
    auth = ""
    for k, v in (headers or {}).items():
        if k.lower() == "authorization":
            auth = v
    if auth.lower().startswith("bearer ") and auth[7:].strip() == want:
        return True
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(path or "").query)
    return (qs.get("access_token") or [""])[0] == want


class EchoManager:
    """API 调用 echo 配对：登记等待者、响应唤醒、断线全收尾。"""

    def __init__(self):
        self._counter = itertools.count(1)
        self._pending = {}

    def next_echo(self):
        return f"ruinyanbot-{next(self._counter)}"

    def register(self, echo, future):
        self._pending[echo] = future

    def resolve(self, payload):
        echo = payload.get("echo")
        fut = self._pending.pop(echo, None)
        if fut is not None and not fut.done():
            fut.set_result(payload)
            return True
        return False

    def fail_all(self, exc):
        pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(exc)

    def discard(self, echo):
        self._pending.pop(echo, None)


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


def parse_event(cfg, event):
    """整理事件；非消息/未批准群返回 None。"""
    if event.get("post_type") != "message":
        return None
    self_id = cfg.get("self_id") or event.get("self_id", "")
    text, quoted, attachments = parse_message_segments(
        event, self_id, cfg.get("nickname_map"))
    group_id = event.get("group_id")
    is_group = event.get("message_type") == "group"
    if is_group:
        wl = [str(g) for g in cfg.get("group_whitelist", [])]
        if wl and str(group_id) not in wl:
            return None  # 未批准群直接丢弃
    else:
        wl = [str(u) for u in cfg.get("private_whitelist", [])]
        if wl and str(event.get("user_id")) not in wl:
            return None
    sender = event.get("sender") or {}
    context = {"platform": "onebot-reverse-ws",
               "message_id": event.get("message_id"),
               "group_id": group_id, "quoted": quoted,
               "attachments": attachments}
    return {"text": text, "group_id": group_id, "is_group": is_group,
            "user_id": event.get("user_id"),
            "name": sender.get("card") or sender.get("nickname") or "群友",
            "message_id": event.get("message_id"), "context": context}


# ---------------------------------------------------------------- 服务端
class ReverseWSAdapter:
    def __init__(self, cfg):
        self.cfg = cfg
        self.log = DeliveryLog(cfg.get("delivery_log") or "delivery_log.jsonl")
        self.echo = EchoManager()
        self.ws = None  # 当前连入的客户端（单账号场景）

    async def api_call(self, action, params):
        if self.ws is None:
            raise ConnectionError("OneBot 客户端还没连进来（等反向连接）")
        echo = self.echo.next_echo()
        fut = asyncio.get_running_loop().create_future()
        self.echo.register(echo, fut)
        try:
            await self.ws.send(json.dumps(
                {"action": action, "params": params, "echo": echo},
                ensure_ascii=False))
            resp = await asyncio.wait_for(
                fut, timeout=float(self.cfg.get("api_timeout", 30)))
        except Exception:
            self.echo.discard(echo)
            raise
        if resp.get("status") not in ("ok", "async") and \
                resp.get("retcode") not in (0, None):
            raise RuntimeError(f"OneBot API {action} 失败：{resp}")
        return resp.get("data")

    async def send_reply(self, ev, text="", image_paths=None):
        segments = []
        if text:
            segments.append({"type": "text", "data": {"text": text}})
        for p in image_paths or []:
            segments.append({"type": "image",
                             "data": {"file": f"file://{p}"}})
        if not segments:
            return None
        key = (f"ob:{ev['group_id'] or ev['user_id']}:{ev['message_id']}:"
               f"{hash(text) & 0xffffffff:x}:{'|'.join(image_paths or [])}")
        if self.log.seen(key):
            return {"skipped": "duplicate"}
        if ev["is_group"]:
            action, params = "send_group_msg", {
                "group_id": ev["group_id"], "message": segments}
        else:
            action, params = "send_private_msg", {
                "user_id": ev["user_id"], "message": segments}
        try:
            data = await self.api_call(action, params)
        except Exception as e:
            # API 明确回失败=没送达；超时/断线=结果不明，不盲目重发
            kind = "not_delivered" if isinstance(e, RuntimeError) else "unknown"
            self.log.record(dedup_key=key, status=kind, error=str(e)[:300])
            raise
        self.log.record(dedup_key=key, status="sent",
                        message_id=(data or {}).get("message_id"))
        return data

    async def handle_event(self, event):
        ev = parse_event(self.cfg, event)
        if not ev or not ev["text"]:
            return None
        switches = load_switches(self.cfg)
        action, reply = bilibili_action(
            ev["text"], ev["group_id"] or ev["user_id"], self.cfg, switches,
            ev["user_id"])
        if action in ("switch_on", "switch_off"):
            save_switches(self.cfg, switches)
        if reply:
            return await self.send_reply(ev, text=reply)
        if action in ("parse", "auto"):
            r = await asyncio.to_thread(
                call_core, self.cfg, ev["text"], ev["name"], ev["user_id"],
                ev["group_id"], ev["context"])
            if not r.get("text"):
                r = {"text": "B站链接解析失败了：这边还没接上解析功能，"
                             "链接先存着，接上后就能看了。"}
            return await self._send_result(ev, r)
        if not should_forward(ev["text"], self.cfg):
            return None
        if is_async_command(ev["text"]):
            try:
                await self.send_reply(ev, text=wait_hint_text(True))
            except Exception as e:
                print("等待提示发送失败（继续做）：", e, file=sys.stderr)
        try:
            r = await asyncio.to_thread(
                call_core, self.cfg, ev["text"], ev["name"], ev["user_id"],
                ev["group_id"], ev["context"])
        except Exception as e:
            r = {"ok": False, "text": f"这条没处理成功：{e}"}
        return await self._send_result(ev, r)

    async def _send_result(self, ev, r):
        try:
            sys.path.insert(0, os.path.dirname(CORE)); import reserved_qq
            for a in reserved_qq.collect(r, ev.get("group_id")):
                await self.api_call(a["action"], a["params"])
        except Exception as e:
            print("reserved action error:", e, file=sys.stderr)
        images = r.get("image_paths") or \
            ([r["image_path"]] if r.get("image_path") else [])
        return await self.send_reply(ev, text=r.get("text") or "",
                                     image_paths=images)

    async def handler(self, ws, *args):
        # websockets 新旧版本 handler 签名不同：path/headers 兼容取
        path = getattr(ws, "path", None) or (args[0] if args else "")
        headers = {}
        req = getattr(ws, "request", None)
        if req is not None:
            headers = dict(req.headers)
            path = path or req.path
        elif hasattr(ws, "request_headers"):
            headers = dict(ws.request_headers)
        if not check_access_token(self.cfg, headers, path or ""):
            print("反向连接 token 校验失败，拒绝", file=sys.stderr)
            await ws.close(code=1008, reason="bad access_token")
            return
        self.ws = ws
        print(f"OneBot 客户端已反向连入：{path}")
        try:
            async for raw in ws:
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if "echo" in payload and "post_type" not in payload:
                    self.echo.resolve(payload)  # API 响应
                    continue
                if payload.get("post_type") == "meta_event":
                    continue  # lifecycle / heartbeat
                asyncio.ensure_future(self._safe_handle(payload))
        finally:
            if self.ws is ws:
                self.ws = None
            self.echo.fail_all(ConnectionError("OneBot 连接断开"))
            print("OneBot 客户端断开，等它重连…")

    async def _safe_handle(self, event):
        try:
            await self.handle_event(event)
        except Exception as e:
            print("处理失败：", e, file=sys.stderr)

    async def serve(self):
        import websockets
        async with websockets.serve(
                self.handler, self.cfg["listen_host"],
                int(self.cfg["listen_port"])):
            print(f"反向 WS 服务端监听 ws://{self.cfg['listen_host']}:"
                  f"{self.cfg['listen_port']}{self.cfg.get('path', '')}"
                  "，等 go-cqhttp/NapCat 连入")
            await asyncio.Future()  # 常驻


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    cfg = load_cfg(args.config)
    try:
        import websockets  # noqa: F401
    except ImportError:
        print("反向 WS 适配器需要 websockets 库：pip install websockets",
              file=sys.stderr)
        return 1
    asyncio.run(ReverseWSAdapter(cfg).serve())
    return 0


# ---------------------------------------------------------------- 自测
def selftest():
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name)

    cfg = dict(DEFAULTS, self_id="10000", group_whitelist=[12345],
               nickname_map={"20001": "阿明"}, admin_ids=[42],
               access_token="YOUR_TOKEN")
    ev = {"post_type": "message", "message_type": "group",
          "group_id": 12345, "user_id": 20002, "message_id": 9,
          "self_id": 10000,
          "sender": {"nickname": "阿珍"},
          "message": [{"type": "reply", "data": {"id": "5"}},
                      {"type": "at", "data": {"qq": "10000"}},
                      {"type": "text", "data": {"text": "/敲 "}},
                      {"type": "at", "data": {"qq": "20001"}},
                      {"type": "at", "data": {"qq": "20003"}},
                      {"type": "image", "data": {"file": "a.png",
                                                 "url": "https://example.invalid/a.png"}}]}
    parsed = parse_event(cfg, ev)
    check("@改昵称+引用段+图片段透传",
          parsed and parsed["text"] == "/敲 @阿明 @20003"
          and parsed["context"]["quoted"]["message_id"] == "5"
          and parsed["context"]["attachments"][0]["type"] == "image")
    check("未批准群丢弃",
          parse_event(cfg, dict(ev, group_id=99999)) is None)
    text, quoted, _ = parse_message_segments(
        {"message": "[CQ:reply,id=7][CQ:at,qq=10000]/菜单"}, "10000", {})
    check("CQ 码字符串解析", text == "/菜单"
          and quoted["message_id"] == "7")
    check("指令/异步名单",
          should_forward("/菜单", cfg) and should_forward("运势", cfg)
          and not should_forward("闲聊", cfg)
          and is_async_command("/唱歌 主题")
          and not is_async_command("/菜单"))
    check("access_token 校验（头/查询/错误）",
          check_access_token(cfg, {"Authorization": "Bearer YOUR_TOKEN"}, "/")
          and check_access_token(cfg, {}, "/onebot/v11/ws?access_token=YOUR_TOKEN")
          and not check_access_token(cfg, {"Authorization": "Bearer wrong"}, "/")
          and check_access_token(dict(cfg, access_token=""), {}, "/"))

    async def echo_test():
        mgr = EchoManager()
        e1, e2 = mgr.next_echo(), mgr.next_echo()
        loop = asyncio.get_running_loop()
        f1, f2 = loop.create_future(), loop.create_future()
        mgr.register(e1, f1)
        mgr.register(e2, f2)
        assert mgr.resolve({"echo": e2, "data": {"message_id": 1}})
        assert f2.result()["data"]["message_id"] == 1 and not f1.done()
        assert not mgr.resolve({"echo": "不存在的"})
        mgr.fail_all(ConnectionError("断线"))
        try:
            await f1
            return False
        except ConnectionError:
            return True

    check("echo 配对+断线收尾", asyncio.run(echo_test()))
    sw = {}
    check("B站默认不自动解析、显式才解析、开关权限",
          bilibili_action("https://b23.tv/xxxx", 12345, cfg, sw, 9)[0] is None
          and bilibili_action("/B站解析 https://b23.tv/xxxx", 12345, cfg,
                              sw, 9)[0] == "parse"
          and bilibili_action("/B站解析 开", 12345, cfg, sw, 9)[0] == "denied"
          and bilibili_action("/B站解析 开", 12345, cfg, sw, 42)[0]
          == "switch_on")
    print(f"selftest: {sum(ok)}/{len(ok)} passed")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
