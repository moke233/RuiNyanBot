#!/usr/bin/env python3
"""语音指令 (2026-12-19): /说 原样朗读(/说话 别名) + /语音回 AI语音回复。

- /说 <文字>(/说话 别名等价): TTS 生成后异步发语音条。
  限100字、每人冷却60秒(owner/rule_break 不受限), 对所有人开放。
  无参进入追问状态(prompt_cmd, 各桥按群+发送者存10分钟, 下一条
  不带斜杠/@的消息即朗读文本; TG 原生命令点选即发送没法带参, 靠这个接)。
- /语音回 <问题>: dispatch 返回 needs_ai + voice_reply 标记入队; 无参同理
  追问, 下一条消息即问题。
  文字回复, 各桥 cmdSend 在发送路径拦截 voice_reply 条目, 确定性调用本文件
  `deliver` 做 TTS 并投递语音条(2026-12-19 修: 不再靠 ai_text 指示 worker
  跑脚本, worker 安全检查不执行队列指定脚本, 两次实测都只回文字)。
投递与 sing.py 同路: QQ 群 send-group-voice / 私聊 send-owner-voice;
TG/DC 写 data/sing_queue.jsonl 各桥消费发音频。
声线由环境变量 TTS_VOICE 指定(默认空=TTS 服务默认声线; 想要
日系高音俏皮少女声这类效果, 在私有配置里填对应声线 ID, 不入仓;
注意有些服务的 default 是男声, 别默认串男声)。TTS 命令由
TTS_CMD 指定(默认 PATH 里的 tts)。QQ 投递走 QQ_BRIDGE_CMD,
纯本地没配桥接时如实失败。详见 core/music.md。
"""
import argparse, fcntl, json, os, re, shutil, subprocess, sys, time, uuid
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("VOICE_CMD_STATE_PATH") or os.path.join(DATA, "voice_cmd_state.json")
QUEUE_PATH = os.environ.get("SING_QUEUE_PATH") or os.path.join(DATA, "sing_queue.jsonl")
JOBS_DIR = os.path.join(DATA, "voice_jobs")
VOICE_DIR = os.path.join(DATA, "voice")
TTS = os.environ.get("TTS_CMD") or "tts"
VOICE = os.environ.get("TTS_VOICE") or ""  # 私有配置填声线 ID, 不入仓
TZ = ZoneInfo("Asia/Shanghai")
MAX_CHARS = 100
COOLDOWN_SECS = 60

TEXTS = {
    "zh": {
        "usage_say": "想让我说什么？直接发文字就行（100字内）。",
        "usage_voice": "想问什么？直接发问题就行，我用语音回你。",
        "too_long": "太长啦，朗读限100字内，缩短一点再喊我。",
        "cooldown": "刚说过啦，歇{secs}秒再喊我说话。",
        "fail": "语音没生成出来，稍后再试。",
        "voice_fail": "语音生成好了但没发出去（多半是群里没开机器人主动发言）。原文：{text}",
    },
    "zh-tw": {
        "usage_say": "想讓我說什麼？直接發文字就行（100字內）。",
        "usage_voice": "想問什麼？直接發問題就行，我用語音回你。",
        "too_long": "太長啦，朗讀限100字內，縮短一點再喊我。",
        "cooldown": "剛說過啦，歇{secs}秒再喊我說話。",
        "fail": "語音沒生成出來，稍後再試。",
        "voice_fail": "語音生成好了但沒發出去（多半是群裡沒開機器人主動發言）。原文：{text}",
    },
    "ja": {
        "usage_say": "何て言ってほしい？そのまま文章を送ってね（100文字以内）。",
        "usage_voice": "何を聞きたい？そのまま質問を送ってね、ボイスで答えるよ。",
        "too_long": "長すぎるよ、読み上げは100文字以内でお願い。",
        "cooldown": "さっき喋ったばかり、{secs}秒休ませてね。",
        "fail": "ボイスが作れなかった、少し待ってまた試してね。",
        "voice_fail": "ボイスはできたけど送れなかった。原文：{text}",
    },
    "en": {
        "usage_say": "What should I say? Just send the text (max 100 chars).",
        "usage_voice": "What do you want to ask? Just send your question and I'll answer by voice.",
        "too_long": "Too long — reading aloud is capped at 100 characters.",
        "cooldown": "Just spoke — give me {secs}s before the next one.",
        "fail": "Voice generation failed, try again later.",
        "voice_fail": "Voice was ready but couldn't be sent. Text: {text}",
    },
}

