#!/usr/bin/env python3
"""音效合成 + 环境音 (2026-12-22 本地轻量功能第一批)。

/音效 <名字>: 梗音效/8bit/警报/恐怖等, 纯合成无素材。
/环境音 <名字> [秒数]: 雨声/海浪/篝火/深夜电台等, 纯合成无素材,
默认30秒, 可带 10-60 秒。
纯标准库合成 (22050Hz 单声道), 有 ffmpeg 转 mp3, 没有就发 wav;
纯本地/非智能体模式可直接用。所有人可用, 每人冷却30秒
(指定的人不受限), 单渲队列等待满3个婉拒, 不堵唱歌/编曲。
投递复用 sing.py 的 QQ/TG/DC 通道。随机种子=名字+请求者+时间,
同名每次略有不同 (环境音尤其)。
"""
import argparse, fcntl, hashlib, json, math, os, random, re, shutil
import struct, subprocess, sys, time, uuid, wave
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("SFX_STATE_PATH") or os.path.join(DATA, "sfx_state.json")
JOBS_DIR = os.path.join(DATA, "sfx_jobs")
ARCHIVE_DIR = os.environ.get("SFX_ARCHIVE_DIR") or os.path.join(DATA, "sfx_archive")
TZ = ZoneInfo("Asia/Shanghai")
SR = 22050
COOLDOWN_SECS = 30
QUEUE_MAX_WAITING = 3
AMBIENT_DEFAULT = 30
AMBIENT_MIN, AMBIENT_MAX = 10, 60

