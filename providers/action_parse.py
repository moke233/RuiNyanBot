#!/usr/bin/env python3
"""动作标记解析器：本地解析校验模型回复里的 [[action:...]] 块。

cookie 网页版 / 官方 API 大脑没有 function calling，靠提示词协议
（providers/prompts/）让模型在回复文字之后带一个动作块，本地解析、
校验、兜底后再执行。模型只是出主意，执行与拍板在本地：
解析不过的动作一律不执行，绝不把模型输出直接当命令透传。

协议（标记前必须先有回复文字）：

    好呀，这就给你唱一小段～
    [[action:sing]]
    title: 示例小曲
    tempo: 120
    style: 欢快儿歌
    chords: C G Am F
    notes:
    大 E4 1
    叔 G4 1
    休 R 0.5
    [[/action]]

    [[action:arrange]] 字段 title/tempo/style/chords，另加 tracks:
    lead: C5:1 E5:1 G5:2
    bass: C3:2 G2:2

    [[action:image]] / [[action:video]] 字段 prompt / negative / ref
    （ref: attached 表示用用户这条消息带的参考图，ref: none 表示不用；
    video 另可带 duration 秒数 2-30 / aspect 16:9|9:16|1:1）

判断类标记不走 parse_reply，走专用解析（误入 parse_reply 一律
不发、text 为空，免得判断理由或未校验的回怼文字漏进群）：
- 怼人判断 parse_diss_reply：[[action:diss target=<id后4>
  form=text|voice|image|sing]] 或 [[judge:diss verdict=skip]]；
  本地校验 target 在配置名单、冷却本地管（prompts/diss-judge-spec.md）。
- 无 @ 判断 parse_ambient_judge：[[judge:ambient verdict=reply|skip
  confidence=0-100]] 理由；本地更严阈值拍板（prompts/ambient-judge-spec.md）。
- 推送文案校验 validate_push_copy / polish_push_copy_or_fallback：
  码必须逐字原样出现且不多出疑似码，不过回退本地模板直发
  （prompts/push-copy-spec.md）。

本地兜底（模型写得不严谨时不翻车）：
- 整句一个音：sing 的 notes 只有一行、歌词却是整句时，
  自动按字展开成逐字音符（同音高，拍数均分、每字至少 0.5 拍）。
- 缺文字补等待提示：标记前没有回复文字时，补一句等待提示，
  不让群里先收到一个光秃秃的动作。
- 标记格式错当纯聊天：块没闭合、动作名未知、音名/字段不合法时，
  整条回复按纯聊天处理、不执行任何动作，坏块从展示文本里去掉；
  若去掉后没剩文字，补一句兜底话，不把标记原文甩进群里。

离线自测：python3 providers/action_parse.py --selftest
"""
import os
import re
import sys

KNOWN_ACTIONS = ("sing", "arrange", "image", "video")
DISS_FORMS = ("text", "voice", "image", "sing")
AMBIENT_DEFAULT_THRESHOLD = 80  # 本地更严阈值：低于此的 reply 改判不回
MAX_ACTIONS = 2  # 一条回复最多带两个动作，防模型刷屏式连发

WAITING_TEXT = {
    "sing": "好呀，马上给你唱，稍等一下下～",
    "arrange": "好呀，马上给你编一段，稍等一下下～",
    "image": "好呀，马上给你画，稍等一下下～",
    "video": "好呀，马上给你做，稍等一下下～",
}
FALLBACK_CHAT = "刚才想整活没整明白，换个说法再跟我说一次嘛～"

_BLOCK_RE = re.compile(
    r"\[\[action:([a-z_]+)\]\](.*?)\[\[/action\]\]", re.S)
_NOTE_RE = re.compile(r"^[A-G](#|b)?[0-8]$")
_CHORD_RE = re.compile(r"^[A-G](#|b)?(m|maj7|m7|7|sus4|sus2|dim|aug|add9)?$")


class ActionError(ValueError):
    pass


def _parse_fields(body):
    """块内 `key: value` 行 + notes:/tracks: 段。返回 (fields, sections)。"""
    fields, sections, current = {}, {}, None
    for raw in body.strip().splitlines():
        line = raw.strip()
        if not line:
            continue
        if line in ("notes:", "tracks:"):
            current = line[:-1]
            sections[current] = []
            continue
        if current:
            sections[current].append(line)
            continue
        m = re.match(r"^([a-z_]+)\s*[:：]\s*(.*)$", line)
        if not m:
            raise ActionError(f"看不懂的行：{line!r}")
        fields[m.group(1)] = m.group(2).strip()
    return fields, sections