def detect_text_lang(text):
    """按文本判说话者语言: 假名->ja, 拉丁字母占优->en, 汉字->zh, 无线索->None。
    与 Discord replyLang 同口径(纯汉字判中文)。"""
    t = text or ""
    if re.search(r"[ぁ-んァ-ヶー]", t):
        return "ja"
    letters = len(re.findall(r"[A-Za-z]", t))
    cjk = len(re.findall(r"[一-鿿]", t))
    if letters and letters > cjk * 2:
        return "en"
    if cjk:
        return "zh"
    if letters:
        return "en"
    return None

# 明确要求语言识别(2026-12-19项目口径): 对方明说用某语言回/说时, 要求语言
# 优先于 owner 日文例外和对方语言/频道语言。只认带要求语境的说法
# (用X语回/说几句X语/X语说一句/X語で話して/in English), 不认单纯提及
# (学英语/英语考试不触发)。
LANG_REQ_NAMES = [
    ("zh", r"中文|汉语|漢語|普通话|中国語|chinese"),
    ("ja", r"日语|日文|日本语|日本語|japanese"),
    ("en", r"英语|英文|英語|english"),
    ("ko", r"韩语|韩文|朝鲜语|韓国語|korean"),
    ("fr", r"法语|法文|フランス語|french"),
    ("de", r"德语|德文|ドイツ語|german"),
    ("es", r"西班牙语|西语|スペイン語|spanish"),
    ("ru", r"俄语|俄文|ロシア語|russian"),
    ("it", r"意大利语|イタリア語|italian"),
    ("pt", r"葡萄牙语|ポルトガル語|portuguese"),
    ("th", r"泰语|thai"),
    ("vi", r"越南语|vietnamese"),
    ("ar", r"阿拉伯语|arabic"),
    ("hi", r"印地语|hindi"),
    ("nl", r"荷兰语|dutch"),
    ("pl", r"波兰语|polish"),
    ("id", r"印度尼西亚语|印尼语|indonesian"),
    ("ms", r"马来语|malay"),
]
def requested_lang(text):
    t = str(text or "")
    for code, names in LANG_REQ_NAMES:
        if re.search(r"(用|以|拿|改用|换成|換成|改成|切换到|切換到)\s*(?:%s)" % names, t, re.I):
            return code
        if re.search(r"(说|講|讲|来|念|读|讀)\s*(几句|一句|两句|点|些|一下)?\s*(?:%s)" % names, t, re.I):
            return code
        if re.search(r"(?:%s)\s*(说|講|讲|回|回复|回答|念|读|讀|听听|来一句|来几句)" % names, t, re.I):
            return code
        if re.search(r"(?:%s)で\s*(話|答|言|返|喋|お願い)" % names, t, re.I):
            return code
        if re.search(r"\b(in|speak|speaking|reply in|answer in|switch to|talk in)\s+(?:%s)\b" % names, t, re.I):
            return code
    return None

TTS_LANGS = {"ar","bn","zh","nl","en","fr","de","hi","id","it","ja","ko","ms","pl","pt","es","ta","te","th","tr","vi"}

def texts_for(lang):
    return TEXTS.get(lang) or TEXTS.get("zh" if lang in ("zh","zh-tw") else "en")

def _norm_lang(lang):
    return lang if lang in TEXTS else None

def speaker_lang(ctx, text=None):
    """对方(触发者)语言, 与回复语言逻辑一致(2026-12-19项目口径):
    只有 owner 在 Discord 是例外(中文触发也日文); 否则按对方语言——
    参数文本判定优先(dispatch 的 trigger_lang 是指令别名语言, 如 /読み上げ
    恒 ja、/say 恒 en, 不能代表对方), 其次 trigger_lang, menu_lang 兜底。
    例外: TG 原生命令名被迫英文(/voice /say 点选即发), 别名 en 不是对方
    说英文的证据, 无参时按频道语言(menu_lang, TG中文群 zh)回追问文案,
    不能串成英文(2026-12-19实测)。QQ/DC 主动打英文指令仍算英文证据。"""
    req = requested_lang(text) or ctx.get("requested_lang") or ctx.get("voice_lang")
    if req:
        return req
    if ctx.get("is_owner") and str(ctx.get("platform") or "").lower() == "dc":
        return "ja"
    detected = detect_text_lang(text)
    if detected:
        return detected
    trigger = _norm_lang(ctx.get("trigger_lang"))
    if trigger and trigger != "en":
        return trigger
    if str(ctx.get("platform") or "").lower() == "tg":
        return _norm_lang(ctx.get("menu_lang")) or "zh"
    return trigger or _norm_lang(ctx.get("menu_lang")) or "zh"

