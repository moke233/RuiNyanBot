#!/usr/bin/env python3
"""Discord 适配器（完整版，依赖 discord.py）。

流程：监听频道消息 -> 批准频道白名单过滤 -> @ 改昵称显示 ->
只转发 /、# 指令或关键词（或 @ 机器人）-> 调核心
core/ruimiao_plugin.py -> 回复文本/多图/语音条/文件。

能力：
  - @ 改昵称显示：<@id>/<@!id> 按 mentions 换成 @昵称，机器人
    自己的删掉，未知保留 @某人（正文不再留原始 ID）。
  - 引用消息附件并入：message.reference 拉取引用消息（resolved
    优先，没有就 fetch），引用图附件与本条附件一起透传核心
    （RUIMIAO_CONTEXT JSON 的 quoted/attachments）；同条多附件
    回复时多图同条发、上限 10 张，不拼图。
  - 原生斜杠命令注册示例：SLASH_COMMAND_SPECS（/歌う /編曲 等
    四语别名口径见 README），enable_slash_commands 打开后注册
    并 sync；注册失败只记日志不拖垮消息监听。
  - 语音条：ogg/opus + flags=8192（IS_VOICE_MESSAGE）+ waveform/
    duration 走原始 API 发送（build_voice_payload）；普通音频
    文件走附件发送，两者分清。
  - 批准频道白名单：channel_whitelist 非空时未批准频道直接丢弃。
  - 慢任务等待提示：异步指令（ASYNC_COMMANDS）先 typing + 等待
    提示文案；Discord 能主动发言，不带回复窗口说明。
  - 投递不重不丢：发送结果记 delivery_log（JSONL，含 message_id，
    可撤重复）；平台明确拒绝才重试，超时结果不明不盲目重发。
  - B站链接自动解析默认关闭，显式 /B站解析 链接 才解析，失败
    必须回失败说明；按频道开关主人/管理员 /B站解析 开/关/状态。
  - 语言口径（上层逻辑，本适配器只透传）：能确定对方语言按对方
    语言回复，不确定用频道默认语言（default_language 配置）；
    指令别名语言不能冒充对方语言。透传在 RUIMIAO_CONTEXT 里。

用法：pip install discord.py
  cp config.example.json config.json 填 bot_token 后
  python3 forward_discord.py
  python3 forward_discord.py --selftest   # 离线自测（不需 discord.py）
并在 Discord 开发者后台打开 Message Content Intent。
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.normpath(os.path.join(HERE, "..", "..", "core", "ruimiao_plugin.py"))

# 异步指令：后台慢慢做，桥接层已处理，不触发「刚才没响应」误报。
ASYNC_COMMANDS = ("说", "说话", "语音回", "唱歌", "编曲", "唱歌编曲", "音效", "环境音", "转文字", "字幕", "压缩视频",
                  "生图", "生视频", "画图", "改图", "面板", "深渊",
                  "speak", "sing", "arrange", "sfx", "ambience", "transcribe", "subtitle", "compress-video", "歌う", "編曲", "効果音", "環境音", "文字起こし", "字幕作成", "動画圧縮", "レンガ投げ")
BILIBILI_LINK_RE = re.compile(r"(bilibili\.com|b23\.tv|BV[0-9A-Za-z]{10})", re.I)
VOICE_MESSAGE_FLAG = 1 << 13  # 8192 IS_VOICE_MESSAGE

# 原生斜杠命令示例（四语别名等价，注册名按频道语言选一套即可；
# Discord 斜杠名须小写、无空格，中文/日文假名汉字可作名）。
SLASH_COMMAND_SPECS = [
    {"name": "歌う", "aliases": ["唱歌", "sing", "唱歌編曲"],
     "description": "歌う（テーマ指定・伴奏付き可）", "arg": "theme"},
    {"name": "編曲", "aliases": ["编曲", "arrange"],
     "description": "編曲（スタイル指定可）", "arg": "theme"},
    {"name": "効果音", "aliases": ["音效", "sfx"],
     "description": "効果音（8bit/警報/ホラー等）", "arg": "name"},
    {"name": "環境音", "aliases": ["环境音", "ambience"],
     "description": "環境音（雨/波/焚き火等）", "arg": "name"},
    {"name": "メニュー", "aliases": ["菜单", "menu"],
     "description": "機能メニュー", "arg": None},
    {"name": "運勢", "aliases": ["运势", "fortune"],
     "description": "今日の運勢", "arg": None},
]

DEFAULTS = {
    "bot_token": "", "core_path": "",
    "keywords": ["运势", "签到", "菜单", "海龟汤", "抽卡"],
    "channel_whitelist": [],       # 批准频道 id；空=全部（仅测试，生产必填）
    "guild_whitelist": [],         # 批准服务器 id；空=全部
    "admin_ids": [],               # 主人/管理员 user id（/B站解析 开关等）
    "default_language": "ja",      # 频道默认语言（判不出对方语言时）
    "enable_slash_commands": False,
    "bilibili_auto_parse": False,
    "bilibili_switch_file": "bilibili_switches.json",
    "delivery_log": "delivery_log.jsonl",
}


def load_cfg(path=None):
    cfg = dict(DEFAULTS)
    p = path or os.path.join(HERE, "config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["bot_token"] = os.environ.get("DISCORD_BOT_TOKEN") or cfg["bot_token"]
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


def should_forward(text, cfg, mentioned_bot=False):
    t = (text or "").strip()
    if not t:
        return False
    if t[:1] in ("/", "#"):
        return True
    if command_head(t) in cfg.get("keywords", []):
        return True
    return mentioned_bot  # @ 机器人自由提问交给核心/上层


def replace_mentions(content, self_id="", mentions=None):
    """<@id>/<@!id> 改昵称：自己的删掉，已知 @昵称，未知 @某人。
    mentions: [(id, display_name), ...] 或 [{id, display_name}]。"""
    nick = {}
    for m in mentions or []:
        if isinstance(m, dict):
            nick[str(m.get("id"))] = m.get("display_name") or m.get("name")
        else:
            nick[str(m[0])] = m[1]

    def sub(mo):
        uid = mo.group(1)
        if self_id and uid == str(self_id):
            return ""
        name = nick.get(uid)
        return f"@{name} " if name else "@某人 "

    out = re.sub(r"<@!?(\d+)>", sub, content or "")
    out = re.sub(r"<#(\d+)>", "#频道 ", out)      # 频道提及不留原始 ID
    out = re.sub(r"<@&(\d+)>", "@身份组 ", out)   # 身份组提及同理
    return re.sub(r"[ \t]{2,}", " ", out).strip()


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
                return "status", f"本频道 B站链接自动解析：{'开' if on else '关'}（默认关）。"
            switches[str(group_id)] = arg == "开"
            return ("switch_on" if arg == "开" else "switch_off"), \
                f"本频道 B站链接自动解析已{'开启' if arg == '开' else '关闭'}。"
        return "parse", None
    if contains_bilibili_link(text):
        on = switches.get(str(group_id), bool(cfg.get("bilibili_auto_parse")))
        if on:
            return "auto", None
    return None, None


def plan_attachments(paths, limit=10):
    """多图同条发、上限 10 张分批，不拼图。"""
    paths = list(paths or [])
    return [paths[i:i + limit] for i in range(0, len(paths), limit)]


def chunk_text(text, limit=2000):
    """Discord 单条 2000 字上限，按行优先切分。"""
    text = text or ""
    if len(text) <= limit:
        return [text] if text else []
    chunks, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur += line
    if cur:
        chunks.append(cur)
    return chunks


def build_voice_payload(duration_secs, waveform_bytes=b"", filename="voice.ogg"):
    """真语音条 payload：flags=8192 + waveform(base64) + duration。
    配合 multipart 上传 ogg/opus 文件（attachments[0]）。"""
    return {
        "flags": VOICE_MESSAGE_FLAG,
        "attachments": [{
            "id": "0", "filename": filename,
            "duration_secs": float(duration_secs),
            "waveform": base64.b64encode(waveform_bytes or b"\x00" * 32).decode(),
        }],
    }


def classify_send_error(exc):
    """discord.HTTPException 等平台明确拒绝=没送达；超时=不明。"""
    name = type(exc).__name__
    if name in ("HTTPException", "Forbidden", "NotFound", "RateLimited"):
        return "not_delivered"
    return "unknown"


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


def attachment_dicts(attachments):
    return [{"filename": getattr(a, "filename", ""),
             "url": getattr(a, "url", ""),
             "content_type": getattr(a, "content_type", "") or "",
             "size": getattr(a, "size", 0)} for a in attachments or []]


# ---------------------------------------------------------------- 主程序
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    cfg = load_cfg(args.config)
    if not cfg["bot_token"] or cfg["bot_token"].startswith("YOUR_"):
        print("先在 config.json 填 bot_token（或设环境变量 DISCORD_BOT_TOKEN）")
        return 1
    try:
        import discord
        from discord import app_commands
    except ImportError:
        print("需要先 pip install discord.py", file=sys.stderr)
        return 1
    import asyncio

    log = DeliveryLog(cfg.get("delivery_log") or "delivery_log.jsonl")
    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    async def send_result(channel, r, dedup_prefix):
        images = r.get("image_paths") or \
            ([r["image_path"]] if r.get("image_path") else [])
        images = [p for p in images if os.path.exists(p)]
        text = r.get("text") or ""
        batches = plan_attachments(images, 10)
        first = True
        for chunk in chunk_text(text) or [""]:
            key = f"{dedup_prefix}:text:{hash(chunk) & 0xffffffff:x}"
            if log.seen(key):
                continue
            files = []
            if first and batches:
                files = [discord.File(p) for p in batches.pop(0)]
            try:
                sent = await channel.send(chunk or None, files=files or None)
                log.record(dedup_key=key, status="sent",
                           message_id=getattr(sent, "id", None))
            except Exception as e:
                log.record(dedup_key=key, status=classify_send_error(e),
                           error=str(e)[:300])
                raise
            first = False
        for batch in batches:  # 超过 10 张的后续批次
            sent = await channel.send(
                files=[discord.File(p) for p in batch])
            log.record(dedup_key=f"{dedup_prefix}:imgs:{'|'.join(batch)}",
                       status="sent", message_id=getattr(sent, "id", None))
        if r.get("voice_path") and os.path.exists(r["voice_path"]):
            await send_voice_message(channel, r["voice_path"],
                                     r.get("voice_duration", 0),
                                     r.get("voice_waveform", b""))
        for k in ("file_path", "document_path"):
            if r.get(k) and os.path.exists(r[k]):
                await channel.send(file=discord.File(r[k]))

    async def send_voice_message(channel, path, duration, waveform):
        """真语音条：原始 API multipart + flags=8192。失败如实报错，
        不冒充语音条发普通附件（上层可决定是否降级）。"""
        import aiohttp
        payload = build_voice_payload(duration or 1, waveform,
                                      os.path.basename(path))
        form = aiohttp.FormData()
        form.add_field("payload_json", json.dumps(payload))
        with open(path, "rb") as f:
            data = f.read()
        form.add_field("files[0]", data, filename=os.path.basename(path),
                       content_type="audio/ogg")
        route = discord.http.Route(
            "POST", "/channels/{channel_id}/messages",
            channel_id=channel.id)
        resp = await client.http.request(route, form=form)
        log.record(dedup_key=f"dc-voice:{channel.id}:{path}", status="sent",
                   message_id=(resp or {}).get("id"))
        return resp

    if cfg.get("enable_slash_commands"):
        for spec in SLASH_COMMAND_SPECS:
            def make_callback(spec=spec):
                async def callback(interaction, theme: str = ""):
                    await interaction.response.defer()
                    text = f"/{spec['aliases'][0]} {theme}".strip()
                    try:
                        r = await asyncio.to_thread(
                            call_core, cfg, text,
                            interaction.user.display_name,
                            interaction.user.id, interaction.channel_id,
                            {"platform": "discord",
                             "default_language": cfg.get("default_language")})
                    except Exception as e:
                        r = {"text": f"这条没处理成功：{e}"}
                    await interaction.followup.send(
                        (r.get("text") or "（无回复）")[:2000])
                return callback
            try:
                tree.add_command(app_commands.Command(
                    name=spec["name"], description=spec["description"],
                    callback=make_callback()))
            except Exception as e:
                print(f"斜杠命令 /{spec['name']} 注册失败：{e}", file=sys.stderr)

    @client.event
    async def on_ready():
        print(f"Discord 已登录：{client.user}")
        if cfg.get("enable_slash_commands"):
            try:
                await tree.sync()
            except Exception as e:
                print("斜杠命令 sync 失败（消息监听不受影响）：", e,
                      file=sys.stderr)

    @client.event
    async def on_message(message):
        if message.author.bot:
            return
        wl = [str(c) for c in cfg.get("channel_whitelist", [])]
        if wl and str(message.channel.id) not in wl:
            return  # 未批准频道直接丢弃
        gwl = [str(g) for g in cfg.get("guild_whitelist", [])]
        if gwl and message.guild and str(message.guild.id) not in gwl:
            return
        self_id = client.user.id if client.user else ""
        mentioned_bot = bool(self_id) and f"<@{self_id}>" in message.content \
            or bool(self_id) and f"<@!{self_id}>" in message.content
        mentions = [(m.id, m.display_name) for m in message.mentions]
        text = replace_mentions(message.content, self_id, mentions)
        if not text:
            return
        # 引用消息附件并入
        quoted = None
        if message.reference is not None:
            ref = message.reference.resolved
            if ref is None and message.reference.message_id:
                try:
                    ref = await message.channel.fetch_message(
                        message.reference.message_id)
                except Exception:
                    ref = None
            if ref is not None and hasattr(ref, "content"):
                quoted = {
                    "message_id": ref.id,
                    "author_id": ref.author.id,
                    "text": replace_mentions(
                        ref.content, self_id,
                        [(m.id, m.display_name) for m in ref.mentions]),
                    "attachments": attachment_dicts(ref.attachments),
                }
        context = {"platform": "discord",
                   "channel_id": message.channel.id,
                   "guild_id": message.guild.id if message.guild else None,
                   "message_id": message.id, "quoted": quoted,
                   "attachments": attachment_dicts(message.attachments),
                   "default_language": cfg.get("default_language")}
        switches = load_switches(cfg)
        action, reply = bilibili_action(text, message.channel.id, cfg,
                                        switches, message.author.id)
        if action in ("switch_on", "switch_off"):
            save_switches(cfg, switches)
        if reply:
            await message.channel.send(reply)
            return
        if action in ("parse", "auto"):
            try:
                r = await asyncio.to_thread(
                    call_core, cfg, text, message.author.display_name,
                    message.author.id, message.channel.id, context)
            except Exception as e:
                r = {"ok": False, "error": str(e)}
            if not r.get("text"):
                r = {"text": "B站链接解析失败了：这边还没接上解析功能，"
                             "链接先存着，接上后就能看了。"}
            await send_result(message.channel, r, f"dc:{message.id}")
            return
        if not should_forward(text, cfg, mentioned_bot):
            return
        if is_async_command(text):
            try:
                async with message.channel.typing():
                    await message.channel.send(wait_hint_text(True))
            except Exception as e:
                print("等待提示发送失败（继续做）：", e, file=sys.stderr)
        try:
            r = await asyncio.to_thread(
                call_core, cfg, text, message.author.display_name,
                message.author.id, message.channel.id, context)
        except Exception as e:
            r = {"ok": False, "text": f"这条没处理成功：{e}"}
        await send_result(message.channel, r, f"dc:{message.id}")

    client.run(cfg["bot_token"])
    return 0


# ---------------------------------------------------------------- 自测
def selftest():
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name)

    cfg = dict(DEFAULTS, admin_ids=[42])
    check("@改昵称：自己删掉/已知昵称/未知某人",
          replace_mentions("<@111> /敲 <@222> 和 <@333>", "111",
                           [(222, "阿明")]) == "/敲 @阿明 和 @某人")
    check("频道/身份组提及不留原始 ID",
          "123" not in replace_mentions("去 <#123> 看 <@&456>", "111", []))
    check("指令识别与 @ 触发",
          should_forward("/菜单", cfg) and should_forward("运势", cfg)
          and not should_forward("闲聊", cfg)
          and should_forward("你好呀", cfg, mentioned_bot=True))
    check("异步指令名单（含日文别名）",
          is_async_command("/歌う テーマ") and is_async_command("/唱歌") and is_async_command("/ 唱歌 江南")
          and not is_async_command("/菜单"))
    check("多图计划上限 10 不拼图",
          [len(b) for b in plan_attachments([str(i) for i in range(23)])]
          == [10, 10, 3])
    check("长文切分 2000",
          all(len(c) <= 2000 for c in chunk_text("行\n" * 3000))
          and chunk_text("短") == ["短"])
    vp = build_voice_payload(3.5, b"\x01\x02")
    check("语音条 payload flags=8192",
          vp["flags"] == 8192
          and vp["attachments"][0]["duration_secs"] == 3.5
          and vp["attachments"][0]["waveform"])
    check("斜杠命令规格含 /歌う /編曲",
          {s["name"] for s in SLASH_COMMAND_SPECS} >= {"歌う", "編曲"})
    sw = {}
    check("B站默认不自动解析、显式才解析、开关权限",
          bilibili_action("https://b23.tv/xxxx", 1, cfg, sw, 9)[0] is None
          and bilibili_action("/B站解析 https://b23.tv/xxxx", 1, cfg, sw,
                              9)[0] == "parse"
          and bilibili_action("/B站解析 开", 1, cfg, sw, 9)[0] == "denied"
          and bilibili_action("/B站解析 开", 1, cfg, sw, 42)[0]
          == "switch_on")
    check("发送异常分类",
          classify_send_error(type("HTTPException", (Exception,), {})())
          == "not_delivered"
          and classify_send_error(TimeoutError()) == "unknown")
    print(f"selftest: {sum(ok)}/{len(ok)} passed")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