def _tempo(fields):
    raw = fields.get("tempo", "120")
    try:
        tempo = int(float(raw))
    except ValueError:
        raise ActionError(f"tempo 不是数字：{raw!r}")
    if not 40 <= tempo <= 240:
        raise ActionError(f"tempo 超出 40-240：{tempo}")
    return tempo


def _chords(fields):
    raw = fields.get("chords", "")
    chords = [c for c in re.split(r"[\s,，]+", raw) if c]
    for c in chords:
        if not _CHORD_RE.match(c):
            raise ActionError(f"和弦写错了：{c!r}")
    return chords


def _beats(raw):
    try:
        beats = float(raw)
    except (TypeError, ValueError):
        raise ActionError(f"拍数不是数字：{raw!r}")
    if not 0 < beats <= 8:
        raise ActionError(f"拍数超出 (0, 8]：{beats}")
    return beats


def _parse_sing(fields, sections, warnings):
    lines = sections.get("notes") or []
    if not lines:
        raise ActionError("sing 缺 notes 逐字音符表")
    notes = []
    for line in lines:
        parts = line.split()
        if len(parts) != 3:
            raise ActionError(f"音符行应为「字 音名 拍数」：{line!r}")
        lyric, note, beats = parts[0], parts[1], _beats(parts[2])
        if note != "R" and not _NOTE_RE.match(note):
            raise ActionError(f"音名不合法：{note!r}")
        notes.append({"lyric": lyric, "note": note, "beats": beats})
    # 兜底：整句一个音 -> 按字展开（假名拗音等 2 字词元不展开）
    if len(notes) == 1 and len(notes[0]["lyric"]) >= 3 and notes[0]["note"] != "R":
        lyric = notes[0]["lyric"]
        per = max(0.5, notes[0]["beats"] / len(lyric))
        notes = [{"lyric": ch, "note": notes[0]["note"], "beats": per}
                 for ch in lyric]
        warnings.append("expanded_single_note")
    return {
        "type": "sing",
        "title": fields.get("title") or "即兴小曲",
        "tempo": _tempo(fields),
        "style": fields.get("style") or "",
        "chords": _chords(fields),
        "notes": notes,
    }


def _parse_arrange(fields, sections, warnings):
    lines = sections.get("tracks") or []
    if not lines:
        raise ActionError("arrange 缺 tracks 音轨表")
    tracks = []
    for line in lines:
        m = re.match(r"^([A-Za-z_][\w-]*)\s*[:：]\s*(.+)$", line)
        if not m:
            raise ActionError(f"音轨行应为「轨名: 音名:拍数 ...」：{line!r}")
        notes = []
        for tok in m.group(2).split():
            if ":" not in tok and "：" not in tok:
                raise ActionError(f"音轨音符应为「音名:拍数」：{tok!r}")
            note, beats = re.split(r"[:：]", tok, maxsplit=1)
            if note != "R" and not _NOTE_RE.match(note):
                raise ActionError(f"音名不合法：{note!r}")
            notes.append({"note": note, "beats": _beats(beats)})
        tracks.append({"name": m.group(1), "notes": notes})
    return {
        "type": "arrange",
        "title": fields.get("title") or "即兴编曲",
        "tempo": _tempo(fields),
        "style": fields.get("style") or "",
        "chords": _chords(fields),
        "tracks": tracks,
    }


def _parse_media(kind, fields, sections, warnings):
    prompt = fields.get("prompt", "").strip()
    if not prompt:
        raise ActionError(f"{kind} 缺 prompt")
    ref = (fields.get("ref") or "none").strip().lower()
    if ref not in ("none", "attached"):
        raise ActionError(f"ref 只能是 none / attached：{ref!r}")
    action = {
        "type": kind,
        "prompt": prompt,
        "negative": fields.get("negative", "").strip(),
        "ref": ref,
    }
    if kind == "video":
        # duration / aspect 可省略（本地/站点默认），写了就必须写对
        raw_duration = (fields.get("duration") or "").strip()
        if raw_duration:
            try:
                duration = int(raw_duration)
            except ValueError:
                raise ActionError(f"duration 应为 2-30 整数秒：{raw_duration!r}")
            if not 2 <= duration <= 30:
                raise ActionError(f"duration 超出 2-30：{duration}")
            action["duration"] = duration
        aspect = (fields.get("aspect") or "").strip()
        if aspect:
            if aspect not in ("16:9", "9:16", "1:1"):
                raise ActionError(f"aspect 只能是 16:9 / 9:16 / 1:1：{aspect!r}")
            action["aspect"] = aspect
    return action