def lang_of(ctx, text=None):
    return speaker_lang(ctx, text)

def say_tts_lang(text, ctx):
    # 朗读例外(2026-12-19项目口径): 按实际发的文本语言读——中文读中文、
    # 日文读日文、英文读英文, owner 在 Discord 发中文也读中文(日语汉字
    # 读法读中文很怪), 不适用 owner 例外。文本判不出(纯数字/符号/太短)
    # 才兜底频道(menu_lang)/对方(trigger_lang)语言。
    if isinstance(ctx, str):
        ctx = {"trigger_lang": ctx}
    lang = (detect_text_lang(text) or _norm_lang(ctx.get("menu_lang"))
            or _norm_lang(ctx.get("trigger_lang")) or "zh")
    return "zh" if lang == "zh-tw" else lang

def tts_lang(text, ctx):
    # 语种按对方语言: owner+Discord->ja; 否则 trigger_lang(对方语言)优先,
    # menu_lang/群默认兜底, 都没有才文本检测。ctx 也可传旧式语言字符串。
    if isinstance(ctx, str):
        ctx = {"trigger_lang": ctx}
    # 明确要求语言/桥接层已定语言优先于 owner 例外(2026-12-19):
    # 各桥 deliver ctx 的 trigger/menu 即回复语言(owner无要求时DC为ja),
    # 直接信任; 都没有才 owner+DC 兜底 ja。
    lang = (ctx.get("requested_lang") or ctx.get("voice_lang")
            or ctx.get("trigger_lang") or ctx.get("menu_lang")
            or detect_text_lang(text)
            or ("ja" if ctx.get("is_owner")
                and str(ctx.get("platform") or "").lower() == "dc" else "zh"))
    return "zh" if lang == "zh-tw" else lang


def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            state = json.load(open(STATE_PATH, encoding="utf-8"))
        except Exception:
            state = {}
        result = fn(state)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

def job_ctx(ctx, text=None):
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    group_kind = ctx.get("group_kind") or ("c2c" if not group_key or group_key.startswith("c2c:") else "group")
    return {"platform": platform, "group_key": group_key, "group_kind": group_kind,
            "is_owner": bool(ctx.get("is_owner")), "lang": speaker_lang(ctx, text),
            "msg_id": ctx.get("msg_id") or "", "proactive": ctx.get("proactive") or "unknown",
            "name": ctx.get("name") or ""}

def spawn_worker(job):
    os.makedirs(JOBS_DIR, exist_ok=True)
    job_path = os.path.join(JOBS_DIR, f"{job['id']}.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    os.chmod(job_path, 0o600)
    if os.environ.get("VOICE_CMD_NO_SPAWN"):
        return job_path
    logf = open(os.path.join(DATA, "voice_cmd_worker.log"), "a", encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "worker", job_path],
                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                     start_new_session=True, cwd=BASE)
    return job_path

def cmd_say(ctx, arg):
    text = (arg or "").strip()
    lang = speaker_lang(ctx, text)
    T = texts_for(lang)
    if not text:
        return {"ok": True, "text": T["usage_say"], "prompt_cmd": "说"}
    if len(text) > MAX_CHARS:
        return {"ok": True, "text": T["too_long"]}
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    bypass = bool(ctx.get("is_owner") or ctx.get("rule_break") or ctx.get("internal"))
    now = time.time()
    if not bypass:
        def check(state):
            users = state.setdefault("users", {})
            wait = COOLDOWN_SECS - (now - float(users.get(uid) or 0))
            if wait > 0:
                return int(wait) + 1
            users[uid] = now
            return 0
        wait = with_state(check)
        if wait:
            return {"ok": True, "text": T["cooldown"].format(secs=wait)}
    job = {"id": uuid.uuid4().hex[:12], "kind": "say", "text": text,
           "tts_lang": say_tts_lang(text, ctx),
           "at": now, **job_ctx(ctx, text)}
    spawn_worker(job)
    return {"ok": True, "text": "", "voice_job": job["id"]}

