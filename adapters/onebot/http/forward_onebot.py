#!/usr/bin/env python3
"""OneBot v11 HTTP 转发适配器（go-cqhttp / NapCat / Gensokyo）。

模式 A（默认）：起本地 HTTP 服务接收 OneBot HTTP 上报事件，
  在 go-cqhttp/NapCat 配置里把 post 地址指到 http://本机:端口/ 即可。
模式 B（--poll）：用 go-cqhttp 私有扩展 get_updates 长轮询拉事件
  （NapCat/Gensokyo 无此接口，请用模式 A 或 WS 适配器）。

收到群/私聊消息 -> 提取纯文本（剥 CQ 码与 @机器人）-> 只转发斜杠指令
或配置关键词 -> 调核心 ruimiao_plugin.py -> send_group_msg/send_private_msg 发回。
纯标准库。配置见 config.example.json，复制为 config.json 后改。
共享口径见 ../../COMMON.md；离线自测：--selftest。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.normpath(os.path.join(HERE, "..", "..", "..", "core", "ruimiao_plugin.py"))

DEFAULTS = {
    "api_base": "http://127.0.0.1:5700",
    "access_token": "",
    "listen_host": "127.0.0.1",
    "listen_port": 5701,
    "self_id": "",
    "group_whitelist": [],          # 空=全部群；填群号列表则只处理这些群
    "keywords": ["运势", "签到", "菜单", "海龟汤", "抽卡"],
    "trigger_prefix": "/",          # 斜杠指令前缀；空字符串=任意文本都转发
    "core_path": "",                # 留空=包内核心入口
    "nickname_map": {},             # QQ号 -> 昵称（@ 改昵称显示）
}

# 异步指令：后台慢慢做，桥接层已处理，不触发「刚才没响应」误报。
# B站链接自动解析默认关闭（见 ../../COMMON.md），显式 /B站解析 才解析。
ASYNC_COMMANDS = ("说", "说话", "语音回", "唱歌", "编曲", "唱歌编曲",
                  "生图", "生视频", "画图", "改图", "面板", "深渊",
                  "speak", "sing", "arrange", "歌う", "編曲")


def command_head(text):
    t = (text or "").strip().replace("／", "/")
    if t[:1] in ("/", "#"):
        t = t[1:].strip()
    return t.split()[0] if t.split() else ""


def is_async_command(text):
    head = command_head(text)
    return any(head == c or head.startswith(c) for c in ASYNC_COMMANDS)


def wait_hint_text(can_proactive=True):
    base = "收到啦，这个要花一点时间，做好了马上发出来，稍等一下哦。"
    if can_proactive:
        return base
    return base + "要是等太久还没发出来就是回复窗口过了，再 @ 我一下就行。"


def load_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def extract_text(event, self_id="", nickname_map=None):
    """从 OneBot 事件提取纯文本：支持消息段数组与 CQ 码字符串。"""
    msg = event.get("message", "")
    parts = []
    if isinstance(msg, list):
        for seg in msg:
            t = seg.get("type")
            if t == "text":
                parts.append(seg.get("data", {}).get("text", ""))
            elif t == "at":
                qq = str(seg.get("data", {}).get("qq", ""))
                if self_id and qq == str(self_id):
                    continue  # @机器人 本身剥掉
                nick = seg.get("data", {}).get("name") or \
                    (nickname_map or {}).get(qq)
                parts.append(f"@{nick} " if nick else f"@{qq} ")
    else:
        text = str(msg)
        if self_id:
            text = re.sub(r"\[CQ:at,qq=%s\]" % re.escape(str(self_id)), "", text)
        text = re.sub(r"\[CQ:[^\]]+\]", "", text)
        parts.append(text)
    return "".join(parts).strip()


def should_forward(text, cfg):
    if not text:
        return False
    prefix = cfg.get("trigger_prefix", "/")
    if prefix and text.startswith(prefix):
        return True
    first = text.split()[0] if text.split() else ""
    return first in cfg.get("keywords", [])


def call_core(cfg, text, name, user_id, group):
    core = cfg.get("core_path") or CORE
    p = subprocess.run(
        [sys.executable, core, text, "--name", str(name),
         "--user-id", str(user_id), "--group", str(group or "")],
        capture_output=True, text=True, timeout=90)
    lines = (p.stdout or "").strip().splitlines()
    if lines:
        return json.loads(lines[-1])
    return {"ok": False, "error": "核心无输出"}


def api_call(cfg, action, params):
    url = cfg["api_base"].rstrip("/") + "/" + action
    data = json.dumps(params).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    if cfg.get("access_token"):
        req.add_header("Authorization", "Bearer " + cfg["access_token"])
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def handle_event(cfg, event):
    if event.get("post_type") != "message":
        return None
    self_id = cfg.get("self_id") or event.get("self_id", "")
    text = extract_text(event, self_id, cfg.get("nickname_map"))
    if not should_forward(text, cfg):
        return None
    sender = event.get("sender", {}) or {}
    name = sender.get("card") or sender.get("nickname") or str(event.get("user_id"))
    user_id = event.get("user_id")
    group_id = event.get("group_id")
    if event.get("message_type") == "group":
        wl = [str(g) for g in cfg.get("group_whitelist", [])]
        if wl and str(group_id) not in wl:
            return None
    reply = call_core(cfg, text, name, user_id, group_id)
    try:
        sys.path.insert(0, os.path.dirname(CORE)); import reserved_qq
        for a in reserved_qq.collect(reply, group_id):
            api_call(cfg, a["action"], a["params"])
    except Exception as e:
        print("reserved action error:", e, file=sys.stderr)
    if not reply.get("ok") and not reply.get("text"):
        return None
    msg = reply.get("text", "")
    if reply.get("image_path"):
        msg += f"\n[CQ:image,file=file://{reply['image_path']}]"
    if event.get("message_type") == "group":
        return api_call(cfg, "send_group_msg",
                        {"group_id": group_id, "message": msg})
    return api_call(cfg, "send_private_msg",
                    {"user_id": user_id, "message": msg})


def serve(cfg):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                event = json.loads(body.decode() or "{}")
                handle_event(cfg, event)
            except Exception as e:
                print("handle error:", e, file=sys.stderr)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def log_message(self, *a):
            pass

    srv = HTTPServer((cfg["listen_host"], int(cfg["listen_port"])), Handler)
    print(f"listening on {cfg['listen_host']}:{cfg['listen_port']}")
    srv.serve_forever()


def poll(cfg):
    offset = 0
    while True:
        try:
            resp = api_call(cfg, "get_updates",
                            {"offset": offset, "timeout": 30})
            for event in resp.get("data", []) or []:
                offset = max(offset, int(event.get("update_id", 0)) + 1)
                try:
                    handle_event(cfg, event)
                except Exception as e:
                    print("handle error:", e, file=sys.stderr)
        except Exception as e:
            print("poll error:", e, file=sys.stderr)
            import time
            time.sleep(5)


def selftest():
    cfg = dict(DEFAULTS, nickname_map={"20001": "阿明"})
    ev = {"message": [{"type": "at", "data": {"qq": "10000"}},
                      {"type": "text", "data": {"text": "/敲 "}},
                      {"type": "at", "data": {"qq": "20001"}}]}
    checks = [
        ("@自己删掉+昵称", extract_text(ev, "10000", cfg["nickname_map"])
         == "/敲 @阿明"),
        ("指令识别", should_forward("/菜单", cfg)
         and should_forward("运势", cfg)
         and not should_forward("闲聊", cfg)),
        ("异步指令名单", is_async_command("/唱歌 主题")
         and not is_async_command("/菜单")),
        ("等待提示口径", "再 @ 我一下" in wait_hint_text(False)
         and "回复窗口" not in wait_hint_text(True)),
    ]
    for name, cond in checks:
        print(("PASS " if cond else "FAIL ") + name)
    print(f"selftest: {sum(c for _, c in checks)}/{len(checks)} passed")
    return 0 if all(c for _, c in checks) else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    ap.add_argument("--poll", action="store_true", help="get_updates 长轮询模式")
    ap.add_argument("--selftest", action="store_true", help="离线自测")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())
    cfg = load_config(args.config)
    poll(cfg) if args.poll else serve(cfg)