_PARSERS = {"sing": _parse_sing, "arrange": _parse_arrange,
            "image": lambda f, s, w: _parse_media("image", f, s, w),
            "video": lambda f, s, w: _parse_media("video", f, s, w)}


def parse_reply(raw):
    """解析模型回复。返回 dict：
    {text: 展示给群里的文字, actions: [校验通过的动作...], warnings: [...]}
    格式错时 actions 为空、text 为纯聊天文本（坏块已去掉）。
    """
    raw = (raw or "").strip()
    warnings = []

    # 判断类标记（diss / ambient）必须走专用解析做本地校验，
    # 误入这里一律不发：回怼文字未经名单/冷却校验不能漏进群，
    # 判断理由更不能当聊天发出去。text 为空 = 调用方不要发送。
    if "[[action:diss" in raw or "[[judge:" in raw:
        return {"text": "", "actions": [],
                "warnings": ["judge_marker_needs_dedicated_parser"]}

    blocks = list(_BLOCK_RE.finditer(raw))

    # 有 [[action 但没配上闭合块 -> 格式错，当纯聊天
    if "[[action" in raw and not blocks:
        text = re.sub(r"\[\[/?action[^\]]*\]\]?", "", raw).strip()
        text = "\n".join(l for l in text.splitlines()
                         if not re.match(r"^(title|tempo|style|chords|notes|tracks|prompt|negative|ref)\s*[:：]", l.strip())
                         and len(l.split()) != 3).strip()
        return {"text": text or FALLBACK_CHAT, "actions": [],
                "warnings": ["malformed_action_as_chat"]}

    if not blocks:
        return {"text": raw, "actions": [], "warnings": warnings}

    text = raw[:blocks[0].start()].strip()
    # 标记之后若还有文字，并回展示文本（模型偶尔把话写在后面）
    tail = raw[blocks[-1].end():].strip()
    if tail:
        text = (text + "\n" + tail).strip() if text else tail

    actions = []
    try:
        for m in blocks[:MAX_ACTIONS]:
            kind, body = m.group(1), m.group(2)
            if kind not in KNOWN_ACTIONS:
                raise ActionError(f"未知动作：{kind!r}")
            fields, sections = _parse_fields(body)
            actions.append(_PARSERS[kind](fields, sections, warnings))
        if len(blocks) > MAX_ACTIONS:
            warnings.append("extra_actions_dropped")
    except ActionError as e:
        # 任一动作格式错 -> 整条当纯聊天，不执行（宁可漏做不要做错）
        return {"text": text or FALLBACK_CHAT, "actions": [],
                "warnings": warnings + [f"malformed_action_as_chat:{e}"]}

    if not text:
        text = WAITING_TEXT[actions[0]["type"]]
        warnings.append("waiting_text_filled")
    return {"text": text, "actions": actions, "warnings": warnings}


# ---- 怼人判断（prompts/diss-judge-spec.md）----

_DISS_RE = re.compile(
    r"\[\[action:diss\s+target=([A-Za-z0-9_-]+)\s+form=([a-z]+)\]\]")
_DISS_SKIP_RE = re.compile(r"\[\[judge:diss\s+verdict=skip\]\]")