TEXTS = {
    "zh": {
        "sfx_usage": ("想听什么音效？直接回名字就行（10分钟内有效）：\n"
                      "· 8bit：跳跃/金币/升级/失败/激光\n"
                      "· 梗向：叮/心跳/爆炸/警报/恐怖/滑哨/敲门\n"
                      "· 也可以回「随机」让我抽一个\n"
                      "环境音发 /环境音 雨声 这样"),
        "amb_usage": ("想听什么环境音？直接回名字就行（10分钟内有效）：\n"
                      "· 雨声/雷雨/海浪/篝火/溪流/森林/虫鸣/风声/深夜电台\n"
                      "· 可带时长，比如「雨声 60」是60秒（10-60秒，默认30秒）\n"
                      "· 也可以回「随机」让我抽一个"),
        "unknown_sfx": "「{arg}」这个音效我还没学会合成。有的：跳跃/金币/升级/失败/激光/叮/心跳/爆炸/警报/恐怖/滑哨/敲门，或者回「随机」。",
        "unknown_amb": "「{arg}」这个环境音我还没学会合成。有的：雨声/雷雨/海浪/篝火/溪流/森林/虫鸣/风声/深夜电台，或者回「随机」。",
        "accepted": "🔊 在合成了，稍等一下，好了发语音条~",
        "queued": "🔊 排上了，前面还有{pos}个，合成完发语音条~",
        "cooldown": "刚发过一个啦，歇会儿，{secs}秒后再喊我。",
        "busy": "前面排了3个啦，合成不过来，稍等一下再点。",
        "done_sfx": "🔊 {name}",
        "done_amb": "🎧 {name}（{dur}秒，纯合成本地生成）",
        "voice_fail": "🔊 {name} 合成好了，但语音条没发出去（多半是群里没开机器人主动发言）。",
        "fail": "这个没合成成，生成出错了，稍后再试。",
    },
    "zh-tw": {
        "sfx_usage": ("想聽什麼音效？直接回名字就行（10分鐘內有效）：\n"
                      "· 8bit：跳躍/金幣/升級/失敗/雷射\n"
                      "· 梗向：叮/心跳/爆炸/警報/恐怖/滑哨/敲門\n"
                      "· 也可以回「隨機」讓我抽一個\n"
                      "環境音發 /環境音 雨聲 這樣"),
        "amb_usage": ("想聽什麼環境音？直接回名字就行（10分鐘內有效）：\n"
                      "· 雨聲/雷雨/海浪/篝火/溪流/森林/蟲鳴/風聲/深夜電台\n"
                      "· 可帶時長，比如「雨聲 60」是60秒（10-60秒，預設30秒）\n"
                      "· 也可以回「隨機」讓我抽一個"),
        "unknown_sfx": "「{arg}」這個音效我還沒學會合成。有的：跳躍/金幣/升級/失敗/雷射/叮/心跳/爆炸/警報/恐怖/滑哨/敲門，或者回「隨機」。",
        "unknown_amb": "「{arg}」這個環境音我還沒學會合成。有的：雨聲/雷雨/海浪/篝火/溪流/森林/蟲鳴/風聲/深夜電台，或者回「隨機」。",
        "accepted": "🔊 在合成了，稍等一下，好了發語音條~",
        "queued": "🔊 排上了，前面還有{pos}個，合成完發語音條~",
        "cooldown": "剛發過一個啦，歇會兒，{secs}秒後再喊我。",
        "busy": "前面排了3個啦，合成不過來，稍等一下再點。",
        "done_sfx": "🔊 {name}",
        "done_amb": "🎧 {name}（{dur}秒，純合成本地生成）",
        "voice_fail": "🔊 {name} 合成好了，但語音條沒發出去。",
        "fail": "這個沒合成成，生成出錯了，稍後再試。",
    },
    "ja": {
        "sfx_usage": ("どんな効果音がいい？名前をそのまま送ってね（10分以内有効）：\n"
                      "· 8bit：ジャンプ/コイン/レベルアップ/失敗/レーザー\n"
                      "· ネタ系：チーン/心音/爆発/警報/ホラー/スライドホイッスル/ノック\n"
                      "· 「ランダム」でおまかせもOK\n"
                      "環境音は /環境音 雨 みたいに送ってね"),
        "amb_usage": ("どんな環境音がいい？名前をそのまま送ってね（10分以内有効）：\n"
                      "· 雨/雷雨/波/焚き火/小川/森/虫の声/風/深夜ラジオ\n"
                      "· 長さ指定可、例「雨 60」で60秒（10〜60秒、既定30秒）\n"
                      "· 「ランダム」でおまかせもOK"),
        "unknown_sfx": "「{arg}」はまだ合成できないや。あるのは：ジャンプ/コイン/レベルアップ/失敗/レーザー/チーン/心音/爆発/警報/ホラー/スライドホイッスル/ノック、または「ランダム」。",
        "unknown_amb": "「{arg}」はまだ合成できないや。あるのは：雨/雷雨/波/焚き火/小川/森/虫の声/風/深夜ラジオ、または「ランダム」。",
        "accepted": "🔊 合成してるよ、少し待ってね。できたらボイスで送る~",
        "queued": "🔊 並んだよ、前に{pos}個。できたらボイスで送る~",
        "cooldown": "さっき送ったばかり、{secs}秒待ってね。",
        "busy": "3個並んでるから少し待ってね。",
        "done_sfx": "🔊 {name}",
        "done_amb": "🎧 {name}（{dur}秒、ローカル合成）",
        "voice_fail": "🔊 {name} できたけどボイスが送れなかった。",
        "fail": "合成できなかった、生成でエラーみたい。後でまた試してね。",
    },
    "en": {
        "sfx_usage": ("Which sound effect? Just reply with a name (valid 10 min):\n"
                      "· 8bit: jump/coin/levelup/fail/laser\n"
                      "· Meme: ding/heartbeat/explosion/alarm/horror/slide-whistle/knock\n"
                      "· Or reply \"random\" and I'll pick one\n"
                      "For ambience send /ambience rain"),
        "amb_usage": ("Which ambience? Just reply with a name (valid 10 min):\n"
                      "· rain/thunderstorm/ocean/campfire/stream/forest/crickets/wind/late-night radio\n"
                      "· Optional length, e.g. \"rain 60\" = 60s (10-60s, default 30s)\n"
                      "· Or reply \"random\" and I'll pick one"),
        "unknown_sfx": "I can't synthesize \"{arg}\" yet. Available: jump/coin/levelup/fail/laser/ding/heartbeat/explosion/alarm/horror/slide-whistle/knock, or \"random\".",
        "unknown_amb": "I can't synthesize \"{arg}\" yet. Available: rain/thunderstorm/ocean/campfire/stream/forest/crickets/wind/late-night radio, or \"random\".",
        "accepted": "🔊 Synthesizing now, hang on — voice message when ready~",
        "queued": "🔊 Queued, {pos} ahead. Voice message when ready~",
        "cooldown": "Just sent one — try again in {secs}s.",
        "busy": "Three already queued — try again in a bit.",
        "done_sfx": "🔊 {name}",
        "done_amb": "🎧 {name} ({dur}s, synthesized locally)",
        "voice_fail": "🔊 {name} is ready but the voice message couldn't be sent.",
        "fail": "That one didn't work out — generation error. Try later.",
    },
}

def lang_of(ctx):
    import sing
    return sing.lang_of(ctx)

# ---------------- 合成原语 (纯标准库) ----------------
def _buf(dur):
    return [0.0] * int(dur * SR)

def _add(buf, start, samples):
    i0 = int(start * SR)
    for i, s in enumerate(samples):
        j = i0 + i
        if 0 <= j < len(buf):
            buf[j] += s

