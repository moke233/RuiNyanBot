#!/usr/bin/env python3
"""自动兑换通知跟随(2026-12-24 锐锐定): 结果与验证码提醒发到本人
最后查状态的地方, 不再永远回登记来源。

口径:
- 按人+游戏系+登记号分别记: 米哈游系(mys)/寒霜(hanshuang)/
  无尽(wujin)分开, 同一人多个号也分开——私信登记号默认 fixed 私信,
  各群登记号默认 follow 且初始地各自登记群, 不会被先建的偏好合并
  拽走(群登记先建 follow 也不会把私信号结果发群里)。
- 两种模式: follow(跟随最后一次查自己状态的地方) /
  fixed(钉在某私信/群/频道, 查状态不拽走)。查状态只更新 follow
  中的号, fixed 私信的号不被群查拽走。
- 明确设置才统一该系全部号: 私信「跟随」=全部号统一跟随
  (含原私信号, 视为同意公开); 「私信」=全部固定私信。
  群/频道「固定」只把当前通知地就是本群/频道的号固定到本群/
  频道(全跟随时查状态已把全部号跟到本群,再固定即全固定;
  混合时私信固定/别群的号不动;有统一设置时先把统一偏好落到
  各号再只改当前在本群的号)。统一设置之后新登记号跟统一设置, 没统一
  设置才按自身来源默认。
- 兼容旧版人级偏好(families[系] 直接是 mode/dest): 读时作为该人
  统一设置保留, 不丢。
- 跨平台已绑定同一人共用(identities 任一命中即同一人, 新平台身份
  并入记录); 未绑定各算各的。
- 纯本地状态文件 data/redeem_notify.json(0600), 环境变量
  REDEEM_NOTIFY_PATH 可覆盖(测试用临时表)。公开仓默认空配置不误跑:
  没登记的人不建记录、没记录按登记来源走原逻辑。
"""
import fcntl
import hashlib
import json
import os
import time

FAMILIES = ("mys", "hanshuang", "wujin")
FAMILY_NAMES = {"mys": "米哈游", "hanshuang": "寒霜", "wujin": "无尽"}
GAME_FAMILY = {"genshin": "mys", "starrail": "mys", "zzz": "mys",
               "bh3": "mys", "mys": "mys",
               "hanshuang": "hanshuang", "wujin": "wujin"}


def family_of(game):
    return GAME_FAMILY.get(str(game or ""), str(game or ""))


def account_key(game, player_id, fallback=""):
    """登记号稳定键: 游戏+玩家ID 哈希(通知文件不存完整ID)。
    没ID时退回 fallback(来源+昵称等)哈希。"""
    raw = f"{game or ''}:{player_id or fallback or ''}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def state_path():
    p = os.environ.get("REDEEM_NOTIFY_PATH")
    if p:
        return p
    here = os.path.dirname(os.path.abspath(__file__))
    # 本地 qq-bridge/data 与公开仓 repo/data 都认: 模块在 core/ 时
    # 优先仓库根 data/(与 codes_watch 的 DATA 一致), 否则模块旁 data/
    root_data = os.path.join(os.path.dirname(here), "data")
    if os.path.basename(here) == "core" and os.path.isdir(root_data):
        return os.path.join(root_data, "redeem_notify.json")
    return os.path.join(here, "data", "redeem_notify.json")


def is_private_dest(dest):
    d = str(dest or "")
    return d.endswith(":c2c") or d == "c2c" or d.startswith("c2c:")