def parse_diss_reply(raw, allowed_targets, cooldown_ok=True):
    """解析怼人判断输出。allowed_targets 是本地配置名单里的
    候选目标标识（id后4 等稳定标识，不认昵称）；cooldown_ok
    由本地冷却逻辑给出。返回 {verdict, text, action, warnings}：
    verdict=diss 时 text 是标记前的回怼文字、action 带
    target/form；verdict=skip/cooldown/invalid 时 text 为空、
    action 为 None，调用方安静不发（格式错也不把文字漏进群）。
    """
    raw = (raw or "").strip()
    allowed = {str(t) for t in (allowed_targets or [])}

    if _DISS_SKIP_RE.search(raw):
        warnings = []
        rest = _DISS_SKIP_RE.sub("", raw).strip()
        if rest:
            warnings.append("diss_skip_extra_text_ignored")
        return {"verdict": "skip", "text": "", "action": None,
                "warnings": warnings}

    marks = list(_DISS_RE.finditer(raw))
    if "[[action:diss" in raw and len(marks) != 1:
        return {"verdict": "invalid", "text": "", "action": None,
                "warnings": ["diss_marker_malformed_or_multiple"]}
    if not marks:
        return {"verdict": "invalid", "text": "", "action": None,
                "warnings": ["diss_no_marker"]}

    target, form = marks[0].group(1), marks[0].group(2)
    if form not in DISS_FORMS:
        return {"verdict": "invalid", "text": "", "action": None,
                "warnings": [f"diss_form_unknown:{form}"]}
    if target not in allowed:
        # 模型编的目标/不在配置名单：一律不怼，文字也不发
        return {"verdict": "invalid", "text": "", "action": None,
                "warnings": [f"diss_target_not_allowed:{target}"]}
    if not cooldown_ok:
        return {"verdict": "cooldown", "text": "", "action": None,
                "warnings": ["diss_cooldown"]}

    text = (raw[:marks[0].start()] + raw[marks[0].end():]).strip()
    warnings = []
    if not text:
        text = "哟，这么有精神？"
        warnings.append("diss_text_filled")
    return {"verdict": "diss", "text": text,
            "action": {"type": "diss", "target": target, "form": form},
            "warnings": warnings}


# ---- 无 @ 判断（prompts/ambient-judge-spec.md）----

_AMBIENT_RE = re.compile(
    r"\[\[judge:ambient\s+verdict=(reply|skip)\s+confidence=(\d{1,3})\]\]\s*(.*)",
    re.S)


def parse_ambient_judge(raw, threshold=AMBIENT_DEFAULT_THRESHOLD):
    """解析无 @ 判断输出，本地更严阈值拍板。返回
    {verdict, reply, confidence, reason, warnings}：reply 是
    本地最终决定（模型说 reply 且 confidence >= threshold
    才为 True；调用方还要复查冷却/预筛）。格式错、缺理由、
    confidence 超出 0-100 一律当不回。"""
    raw = (raw or "").strip()
    m = _AMBIENT_RE.fullmatch(raw)
    if not m:
        return {"verdict": "skip", "reply": False, "confidence": 0,
                "reason": "", "warnings": ["ambient_marker_malformed"]}
    verdict, confidence = m.group(1), int(m.group(2))
    reason = " ".join(m.group(3).split())
    reason = re.sub(r"^理由\s*[:：]\s*", "", reason)
    if confidence > 100 or not reason:
        return {"verdict": "skip", "reply": False,
                "confidence": confidence, "reason": reason,
                "warnings": ["ambient_confidence_or_reason_invalid"]}
    warnings = []
    reply = verdict == "reply" and confidence >= threshold
    if verdict == "reply" and not reply:
        warnings.append(f"ambient_below_threshold:{confidence}<{threshold}")
    return {"verdict": verdict, "reply": reply,
            "confidence": confidence, "reason": reason,
            "warnings": warnings}


# ---- 推送文案校验（prompts/push-copy-spec.md）----

# 疑似兑换码：字母数字混合的长串，或全大写长串。纯数字（日期）、
# 普通英文词（无数字、非全大写）不算，免得误杀正常文案。
_SUSPECT_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9][A-Za-z0-9_-]{5,}"
                         r"(?![A-Za-z0-9_-])")
_URL_RE = re.compile(r"https?://[^\s，。；、）)]+")


def _is_suspect(token):
    has_digit = any(c.isdigit() for c in token)
    has_alpha = any(c.isalpha() for c in token)
    if has_digit and has_alpha:
        return True
    return len(token) >= 8 and token.isupper() and has_alpha