def _tone(dur, f0, f1=None, wave_type="sine", amp=0.6, decay=0.0,
          attack=0.005):
    n = int(dur * SR)
    f1 = f0 if f1 is None else f1
    sin = math.sin
    phase = 0.0
    dphase0 = 2 * math.pi * f0 / SR
    dphase_step = 2 * math.pi * (f1 - f0) / SR / max(1, n - 1)
    decay_mul = math.exp(-decay / SR) if decay else 1.0
    env = 1.0
    attack_n = max(1, int(attack * SR)) if attack > 0 else 0
    tail_n = int(0.01 * SR)
    out = []
    append = out.append
    for i in range(n):
        phase += dphase0 + dphase_step * i
        if wave_type == "square":
            v = 0.55 if sin(phase) >= 0 else -0.55
        elif wave_type == "triangle":
            v = 2 * abs(2 * (phase / (2 * math.pi) % 1) - 1) - 1
        elif wave_type == "saw":
            v = 2 * (phase / (2 * math.pi) % 1) - 1
        else:
            v = sin(phase)
        e = env
        if i < attack_n:
            e *= i / attack_n
        if i >= n - tail_n:
            e *= (n - i) / tail_n
        append(amp * e * v)
        env *= decay_mul
    return out

def _noise(dur, rng, amp=0.5, lowpass=0.0, highpass=0.0):
    """lowpass/highpass: 0=关, 越接近1截止越低/越高 (一阶滤波系数)。"""
    n = int(dur * SR)
    out = []
    lp = 0.0
    prev_in = prev_out = 0.0
    lp_gain = 1.0 / max(0.05, (1 - lowpass)) ** 0.5 if lowpass else 1.0
    rand = rng.random
    for _ in range(n):
        x = rand() * 2 - 1
        if lowpass:
            lp += (1 - lowpass) * (x - lp)
            x = lp * lp_gain
        if highpass:
            y = highpass * (prev_out + x - prev_in)
            prev_in, prev_out = x, y
            x = y
        out.append(amp * x)
    return out

def _finish(buf, fade=0.01, peak=0.85):
    if not buf:
        return buf
    m = max(abs(x) for x in buf) or 1.0
    g = peak / m
    fn = int(fade * SR)
    out = []
    for i, x in enumerate(buf):
        env = 1.0
        if fn and i < fn:
            env = i / fn
        if fn and i >= len(buf) - fn:
            env = min(env, (len(buf) - i) / fn)
        out.append(max(-1.0, min(1.0, x * g * env)))
    return out

# ---------------- 音效 ----------------
def sfx_jump(rng):
    b = _buf(0.35)
    _add(b, 0, _tone(0.3, 300, 1200, "square", 0.5))
    return _finish(b)

def sfx_coin(rng):
    b = _buf(0.5)
    _add(b, 0, _tone(0.09, 988, wave_type="square", amp=0.45))
    _add(b, 0.09, _tone(0.35, 1319, wave_type="square", amp=0.45, decay=4))
    return _finish(b)

def sfx_levelup(rng):
    b = _buf(0.9)
    for i, f in enumerate([523, 659, 784, 1047, 1319]):
        _add(b, i * 0.11, _tone(0.35, f, wave_type="square", amp=0.4,
                                decay=3))
    return _finish(b)

def sfx_fail(rng):
    b = _buf(1.1)
    for i, f in enumerate([392, 370, 349, 311]):
        _add(b, i * 0.22, _tone(0.3, f, f * 0.97, "triangle", 0.6))
    return _finish(b)

def sfx_laser(rng):
    b = _buf(0.4)
    _add(b, 0, _tone(0.32, 1800, 200, "saw", 0.4, decay=2))
    return _finish(b)

def sfx_ding(rng):
    b = _buf(1.2)
    for f, a in [(1568, 0.5), (2093, 0.25), (2637, 0.12)]:
        _add(b, 0, _tone(1.1, f, amp=a, decay=3.5))
    return _finish(b)

def sfx_heartbeat(rng):
    b = _buf(2.4)
    for base in (0.0, 0.85, 1.65):
        _add(b, base, _tone(0.16, 58, 45, amp=0.95, decay=9))
        _add(b, base + 0.22, _tone(0.13, 52, 42, amp=0.7, decay=10))
    return _finish(b)

def sfx_explosion(rng):
    b = _buf(1.6)
    nz = _noise(1.5, rng, amp=0.9, lowpass=0.92)
    nz = [x * math.exp(-2.6 * i / SR) for i, x in enumerate(nz)]
    _add(b, 0, nz)
    _add(b, 0, _tone(1.2, 90, 32, amp=0.8, decay=2.2))
    return _finish(b)

def sfx_alarm(rng):
    b = _buf(2.0)
    for i in range(4):
        _add(b, i * 0.5, _tone(0.25, 880, wave_type="square", amp=0.38))
        _add(b, i * 0.5 + 0.25, _tone(0.25, 660, wave_type="square",
                                      amp=0.38))
    return _finish(b)