def cmd_voice_reply(ctx, arg):
    q = (arg or "").strip()
    lang = speaker_lang(ctx, q)
    T = texts_for(lang)
    if not q:
        return {"ok": True, "text": T["usage_voice"], "prompt_cmd": "语音回"}
    if lang not in TTS_LANGS:
        ai_text = (
            f"【语言要求】{ctx.get('name','群友')} 要求用 {lang} 语言回复：{q}\n"
            f"该语言语音合成不支持, 改用文字回复并明说一句语音不支持该语言、"
            f"先用文字回。按 {lang} 语言回答。")
        return {"ok": True, "needs_ai": True, "voice_reply": False,
                "voice_lang": lang, "ai_text": ai_text}
    ai_text = (
        f"【语音回】{ctx.get('name','群友')} 用 /语音回 问：{q}\n"
        f"要求：像正常 @ 对话一样回答，但回复要适合朗读——口语化、简短（150字内）、"
        f"不要 markdown/链接/列表符号。直接用普通文字回复即可，桥接层会自动把回复"
        f"转成语音条发送（不要跑任何脚本、不要另发文字确认）。"
        f"按回复语言回答（明确要求某语言时按要求语言；否则 Discord 跟随触发者语言，owner 中文触发也用日文）。"
    )
    return {"ok": True, "needs_ai": True, "voice_reply": True,
            "voice_lang": lang, "ai_text": ai_text}

def cmd_deliver(ctx, arg):
    text = (arg or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    job = {"id": uuid.uuid4().hex[:12], "kind": "voice_reply", "text": text[:500],
           "tts_lang": tts_lang(text, ctx), "at": time.time(), **job_ctx(ctx)}
    if os.environ.get("VOICE_CMD_NO_SPAWN"):
        spawn_worker(job)
        return {"ok": True, "voice_job": job["id"], "dry_run": True}
    ok = run_worker(job)
    return {"ok": ok, "voice_job": job["id"],
            **({} if ok else {"error": "voice deliver failed"})}

def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)