def _load(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
        return d if isinstance(d, dict) else {"people": []}
    except FileNotFoundError:
        return {"people": []}
    except Exception:
        return None  # 坏了不乱改, 调用方退回登记来源


def _save(path, state):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _ident_match(a, b):
    """两个身份是不是同一人: uid(跨平台绑定主账号哈希)相等,
    或同平台 raw_hash 相等。空值不算。"""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    au, bu = str(a.get("uid") or ""), str(b.get("uid") or "")
    if au and bu and au == bu:
        return True
    ar, br = str(a.get("raw_hash") or ""), str(b.get("raw_hash") or "")
    ap = str(a.get("platform") or "").lower()
    bp = str(b.get("platform") or "").lower()
    return bool(ar and br and ar == br and ap and ap == bp)


def _find_person(state, identities):
    for person in state.get("people") or []:
        for mine in person.get("identities") or []:
            if any(_ident_match(mine, i) for i in identities or []):
                return person
    return None


def _merge_identities(person, identities):
    cur = person.setdefault("identities", [])
    for ident in identities or []:
        if not isinstance(ident, dict):
            continue
        if not (ident.get("uid") or ident.get("raw_hash")):
            continue
        same = next((c for c in cur if _ident_match(c, ident)), None)
        if same is None:
            cur.append({k: ident[k] for k in
                        ("platform", "uid", "raw_hash", "mention_id")
                        if ident.get(k)})
        else:
            for k in ("platform", "uid", "raw_hash", "mention_id"):
                if ident.get(k) and not same.get(k):
                    same[k] = ident[k]


def _default_pref(source_dest):
    """登记来源 -> 默认通知偏好。私聊登记固定私信(不自动公开),
    群/频道登记跟随、初始地=登记来源。来源不明也跟随但无初始地,
    结果分组退回原兜底。"""
    src = str(source_dest or "")
    if is_private_dest(src):
        return {"mode": "fixed", "dest": src, "prev_dest": "",
                "source_dest": src, "updated_at": int(time.time())}
    return {"mode": "follow", "dest": src, "prev_dest": "",
            "source_dest": src, "updated_at": int(time.time())}


def _with_state(fn):
    path = state_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    lock_f = open(path + ".lock", "a+")
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        state = _load(path)
        if state is None:
            return None
        out, dirty = fn(state)
        if dirty:
            _save(path, state)
        return out
    finally:
        fcntl.flock(lock_f, fcntl.LOCK_UN)
        lock_f.close()


def _family_struct(person, family):
    """该系结构 {unified, accounts}; 旧版人级偏好(mode/dest 直存)
    迁移为统一设置保留。"""
    fams = person.setdefault("families", {})
    cur = fams.get(family)
    if isinstance(cur, dict) and "mode" in cur:  # 旧版人级偏好
        cur = {"unified": cur, "accounts": {}}
        fams[family] = cur
    elif not isinstance(cur, dict):
        cur = {"unified": None, "accounts": {}}
        fams[family] = cur
    cur.setdefault("unified", None)
    if not isinstance(cur.get("accounts"), dict):
        cur["accounts"] = {}
    return cur


def _ensure_person(state, identities):
    person = _find_person(state, identities)
    if person is None:
        person = {"identities": [], "families": {}}
        state.setdefault("people", []).append(person)
    _merge_identities(person, identities)
    return person


def _effective(fam, key="", source_dest=""):
    """某号有效偏好: 统一设置优先, 其次该号自己的, 都没有按
    该号登记来源默认。"""
    if fam.get("unified"):
        return fam["unified"]
    if key and (fam.get("accounts") or {}).get(key):
        return fam["accounts"][key]
    return None


def peek(identities, family, source_dest="", account_key=""):
    """只读看偏好; 没记录按该号登记来源给默认(不落盘)。"""
    state = _load(state_path())
    if state is not None:
        person = _find_person(state, identities)
        if person is not None:
            fam = _family_struct(person, family)
            pref = _effective(fam, account_key, source_dest)
            if pref:
                return dict(pref)
    return _default_pref(source_dest)


def touch_accounts(identities, family, current_dest, accounts):
    """本人查自己状态: accounts=[{key,label,source_dest}] 名下该系
    全部号。follow 中的号通知地跟到当前地, fixed 不动; 有统一
    设置时统一偏好 follow 才跟。返回 [(account, pref)]。"""
    def work(state):
        person = _ensure_person(state, identities)
        fam = _family_struct(person, family)
        out = []
        if fam.get("unified"):
            pref = fam["unified"]
            if pref.get("mode") == "follow" and current_dest and \
                    pref.get("dest") != current_dest:
                pref["prev_dest"] = pref.get("dest") or ""
                pref["dest"] = current_dest
                pref["updated_at"] = int(time.time())
            for acc in accounts or []:
                fam["accounts"][acc["key"]] = dict(pref)
                out.append((acc, dict(pref)))
            return out, True
        for acc in accounts or []:
            pref = fam["accounts"].get(acc["key"])
            if pref is None:
                pref = _default_pref(acc.get("source_dest") or "")
                fam["accounts"][acc["key"]] = pref
            if pref.get("mode") == "follow" and current_dest and \
                    pref.get("dest") != current_dest:
                pref["prev_dest"] = pref.get("dest") or ""
                pref["dest"] = current_dest
                pref["updated_at"] = int(time.time())
            out.append((acc, dict(pref)))
        return out, True
    got = _with_state(work)
    if got is None:
        return [(acc, _default_pref(acc.get("source_dest") or ""))
                for acc in accounts or []]
    return got


def touch_check(identities, family, current_dest, source_dest="",
                accounts=None):
    """兼容旧调用: 传 accounts 时按号更新、返回第一个号偏好;
    不传只在已有统一设置时更新它, 不新建人级偏好合并多号。"""
    if accounts:
        got = touch_accounts(identities, family, current_dest, accounts)
        return got[0][1] if got else _default_pref(source_dest)
    def work(state):
        person = _find_person(state, identities)
        if person is None:
            return None, False
        _merge_identities(person, identities)
        fam = _family_struct(person, family)
        pref = fam.get("unified")
        if pref and pref.get("mode") == "follow" and current_dest and \
                pref.get("dest") != current_dest:
            pref["prev_dest"] = pref.get("dest") or ""
            pref["dest"] = current_dest
            pref["updated_at"] = int(time.time())
            return dict(pref), True
        return (dict(pref) if pref else None), True
    return _with_state(work) or _default_pref(source_dest)


def set_pref(identities, family, mode, dest, source_dest="",
             accounts=None):
    """明确设置=统一该系全部号: follow(全部跟随, dest=当前地) /
    fixed(全部钉在 dest)。新登记号之后也跟统一设置。返回偏好。"""
    def work(state):
        person = _ensure_person(state, identities)
        fam = _family_struct(person, family)
        old = fam.get("unified") or {}
        pref = {"mode": mode, "dest": dest or old.get("dest") or "",
                "prev_dest": old.get("dest") if old.get("dest") and
                old.get("dest") != dest else old.get("prev_dest") or "",
                "source_dest": source_dest or old.get("source_dest") or "",
                "updated_at": int(time.time())}
        fam["unified"] = pref
        for acc in accounts or []:
            fam["accounts"][acc["key"]] = dict(pref)
        return dict(pref), True
    return _with_state(work) or _default_pref(source_dest)


def set_accounts_fixed(identities, family, dest, subset, accounts=None):
    """群/频道「固定」: 只把 subset(当前通知在本群的号)固定到 dest,
    其他号不动。有统一设置时先把统一偏好 materialize 到全部
    accounts 再清统一, 免得其他号被顺带改掉。返回固定后偏好。"""
    def work(state):
        person = _ensure_person(state, identities)
        fam = _family_struct(person, family)
        unified = fam.get("unified")
        if unified:
            for acc in accounts or []:
                fam["accounts"].setdefault(acc["key"], dict(unified))
            fam["unified"] = None
        pref = None
        for acc in subset or []:
            old = fam["accounts"].get(acc["key"]) or {}
            pref = {"mode": "fixed", "dest": dest,
                    "prev_dest": old.get("dest") if old.get("dest")
                    and old.get("dest") != dest
                    else old.get("prev_dest") or "",
                    "source_dest": acc.get("source_dest")
                    or old.get("source_dest") or "",
                    "updated_at": int(time.time())}
            fam["accounts"][acc["key"]] = pref
        return (dict(pref) if pref else None), True
    return _with_state(work)


def hint_once(identities, family, dest, window=600):
    """登记提示防刷屏: 同人同系同地 window 秒内只提示一次
    (连续添加多号只首个提示, 完成汇总不重复)。True=这次该提示。"""
    key = f"{family}|{dest}"
    def work(state):
        person = _ensure_person(state, identities)
        hints = person.setdefault("hints", {})
        now = int(time.time())
        if now - int(hints.get(key) or 0) < window:
            return False, True
        hints[key] = now
        return True, True
    got = _with_state(work)
    return True if got is None else got


def dest_chain(identities, family, source_dest="", account_key=""):
    """某号结果发送兜底链: [通知地, 上一个地, 该号登记来源] 去重。
    私信号默认 fixed 私信, 链里不会出现别的群。"""
    pref = peek(identities, family, source_dest, account_key)
    chain = []
    for d in (pref.get("dest"), pref.get("prev_dest"),
              pref.get("source_dest"), source_dest):
        d = str(d or "")
        # 固定私信的号兜底也不进群: 来源是群但模式 fixed 私信时
        # 只保留私信地, 发不回去进待发(调用方处理)
        if pref.get("mode") == "fixed" and \
                is_private_dest(pref.get("dest")) and \
                not is_private_dest(d):
            continue
        if d and d not in chain:
            chain.append(d)
    return chain


def dest_label(dest, current_dest="", ja=False):
    """通知地展示名: 私信/本群/本频道/群聊/频道/微信群。"""
    d = str(dest or "")
    if not d:
        return "未定" if not ja else "未定"
    if is_private_dest(d):
        return "DM" if ja else "私信"
    if current_dest and d == current_dest:
        if d.startswith("dc:"):
            return "このチャンネル" if ja else "本频道"
        return "このグループ" if ja else "本群"
    if d.startswith("dc:"):
        return "チャンネル" if ja else "频道"
    if d.startswith("wechat:"):
        return "微信群"
    if d.startswith("tg:"):
        return "Telegramグループ" if ja else "TG群"
    return "グループ" if ja else "群聊"


def pref_label(pref, current_dest="", ja=False):
    mode = pref.get("mode") if isinstance(pref, dict) else ""
    where = dest_label((pref or {}).get("dest"), current_dest, ja)
    if ja:
        return f"{where}（{'追従' if mode == 'follow' else '固定'}）"
    return f"{where}（{'跟随' if mode == 'follow' else '固定'}）"
