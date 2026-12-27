#!/usr/bin/env python3
"""Batch-2 shared button / status-card protocol (foundation E).

One dispatch output shape for QQ / Telegram / Discord. Batch-1 output
({ok,text,image_path?,needs_ai?,ai_text?,action?}) stays valid; batch-2
producers may add these OPTIONAL fields:

  buttons:      [[{text, callback, style?, disabled?}, ...], ...]
                Rows of buttons. `callback` is the unified click payload
                "b2:<cmd>:<arg>" (arg may be empty and may contain spaces
                and further colons; cmd never contains ':' or whitespace).
                Shorthand {text, cmd, arg} is accepted and normalized to
                callback. Clicking is exactly equivalent to sending
                "/<cmd> <arg>" through dispatch (same ctx, plus
                ctx["via"]="button"). Limits (intersection of TG/DC):
                <=5 rows, <=5 buttons/row, <=25 total, text 1..80 chars,
                callback <=64 UTF-8 bytes (TG callback_data limit; DC
                custom_id allows 100). So arg carries short ids/names,
                never free-form long text.
                style: primary|success|danger|secondary (DC colour;
                TG ignores it). disabled: DC greys it out; TG has no
                disabled state, the button stays clickable and dispatch
                must answer repeat clicks gracefully (e.g. popup).
  card_id:      str, [A-Za-z0-9_.:-]{1,64}. Status card identity, scoped
                per group (store key = platform:group_key:card_id).
                First result with a card_id sends a new message; later
                results with the same card_id EDIT that message in place
                (报名/预测/桌游大厅...). Cards are text-only (no image).
  card_final:   bool. Terminal update (closed/settled): bridges still
                edit in place; QQ throttle is bypassed so the final
                state always lands.
  edit:         bool. On a button click, edit the clicked message in
                place with this text/buttons even without a card_id.
  popup_text:   str. Click feedback visible ONLY to the clicker
                (TG answerCallbackQuery alert, <=200 chars shown;
                DC ephemeral message, <=2000 chars). Never posted to
                the group. Only meaningful for button-triggered results;
                on plain command results bridges ignore it.
  popup_alert:  bool, default True. TG: alert dialog vs transient toast.
  private_text: str. Sensitive payload for the clicker only (own hand,
                own balance detail...). Goes to popup/ephemeral, or DM
                when too long for the popup. NEVER into group text.
                On QQ (no popup) it is dropped in groups (hint to DM)
                and inlined only in c2c. Producers must not also put
                the same content in `text`.
  text:         may be empty when popup_text/private_text carry the
                whole reply (pure click feedback), or when only the
                buttons of a card change (edit + buttons, no text ->
                bridges update markup only).

ctx additions bridges pass to dispatch:
  via: "command" | "button"; card_id: clicked card if known;
  caps: {..., "buttons": bool, "edit": bool, "popup": bool}
        TG/DC True, QQ/WeChat False. Producers may use caps to skip
        building buttons, but must still return usable `text` for QQ.

QQ degradation (no buttons / no edit / no popup): buttons become hint
lines "· <text>：发 /<cmd> <arg>"; card updates are re-sent as fresh
text but throttled (QQ_CARD_MIN_INTERVAL secs per card, card_final
bypasses); popup_text is dropped; private_text never enters a group.
See qq_degrade().

Security: callback payloads are untrusted input (old buttons live
forever, anyone in the group can click). Bridges re-check chat/channel
approval exactly like messages, and dispatch handlers must re-validate
permission/state per click (a button is not authorization: closing a
signup still checks creator/owner; joining a closed signup answers
popup "已结束"). Handlers should be idempotent against double clicks.

This module is importable (helpers + CardStore) and runnable:
  batch2_buttons.py --selftest
  batch2_buttons.py validate            # dispatch JSON on stdin
  batch2_buttons.py parse-callback <s>  # -> {"cmd":..,"arg":..}
  batch2_buttons.py qq-degrade [--c2c] [--last-card-sent-at <epoch>]
                                        # result JSON on stdin ->
                                        # {send,text,private_action,
                                        #  next_allowed_at}
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import time

CALLBACK_PREFIX = "b2:"
MAX_ROWS = 5
MAX_PER_ROW = 5
MAX_BUTTONS = 25
MAX_BUTTON_TEXT = 80
MAX_CALLBACK_BYTES = 64          # Telegram callback_data hard limit
TG_POPUP_LIMIT = 200             # answerCallbackQuery text limit
DC_POPUP_LIMIT = 2000            # ephemeral message content limit
CARD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
STYLES = ("primary", "success", "danger", "secondary")
QQ_CARD_MIN_INTERVAL = 20        # secs between QQ card re-sends
CARD_TTL_SECS = 7 * 86400


# ------------------------------------------------------------ callbacks
def make_callback(cmd, arg=""):
    """'b2:<cmd>:<arg>'; raises ValueError if it cannot round-trip."""
    cmd = str(cmd or "").strip().lstrip("/")
    arg = "" if arg is None else str(arg).strip()
    if not cmd or ":" in cmd or re.search(r"\s", cmd):
        raise ValueError(f"bad callback cmd: {cmd!r}")
    cb = f"{CALLBACK_PREFIX}{cmd}:{arg}"
    if len(cb.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError(
            f"callback over {MAX_CALLBACK_BYTES} bytes: {cb!r} "
            "(arg must be a short id/name, not free text)")
    return cb


def parse_callback(data):
    """'b2:<cmd>:<arg>' -> (cmd, arg) or None. arg keeps spaces/colons."""
    if not isinstance(data, str) or not data.startswith(CALLBACK_PREFIX):
        return None
    rest = data[len(CALLBACK_PREFIX):]
    if ":" in rest:
        cmd, arg = rest.split(":", 1)
    else:
        cmd, arg = rest, ""
    cmd = cmd.strip()
    if not cmd or re.search(r"\s", cmd):
        return None
    return cmd, arg.strip()


def button(text, cmd, arg="", style=None, disabled=False):
    b = {"text": str(text), "callback": make_callback(cmd, arg)}
    if style:
        b["style"] = style
    if disabled:
        b["disabled"] = True
    return b


def button_rows(buttons, per_row=3):
    """Chunk a flat button list into rows (<=MAX_PER_ROW each)."""
    per_row = max(1, min(int(per_row), MAX_PER_ROW))
    return [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]


# ------------------------------------------------------------ validation
def _normalize_button(b, errors, where):
    if not isinstance(b, dict):
        errors.append(f"{where}: button must be an object")
        return None
    text = b.get("text")
    if not isinstance(text, str) or not text.strip():
        errors.append(f"{where}: button text missing")
        return None
    if len(text) > MAX_BUTTON_TEXT:
        errors.append(f"{where}: button text over {MAX_BUTTON_TEXT} chars")
        return None
    cb = b.get("callback")
    if cb is None and b.get("cmd"):
        try:
            cb = make_callback(b["cmd"], b.get("arg", ""))
        except ValueError as e:
            errors.append(f"{where}: {e}")
            return None
    if parse_callback(cb) is None:
        errors.append(f"{where}: callback must be 'b2:<cmd>:<arg>', got {cb!r}")
        return None
    if len(cb.encode("utf-8")) > MAX_CALLBACK_BYTES:
        errors.append(f"{where}: callback over {MAX_CALLBACK_BYTES} bytes")
        return None
    out = {"text": text, "callback": cb}
    if b.get("style") is not None:
        if b["style"] not in STYLES:
            errors.append(f"{where}: style must be one of {STYLES}")
            return None
        out["style"] = b["style"]
    if b.get("disabled"):
        out["disabled"] = True
    return out


def validate_result(result):
    """Check/normalize one dispatch output dict.

    Returns (ok, errors, warnings, normalized). Normalized is a shallow
    copy with buttons rewritten to canonical {text,callback,...} form;
    unknown top-level fields pass through untouched (batch-1 compat).
    """
    errors, warnings = [], []
    if not isinstance(result, dict):
        return False, ["result must be an object"], [], None
    out = dict(result)

    buttons = result.get("buttons")
    if buttons is not None:
        if not isinstance(buttons, list) or not buttons:
            errors.append("buttons must be a non-empty list of rows")
            buttons = None
        else:
            if len(buttons) > MAX_ROWS:
                errors.append(f"buttons over {MAX_ROWS} rows (DC limit)")
            norm_rows, total = [], 0
            for i, row in enumerate(buttons):
                if not isinstance(row, list) or not row:
                    errors.append(f"buttons[{i}] must be a non-empty row")
                    continue
                if len(row) > MAX_PER_ROW:
                    errors.append(f"buttons[{i}] over {MAX_PER_ROW} per row (DC limit)")
                norm_row = []
                for j, b in enumerate(row):
                    nb = _normalize_button(b, errors, f"buttons[{i}][{j}]")
                    if nb:
                        norm_row.append(nb)
                        total += 1
                if norm_row:
                    norm_rows.append(norm_row)
            if total > MAX_BUTTONS:
                errors.append(f"buttons over {MAX_BUTTONS} total")
            out["buttons"] = norm_rows or None
            if out["buttons"] is None:
                del out["buttons"]

    card_id = result.get("card_id")
    if card_id is not None:
        if not isinstance(card_id, str) or not CARD_ID_RE.match(card_id):
            errors.append("card_id must match [A-Za-z0-9_.:-]{1,64}")
        if result.get("image_path"):
            warnings.append("card_id + image_path: cards are text-only, "
                            "bridges send the image as a new message and "
                            "do not track it as the card")
    for flag in ("card_final", "edit", "popup_alert"):
        if flag in result and not isinstance(result[flag], bool):
            errors.append(f"{flag} must be bool")
    for field in ("text", "popup_text", "private_text"):
        if field in result and result[field] is not None \
                and not isinstance(result[field], str):
            errors.append(f"{field} must be str")
    if isinstance(result.get("popup_text"), str) \
            and len(result["popup_text"]) > DC_POPUP_LIMIT:
        warnings.append("popup_text over 2000 chars: DC ephemeral truncates, "
                        "TG shows 200; move long content to private_text/DM")

    if result.get("ok"):
        has_payload = any(result.get(k) for k in
                          ("text", "popup_text", "private_text",
                           "image_path", "needs_ai", "action"))
        if not has_payload and not (result.get("edit") and out.get("buttons")):
            errors.append("ok result needs text/popup_text/private_text/"
                          "image_path/needs_ai/action (or edit+buttons)")
    return not errors, errors, warnings, out


def popup_for(result, platform):
    """Clicker-only text for a result, truncated to the platform limit.

    private_text wins over popup_text. Returns (text, truncated_bool).
    """
    text = result.get("private_text") or result.get("popup_text") or ""
    limit = TG_POPUP_LIMIT if platform == "tg" else DC_POPUP_LIMIT
    if len(text) > limit:
        return text[:limit - 1] + "…", True
    return text, False


# ------------------------------------------------------------ QQ degrade
def qq_degrade(result, *, is_group=True, last_card_sent_at=None, now=None,
               min_interval=QQ_CARD_MIN_INTERVAL):
    """Render a batch-2 result for QQ (no buttons/edit/popup).

    Returns {send, text, private_action, next_allowed_at}:
    - buttons become '· <text>：发 /<cmd> <arg>' hint lines;
    - card re-sends inside min_interval are suppressed (send=False,
      next_allowed_at tells the bridge when to flush the latest copy);
      card_final always sends;
    - popup_text dropped; private_text: 'inline' only in c2c, in a
      group 'drop' (never posted) with a DM hint appended to text.
    """
    now = time.time() if now is None else now
    text = (result.get("text") or "").strip()
    lines = [text] if text else []
    for row in result.get("buttons") or []:
        for b in row:
            parsed = parse_callback(b.get("callback", ""))
            if parsed:
                cmd, arg = parsed
                lines.append(f"· {b['text']}：发 /{cmd}" + (f" {arg}" if arg else ""))
    private_action = "none"
    if result.get("private_text"):
        if is_group:
            private_action = "drop"
            lines.append("（你的私密结果不在群里发，私聊我查看。）")
        else:
            private_action = "inline"
            lines.append(result["private_text"])
    send, next_allowed = True, None
    if result.get("card_id") and last_card_sent_at is not None \
            and not result.get("card_final"):
        elapsed = now - last_card_sent_at
        if elapsed < min_interval:
            send = False
            next_allowed = last_card_sent_at + min_interval
    return {"send": send, "text": "\n".join(lines),
            "private_action": private_action, "next_allowed_at": next_allowed}


# ------------------------------------------------------------ card store
def card_key(platform, group_key, card_id):
    return f"{platform}:{group_key}:{card_id}"


def content_hash(text, buttons):
    raw = json.dumps([text or "", buttons or []], ensure_ascii=False,
                     sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class CardStore:
    """card_id -> sent message, per bridge data dir (JSON, 0600, flock).

    Entry: {chat_id|channel_id, message_id, group_key, card_id,
            updated_at, hash, final}. Bridges use it to edit the original
    message on repeat card_id, skip no-op edits (same hash), and fall
    back to a fresh send when the stored message is gone.
    """

    def __init__(self, path, ttl_secs=CARD_TTL_SECS, clock=time.time):
        self.path = path
        self.ttl = ttl_secs
        self.clock = clock

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, key):
        entry = (self._load().get("cards") or {}).get(key)
        if entry and self.clock() - entry.get("updated_at", 0) > self.ttl:
            return None
        return entry

    def put(self, key, entry):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        fd = os.open(self.path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self._load()
            cards = data.setdefault("cards", {})
            now = self.clock()
            for k in [k for k, v in cards.items()
                      if now - v.get("updated_at", 0) > self.ttl]:
                del cards[k]
            entry = dict(entry, updated_at=now)
            cards[key] = entry
            tmp = f"{self.path}.tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            return entry
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def drop(self, key):
        fd = os.open(self.path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self._load()
            if (data.get("cards") or {}).pop(key, None) is not None:
                tmp = f"{self.path}.tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


# ------------------------------------------------------------ selftest
def _selftest():
    import tempfile
    fails = []

    def check(name, cond):
        print(("ok  " if cond else "FAIL"), name)
        if not cond:
            fails.append(name)

    # callback round-trip: Chinese cmd, arg with spaces and colons
    cb = make_callback("报名", "周六 19:30 场")
    check("make/parse roundtrip", parse_callback(cb) == ("报名", "周六 19:30 场"))
    check("empty arg", parse_callback(make_callback("签到")) == ("签到", ""))
    check("no trailing colon", parse_callback("b2:签到") == ("签到", ""))
    check("bad prefix", parse_callback("x:签到:") is None)
    check("cmd with space", parse_callback("b2:报 名:x") is None)
    try:
        make_callback("报名", "长" * 30)
        check("over-64-bytes raises", False)
    except ValueError:
        check("over-64-bytes raises", True)

    good = {"ok": True, "text": "报名中", "card_id": "signup:abc123",
            "buttons": [[button("加入", "报名", "周六场", style="success"),
                         {"text": "退出", "cmd": "退出报名"}]]}
    ok, errs, warns, norm = validate_result(good)
    check("valid card result", ok and not errs)
    check("shorthand normalized",
          norm["buttons"][0][1]["callback"] == "b2:退出报名:")
    ok, errs, _, _ = validate_result(
        {"ok": True, "text": "x", "buttons": [[button("a", "签到")] * 6]})
    check("row over 5 rejected", not ok)
    ok, errs, _, _ = validate_result(
        {"ok": True, "text": "x", "buttons": [[button("a", "签到")]] * 6})
    check("over 5 rows rejected", not ok)
    ok, _, _, _ = validate_result(
        {"ok": True, "text": "x",
         "buttons": [[{"text": "a", "callback": "plain"}]]})
    check("non-b2 callback rejected", not ok)
    ok, _, _, _ = validate_result({"ok": True, "text": "x", "card_id": "有 空格"})
    check("bad card_id rejected", not ok)
    ok, _, _, _ = validate_result({"ok": True, "popup_text": "已加入"})
    check("popup-only result ok", ok)
    ok, _, _, _ = validate_result({"ok": True})
    check("empty ok result rejected", not ok)
    ok, _, warns, _ = validate_result(
        {"ok": True, "text": "x", "card_id": "c1", "image_path": "/tmp/x.png"})
    check("card+image warns", ok and bool(warns))
    check("batch1 result still valid",
          validate_result({"ok": True, "text": "hi"})[0])

    text, trunc = popup_for({"private_text": "密" * 300,
                             "popup_text": "公开反馈"}, "tg")
    check("private wins + TG truncates", trunc and len(text) == 200)
    text, trunc = popup_for({"popup_text": "已加入"}, "dc")
    check("DC popup passthrough", text == "已加入" and not trunc)

    r = {"ok": True, "text": "报名中（2/10）", "card_id": "signup:1",
         "popup_text": "只给点击者", "private_text": "你的手牌是X",
         "buttons": [[button("加入", "报名", "周六场")]]}
    d = qq_degrade(r, is_group=True, last_card_sent_at=1000, now=1005)
    check("QQ card throttled", d["send"] is False
          and d["next_allowed_at"] == 1020)
    check("QQ hint line", "· 加入：发 /报名 周六场" in d["text"])
    check("QQ group never leaks private/popup",
          "你的手牌是X" not in d["text"] and "只给点击者" not in d["text"]
          and d["private_action"] == "drop")
    d = qq_degrade(dict(r, card_final=True), is_group=True,
                   last_card_sent_at=1000, now=1005)
    check("QQ final bypasses throttle", d["send"] is True)
    d = qq_degrade(r, is_group=False, last_card_sent_at=None, now=1005)
    check("QQ c2c inlines private",
          d["private_action"] == "inline" and "你的手牌是X" in d["text"])

    with tempfile.TemporaryDirectory() as td:
        store = CardStore(os.path.join(td, "cards.json"), clock=lambda: 5000)
        key = card_key("tg", "tg:-1001", "signup:1")
        store.put(key, {"chat_id": -1001, "message_id": 42,
                        "hash": content_hash("a", [])})
        got = store.get(key)
        check("card store roundtrip", got["message_id"] == 42)
        check("hash stable", content_hash("a", []) == content_hash("a", [])
              and content_hash("a", []) != content_hash("b", []))
        old = CardStore(os.path.join(td, "cards.json"), ttl_secs=10,
                        clock=lambda: 99999)
        check("card store TTL expiry", old.get(key) is None)
        store.drop(key)
        check("card store drop", store.get(key) is None)

    print(json.dumps({"selftest": "failed" if fails else "passed",
                      "failed": fails}, ensure_ascii=False))
    return 1 if fails else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cmd", nargs="?",
                   choices=["validate", "parse-callback", "qq-degrade"])
    p.add_argument("arg", nargs="?")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--c2c", action="store_true")
    p.add_argument("--last-card-sent-at", type=float, default=None)
    a = p.parse_args()
    if a.selftest:
        return _selftest()
    if a.cmd == "validate":
        result = json.load(sys.stdin)
        ok, errors, warnings, norm = validate_result(result)
        print(json.dumps({"ok": ok, "errors": errors, "warnings": warnings,
                          "normalized": norm}, ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd == "qq-degrade":
        result = json.load(sys.stdin)
        ok, _e, _w, norm = validate_result(result)
        print(json.dumps(qq_degrade(
            norm if ok else result, is_group=not a.c2c,
            last_card_sent_at=a.last_card_sent_at), ensure_ascii=False))
        return 0
    if a.cmd == "parse-callback":
        parsed = parse_callback(a.arg or "")
        print(json.dumps({"cmd": parsed[0], "arg": parsed[1]}
                         if parsed else None, ensure_ascii=False))
        return 0 if parsed else 1
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