def sfx_horror(rng):
    b = _buf(3.2)
    for f in (55, 58.3, 110, 116.5):  # 低音不协和持续音
        seg = _tone(3.1, f, f * rng.uniform(0.99, 1.01), amp=0.28)
        seg = [x * (0.25 + 0.75 * i / len(seg)) for i, x in enumerate(seg)]
        _add(b, 0, seg)
    _add(b, 1.9, _tone(1.1, 1244, 1175, amp=0.10, decay=1.2))  # 远处尖音
    nz = _noise(3.1, rng, amp=0.10, lowpass=0.97)
    _add(b, 0, nz)
    return _finish(b)

def sfx_slide_whistle(rng):
    b = _buf(1.1)
    _add(b, 0, _tone(0.45, 500, 1500, amp=0.5))
    _add(b, 0.45, _tone(0.55, 1500, 350, amp=0.5))
    return _finish(b)

def sfx_knock(rng):
    b = _buf(1.0)
    for at in (0.0, 0.28, 0.56):
        nz = _noise(0.09, rng, amp=0.7, lowpass=0.85)
        nz = [x * math.exp(-28 * i / SR) for i, x in enumerate(nz)]
        _add(b, at, nz)
        _add(b, at, _tone(0.12, 140, 90, amp=0.7, decay=18))
    return _finish(b)

# ---------------- 环境音 ----------------
def _lfo_noise(dur, rng, amp, lowpass, lfo_hz, lfo_depth, highpass=0.0):
    nz = _noise(dur, rng, amp=amp, lowpass=lowpass, highpass=highpass)
    return [x * (1 - lfo_depth / 2 + lfo_depth / 2 *
                 math.sin(2 * math.pi * lfo_hz * i / SR + 1.3))
            for i, x in enumerate(nz)]

def amb_rain(dur, rng):
    b = _lfo_noise(dur, rng, 0.55, 0.55, 0.07, 0.25)
    hp = _noise(dur, rng, amp=0.16, highpass=0.75)  # 雨点嘶声
    return _finish([x + y for x, y in zip(b, hp)], fade=0.6, peak=0.7)

def amb_thunderstorm(dur, rng):
    b = list(amb_rain(dur, rng))
    t = rng.uniform(2, 5)
    while t < dur - 2:
        nz = _noise(2.2, rng, amp=0.85, lowpass=0.96)
        nz = [x * math.sin(math.pi * min(1, i / len(nz))) ** 1.5
              for i, x in enumerate(nz)]
        _add(b, t, nz)
        t += rng.uniform(7, 14)
    return _finish(b, fade=0.6, peak=0.8)

def amb_ocean(dur, rng):
    b = _lfo_noise(dur, rng, 0.75, 0.88, 0.09, 0.85)
    foam = _lfo_noise(dur, rng, 0.12, 0.3, 0.09, 0.9, highpass=0.6)
    return _finish([x + y for x, y in zip(b, foam)], fade=0.8, peak=0.75)

def amb_campfire(dur, rng):
    b = _lfo_noise(dur, rng, 0.4, 0.93, 0.15, 0.4)
    t = 0.1
    while t < dur - 0.1:  # 噼啪火星
        nz = _noise(0.03, rng, amp=rng.uniform(0.3, 0.9), lowpass=0.5)
        nz = [x * math.exp(-90 * i / SR) for i, x in enumerate(nz)]
        _add(b, t, nz)
        t += rng.expovariate(6)
    return _finish(b, fade=0.6, peak=0.75)

def amb_stream(dur, rng):
    b = _lfo_noise(dur, rng, 0.5, 0.45, 0.6, 0.35, highpass=0.35)
    t = 0.2
    while t < dur - 0.3:  # 水泡咕嘟
        f = rng.uniform(400, 900)
        _add(b, t, _tone(0.12, f, f * 1.6, amp=0.10, decay=14))
        t += rng.expovariate(2.5)
    return _finish(b, fade=0.6, peak=0.7)

def amb_forest(dur, rng):
    b = _lfo_noise(dur, rng, 0.30, 0.9, 0.05, 0.6)  # 林间风
    t = rng.uniform(0.5, 2)
    while t < dur - 1:  # 鸟鸣短句
        f = rng.uniform(2400, 4200)
        for k in range(rng.randint(2, 4)):
            _add(b, t + k * 0.16,
                 _tone(0.11, f, f * rng.uniform(1.1, 1.35), amp=0.16,
                       decay=10))
        t += rng.uniform(2.5, 6)
    return _finish(b, fade=0.8, peak=0.7)