def queue_entry(job, text, audio_path=None):
    entry = {"id": job["id"], "platform": job["platform"], "group_key": job["group_key"],
             "group_kind": job.get("group_kind") or "group", "kind": "voice",
             "text": text, "audio_path": audio_path, "title": "锐喵说话",
             "status": "pending", "at": time.time()}
    fd = os.open(QUEUE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with open(QUEUE_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.chmod(QUEUE_PATH, 0o600)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _qq_bridge_argv():
    """QQ 投递桥接 CLI 命令前缀: 环境变量 QQ_BRIDGE_CMD 指向桥接本体
    (如 adapters/qq/bridge.mjs, .mjs/.js 自动用 node 跑; 也可填可执行文件
    或带参数的命令)。纯本地模式没配桥接时返回 None, 投递如实失败,
    不装成功。"""
    import shlex
    parts = shlex.split(os.environ.get("QQ_BRIDGE_CMD") or "")
    if not parts:
        return None
    if len(parts) == 1 and parts[0].endswith((".mjs", ".js")):
        return ["node", parts[0]]
    return parts

def qq_cli(args, stdin_text=None):
    argv = _qq_bridge_argv()
    if not argv:
        log("qq", args[0], "fail QQ_BRIDGE_CMD 未配置(纯本地模式无桥接)")
        return False
    out = subprocess.run([*argv, *args],
                         input=stdin_text, capture_output=True, text=True, timeout=120)
    ok = '"sent"' in (out.stdout or "")
    log("qq", args[0], "ok" if ok else f"fail {(out.stdout or out.stderr or '')[-160:]}")
    return ok

def deliver_audio(job, audio_path):
    if job["platform"] == "qq":
        if job["group_kind"] == "c2c":
            if not job["is_owner"]:
                log(job["id"], "qq c2c non-owner, cannot deliver")
                return False
            return qq_cli(["send-owner-voice", "--file", audio_path])
        # 主动发言未确认: 直接被动回复原消息; 已确认 ok 但主动失败也降级被动
        if job.get("proactive") != "ok" and job.get("msg_id"):
            if qq_cli(["send-group-voice-reply", job["group_key"], job["msg_id"],
                       "--file", audio_path]):
                return True
        elif qq_cli(["send-group-voice", job["group_key"], "--file", audio_path]):
            return True
        elif job.get("msg_id") and qq_cli(["send-group-voice-reply", job["group_key"],
                                           job["msg_id"], "--file", audio_path]):
            return True
        T = texts_for(job["lang"])
        fail_text = T["voice_fail"].format(text=job["text"][:200])
        if job.get("msg_id"):
            qq_cli(["send-group-reply", job["group_key"], job["msg_id"]], stdin_text=fail_text)
        else:
            qq_cli(["send-group", job["group_key"]], stdin_text=fail_text)
        return False
    queue_entry(job, f"🎙️ {job['text'][:200]}", audio_path)
    return True

def deliver_fail(job):
    T = texts_for(job["lang"])
    if job["platform"] == "qq":
        if job["group_kind"] == "c2c":
            if job["is_owner"]:
                qq_cli(["notify-owner"], stdin_text=T["fail"])
        elif job.get("proactive") != "ok" and job.get("msg_id"):
            qq_cli(["send-group-reply", job["group_key"], job["msg_id"]], stdin_text=T["fail"])
        else:
            if not qq_cli(["send-group", job["group_key"]], stdin_text=T["fail"]) and job.get("msg_id"):
                qq_cli(["send-group-reply", job["group_key"], job["msg_id"]], stdin_text=T["fail"])
    else:
        queue_entry(job, T["fail"], None)

def run_worker(job):
    if job.get("tts_lang") not in TTS_LANGS:
        # TTS不支持该语言: 明说改文字, 把回复原文发出去不丢内容
        note = "（该语言语音合成不支持，先用文字回）"
        if job["platform"] == "qq":
            if job["group_kind"] == "c2c":
                if job["is_owner"]:
                    qq_cli(["notify-owner"], stdin_text=job["text"] + note)
            elif job.get("msg_id"):
                qq_cli(["send-group-reply", job["group_key"], job["msg_id"]],
                       stdin_text=job["text"] + note)
            else:
                qq_cli(["send-group", job["group_key"]], stdin_text=job["text"] + note)
        else:
            queue_entry(job, job["text"] + note, None)
        return True
    try:
        os.makedirs(VOICE_DIR, exist_ok=True)
        dest = os.path.join(VOICE_DIR, f"say-{job['id']}.mp3")
        if not (os.path.exists(TTS) or shutil.which(TTS)):
            log(job["id"], "tts missing:", TTS,
                "(配 TTS_CMD 指向 TTS 命令, 见 core/music.md)")
            deliver_fail(job)
            return False
        cmd = [TTS, "speak", "--language", job["tts_lang"],
               "--text-stdin", "--output", dest]
        if VOICE:
            cmd[2:2] = ["--voice", VOICE]
        out = subprocess.run(cmd,
                             input=job["text"], capture_output=True, text=True, timeout=180)
        size = os.path.getsize(dest) if os.path.exists(dest) else 0
        log(job["id"], job["kind"], "tts rc=", out.returncode, "size=", size,
            (out.stderr or "")[-120:] if out.returncode else "")
        if out.returncode != 0 or size < 1024:
            deliver_fail(job)
            return False
        return deliver_audio(job, dest)
    except Exception as e:
        log(job["id"], "worker exception", type(e).__name__, str(e)[:160])
        try:
            deliver_fail(job)
        except Exception:
            pass
        return False

def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("job", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    if a.sub == "worker":
        job = json.load(open(a.job, encoding="utf-8"))
        ok = run_worker(job)
        log(job["id"], "done delivered=", ok)
        return
    ctx = json.loads(a.ctx)
    if a.sub == "say":
        print(json.dumps(cmd_say(ctx, a.arg), ensure_ascii=False))
    elif a.sub == "voice_reply":
        print(json.dumps(cmd_voice_reply(ctx, a.arg), ensure_ascii=False))
    elif a.sub == "deliver":
        print(json.dumps(cmd_deliver(ctx, a.arg), ensure_ascii=False))
    else:
        print(json.dumps({"ok": False, "error": "unknown sub"}, ensure_ascii=False))

if __name__ == "__main__":
    main()