def validate_push_copy(text, codes, allowed_tokens=(), allowed_urls=(),
                       max_chars=800):
    """逐字校验模型润色的推送文案。返回 {ok, missing, extra, reasons}：
    每个码必须逐字原样出现且只出现一次（改一位、加空格拆开都算
    missing）；文案里不许多出疑似码（模型自己编的码算 extra）；
    本地没给的链接、动作标记、未替换占位符也打回。
    allowed_tokens/allowed_urls 放行本地确实给了的词/链接。"""
    text = (text or "").strip()
    codes = [str(c).strip() for c in (codes or []) if str(c).strip()]
    reasons, missing, extra = [], [], []
    if not codes:
        return {"ok": False, "missing": [], "extra": [],
                "reasons": ["no_codes_given"]}
    if not text:
        reasons.append("empty_text")
    if len(text) > max_chars:
        reasons.append(f"text_too_long:{len(text)}>{max_chars}")
    if "[[action" in text or "[[judge" in text:
        reasons.append("marker_leaked")
    if "{{" in text or "}}" in text:
        reasons.append("placeholder_leaked")

    for code in codes:
        count = len(re.findall(
            r"(?<![A-Za-z0-9_-])" + re.escape(code) +
            r"(?![A-Za-z0-9_-])", text))
        if count == 0:
            missing.append(code)
        elif count > 1:
            reasons.append(f"code_duplicated:{code}")
    if missing:
        reasons.append("code_missing_or_altered")

    allowed = set(codes) | {str(t) for t in allowed_tokens}
    scan = text
    for url in _URL_RE.findall(text):
        if url not in set(allowed_urls):
            reasons.append(f"url_not_given:{url}")
        scan = scan.replace(url, " ")
    for token in _SUSPECT_RE.findall(scan):
        if token not in allowed and _is_suspect(token):
            extra.append(token)
    if extra:
        reasons.append("extra_suspect_codes")

    return {"ok": not reasons, "missing": missing, "extra": extra,
            "reasons": reasons}


def _render_push_fallback(game, codes, expiry=None, reward=None, note=None):
    """本地模板兜底文案：优先用 core/templates.py 的同一份实现，
    导入不到时用最小版（码逐字原样、单独一行）保证能发。"""
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.templates import render_push_copy
        return render_push_copy(game, codes, expiry=expiry,
                                reward=reward, note=note)
    except Exception:
        lines = ["新兑换码来啦，收好～"] + [str(c) for c in codes]
        if reward:
            lines.append(f"奖励：{reward}")
        if expiry:
            lines.append(f"有效期：{expiry}，记得及时兑掉")
        if note:
            lines.append(str(note))
        return "\n".join(lines)


def polish_push_copy_or_fallback(model_text, game, codes, expiry=None,
                                 reward=None, note=None, **validate_kw):
    """模型文案过校验就用模型的，不过就回退本地模板直发。
    返回 {text, used_fallback, validation}。不重试模型：
    码是本地巡检到的事实，时效优先，模板文案立刻能发。"""
    validation = validate_push_copy(model_text, codes, **validate_kw)
    if validation["ok"]:
        return {"text": model_text.strip(), "used_fallback": False,
                "validation": validation}
    return {"text": _render_push_fallback(game, codes, expiry=expiry,
                                          reward=reward, note=note),
            "used_fallback": True, "validation": validation}