def amb_crickets(dur, rng):
    b = _lfo_noise(dur, rng, 0.16, 0.94, 0.04, 0.5)
    for f, rate, amp in [(4200, 22, 0.16), (5100, 17, 0.10)]:
        seg = _tone(dur, f, amp=amp)
        seg = [x * (1 if (i * rate // SR) % 2 == 0 else 0.08) *
               (0.7 + 0.3 * math.sin(2 * math.pi * 0.11 * i / SR))
               for i, x in enumerate(seg)]
        b = [x + y for x, y in zip(b, seg)]
    return _finish(b, fade=0.8, peak=0.65)

def amb_wind(dur, rng):
    b = _lfo_noise(dur, rng, 0.7, 0.94, 0.06, 0.9)
    b2 = _lfo_noise(dur, rng, 0.25, 0.8, 0.13, 0.8)
    return _finish([x + y for x, y in zip(b, b2)], fade=0.8, peak=0.75)

def amb_radio(dur, rng):
    # 深夜电台: lofi 和弦垫 + 黑胶噼啪 + 底噪哼声
    b = _buf(dur)
    chords = [[220, 261.6, 329.6], [174.6, 220, 261.6],
              [196, 246.9, 293.7], [164.8, 196, 261.6]]
    seg_dur = 4.0
    t = 0.0
    ci = 0
    cache = {}  # 和弦段只合成一轮并复用, 省CPU; 噼啪/底噪连续不断掩盖循环感
    while t < dur:
        d = min(seg_dur, dur - t)
        key = (ci % len(chords), round(d, 2))
        if key not in cache:
            seg_all = [0.0] * int(d * SR)
            for f in chords[ci % len(chords)]:
                seg = _tone(d, f, amp=0.16)
                seg = [x * math.sin(math.pi * min(1, i / len(seg))) ** 0.7
                       for i, x in enumerate(seg)]
                _add(seg_all, 0, seg)
            cache[key] = seg_all
        _add(b, t, cache[key])
        t += seg_dur
        ci += 1
    nz = _noise(dur, rng, amp=0.035, lowpass=0.4)  # 磁带底噪
    b = [x + y for x, y in zip(b, nz)]
    t = 0.1
    while t < dur - 0.05:  # 黑胶噼啪
        pop = _noise(0.012, rng, amp=rng.uniform(0.1, 0.35), lowpass=0.3)
        pop = [x * math.exp(-160 * i / SR) for i, x in enumerate(pop)]
        _add(b, t, pop)
        t += rng.expovariate(3)
    _add(b, 0, _tone(dur, 50, amp=0.015))  # 电流哼声
    return _finish(b, fade=0.8, peak=0.7)

# key: (显示名{lang}, 别名表, 生成函数)
SFX = {
    "jump": ({"zh": "8bit跳跃", "zh-tw": "8bit跳躍", "ja": "8bitジャンプ", "en": "8bit jump"},
             ["跳跃", "跳躍", "ジャンプ", "jump", "8bit跳", "蹦"], sfx_jump),
    "coin": ({"zh": "金币", "zh-tw": "金幣", "ja": "コイン", "en": "coin"},
             ["金币", "金幣", "コイン", "coin", "吃金币", "硬币"], sfx_coin),
    "levelup": ({"zh": "升级", "zh-tw": "升級", "ja": "レベルアップ", "en": "level up"},
                ["升级", "升級", "レベルアップ", "levelup", "level up", "level-up"], sfx_levelup),
    "fail": ({"zh": "失败", "zh-tw": "失敗", "ja": "失敗", "en": "fail"},
             ["失败", "失敗", "gameover", "game over", "游戏结束", "輸了", "输了"], sfx_fail),
    "laser": ({"zh": "激光", "zh-tw": "雷射", "ja": "レーザー", "en": "laser"},
              ["激光", "雷射", "レーザー", "laser", "镭射"], sfx_laser),
    "ding": ({"zh": "叮", "zh-tw": "叮", "ja": "チーン", "en": "ding"},
             ["叮", "チーン", "ding", "铃铛", "鈴鐺", "提示音", "bell"], sfx_ding),
    "heartbeat": ({"zh": "心跳", "zh-tw": "心跳", "ja": "心音", "en": "heartbeat"},
                  ["心跳", "心音", "heartbeat", "心跳声"], sfx_heartbeat),
    "explosion": ({"zh": "爆炸", "zh-tw": "爆炸", "ja": "爆発", "en": "explosion"},
                  ["爆炸", "爆発", "explosion", "boom", "砰"], sfx_explosion),
    "alarm": ({"zh": "警报", "zh-tw": "警報", "ja": "警報", "en": "alarm"},
              ["警报", "警報", "alarm", "警笛", "警告"], sfx_alarm),
    "horror": ({"zh": "恐怖氛围", "zh-tw": "恐怖氛圍", "ja": "ホラー", "en": "horror"},
               ["恐怖", "ホラー", "horror", "惊悚", "驚悚", "吓人"], sfx_horror),
    "slide_whistle": ({"zh": "滑哨", "zh-tw": "滑哨", "ja": "スライドホイッスル", "en": "slide whistle"},
                      ["滑哨", "スライドホイッスル", "slide-whistle", "slide whistle", "滑稽哨"], sfx_slide_whistle),
    "knock": ({"zh": "敲门", "zh-tw": "敲門", "ja": "ノック", "en": "knock"},
              ["敲门", "敲門", "ノック", "knock", "敲敲"], sfx_knock),
}
AMBIENT = {
    "rain": ({"zh": "雨声", "zh-tw": "雨聲", "ja": "雨の音", "en": "rain"},
             ["雨声", "雨聲", "雨の音", "雨", "rain", "下雨"], amb_rain),
    "thunderstorm": ({"zh": "雷雨", "zh-tw": "雷雨", "ja": "雷雨", "en": "thunderstorm"},
                     ["雷雨", "雷暴雨", "thunderstorm", "打雷"], amb_thunderstorm),
    "ocean": ({"zh": "海浪", "zh-tw": "海浪", "ja": "波の音", "en": "ocean waves"},
              ["海浪", "波の音", "波", "海边", "海邊", "ocean", "waves", "海"], amb_ocean),
    "campfire": ({"zh": "篝火", "zh-tw": "篝火", "ja": "焚き火", "en": "campfire"},
                 ["篝火", "焚き火", "campfire", "火堆", "壁炉", "壁爐"], amb_campfire),
    "stream": ({"zh": "溪流", "zh-tw": "溪流", "ja": "小川", "en": "stream"},
               ["溪流", "小川", "stream", "流水", "河边", "河邊"], amb_stream),
    "forest": ({"zh": "森林", "zh-tw": "森林", "ja": "森", "en": "forest"},
               ["森林", "森", "forest", "鸟鸣", "鳥鳴", "林间", "林間"], amb_forest),
    "crickets": ({"zh": "虫鸣", "zh-tw": "蟲鳴", "ja": "虫の声", "en": "crickets"},
                 ["虫鸣", "蟲鳴", "虫の声", "crickets", "夏夜", "蛐蛐"], amb_crickets),
    "wind": ({"zh": "风声", "zh-tw": "風聲", "ja": "風の音", "en": "wind"},
             ["风声", "風聲", "風の音", "风", "風", "wind", "刮风"], amb_wind),
    "radio": ({"zh": "深夜电台", "zh-tw": "深夜電台", "ja": "深夜ラジオ", "en": "late-night radio"},
              ["深夜电台", "深夜電台", "深夜ラジオ", "电台", "電台", "radio", "lofi", "黑胶", "黑膠"], amb_radio),
}
RANDOM_WORDS = ("随机", "隨機", "ランダム", "random", "随便", "隨便", "おまかせ")
HELP_WORDS = ("", "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單", "列表", "list")

def parse(kind, arg, rng):
    """返回 (key, dur) 或 (None, dur)。kind: sfx/ambient。"""
    table = SFX if kind == "sfx" else AMBIENT
    arg = (arg or "").strip()
    dur = AMBIENT_DEFAULT
    m = re.search(r"(\d{1,3})\s*(秒|s|sec|seconds?)?\s*$", arg, re.I)
    if kind == "ambient" and m and re.search(r"\d", arg):
        # 只在数字是独立尾巴时当时长 (雨声60 / 雨声 60秒 / rain 60)
        head = arg[:m.start()].strip()
        if head:
            dur = max(AMBIENT_MIN, min(AMBIENT_MAX, int(m.group(1))))
            arg = head
    low = arg.lower()
    if any(w in low for w in RANDOM_WORDS):
        return rng.choice(list(table)), dur
    # 最长别名优先, 防「雨」抢「雷雨」、「风」抢「风声」
    best, best_len = None, 0
    for key, (_, aliases, _) in table.items():
        for a in aliases:
            if a.lower() in low and len(a) > best_len:
                best, best_len = key, len(a)
    return best, dur

def render_audio(kind, key, dur, seed_text, out_dir):
    """合成并写文件, 返回 (path, seconds)。有 ffmpeg 转 mp3。"""
    rng = random.Random(hashlib.sha256(seed_text.encode()).hexdigest())
    table = SFX if kind == "sfx" else AMBIENT
    gen = table[key][2]
    samples = gen(rng) if kind == "sfx" else gen(dur, rng)
    os.makedirs(out_dir, exist_ok=True)
    wav_path = os.path.join(out_dir, f"{kind}_{key}.wav")
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(struct.pack(f"<{len(samples)}h",
                                  *[int(s * 32767) for s in samples]))
    os.chmod(wav_path, 0o600)
    seconds = round(len(samples) / SR, 2)
    if shutil.which("ffmpeg"):
        mp3_path = wav_path[:-4] + ".mp3"
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", wav_path,
                            "-codec:a", "libmp3lame", "-b:a", "96k", mp3_path],
                           capture_output=True, timeout=60)
        if r.returncode == 0 and os.path.exists(mp3_path):
            os.remove(wav_path)
            os.chmod(mp3_path, 0o600)
            return mp3_path, seconds
    return wav_path, seconds

# ---------------- 指令入口(同步秒回) ----------------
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

def cmd_sfx(ctx, kind, arg):
    lang = lang_of(ctx)
    T = TEXTS[lang]
    arg = (arg or "").strip()
    prompt_cmd = "音效" if kind == "sfx" else "环境音"
    if arg.lower() in HELP_WORDS:
        return {"ok": True, "text": T["sfx_usage" if kind == "sfx" else "amb_usage"],
                "prompt_cmd": prompt_cmd}
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    now = time.time()
    rng = random.Random(f"{uid}|{now}")
    key, dur = parse(kind, arg, rng)
    if not key:
        return {"ok": True,
                "text": T["unknown_sfx" if kind == "sfx" else "unknown_amb"].format(arg=arg[:20]),
                "prompt_cmd": prompt_cmd}
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    group_kind = ctx.get("group_kind") or (
        "c2c" if not group_key or group_key.startswith("c2c:") else "group")
    names = (SFX if kind == "sfx" else AMBIENT)[key][0]
    job = {"id": uuid.uuid4().hex[:12], "uid": uid, "platform": platform,
           "group_key": group_key, "group_kind": group_kind,
           "is_owner": bool(ctx.get("is_owner")),
           "msg_id": ctx.get("msg_id") or "",
           "proactive": ctx.get("proactive") or "unknown", "lang": lang,
           "kind": kind, "key": key, "dur": dur,
           "title": names.get(lang) or names["zh"],
           "name": ctx.get("name") or "", "at": now}
    try:
        import generation_gate as gg
        designated = gg.is_designated(uid, ctx)
    except Exception:
        designated = False

    def enqueue(state):
        users = state.setdefault("users", {})
        last = float((users.get(uid) or {}).get("last") or 0)
        if not designated and now - last < COOLDOWN_SECS:
            return ("cooldown", int(COOLDOWN_SECS - (now - last)) + 1)
        q = state.setdefault("queue", [])
        running = state.get("running") or {}
        if running.get("job") and now - float(running.get("at") or 0) > 300:
            state["running"] = {}
            running = {}
        if not designated and len(q) >= QUEUE_MAX_WAITING:
            return ("full", len(q))
        q.append(job)
        state["queue"] = q
        users[uid] = {"last": now}
        ahead = (1 if running.get("job") else 0) + \
            next(i for i, j in enumerate(q) if j["id"] == job["id"])
        return ("ok", ahead)

    verdict, val = with_state(enqueue)
    if verdict == "cooldown":
        return {"ok": True, "text": T["cooldown"].format(secs=val)}
    if verdict == "full":
        return {"ok": True, "text": T["busy"]}
    os.makedirs(JOBS_DIR, exist_ok=True)
    job_path = os.path.join(JOBS_DIR, f"{job['id']}.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    os.chmod(job_path, 0o600)
    accepted = T["queued"].format(pos=val) if val else T["accepted"]
    import sing as _sing
    accepted = _sing.with_wait_timeout_note(accepted, ctx, lang, group_kind)
    if os.environ.get("SFX_NO_SPAWN"):
        return {"ok": True, "text": accepted, "sfx_job": job["id"],
                "kind": kind, "key": key, "dur": dur, "ahead": val}
    spawn_worker()
    return {"ok": True, "text": accepted, "sfx_job": job["id"],
            "kind": kind, "key": key, "dur": dur, "ahead": val}

def spawn_worker():
    os.makedirs(DATA, exist_ok=True)
    logf = open(os.path.join(DATA, "sfx_worker.log"), "a", encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "queue-worker"],
                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                     start_new_session=True, cwd=_CORE_DIR)