def _selftest():
    # 1) 唱歌示例原样解析：逐字音符 + chords + tempo + style
    r = parse_reply(
        "好呀，这就给你唱一小段～\n"
        "[[action:sing]]\n"
        "title: 示例小曲\ntempo: 120\nstyle: 欢快儿歌\nchords: C G Am F\n"
        "notes:\n大 E4 1\n叔 G4 1\n别 A4 1\n嘴 G4 1\n硬 E4 2\n休 R 0.5\n"
        "[[/action]]")
    assert r["text"].startswith("好呀"), r
    a = r["actions"][0]
    assert a["type"] == "sing" and a["tempo"] == 120 and a["style"] == "欢快儿歌"
    assert a["chords"] == ["C", "G", "Am", "F"]
    assert [n["lyric"] for n in a["notes"]] == list("大叔别嘴硬休")
    assert a["notes"][-1] == {"lyric": "休", "note": "R", "beats": 0.5}
    assert not r["warnings"], r

    # 2) 编曲示例原样解析
    r = parse_reply(
        "来啦，编一段给你听～\n[[action:arrange]]\n"
        "title: 示例编曲\ntempo: 100\nstyle: 抒情慢歌\nchords: C, G, Am, F\n"
        "tracks:\nlead: C5:1 E5:1 G5:2\nbass: C3:2 G2:2\n[[/action]]")
    a = r["actions"][0]
    assert a["type"] == "arrange" and a["chords"] == ["C", "G", "Am", "F"]
    assert a["tracks"][0]["name"] == "lead"
    assert a["tracks"][0]["notes"][2] == {"note": "G5", "beats": 2.0}

    # 3) 兜底：整句一个音自动展开
    r = parse_reply(
        "唱给你听～\n[[action:sing]]\ntitle: 展开示例\ntempo: 120\n"
        "notes:\n大叔大叔别嘴硬 E4 7\n[[/action]]")
    a = r["actions"][0]
    assert [n["lyric"] for n in a["notes"]] == list("大叔大叔别嘴硬")
    assert all(n["note"] == "E4" and n["beats"] == 1.0 for n in a["notes"])
    assert "expanded_single_note" in r["warnings"]

    # 4) 兜底：缺文字补等待提示
    r = parse_reply(
        "[[action:image]]\nprompt: 一只猫坐在窗边，午后阳光\nref: attached\n[[/action]]")
    assert r["text"] == WAITING_TEXT["image"], r
    assert r["actions"][0]["ref"] == "attached"
    assert "waiting_text_filled" in r["warnings"]

    # 5) 兜底：标记格式错（音名写错）当纯聊天、不执行
    r = parse_reply(
        "我本来想唱的……\n[[action:sing]]\ntempo: 120\n"
        "notes:\n大 H4 1\n[[/action]]")
    assert r["actions"] == [] and r["text"] == "我本来想唱的……"
    assert any(w.startswith("malformed_action_as_chat") for w in r["warnings"])

    # 6) 兜底：块没闭合当纯聊天，标记原文不进展示文本
    r = parse_reply("等我一下\n[[action:sing]]\ntitle: 没写完")
    assert r["actions"] == [] and "[[action" not in r["text"], r

    # 7) 纯聊天无标记、未知动作、超量动作截断
    assert parse_reply("今天天气不错")["actions"] == []
    r = parse_reply("好\n[[action:dance]]\nstyle: 随便\n[[/action]]")
    assert r["actions"] == []
    block = "[[action:image]]\nprompt: 猫\n[[/action]]\n"
    r = parse_reply("画三张\n" + block * 3)
    assert len(r["actions"]) == MAX_ACTIONS
    assert "extra_actions_dropped" in r["warnings"]

    # 8) 生视频示例原样解析（video-spec.md 正例）：duration/aspect
    r = parse_reply(
        "好呀，照着你发的图让她动起来～\n[[action:video]]\n"
        "prompt: 同一角色站在雪地里回头比耶，围巾被风吹起，镜头固定，"
        "雪花缓缓飘落，标准二次元比例\n"
        "negative: 猫耳，猫尾，变形，画面抖动\nref: attached\n"
        "duration: 5\naspect: 9:16\n[[/action]]")
    a = r["actions"][0]
    assert a["type"] == "video" and a["duration"] == 5
    assert a["aspect"] == "9:16" and a["ref"] == "attached"
    # duration/aspect 写错 -> 格式错当纯聊天
    r = parse_reply("做视频\n[[action:video]]\nprompt: 猫\n"
                    "duration: 5s\n[[/action]]")
    assert r["actions"] == []
    r = parse_reply("做视频\n[[action:video]]\nprompt: 猫\n"
                    "aspect: 竖屏\n[[/action]]")
    assert r["actions"] == []

    # 9) 怼人判断：名单内目标+形式解析；不怼/冷却/名单外/格式错安静
    r = parse_diss_reply(
        "我有名字的，记一下嘛，又不收费～\n"
        "[[action:diss target=1234 form=text]]", ["1234"])
    assert r["verdict"] == "diss" and r["action"]["form"] == "text"
    assert r["text"].startswith("我有名字")
    r = parse_diss_reply("[[judge:diss verdict=skip]]", ["1234"])
    assert r["verdict"] == "skip" and r["text"] == "" and not r["action"]
    # 目标不在配置名单（模型编的）：不怼，文字也不发
    r = parse_diss_reply("怼你\n[[action:diss target=9999 form=sing]]",
                         ["1234"])
    assert r["verdict"] == "invalid" and r["text"] == ""
    # 冷却中：本地管，模型说怼也不发
    r = parse_diss_reply("怼你\n[[action:diss target=1234 form=text]]",
                         ["1234"], cooldown_ok=False)
    assert r["verdict"] == "cooldown" and r["text"] == ""
    # 形式写错 / 目标填昵称：格式错安静
    assert parse_diss_reply(
        "怼你\n[[action:diss target=1234 form=video]]",
        ["1234"])["verdict"] == "invalid"
    assert parse_diss_reply(
        "怼你\n[[action:diss target=小明 form=text]]",
        ["1234"])["verdict"] == "invalid"
    # 判断标记误入 parse_reply：不发，防未校验回怼/理由漏进群
    r = parse_reply("怼你\n[[action:diss target=1234 form=text]]")
    assert r["text"] == "" and r["actions"] == []

    # 10) 无 @ 判断：本地更严阈值拍板，格式错当不回
    r = parse_ambient_judge(
        "[[judge:ambient verdict=reply confidence=88]] 理由: 短跟问")
    assert r["reply"] and r["confidence"] == 88 and r["reason"] == "短跟问"
    r = parse_ambient_judge(
        "[[judge:ambient verdict=reply confidence=70]] 理由: 大概在叫我")
    assert not r["reply"] and r["verdict"] == "reply"  # 低于阈值改判
    assert any("below_threshold" in w for w in r["warnings"])
    r = parse_ambient_judge(
        "[[judge:ambient verdict=skip confidence=92]] 理由: 群友互聊")
    assert not r["reply"]
    assert not parse_ambient_judge("来啦来啦～")["reply"]
    assert not parse_ambient_judge(
        "[[judge:ambient verdict=reply confidence=95]]")["reply"]  # 缺理由
    assert not parse_ambient_judge(
        "[[judge:ambient verdict=reply confidence=0.95]] 理由: x")["reply"]

    # 11) 推送文案校验：示例原样过；改一位码/多编码/重复码必失败
    good = ("旅行者们，前瞻的原神兑换码来啦，第一个先收好～\n"
            "EXAMPLECODE01\n明日 12:00 前兑掉，别放过期啦")
    v = validate_push_copy(good, ["EXAMPLECODE01"])
    assert v["ok"], v
    altered = good.replace("EXAMPLECODE01", "EXAMPLECODE0I")  # 1 改成 I
    v = validate_push_copy(altered, ["EXAMPLECODE01"])
    assert not v["ok"] and v["missing"] == ["EXAMPLECODE01"], v
    assert "EXAMPLECODE0I" in v["extra"], v
    v = validate_push_copy(good + "\n顺便再送一个 EXAMPLECODE99",
                           ["EXAMPLECODE01"])
    assert not v["ok"] and "EXAMPLECODE99" in v["extra"], v
    v = validate_push_copy(good + "\nEXAMPLECODE01", ["EXAMPLECODE01"])
    assert not v["ok"], v  # 同一码出现两次
    v = validate_push_copy("码来啦 EXAMPLE CODE 01", ["EXAMPLECODE01"])
    assert not v["ok"], v  # 加空格拆开
    # 汇总条两码逐字都在才过，漏一个就失败
    summary = ("开拓者们，前瞻最后一个码，汇总一下～\n"
               "国服：EXAMPLECODE03\n国际服：EXAMPLECODE04")
    assert validate_push_copy(
        summary, ["EXAMPLECODE03", "EXAMPLECODE04"])["ok"]
    assert not validate_push_copy(
        summary, ["EXAMPLECODE03", "EXAMPLECODE05"])["ok"]

    # 12) 润色或回退：好文案用模型的，改码文案回退本地模板直发
    r = polish_push_copy_or_fallback(good, "genshin", ["EXAMPLECODE01"],
                                     expiry="明日 12:00 前")
    assert not r["used_fallback"] and r["text"] == good
    r = polish_push_copy_or_fallback(altered, "genshin", ["EXAMPLECODE01"],
                                     expiry="明日 12:00 前")
    assert r["used_fallback"] and "EXAMPLECODE01" in r["text"]
    assert "EXAMPLECODE0I" not in r["text"] and "旅行者" in r["text"]

    print("action_parse selftest OK：唱歌/编曲/生视频示例解析、整句一音展开、"
          "缺文字补等待提示、格式错当纯聊天、未知/超量动作处理、"
          "怼人判断名单/冷却校验、无@判断阈值拍板、"
          "推送文案码逐字校验（改一位必失败）与模板回退")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