# ---------------- worker ----------------
def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)

def _prune_archive(keep=200):
    try:
        files = sorted((os.path.join(ARCHIVE_DIR, f)
                        for f in os.listdir(ARCHIVE_DIR)),
                       key=os.path.getmtime)
        for p in files[:-keep] if len(files) > keep else []:
            os.remove(p)
    except Exception:
        pass

def run_job(job):
    try:
        out_dir = os.path.join(ARCHIVE_DIR, job["id"])
        path, seconds = render_audio(
            job["kind"], job["key"], job.get("dur") or AMBIENT_DEFAULT,
            f"{job['key']}|{job['uid']}|{job['at']}", out_dir)
        job["seconds"] = seconds
        log(job["id"], "rendered", job["kind"], job["key"], seconds, "s")
        _prune_archive()
        return deliver(job, path)
    except Exception as e:
        log(job["id"], "worker exception", type(e).__name__, str(e)[:200])
        try:
            deliver_fail(job)
        except Exception:
            pass
        return False

def deliver(job, audio_path):
    import sing
    T = TEXTS[job["lang"]]
    if job["kind"] == "ambient":
        done = T["done_amb"].format(name=job["title"],
                                    dur=int(job.get("seconds") or job["dur"]))
    else:
        done = T["done_sfx"].format(name=job["title"])
    if job["platform"] == "qq":
        if job["group_kind"] == "c2c":
            if not job["is_owner"]:
                log(job["id"], "qq c2c non-owner, cannot deliver")
                return False
            sing.qq_cli(["notify-owner"], stdin_text=done)
            return sing.qq_cli(["send-owner-voice", "--file", audio_path])
        if job.get("proactive") != "ok" and job.get("msg_id"):
            if sing.qq_cli(["send-group-voice-reply", job["group_key"],
                            job["msg_id"], "--file", audio_path]):
                return True
            return sing.qq_cli(["send-group-reply", job["group_key"],
                                job["msg_id"]],
                               stdin_text=T["voice_fail"].format(name=job["title"]))
        sing.qq_cli(["send-group", job["group_key"]], stdin_text=done)
        if sing.qq_cli(["send-group-voice", job["group_key"],
                        "--file", audio_path]):
            return True
        if job.get("msg_id") and sing.qq_cli(
                ["send-group-voice-reply", job["group_key"], job["msg_id"],
                 "--file", audio_path]):
            return True
        fail_text = T["voice_fail"].format(name=job["title"])
        if job.get("msg_id"):
            sing.qq_cli(["send-group-reply", job["group_key"], job["msg_id"]],
                        stdin_text=fail_text)
        else:
            sing.qq_cli(["send-group", job["group_key"]], stdin_text=fail_text)
        return False
    sing.queue_entry(job, done, audio_path)
    return True

def deliver_fail(job):
    import sing
    text = TEXTS[job["lang"]]["fail"]
    if job["platform"] == "qq":
        if job["group_kind"] == "c2c":
            if job["is_owner"]:
                sing.qq_cli(["notify-owner"], stdin_text=text)
        elif job.get("proactive") != "ok" and job.get("msg_id"):
            sing.qq_cli(["send-group-reply", job["group_key"], job["msg_id"]],
                        stdin_text=text)
        else:
            if not sing.qq_cli(["send-group", job["group_key"]],
                               stdin_text=text) and job.get("msg_id"):
                sing.qq_cli(["send-group-reply", job["group_key"],
                             job["msg_id"]], stdin_text=text)
    else:
        sing.queue_entry(job, text, None)

def queue_worker():
    while True:
        def claim(state):
            running = state.get("running") or {}
            now = time.time()
            if running.get("job") and now - float(running.get("at") or 0) < 300:
                return None
            q = state.get("queue") or []
            if not q:
                state["running"] = {}
                return None
            job = q.pop(0)
            state["queue"] = q
            state["running"] = {"job": job["id"], "at": now}
            return job
        job = with_state(claim)
        if not job:
            return
        log(job["id"], "start", job.get("kind"), job.get("key"))
        delivered = run_job(job)
        with_state(lambda s: s.update({"running": {}}))
        log(job["id"], "done delivered=", delivered)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--out", default="")
    a = p.parse_args()
    if a.sub == "queue-worker":
        queue_worker()
        return
    if a.sub in ("sfx", "ambient"):
        ctx = json.loads(a.ctx)
        print(json.dumps(cmd_sfx(ctx, a.sub, a.arg), ensure_ascii=False))
        return
    if a.sub == "render":
        # 本地直渲验证: render --arg 'sfx 跳跃' / 'ambient 雨声 10' --out dir
        parts = a.arg.strip().split(None, 1)
        kind = parts[0] if parts and parts[0] in ("sfx", "ambient") else "sfx"
        rest = parts[1] if len(parts) > 1 else ""
        key, dur = parse(kind, rest, random.Random(0))
        if not key:
            print(json.dumps({"ok": False, "error": f"unknown {rest}"},
                             ensure_ascii=False))
            return
        path, seconds = render_audio(kind, key, dur, f"render|{key}",
                                     a.out or ARCHIVE_DIR)
        print(json.dumps({"ok": True, "kind": kind, "key": key,
                          "path": path, "seconds": seconds,
                          "bytes": os.path.getsize(path)},
                         ensure_ascii=False))
        return
    print(json.dumps({"ok": False, "error": "unknown sub"}, ensure_ascii=False))

if __name__ == "__main__":
    main()
