#!/usr/bin/env python3
"""六款游戏兑换码推送流水线（自研，只读公开接口，不用账号凭证）。

原神/星铁/绝区零/崩坏三: 米游社官方账号帖 + 游戏内公告 API（主力，10 分钟一轮）
      + 米游社搜索信号（30 分钟）+ B站 Wiki 补漏（12 小时）。
无尽冬日: TapTap 官方论坛帖（10 分钟，只跟进新帖）。
寒霜启示录: WoSTools/WhiteoutRedeem/WosTime 实测有效先推（10 分钟）+ buffbuff/GamesRadar 互校。
cron 每 10 分钟唤醒，脚本内按源间隔到期才查，并行抓取。
路由: data/codes_routing.json 直白配置（项目口径，可追加群；文件不存在=
      空路由、只巡检不推送并提示）。示例（真实群名/ID 只填本地配置，不入仓）:
      {"wechat_enabled": false,
       "bridge": {"qq_script": "bridges/qq/qq.mjs",
                  "discord_script": "bridges/discord/discord.mjs",
                  "discord_data_dir": "data/discord",
                  "qq_chatlog": "data/chatlog.jsonl",
                  "discord_chatlog": "data/discord_chatlog.jsonl"},
       "discord_redeem_summary_channels":
         {"dc:<兑换码频道ID>": "<同服务器杂谈频道ID>"},
       "groups": [
         {"channel": "qq", "name": "示例群A", "group_openid": "YOUR_GROUP_OPENID",
          "games": ["genshin", "starrail"]},
         {"channel": "qq", "name": "示例群B", "group_openid": "YOUR_GROUP_OPENID",
          "games": ["hanshuang", "wujin"]},
         {"channel": "discord", "name": "示例频道", "channel_id": "YOUR_CHANNEL_ID",
          "games": ["hanshuang"], "lang": "ja",
          "redeem_summary_channel_id": "YOUR_ZATSUDAN_CHANNEL_ID"},
         {"channel": "wechat", "name": "示例微信群", "games": ["wujin"]}]}
      群条目可加 "no_push": true（只配功能/默认查询、不主动推码）。
      QQ/Discord 发送走桥接脚本（环境变量 RUINYAN_QQ_BRIDGE_SCRIPT /
      RUINYAN_DISCORD_BRIDGE_SCRIPT 优先，其次 routing 的 bridge.*_script，
      相对路径按仓库根解析；默认 adapters/qq-official/qq.mjs 与
      adapters/discord/discord.mjs）。桥脚本接口约定（stdin 收正文）：
        node <qq_script> send-group <group_openid>   # 被拒时 stdout JSON 带 code
        node <qq_script> notify-owner
        node <discord_script> send-channel <channel_id>  # 成功 stdout 含 "sent"
      脚本缺失时如实报错返回失败，不假装已发。
      微信接入未通、默认关：wechat 路由条目只保留为配置项，
      顶层 "wechat_enabled" 不为 true 时一律跳过不入队、不声称已发；
      自己接通微信并确认能发后才改 true，届时写
      data/wechat_push_queue.jsonl 待发队列，由自己的微信 worker
      发送并标记已发。
前瞻: 官方预告帖自动排期 -> 开播前 10 分钟自动启动蹲守进程，
      45 秒一轮查米游社官方帖 + 搜索共识（≥2 帖同码采信），
      节奏按项目口径:
      第 1 个国服码单独发、第 2 个国服码单独发、
      第 3 个发汇总（三国服码 + 国际服码单独标注）。
      2026-12-17 项目口径补充: 第1、2个码若群里已有人先发, 该群不重复发,
      后面没发的照常发; 第3个汇总照常发, 除非群里已有人发了同样
      详细的汇总(三国服码齐全且带国际服/兑换方式/有效期信息)。
规矩: 23:00~08:00 静默（过期 <12h 例外）、不 @全体、去重、错码更正、
      过期前一天提醒、排期后 notify-owner 私聊主人。
默认 dry-run，只打印不发送；--live 才真发。
"""
import argparse, base64, fcntl, hashlib, html, json, os, re, socket, ssl
import struct, subprocess, sys, threading, time, unicodedata
import urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))  # 静默/过期按北京时间（VM 是 UTC）

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("CODES_WATCH_DATA_DIR") or os.path.join(BASE, "data")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # core/ 兄弟脚本可 import
STATE_F = os.path.join(DATA, "codes_state.json")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}

ROUTING_F = os.path.join(DATA, "codes_routing.json")
WECHAT_QUEUE_F = os.path.join(DATA, "wechat_push_queue.jsonl")
PROACTIVE_F = os.path.join(DATA, "group_proactive.json")
STASH_F = os.path.join(DATA, "codes_stash.json")
# 主动发言被拒的错误码（群主未开「机器人主动在群聊内发言」等）
PROACTIVE_REJECT_CODES = {40034105}

GAMES = {
    "genshin": {"name": "原神", "audience": "旅行者", "currency": "原石", "gids": 2,
                "mys_uid": 75276539,
                "ann": "https://hk4e-api.mihoyo.com/common/hk4e_cn/announcement/api/getAnnContent?game=hk4e&game_biz=hk4e_cn&lang=zh-cn&bundle_id=hk4e_cn&platform=pc&region=cn_gf01&level=60&uid=100000001",
                "redeem": "游戏内：派蒙菜单→设置→账户→兑换码",
                "gift": "https://genshin.hoyoverse.com/gift",
                "wiki": "https://wiki.biligame.com/ys/%E5%85%91%E6%8D%A2%E7%A0%81"},
    "starrail": {"name": "星铁", "audience": "开拓者", "currency": "星琼", "gids": 6,
                 "mys_uid": 288909600,
                 "ann": "https://hkrpg-api.mihoyo.com/common/hkrpg_cn/announcement/api/getAnnContent?game=hkrpg&game_biz=hkrpg_cn&lang=zh-cn&bundle_id=hkrpg_cn&platform=pc&region=prod_gf_cn&level=70&uid=100000001",
                 "redeem": "游戏内：手机菜单→…→兑换码",
                 "gift": "https://hsr.hoyoverse.com/gift",
                 "wiki": "https://wiki.biligame.com/sr/%E5%85%91%E6%8D%A2%E7%A0%81"},
    # 绝区零/崩坏三 2026-12-24 由预留转正式巡查, 与原神/星铁同规格:
    # 官方账号帖(绝区零 uid 152039148 / 崩坏三爱酱小跟班 uid 73565430,
    # 搜索接口实测 is_official) + 公告 API(announcement-api, 绝区零实测
    # 有内容; 崩坏三同形状接口实测返回空列表, 有公告时自动带上, 空=
    # 源活着没码不算失败) + 米游社搜索(gids 8/1 实测) + B站 Wiki 补漏。
    # 前瞻码数与原铁不同: 绝区零/崩坏三一期通常 1 个, preview_expected=1,
    # 不套原铁 1/3、2/3、汇总的节奏。
    "zzz": {"name": "绝区零", "audience": "绳匠", "currency": "菲林", "gids": 8,
            "mys_uid": 152039148, "preview_expected": 1,
            "ann": "https://announcement-api.mihoyo.com/common/nap_cn/announcement/api/getAnnContent?game=nap&game_biz=nap_cn&lang=zh-cn&bundle_id=nap_cn&platform=pc&region=prod_gf_cn&level=60&uid=100000001",
            "redeem": "游戏内：菜单→更多→兑换码（绳网等级≥5）",
            "gift": "",
            "wiki": "https://wiki.biligame.com/zzz/%E5%85%91%E6%8D%A2%E7%A0%81"},
    "bh3": {"name": "崩坏三", "audience": "舰长", "currency": "水晶", "gids": 1,
            "mys_uid": 73565430, "preview_expected": 1,
            "ann": "https://announcement-api.mihoyo.com/common/bh3_cn/announcement/api/getAnnContent?game=bh3&game_biz=bh3_cn&lang=zh-cn&bundle_id=bh3_cn&platform=pc&region=ios01&level=80&uid=100000001",
            "redeem": "游戏内：头像→账号→兑换码",
            "gift": "",
            "wiki": "https://wiki.biligame.com/bh3/%E5%85%91%E6%8D%A2%E7%A0%81"},
    "wujin": {"name": "无尽冬日", "audience": "领主", "channel": "official",
              "redeem": "兑换：头像→设置→兑换中心（iOS 走 wjdr-giftcode.centurygames.cn），熔炉9级以上",
              "taptap": "https://www.taptap.cn/app/521534/topic"},
    "hanshuang": {"name": "寒霜启示录", "audience": "领主", "channel": "global",
                  "redeem": "兑换：wos-giftcode.centurygame.com 输入玩家ID+兑换码（区分大小写）",
                  "wostools": "https://wostools.net/gift-codes",
                  "buffbuff": "https://buffbuff.com/blog/whiteout-survival-gift-codes",
                  "gamesradar": "https://www.gamesradar.com/games/survival/whiteout-survival-codes-gift/",
                  "whiteoutredeem": "https://whiteoutredeem.com/whiteout-survival-codes",
                  "wostime": "https://wostime.com/gift-codes/"},
}
CODE_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z0-9]{8,16}(?![A-Za-z0-9])")
CN_CODE_RE = re.compile(r"[一-鿿]{4,12}")
STOPWORDS = {"兑换码", "有效期", "前瞻特别节目", "版本更新", "维护补偿"}

# ---------- 合并去重 / 复活重推（规则见 codes_dedup_rules.md） ----------
SILENCE_WINDOW = 72 * 3600        # 推后 72 小时内同码一律静默
REVIVE_MIN_GAP = 14 * 86400       # 复活重推距上次推送至少 14 天
OFFICIAL_SOURCES = {"官方公告", "米游社官方帖", "TapTap官方帖", "双源互校",
                    "WoSTools实测", "WhiteoutRedeem实测", "WosTime实测"}
# 实用最优解巡检间隔（秒）：cron 每 10 分钟唤醒，脚本内按源判断到期
POLL_INTERVALS = {"genshin": 600, "starrail": 600, "zzz": 600,
                  "bh3": 600, "wujin": 600,
                  "hanshuang": 600, "mys_search": 1800, "wiki": 43200}
# ---------- 源健康上报（2026-12-22 口径） ----------
# 每轮每源抓取结果打一行 [source-health] {json}，守护进程
# (tools/codes_daemon.py) 解析后维护 codes_health.json：连续失败
# 达阈值（默认 3）判定源挂了写唤醒队列报主人，只报一次；恢复再报
# 一声。状态四类：ok=抓到且有候选、empty=抓到但没码（源活着，
# 不算失败——公告/Wiki 长期无码是常态，算失败会天天误报）、
# timeout/error=失败。单源失败只记自己，不拖其他源推送。
SOURCE_LABELS = {
    "genshin": "原神米游社官方帖", "genshin_ann": "原神游戏公告",
    "genshin_search": "原神米游社搜索", "genshin_wiki": "原神B站Wiki",
    "starrail": "星铁米游社官方帖", "starrail_ann": "星铁游戏公告",
    "starrail_search": "星铁米游社搜索", "starrail_wiki": "星铁B站Wiki",
    "zzz": "绝区零米游社官方帖", "zzz_ann": "绝区零游戏公告",
    "zzz_search": "绝区零米游社搜索", "zzz_wiki": "绝区零B站Wiki",
    "bh3": "崩坏三米游社官方帖", "bh3_ann": "崩坏三游戏公告",
    "bh3_search": "崩坏三米游社搜索", "bh3_wiki": "崩坏三B站Wiki",
    "wujin": "无尽冬日TapTap官方论坛",
    "hanshuang_wostools": "寒霜WoSTools",
    "hanshuang_buffbuff": "寒霜buffbuff",
    "hanshuang_gamesradar": "寒霜GamesRadar",
    "hanshuang_whiteoutredeem": "寒霜WhiteoutRedeem",
    "hanshuang_wostime": "寒霜WosTime",
}
_SOURCE_RESULTS = []
_SOURCE_LOCK = threading.Lock()


def _is_timeout(e):
    if isinstance(e, (TimeoutError, socket.timeout)):
        return True
    reason = getattr(e, "reason", None)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return True
    return "timed out" in str(e).lower() or "timeout" in str(e).lower()


def record_source_result(source, status, detail="", count=None):
    """记录一源本轮结果并打状态行给守护进程解析。status 见上四类。"""
    entry = {"source": source, "label": SOURCE_LABELS.get(source, source),
             "status": status, "detail": str(detail)[:300]}
    if count is not None:
        entry["count"] = count
    with _SOURCE_LOCK:
        _SOURCE_RESULTS.append(entry)
    print("[source-health] " + json.dumps(entry, ensure_ascii=False),
          flush=True)
    return entry


def record_source_error(source, e):
    return record_source_result(
        source, "timeout" if _is_timeout(e) else "error",
        f"{type(e).__name__}: {e}")



def normalize_code(code):
    """只用于比对：全角转半角、去空格与包裹符、英数大小写不敏感。
    推送保留官方原样（寒霜/无尽区分大小写）。繁简不合并。"""
    c = unicodedata.normalize("NFKC", str(code))
    c = re.sub(r"[\s《》「」『』【】\[\]()（）]", "", c)
    return c.upper()


def code_key(game, code, channel="cn"):
    return f"{game}|{channel}|{normalize_code(code)}"


def migrate_state(state):
    """旧键 game:CODE -> game|cn|NORMALIZED，并补齐状态机字段。幂等。"""
    pushed = state.setdefault("pushed", {})
    for key in list(pushed):
        entry = pushed[key]
        if "|" not in key and ":" in key:
            game, code = key.split(":", 1)
            new_key = code_key(game, code)
            entry.setdefault("code_raw", code)
            entry.setdefault("game", game)
            entry.setdefault("channel", "cn")
            if new_key in pushed and new_key != key:
                # 新旧同码合并：保留已推状态，来源累加
                keep = pushed[new_key]
                if entry.get("status", "").startswith("pushed"):
                    keep.update({k: v for k, v in entry.items()
                                 if k not in keep})
                del pushed[key]
                entry = keep
            else:
                pushed[new_key] = pushed.pop(key)
        at = entry.get("at") or entry.get("last_pushed_at") or time.time()
        entry.setdefault("first_seen_at", at)
        entry.setdefault("last_seen_at", at)
        entry.setdefault("sources", [entry["source"]] if entry.get("source") else [])
        if str(entry.get("status", "")).startswith("pushed"):
            entry.setdefault("push_count", 1)
            entry.setdefault("last_pushed_at", at)
        else:
            entry.setdefault("push_count", 0)
            entry.setdefault("last_pushed_at", None)
        entry.setdefault("revive_count", 0)
    state.setdefault("schedule", [])
    state.setdefault("reminded", [])
    return state


def decide_push(entry, official, now=None):
    """返回 new / revive / silent / unconfirmed。
    - 从未推过（或只记过待核对）+ 官方源 -> new（待核对不挡官方确认）
    - 已推且未过期 -> silent（72h 窗口内更是如此，有效期内不重推）
    - 已过期 + 官方重新发布 + 距上次推送 >=14 天 -> revive
    - 非官方源永远只记待核对，不单独触发推送/复活"""
    now = now or time.time()
    if not official:
        return "unconfirmed"
    if entry is None:
        return "new"
    status = entry.get("status", "")
    if status in ("seen_unconfirmed", "candidate", "candidate_revive") \
            and not entry.get("push_count"):
        return "new"
    if status == "expired" or status == "candidate_revive":
        last = entry.get("last_pushed_at") or 0
        return "revive" if now - last >= REVIVE_MIN_GAP else "silent"
    return "silent"


def fetch(url, timeout=8):
    last = None
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            time.sleep(0.5)
    # 部分站点(WoSTools/WhiteoutRedeem)会掐 urllib 的连接
    # (IncompleteRead/RemoteDisconnected)，curl 能正常抓，作兜底。
    import shutil
    if shutil.which("curl"):
        try:
            p = subprocess.run(
                ["curl", "-sL", "--max-time", str(timeout + 7),
                 "-A", UA["User-Agent"], url],
                capture_output=True, timeout=timeout + 10)
            if p.returncode == 0 and p.stdout:
                return p.stdout.decode("utf-8", "replace")
        except Exception:
            pass
    raise last


def load_state():
    if os.path.exists(STATE_F):
        s = migrate_state(json.load(open(STATE_F)))
    else:
        s = {"pushed": {}, "schedule": [], "reminded": []}
    s.setdefault("last_poll", {})
    s.setdefault("taptap_seen", [])
    return s


def save_state(s):
    """带锁合并保存：日常巡检与前瞻蹲守进程并发时不互相覆盖已推记录。"""
    os.makedirs(DATA, exist_ok=True)  # DATA 可由 CODES_WATCH_DATA_DIR 指临时目录
    lock_f = open(STATE_F + ".lock", "w")
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        if os.path.exists(STATE_F):
            try:
                disk = load_state()
                for k, v in disk.get("pushed", {}).items():
                    cur = s["pushed"].get(k)
                    if cur is None or (v.get("push_count", 0)
                                       > cur.get("push_count", 0)):
                        s["pushed"][k] = v
                seen = {x.get("title") for x in s.get("schedule", [])}
                for x in disk.get("schedule", []):
                    if x.get("title") not in seen:
                        s["schedule"].append(x)
                for k, v in disk.get("last_poll", {}).items():
                    s["last_poll"][k] = max(v, s["last_poll"].get(k, 0))
            except Exception:
                pass
        tmp = STATE_F + ".tmp"
        with open(tmp, "w") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_F)
    finally:
        fcntl.flock(lock_f, fcntl.LOCK_UN)
        lock_f.close()


def load_routing_config():
    """路由配置全量（groups + bridge + discord_redeem_summary_channels
    + wechat_enabled）。文件不存在/损坏 = 空配置（空路由），只提示不崩。"""
    try:
        cfg = json.load(open(ROUTING_F))
        return cfg if isinstance(cfg, dict) else {}
    except FileNotFoundError:
        print(f"[codes] 路由配置不存在: {ROUTING_F}（空路由，不推送；"
              "照文件头示例建 data/codes_routing.json）", file=sys.stderr)
        return {}
    except Exception as e:
        print(f"routing load failed: {e}", file=sys.stderr)
        return {}


def load_routing():
    """直白路由配置 data/codes_routing.json 的 groups，追加群改配置即可。"""
    return load_routing_config().get("groups", []) or []


def wechat_enabled():
    """微信接入未通、默认关：配置顶层 wechat_enabled=true 才入队。"""
    return load_routing_config().get("wechat_enabled") is True


def _cfg_path(env_name, cfg_key, default_rel):
    """桥接路径：环境变量 > routing bridge.<cfg_key> > 仓库内默认相对路径。
    相对路径按仓库根解析；返回绝对路径（不保证存在，调用方如实报错）。"""
    raw = os.environ.get(env_name) or \
        (load_routing_config().get("bridge") or {}).get(cfg_key) or default_rel
    raw = os.path.expanduser(str(raw))
    return raw if os.path.isabs(raw) else os.path.join(BASE, raw)


def qq_bridge_script():
    return _cfg_path("RUINYAN_QQ_BRIDGE_SCRIPT", "qq_script",
                     os.path.join("adapters", "qq-official", "qq.mjs"))


def discord_bridge_script():
    return _cfg_path("RUINYAN_DISCORD_BRIDGE_SCRIPT", "discord_script",
                     os.path.join("adapters", "discord", "discord.mjs"))


def _run_bridge(script, args, text, env_name):
    """跑桥接脚本发一条。脚本缺失如实报错（返回 None），不假装已发。"""
    if not os.path.isfile(script):
        print(f"[codes] 桥接脚本不存在: {script}（设环境变量 {env_name} "
              "或 routing bridge 配置指向你的桥）", file=sys.stderr)
        return None
    return subprocess.run(["node", script] + args, input=text.encode(),
                          capture_output=True, timeout=60)


# ---------- 主动推送失败自动暂停（2026-12-22 项目口径） ----------
# QQ 群主动推送被拒（40034105 等）后暂时改成不推：路由加 paused 标记、
# group_proactive 记 no，之后不反复试发。恢复条件二选一：
#   1) 主人明确说开 -> --resume-push <群名或group_openid> 清 paused 并把
#      proactive 记回 unknown，下次推送试发一次，成功恢复、再被拒再暂停；
#   2) 其他形式 send-group* 成功、group_proactive 记 ok -> 自动清 paused，
#      按路由原 games 恢复推送（games 本身从未改动）。
# Discord/微信不受影响。

def stash_for_group(gid, game, code, text, expiry=None, kind="code"):
    """主动推送发不出去的码/结果按群攒存, 下次该群@回复时附带(只附一次,
    过期/超24h/已有人发过在附带时丢弃)。"""
    if not gid or not text: return False
    try: data=json.load(open(STASH_F))
    except Exception: data={}
    lst=data.setdefault(gid,[])
    key=(game,normalize_code(code or ""),kind)
    if any((e.get("game"),normalize_code(e.get("code") or ""),e.get("kind"))==key and kind=="code" for e in lst):
        return True
    lst.append({"game":game,"code":code,"text":text,"expiry":expiry,
                "kind":kind,"ts":time.time()})
    data[gid]=[e for e in lst if time.time()-float(e.get("ts") or 0)<24*3600][-20:]
    _atomic_write_json(STASH_F,data)
    print(f"[codes-stash] 攒存 {game} {code or kind} -> 群{gid[-6:]}")
    return True


def stash_appendix(gid):
    """取该群攒存并拼补发文案(只发一次,过期/超24h丢弃)。
    补发时带引导:群主开主动发言。"""
    try: data=json.load(open(STASH_F))
    except Exception: return ""
    lst=data.pop(gid,[])
    if not lst: return ""
    _atomic_write_json(STASH_F,data)
    now=time.time()
    keep=[e for e in lst if now-float(e.get("ts") or 0)<24*3600
          and not (e.get("expiry") and float(e["expiry"])<now)]
    if not keep: return ""
    return ("之前主动推送没发出去，攒到现在一起发（过期就别兑了）：\n"
            + "\n".join(e.get("text","") for e in keep)
            + "\n群主开一下主动发言，下次新码就能直接推了。")

def proactive_status(gid):
    try:
        rec = (json.load(open(PROACTIVE_F)).get("groups") or {}).get(gid) or {}
    except Exception:
        rec = {}
    return rec.get("status") if rec.get("status") in ("ok", "no") else "unknown"


def _atomic_write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def record_proactive(gid, status, source="codes_watch"):
    if not gid or status not in ("ok", "no", "unknown"):
        return
    try:
        data = json.load(open(PROACTIVE_F))
    except Exception:
        data = {}
    data.setdefault("groups", {})
    if status == "unknown":
        data["groups"].pop(gid, None)
    else:
        prev = data["groups"].get(gid) or {}
        if prev.get("status") == status:
            return
        data["groups"][gid] = {"status": status, "updated_at": int(time.time()),
                               "source": source}
    _atomic_write_json(PROACTIVE_F, data)


def set_routing_paused(gid, paused, reason=""):
    """给路由里该 QQ 群加/清 paused 标记，games 原样保留。返回是否改动。"""
    try:
        cfg = json.load(open(ROUTING_F))
    except Exception:
        return False
    changed = False
    for g in cfg.get("groups", []):
        if g.get("channel") != "qq" or g.get("group_openid") != gid:
            continue
        if paused and not g.get("paused"):
            g["paused"] = True
            g["paused_at"] = int(time.time())
            g["paused_reason"] = reason or "主动推送被拒，自动暂停"
            changed = True
        elif not paused and g.get("paused"):
            for k in ("paused", "paused_at", "paused_reason"):
                g.pop(k, None)
            changed = True
    if changed:
        _atomic_write_json(ROUTING_F, cfg)
    return changed


def qq_push_paused(g):
    """该 QQ 路由目标现在是否暂停主动推送。顺带做状态同步：
    proactive=ok 且带 paused -> 自动恢复；proactive=no 且没 paused -> 补暂停。"""
    gid = g.get("group_openid")
    status = proactive_status(gid)
    if status == "ok":
        if g.get("paused"):
            set_routing_paused(gid, False)
            print(f"[codes-pause] {g.get('name','')} 主动发言已确认可发，"
                  f"自动恢复推送 {g.get('games')}")
        return False
    if status == "no":
        if not g.get("paused"):
            set_routing_paused(gid, True, "主动发言记录为不可发，自动暂停推送")
        return True
    return bool(g.get("paused"))


def resume_push(target):
    """主人明确说开：按群名或 group_openid 清 paused、proactive 回 unknown，
    下次推送试发一次。返回匹配到的群名列表。"""
    hit = []
    for g in load_routing():
        if g.get("channel") != "qq":
            continue
        if target in (g.get("name"), g.get("group_openid")):
            set_routing_paused(g.get("group_openid"), False)
            record_proactive(g.get("group_openid"), "unknown")
            hit.append(g.get("name", ""))
    return hit


def send_qq_group(text, live, gid, name=""):
    if not live:
        print(f"[dry-run qq send-group {name}]\n{text}\n---")
        return True
    if not gid:
        print("no group_openid in routing", file=sys.stderr); return False
    # 已暂停的群不试发（兑换码推送与自动兑换结果同口径）
    routed = next((g for g in load_routing()
                   if g.get("channel") == "qq"
                   and g.get("group_openid") == gid), {"group_openid": gid,
                                                       "name": name})
    if qq_push_paused(routed):
        print(f"[codes-pause] {name or gid} 已暂停主动推送，跳过发送")
        return False
    p = _run_bridge(qq_bridge_script(), ["send-group", gid], text,
                    "RUINYAN_QQ_BRIDGE_SCRIPT")
    if p is None:
        return False
    out = p.stdout.decode().strip()
    print(out)
    if p.returncode == 0:
        return True
    # 主动发言被拒：记 no + 路由 paused，之后不反复试发（2026-12-22项目口径）。
    # 桥脚本本身也可能记 group_proactive，这里再兜一层并落 paused 标记。
    code = None
    try:
        code = json.loads(out).get("code")
    except Exception:
        m = re.search(r'"code"\s*:\s*(\d+)', out)
        code = int(m.group(1)) if m else None
    if code in PROACTIVE_REJECT_CODES:
        record_proactive(gid, "no", "codes_watch")
        set_routing_paused(gid, True,
                           f"主动推送被拒(code={code})，自动暂停，等主人说开或"
                           "其他形式确认能主动发言再恢复")
        print(f"[codes-pause] {name or gid} 主动推送被拒 code={code}，"
              "已暂停该群推送，不再试发")
    return False


def send_discord_channel(text, live, channel_id, name=""):
    """Discord 主动推送：桥脚本 send-channel 只发已批准频道。"""
    if not live:
        print(f"[dry-run discord send-channel {name}]\n{text}\n---")
        return True
    if not channel_id:
        print("no channel_id in routing", file=sys.stderr); return False
    p = _run_bridge(discord_bridge_script(),
                    ["send-channel", str(channel_id)], text,
                    "RUINYAN_DISCORD_BRIDGE_SCRIPT")
    if p is None:
        return False
    print(p.stdout.decode().strip())
    return p.returncode == 0 and '"sent"' in p.stdout.decode()


def queue_wechat(text, live, group_name, game):
    """微信待发队列：worker 发到对应群后标记 status=sent。
    微信接入未通、默认关：wechat_enabled 不为 true 时跳过不入队，
    明说未发送（返回 True 只表示本轮已处理、不反复重试同一条，
    不代表已送达）。"""
    if not wechat_enabled():
        print(f"[wechat disabled] 微信接入未通/默认关，跳过未发送 -> {group_name}")
        return True
    entry = {"id": hashlib.md5(f"{group_name}|{text}".encode()).hexdigest()[:16],
             "group": group_name, "game": game, "text": text,
             "queued_at": time.time(), "status": "pending"}
    if not live:
        print(f"[dry-run wechat queue -> {group_name}]\n{text}\n---")
        return True
    existing = set()
    if os.path.exists(WECHAT_QUEUE_F):
        for line in open(WECHAT_QUEUE_F):
            try:
                existing.add(json.loads(line).get("id"))
            except Exception:
                pass
    if entry["id"] in existing:
        print(f"[wechat queue dedup] {group_name} {entry['id']}")
        return True
    with open(WECHAT_QUEUE_F, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(f"[wechat queued] {group_name} {entry['id']}")
    return True


def fmt_hanshuang_ja(code, expiry=None, revive=False, kind="single"):
    """Discord 日语频道用的寒霜文案（路由 lang=ja 的频道用日语）。
    术语按日服官方交换中心：プレイヤーID / 交換コード / 交換センター /
    報酬はメールボックスに配布。"""
    if kind == "expiry":
        return (f"⏰ ホワサバのギフトコードは明日まで有効です\n"
                f"未交換の方はお早めにどうぞ：{code}")
    head = (f"♻️ ホワサバ ギフトコード再配布：{code}" if revive
            else f"🎁 ホワサバ ギフトコード配布：{code}")
    lines = [head,
             "交換センター（wos-giftcode.centurygame.com）で"
             "プレイヤーIDと交換コードを入力してください",
             "※大文字・小文字が区別されます。"
             "報酬はゲーム内のメールボックスに配布されます"]
    if revive:
        lines.append("前回交換済みの方も、再度交換できる場合があります")
    if expiry:
        # Discord 时间戳标记：各成员按自己时区显示，不用列 UTC/JST/北京时间
        try:
            exp_dt = datetime.strptime(str(expiry)[:10], "%Y-%m-%d")
            exp_dt = exp_dt.replace(hour=23, minute=59,
                                    tzinfo=timezone.utc)
            lines.append(f"有効期限：<t:{int(exp_dt.timestamp())}:F>まで")
        except ValueError:
            lines.append(f"有効期限：{expiry}まで")
    return "\n".join(lines)


def _chatlog_texts(target, since):
    """读目标群最近消息文本(QQ/Discord有记录; 微信无记录返回空=不跳过)。"""
    if target.get("channel") == "discord":
        path = _cfg_path("RUINYAN_DISCORD_CHATLOG", "discord_chatlog",
                         os.path.join("data", "discord_chatlog.jsonl"))
        out = []
        try:
            lines = open(path, encoding="utf-8").read().splitlines()[-20000:]
        except Exception:
            return []
        for line in lines:
            try:
                d = json.loads(line)
            except Exception:
                continue
            # 按频道过滤：一个 Discord 频道有人手动发过码，只跳过该频道，
            # 不能误伤其他服务器/频道的推送（如 JRX 已发不跳过 1548）。
            if str(d.get("channel_id") or "") != str(target.get("channel_id") or ""):
                continue
            try:
                at = float(d.get("at") or 0)
            except (TypeError, ValueError):
                continue
            if d.get("role") == "user" and at >= since:
                out.append(d.get("text", ""))
        return out
    if target.get("channel") != "qq":
        return []
    path = _cfg_path("RUINYAN_QQ_CHATLOG", "qq_chatlog",
                     os.path.join("data", "chatlog.jsonl"))
    out = []
    try:
        lines = open(path, encoding="utf-8").read().splitlines()[-20000:]
    except Exception:
        return []
    for line in lines:
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("role") != "user" or d.get("via") != "qq-group":
            continue
        if d.get("group_openid") != target.get("group_openid"):
            continue
        try:
            if float(d.get("at") or 0) < since:
                continue
        except (TypeError, ValueError):
            continue
        out.append(d.get("text", ""))
    return out


def _target_key(target):
    return f"{target.get('channel')}:{target.get('channel_id') or target.get('group_openid') or target.get('name')}"


def _manual_posted():
    try:
        d=json.load(open(os.path.join(DATA,"manual_posted.json")))
        return d if isinstance(d,dict) else {}
    except Exception:
        return {}


def _record_manual_posted(game, code, target):
    """手动已发登记: 扫描时落盘, 后续源推送按频道去重不重发
    (不依赖 chatlog 是否还在尾部窗口内)。"""
    d=_manual_posted(); key=f"{game}|{normalize_code(code)}"
    d.setdefault(key,{})[_target_key(target)]=time.time()
    d={k:{t:v for t,v in vv.items() if time.time()-float(v or 0)<7*86400}
       for k,vv in d.items()}
    d={k:vv for k,vv in d.items() if vv}
    try:
        os.makedirs(DATA,exist_ok=True)
        tmp=os.path.join(DATA,"manual_posted.json.tmp")
        with open(tmp,"w") as f: json.dump(d,f)
        os.chmod(tmp,0o600); os.replace(tmp,os.path.join(DATA,"manual_posted.json"))
    except Exception:
        pass


def group_already_posted(target, codes, since, detailed=False):
    """群里是否已有人发过这些码。detailed=True 时要求同一条消息
    含全部码且带国际服/兑换/有效期等详情(汇总级)。"""
    want = [normalize_code(c) for c in codes]
    if not detailed:
        posted=_manual_posted()
        tk=_target_key(target)
        for k,vv in posted.items():
            if k.split("|")[-1] in want and float(vv.get(tk) or 0)>=since:
                return True
    for text in _chatlog_texts(target, since):
        norm = normalize_code(text)
        if detailed:
            if all(w in norm for w in want) and any(
                    k in text for k in ("国际服", "兑换", "有效期", "gift")):
                return True
        elif any(w in norm for w in want):
            return True
    return False


def route_push(game, text, live, code=None, expiry=None, revive=False,
               kind="single", skip_posted_codes=None, skip_detailed=False,
               since=None):
    """按路由把一条文案发到所有订阅该游戏的群。任一成功即 True。
    路由条目 lang=ja 且为寒霜时，单独生成日语文案。"""
    # no_push 群只配功能/菜单裁剪/默认查询，不主动推码（项目口径）
    import codes_push as _cp
    targets = []
    for g in load_routing():
        ch, tid = g.get("channel"), g.get("group_openid") or g.get("channel_id") or g.get("name", "")
        platform = {"qq": "qq", "discord": "dc"}.get(ch, ch)
        gk = tid if ch != "discord" else f"dc:{tid}"
        # 群开关关了不推码也不攒码(2026-12-24)
        try:
            import group_switch as _gs
            if not _gs.is_enabled(platform, gk):
                continue
        except Exception:
            pass
        if _cp.effective(platform, gk, game, routed=(game in g.get("games", []) and not g.get("no_push"))):
            targets.append(g)
    routed_keys = {(g.get("channel"), g.get("group_openid") or g.get("channel_id"))
                   for g in load_routing()}
    for _t in _cp.synth_targets(game, routed_keys):
        _ch = _t.get("channel"); _tid = _t.get("group_openid") or _t.get("channel_id")
        try:
            import group_switch as _gs
            if not _gs.is_enabled("qq" if _ch == "qq" else "dc",
                                  _tid if _ch == "qq" else f"dc:{_tid}"):
                continue
        except Exception:
            pass
        targets.append(_t)
    try:
        import codes_channel as _cc
        targets = _cc.remap_targets(targets)
    except Exception:
        pass
    if not targets:
        print(f"[no route] {game}", file=sys.stderr)
        return False
    # 其他兑换码同样去重(2026-12-17项目口径): 同群24小时内已有人
    # 发过就不重复发; 过期提醒不适用(本来就是提醒)。窗口取24h:
    # 同一天内重复最烦人, 超过一天没看到的人多、补发有价值。
    if code and not skip_posted_codes and kind != "expiry":
        skip_posted_codes = [code]
        since = time.time() - 24 * 3600
    ok = False
    for g in targets:
        if skip_posted_codes and group_already_posted(
                g, skip_posted_codes, since or (time.time() - 7200),
                detailed=skip_detailed):
            print(f"[preview dedup] {g.get('name','')} 已有人发过, 跳过")
            ok = True  # 群里已有, 视为已送达, 不再补发
            continue
        if g.get("channel") == "qq":
            # 主动推送失败自动暂停的群直接跳过，不试发（2026-12-22项目口径）；
            # dry-run 也跳过并明说，免得模拟结果误导。恢复见 qq_push_paused。
            if qq_push_paused(g):
                print(f"[codes-pause] {g.get('name','')} 已暂停主动推送，攒到下次@附带")
                if live: stash_for_group(g.get("group_openid"),game,code,text,expiry,kind)
                continue
            sent = send_qq_group(text, live, g.get("group_openid"), g.get("name", ""))
            if not sent and live:
                stash_for_group(g.get("group_openid"),game,code,text,expiry,kind)
            ok = sent or ok
        elif g.get("channel") == "wechat":
            ok = queue_wechat(text, live, g.get("name", ""), game) or ok
        elif g.get("channel") == "discord":
            dtext = (fmt_hanshuang_ja(code, expiry=expiry, revive=revive,
                                      kind=kind)
                     if g.get("lang") == "ja" and game == "hanshuang" and code
                     else text)
            ok = send_discord_channel(dtext, live, g.get("channel_id"),
                                      g.get("name", "")) or ok
    return ok


def send_group(text, live, game="genshin", **kw):
    return route_push(game, text, live, **kw)


REDEEM_REGISTRY = {"hanshuang": ("wos_redeem_registry.json", "wos_redeem.py"),
                   "wujin": ("wjdr_redeem_registry.json", "wjdr_redeem.py"),
                   "genshin": ("mys_redeem_registry.json", "mys_redeem.py"),
                   "starrail": ("mys_redeem_registry.json", "mys_redeem.py"),
                   # 绝区零/崩坏三 2026-12-24 预留转正式: 巡查源+路由
                   # 已配, 新码推送后与原神/星铁同口径自动兑换
                   "zzz": ("mys_redeem_registry.json", "mys_redeem.py"),
                   "bh3": ("mys_redeem_registry.json", "mys_redeem.py")}
REDEEM_GAME_NAMES = {"hanshuang": "寒霜", "wujin": "无尽",
                     "genshin": "原神", "starrail": "星铁",
                     "zzz": "绝区零", "bh3": "崩坏三"}
MYS_REDEEM_GAMES = ("genshin", "starrail", "zzz", "bh3")



AUTO_REDEEM_DONE_F = os.path.join(DATA, "auto_redeem_done.json")


def _auto_redeem_done(game, code, mark=False):
    """同码24h内只自动兑一轮: 手动码先兑了, 源后抓到不再重复回报;
    老码复活间隔远超24h不受影响。"""
    key = f"{game}|{normalize_code(code)}"
    try:
        done = json.load(open(AUTO_REDEEM_DONE_F))
    except Exception:
        done = {}
    if mark:
        done[key] = time.time()
        done = {k: v for k, v in done.items()
                if time.time() - float(v or 0) < 30 * 86400}
        try:
            tmp = AUTO_REDEEM_DONE_F + f".tmp{os.getpid()}"
            with open(tmp, "w") as f:
                json.dump(done, f)
            os.chmod(tmp, 0o600)
            os.replace(tmp, AUTO_REDEEM_DONE_F)
        except Exception:
            pass
        return False
    return time.time() - float(done.get(key) or 0) < 24 * 3600


def _mention_of(e, dest):
    """登记身份里存的 mention_id -> 该平台 @ 语法。只 @ 与去向同平台的
    身份; 没存 mention_id 的旧登记不 @, 只报游戏昵称。"""
    plat = {"discord": ("discord", "dc"), "qq": ("qq",)}.get(dest[0], ())
    for ident in e.get("identities") or []:
        if isinstance(ident, dict) and ident.get("mention_id") and \
                str(ident.get("platform") or "") in plat:
            return f"<@{ident['mention_id']}>"
    return ""


def auto_redeem(code, live, game="hanshuang"):
    """新码/复活码推送成功后，给对应游戏登记表里公开报ID的人自动兑换，
    结果按登记来源分组发回各自群/频道。无登记跳过；dry-run 只打印不兑。"""
    reg_name, script = REDEEM_REGISTRY[game]
    reg_f = os.path.join(DATA, reg_name)
    try:
        reg = json.load(open(reg_f))
    except Exception:
        reg = []
    if game in MYS_REDEEM_GAMES:
        reg = [e for e in reg if e.get("game") == game
               and e.get("enabled", True)]
    if not reg:
        print("[auto-redeem] 登记表为空，跳过")
        return
    if _auto_redeem_done(game, code):
        print(f"[auto-redeem] {code} 24h内已兑过一轮，跳过不重复回报")
        return
    if not live:
        print(f"[dry-run auto-redeem] {code} 登记{len(reg)}人（不真兑）")
        return
    _auto_redeem_done(game, code, mark=True)
    try:
        cmd = [sys.executable, os.path.join(BASE, "core", script),
               "redeem", "--code", code]
        if game in MYS_REDEEM_GAMES:
            cmd += ["--game", game]
        p = subprocess.run(cmd,
                           capture_output=True, timeout=1800)
        out = p.stdout.decode().strip()
    except Exception as e:
        out = f"自动兑换脚本出错：{type(e).__name__}"
    print("[auto-redeem]\n" + out)
    send_redeem_results_by_source(code, out, reg, live, game)


def auto_redeem_hanshuang(code, live):
    return auto_redeem(code, live, "hanshuang")


# Discord 登记者的自动兑换汇总发对应服务器杂谈频道(项目口径):
# 日文文案, ID 脱敏只露后4位; QQ寒霜群汇总照旧。频道映射不写死：
# routing 顶层 discord_redeem_summary_channels（source_group 或
# "dc:<兑换码频道ID>" -> 杂谈频道ID），或 discord 路由条目的
# redeem_summary_channel_id；都没配时再按 discord_data_dir 里的
# channel_guild.json + allow.json 找同 guild 的非兑换码批准频道。
DC_STATUS_JA = {"success": "成功", "already": "交換済み", "expired": "期限切れ",
                "bad_code": "コードが見つからない", "used_up": "使用上限",
                "wrong_state": "IDと鯖番号が合わない", "rate_limited": "頻度制限",
                "not_eligible": "交換不可（課金者専用コードの可能性、対象外）",
                "failed": "失敗"}


def dc_zatsudan_channel(source_group):
    """登记来源 -> 对应服务器杂谈频道ID。新登记 source_group=dc:<频道ID>,
    经配置映射 / Discord 数据目录的 channel_guild.json 找同 guild
    的非兑换码批准频道。"""
    src = str(source_group or "")
    mapping = load_routing_config().get(
        "discord_redeem_summary_channels") or {}
    if src in mapping:
        return str(mapping[src])
    if not src.startswith("dc:"):
        return None
    ch = src[3:]
    for g in load_routing():
        if (g.get("channel") == "discord"
                and str(g.get("channel_id")) == ch
                and g.get("redeem_summary_channel_id")):
            return str(g["redeem_summary_channel_id"])
    dc_data = _cfg_path("RUINYAN_DISCORD_DATA_DIR", "discord_data_dir",
                        os.path.join("data", "discord"))
    try:
        ch_guild = json.load(open(os.path.join(dc_data, "channel_guild.json")))
        approved = json.load(open(os.path.join(dc_data, "allow.json"))) \
            .get("approved_channels", [])
    except Exception:
        return None
    guild = ch_guild.get(ch)
    if not guild:
        return None
    gift = {str(g.get("channel_id")) for g in load_routing()
            if g.get("channel") == "discord"}
    for cand in approved:
        cand = str(cand)
        if ch_guild.get(cand) == guild and cand not in gift:
            return cand
    return None


STATUS_ZH = {"success": "成功", "already": "已兑过", "expired": "码已过期",
             "bad_code": "码本身不可用", "used_up": "已达使用上限",
             "wrong_state": "玩家ID和区号对不上", "rate_limited": "被限频",
             "not_eligible": "兑不了（这个码可能是氪佬专属，你的账号兑不了）",
             "login_expired": "cookie已失效，需重新登记",
             "risk": "触发风控，已停下请手动兑",
             "failed": "失败"}


def _qq_hanshuang_group():
    for g in load_routing():
        if (g.get("channel") == "qq" and "hanshuang" in g.get("games", [])
                and not g.get("no_push")):
            return g
    return None


def _is_owner_entry(e):
    """私聊登记是不是主人本人: identities 的 uid/raw_hash 与主人 openid
    的 sha256 前16位比对(登记表只存哈希)。"""
    try:
        allow = json.load(open(os.path.join(DATA, "allow.json")))
    except Exception:
        return False
    owner_hashes = {hashlib.sha256(str(o).encode()).hexdigest()[:16]
                    for o in (allow.get("owner_openids") or [])
                    + (allow.get("owner_member_openids") or [])}
    for ident in e.get("identities") or []:
        if isinstance(ident, dict) and owner_hashes & {
                str(ident.get("uid") or ""), str(ident.get("raw_hash") or "")}:
            return True
    return False


def classify_redeem_source(e):
    """登记来源 -> (去向key, 语言, 标注)。谁在哪登记, 结果发回哪
    (2026-12-19 项目口径纠正: 不是全员汇总发一处)。
    去向key: ("qq", group_openid) / ("discord", channel_id) /
             ("wechat", 群名) / ("owner_dm",) / ("fallback",)"""
    src = str(e.get("source_group") or "").strip()
    # Discord: dc:<频道ID> 或旧写法
    ch = dc_zatsudan_channel(src)
    if ch:
        return ("discord", ch), "ja", ""
    # 微信群: 群名本身(旧登记)或 wechat:<群名>
    wx_names = {g.get("name") for g in load_routing()
                if g.get("channel") == "wechat"}
    if src in wx_names:
        return ("wechat", src), "zh", ""
    if src.startswith("wechat:") and src[7:] in wx_names:
        return ("wechat", src[7:]), "zh", ""
    # QQ 私聊登记(主人/信任名单): 主人私聊回本人; 官方机器人私聊主动
    # 推送只通主人, 其他人私聊登记发不回去, 兜底寒霜群并标注
    if src in ("qq:c2c", "c2c") or src.startswith("c2c:"):
        if _is_owner_entry(e):
            return ("owner_dm",), "zh", ""
        return ("fallback",), "zh", "私聊登记，机器人私聊发不回去"
    # QQ 群登记: qq:<group_openid>(新登记存具体群)
    if src.startswith("qq:") and len(src) > 12:
        return ("qq", src[3:]), "zh", ""
    # 其余(qq:group 旧登记没存具体群 / tg / 空 / 不认识)来源不明兜底
    return ("fallback",), "zh", "来源不明"


def classify_notify_dest(dest_str, e):
    """通知地字符串 -> (去向key, 语言, 标注)。复用登记来源分类;
    私信通知地非主人: 官方机器人私聊主动推送只通主人, 进待发队列
    不进群(2026-12-24 隐私口径: 未明确转群前结果绝不进群)。"""
    src = str(dest_str or "").strip()
    if src.endswith(":c2c") or src == "c2c" or src.startswith("c2c:"):
        if _is_owner_entry(e):
            return ("owner_dm",), "zh", ""
        return ("pending_dm",), "zh", ""
    if src.startswith("tg:") and len(src) > 3:
        return ("pending_tg", src[3:]), "zh", ""
    fake = dict(e)
    fake["source_group"] = src
    return classify_redeem_source(fake)


def _queue_pending_notify(text, live, why):
    """发不出去又不能进群的通知进待发队列, 不丢、不反复试被拒群。"""
    print(f"[auto-redeem] 通知待发({why}):\n{text}")
    if not live:
        return True
    try:
        path = os.path.join(DATA, "redeem_notify_pending.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"text": text, "why": why,
                                "at": int(time.time()),
                                "status": "pending"},
                               ensure_ascii=False) + "\n")
        os.chmod(path, 0o600)
        return True
    except Exception:
        return False


def send_redeem_results_by_source(code, out, reg, live, game="hanshuang"):
    """按通知地分组发自动兑换结果(2026-12-24 通知跟随): 每号结果发到
    本人最后查状态的地方(私聊登记默认固定私信, 明确开启跟随才进群), 按目的地合并一条 @ 全组, 一人多号逐号列。通知地
    发不出去沿兜底链退上一个地/登记来源, 不丢、不反复试被拒群。
    称呼游戏昵称+ID后4位; 语言按频道(Discord日文/其余中文);
    微信进待发队列。out 每人一行且与登记表同序。"""
    results = []
    for ln in out.splitlines():
        m = re.match(r"^(.*) \.\.\.(\d{4}): (\w+) ?(.*)$", ln)
        if m:
            results.append(m.groups())  # nick, tail, status, detail
    paired = []
    if len(results) == len(reg):
        paired = list(zip(reg, results))
    else:
        by_tail = {}
        for r in results:
            by_tail.setdefault(r[1], []).append(r)
        for e in reg:
            tail = str(e.get("player_id", ""))[-4:]
            if by_tail.get(tail):
                paired.append((e, by_tail[tail].pop(0)))
    _wr = None
    if game == "hanshuang":
        try:
            import wos_redeem as _wr
        except Exception:
            _wr = None
    try:
        import redeem_notify as _rn
    except Exception:
        _rn = None
    hg = _qq_hanshuang_group()
    if game in MYS_REDEEM_GAMES:
        hg = next((g for g in load_routing()
                   if g.get("channel") == "qq"
                   and game in g.get("games", [])
                   and not g.get("no_push")), hg)
    items = []
    reg_dirty = False
    for e, (nick, tail, status, detail) in paired:
        # 通知地兜底链: [通知地, 上一个地, 登记来源]
        chain = []
        if _rn is not None:
            try:
                chain = _rn.dest_chain(
                    e.get("identities") or [], _rn.family_of(game),
                    e.get("source_group") or "",
                    _rn.account_key(game, e.get("player_id") or "",
                                    f"{e.get('source_group') or ''}:"
                                    f"{e.get('nickname') or ''}"))
            except Exception:
                chain = []
        if not chain:
            chain = [str(e.get("source_group") or "")]
        dests = []
        for d in chain:
            dest, lang, note = classify_notify_dest(d, e)
            if dest == ("fallback",) and hg:
                dest = ("qq", hg.get("group_openid"))
            if (dest, lang) not in [(x[0], x[1]) for x in dests]:
                dests.append((dest, lang, note))
        before = e.get("game_nickname")
        if _wr is not None:
            nick = _wr.display_name(e, allow_fetch=live) or nick
        else:
            nick = str(e.get("game_nickname") or e.get("nickname")
                       or nick or "").strip()
        reg_dirty = reg_dirty or e.get("game_nickname") != before
        items.append({"entry": e, "dests": dests, "idx": 0,
                      "nick": nick, "tail": tail, "status": status,
                      "detail": detail})
    if live and reg_dirty:
        try:
            reg_f = os.path.join(DATA, REDEEM_REGISTRY[game][0])
            tmp = f"{reg_f}.tmp.{os.getpid()}"
            with open(tmp, "w") as f:
                json.dump(reg, f, ensure_ascii=False, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, reg_f)
        except Exception:
            pass
    qq_names = {g.get("group_openid"): g.get("name", "")
                for g in load_routing() if g.get("channel") == "qq"}
    pending = items
    while pending:
        groups = {}
        for it in pending:
            dest, lang, note = it["dests"][it["idx"]]
            groups.setdefault((dest, lang), []).append(it)
        failed = []
        for (dest, lang), group_items in groups.items():
            mentions, lines = [], []
            for it in group_items:
                mention = _mention_of(it["entry"], dest)
                if mention and mention not in mentions:
                    mentions.append(mention)
                who = (f"{it['nick']} ...{it['tail']}" if it["nick"]
                       else f"...{it['tail']}")
                note = it["dests"][it["idx"]][2]
                if lang == "ja":
                    st = DC_STATUS_JA.get(it["status"], it["status"])
                    extra = ("" if it["status"] in
                             ("success", "already", "not_eligible")
                             else f"（{it['detail']}）")
                    lines.append(f"- {who}：{st}{extra}")
                else:
                    st = STATUS_ZH.get(it["status"], it["status"])
                    if it["status"] == "wrong_state" and game == "wujin":
                        st = "角色ID和王国对不上"
                    extra = ("" if it["status"] in
                             ("success", "already", "not_eligible")
                             else f"（{it['detail']}）")
                    tag = f"［{note}］" if note else ""
                    lines.append(f"- {who}：{st}{extra}{tag}")
            head = (f"🤖 ホワサバ自動交換 {code}：" if lang == "ja"
                    else f"🤖 {REDEEM_GAME_NAMES.get(game, game)}"
                         f"自动兑换 {code}：")
            at = " ".join(mentions)
            text = head + (f" {at}" if at else "") + "\n" + "\n".join(lines)
            if dest[0] == "discord":
                ok = send_discord_channel(text, live, dest[1],
                                          f"dc-zatsudan-{dest[1][-4:]}")
            elif dest[0] == "qq":
                ok = send_qq_group(text, live, dest[1],
                                   qq_names.get(dest[1], "qq群"))
                if not ok and live:
                    ok = stash_for_group(dest[1], game, code, text, kind="result")
            elif dest[0] == "wechat":
                ok = queue_wechat(text, live, dest[1], game)
                print(f"[auto-redeem] 微信群「{dest[1]}」结果进待发队列"
                      "（小号未登录，尚未实际发出）")
            elif dest[0] == "owner_dm":
                ok = notify_owner(text, live)
            elif dest[0] in ("pending_dm", "pending_tg"):
                ok = _queue_pending_notify(
                    text, live,
                    "私信通知地暂发不出去" if dest[0] == "pending_dm"
                    else "TG通知地暂无发送通道")
            else:  # fallback 且无路由群
                ok = _queue_pending_notify(text, live, "无可用通知地")
            if not ok:
                # 沿兜底链退下一个地; 链走完进待发队列不丢
                for it in group_items:
                    if it["idx"] + 1 < len(it["dests"]):
                        it["idx"] += 1
                        failed.append(it)
                    else:
                        _queue_pending_notify(
                            text, live, "通知地与兜底都发不出去")
                        break
        pending = failed


def notify_owner(text, live):
    if not live:
        print("[dry-run notify-owner]\n" + text + "\n---")
        return True
    # 主人通知跨平台私信(2026-12-24): QQ/TG/DC/微信能发哪边发哪边
    try:
        import owner_ops
        kind = "source_down" if ("源" in text and ("挂" in text or "失败" in text)) else "general"
        r = owner_ops.notify(kind, text)
        print("[owner-notify]", r.get("results"))
        return bool(r.get("ok"))
    except Exception:
        pass
    p = _run_bridge(qq_bridge_script(), ["notify-owner"], text,
                    "RUINYAN_QQ_BRIDGE_SCRIPT")
    if p is None:
        return False
    print(p.stdout.decode().strip())
    return p.returncode == 0


def quiet_now(now=None):
    h = (now or datetime.now(CST)).hour
    return h >= 23 or h < 8


def fmt_single(game, code, expiry=None, source="官方公告", revive=False):
    g = GAMES[game]
    if revive:
        head = f"♻️ {g['name']}老码复活，{g['audience']}们收好：{code}"
    else:
        head = f"🎁 {g['name']}新兑换码，{g['audience']}们收好：{code}"
    lines = [head, g["redeem"]]
    if revive:
        lines.append("官方刷新/重新生效，之前兑过的也可能再兑一次")
    if expiry:
        lines.append(f"有效期至 {expiry}，尽快换")
    return "\n".join(lines)


def fmt_preview_single(game, code, idx):
    g = GAMES[game]
    total = g.get("preview_expected", 3)
    label = f" {idx}/{total}" if total > 1 else ""
    return (f"🎁 {g['name']}前瞻兑换码{label}（国服，速报）\n"
            f"{code}\n{g['redeem']}\n有效期约1~3天，以官方帖为准，尽快换")


def fmt_preview_summary(game, cn_codes, intl_codes, expiry=None):
    g = GAMES[game]
    lines = [f"🎁 {g['name']}前瞻兑换码汇总（国服 {len(cn_codes)} 个）"]
    lines += cn_codes
    lines.append(g["redeem"])
    if intl_codes:
        lines.append("国际服（单独标注，与国服不通用）：")
        lines += intl_codes
        if g.get("gift"):
            lines.append(f"国际服兑换：{g['gift']}")
    if expiry:
        lines.append(f"有效期至 {expiry}，尽快换")
    return "\n".join(lines)


# ---------- 日常来源 ----------
def extract_codes_near_keyword(text):
    """只在「兑换码」上下文附近提取，避免公告正文误报。"""
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    out = []
    for m in re.finditer("兑换码", text):
        seg = text[m.start():m.start() + 300]
        out += CODE_RE.findall(seg)
        # 中文短语码只认明确标注，避免把公告正文当码
        for pat in (r"(?:国服|兑换码)[:：]\s*([一-鿿]{4,12})",
                    r"「([一-鿿]{4,12})」"):
            for c in re.findall(pat, seg):
                if c not in STOPWORDS and "兑换" not in c:
                    out.append(c)
    return list(dict.fromkeys(out))


def poll_announcements(game):
    g = GAMES[game]
    d = json.loads(fetch(g["ann"]))
    found = []
    for it in (d.get("data") or {}).get("list", []):
        title, content = it.get("title", ""), it.get("content", "")
        if "兑换码" in title or "兑换码" in content:
            for code in extract_codes_near_keyword(title + " " + content):
                found.append({"game": game, "code": code, "source": "官方公告",
                              "title": title})
        if "前瞻" in title and ("特别节目" in title or "直播" in title) \
                and "预告" in title:
            found.append({"game": game, "preview_title": title,
                          "content": re.sub(r"<[^>]+>", " ", content)[:500]})
    return found


def poll_mys_search(game):
    """米游社公开搜索（无需登录），只作发现信号，官方帖优先。"""
    g = GAMES[game]
    url = ("https://bbs-api.miyoushe.com/post/wapi/searchPosts?"
           f"keyword=%E5%85%91%E6%8D%A2%E7%A0%81&gids={g['gids']}&size=10")
    d = json.loads(fetch(url))
    found = []
    for it in (d.get("data") or {}).get("posts", []):
        p = it.get("post", {})
        subj = p.get("subject", "")
        if "兑换码" not in subj:
            continue
        official = bool((p.get("post_status") or {}).get("is_official"))
        for code in extract_codes_near_keyword(subj + " " + p.get("content", "")):
            found.append({"game": game, "code": code,
                          "source": "米游社官方帖" if official else "米游社帖(待核对)",
                          "title": subj, "official": official})
    return found


def _mys_structured_text(post):
    """米游社 structured_content 是 Quill JSON，抽纯文本 inserts。"""
    raw = post.get("structured_content") or ""
    if not raw:
        return post.get("content", "")
    try:
        parts = []
        for op in json.loads(raw):
            ins = op.get("insert")
            if isinstance(ins, str):
                parts.append(ins)
        return "".join(parts) or post.get("content", "")
    except Exception:
        return post.get("content", "")


def poll_mys_official(game):
    """米游社官方账号帖子列表（主力源）：官方原文、含前瞻预告排期信号。
    只推 3 天内的帖子里的码，防首次启用把旧帖过期码当新码推。"""
    g = GAMES[game]
    url = (f"https://bbs-api.miyoushe.com/post/wapi/userPost"
           f"?uid={g['mys_uid']}&size=10")
    d = json.loads(fetch(url))
    found = []
    now = time.time()
    for it in (d.get("data") or {}).get("list", []):
        p = it.get("post") or {}
        subj = p.get("subject", "")
        text = subj + "\n" + _mys_structured_text(p)
        if "前瞻" in subj and "预告" in subj and \
                ("特别节目" in subj or "直播" in subj):
            found.append({"game": game, "preview_title": subj,
                          "content": text[:1000]})
        age = now - (p.get("created_at") or 0)
        if age > 3 * 86400:
            continue
        for code in extract_codes_near_keyword(text):
            found.append({"game": game, "code": code,
                          "source": "米游社官方帖", "title": subj,
                          "official": True})
    return found


def poll_wiki(game):
    # 失败抛给 run_daily 按源记录健康状态（单源失败不拖其他源），
    # 不再吞成空列表——否则源挂了和没码分不清。
    page = fetch(GAMES[game]["wiki"])
    return [{"game": game, "code": c, "source": "B站Wiki核对"}
            for c in extract_codes_near_keyword(page)]


def poll_intl(game):
    try:
        d = json.loads(fetch(f"https://hoyo-codes.seria.moe/codes?game={game}"))
        ok = [c for c in d.get("codes", []) if c.get("status") == "OK"]
        ok.sort(key=lambda c: c.get("id", 0), reverse=True)
        return [c["code"] for c in ok[:3]]
    except Exception as e:
        print(f"intl {game} fetch failed: {e}", file=sys.stderr)
        return []


def strip_tags(page):
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", "\n", text))
    return re.sub(r"[ \t]+", " ", text)


def poll_taptap_wujin(state=None):
    """TapTap 官方论坛：只认结构化「兑换码：X + 结束时间/有效期至」，
    避开玩家邀请码。官方帖格式固定，视为官方源。
    只跟进没见过的新帖子页，列表没变化时一轮只抓列表页。"""
    page = fetch(GAMES["wujin"]["taptap"])
    pat = re.compile(
        r"兑换码[:：]\s*([^\s，。；、]{2,20})\s*"
        r"(?:结束时间|有效期至)[:：]\s*(\d{4}-\d{2}-\d{2})")
    texts = [strip_tags(page)]
    # 列表页正文截断，跟进帖子页解析；标题含兑换码/活动预告/公告的优先
    anchors = re.findall(r'href="/moment/(\d+)[^"]*"[^>]*>(.*?)</a>', page, re.S)
    prio = [mid for mid, inner in anchors
            if any(k in inner for k in ("兑换码", "活动预告", "公告"))]
    rest = [mid for mid, _ in anchors if mid not in prio]
    all_ids = list(dict.fromkeys(prio + rest))
    seen = set((state or {}).get("taptap_seen", []))
    moment_ids = [m for m in all_ids if m not in seen][:8]
    if state is not None:
        state["taptap_seen"] = list(dict.fromkeys(
            all_ids + list(state.get("taptap_seen", []))))[:200]
    for mid in moment_ids:
        try:
            texts.append(strip_tags(fetch(f"https://www.taptap.cn/moment/{mid}")))
        except Exception as e:
            print(f"taptap moment {mid} failed: {e}", file=sys.stderr)
    found = []
    for text in texts:
        for code, expiry in pat.findall(text):
            if "邀请" in code:
                continue
            found.append({"game": "wujin", "code": code, "channel": "official",
                          "source": "TapTap官方帖", "expiry": expiry})
    # 去重保序
    seen, out = set(), []
    for f in found:
        if f["code"] not in seen:
            seen.add(f["code"]); out.append(f)
    return out


# 寒霜码可以数字开头（如 4EmrNaz4a），首字符不能限定为字母，
# 否则会把首位数字吞掉推出残码；纯数字在 _hs_codes_in 里过滤。
HS_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,20})(?![A-Za-z0-9])")
HS_STOP = {"Whiteout", "Survival", "Active", "Expired", "Working", "Gift",
           "Codes", "Code", "Redeem", "Rewards", "Reward", "December",
           "November", "January", "February", "October", "September",
           "August", "Century", "Games", "Player", "Android", "Settings",
           "GamesRadar", "BuffBuff", "WoSTools", "WhiteoutRedeem", "WosTime",
           "Copy", "Status"}


def _hs_active_segment(text, start_markers, end_markers):
    low = text.lower()
    start = 0
    for m in start_markers:
        i = low.rfind(m.lower())
        if i >= 0:
            start = max(start, i)
    end = len(text)
    for m in end_markers:
        i = low.find(m.lower(), start + 10)
        if i >= 0:
            end = min(end, i)
    return text[start:end]


def _hs_codes_in(segment):
    return {c for c in HS_TOKEN_RE.findall(segment)
            if c not in HS_STOP and any(ch.isalpha() for ch in c)
            and any(ch.isdigit() or ch.isupper() for ch in c[1:])}


def poll_hanshuang():
    """WoSTools/WhiteoutRedeem/WosTime 实测有效先推 + buffbuff/GamesRadar 互校；
    两家都有实际兑换结果标记，active 单源即推，不等第二家；
    其余单源记待核对，双源一致且无人标过期才推。"""
    per_source, expired = {}, set()
    specs = [
        ("WoSTools", GAMES["hanshuang"]["wostools"],
         ["Known Gift Codes"], ["About Whiteout"]),
        ("buffbuff", GAMES["hanshuang"]["buffbuff"],
         ["Active Whiteout Survival Gift Codes"],
         ["Expired Whiteout Survival Gift Codes"]),
        ("GamesRadar", GAMES["hanshuang"]["gamesradar"],
         ["currently be redeemed", "All Whiteout Survival codes"],
         ["Expired Whiteout Survival codes"]),
        ("WhiteoutRedeem", GAMES["hanshuang"]["whiteoutredeem"], [], []),
        ("WosTime", GAMES["hanshuang"]["wostime"], [], []),
    ]
    for name, url, starts, ends in specs:
        src_key = "hanshuang_" + name.lower()
        try:
            raw = fetch(url)
            text = strip_tags(raw)
        except Exception as e:
            # 子源单独记健康：一个挂了其他两个照常互校推送
            print(f"hanshuang {name} fetch failed: {e}", file=sys.stderr)
            record_source_error(src_key, e)
            continue
        if name == "buffbuff":
            # 表格在原始 HTML 的 data-code 属性里，strip 后会丢
            per_source[name] = {
                c for c in re.findall(
                    r'data-code="([^"]+)"(?:(?!</tr>).){0,1500}?game-code-status Working',
                    raw, re.S) if c not in HS_STOP}
            print(f"[hanshuang] {name}: active={sorted(per_source[name])}")
            record_source_result(
                src_key, "ok" if per_source[name] else "empty",
                count=len(per_source[name]))
            continue
        if name == "WhiteoutRedeem":
            # 状态页结构: <code data-code-value>码</code> 后跟状态徽标
            # active/expired/restricted/exhausted/unverified；只认 active
            # 先推，expired 记入过期集，restricted 等不推也不算过期。
            act, exp = set(), set()
            for m in re.finditer(
                    r"<code[^>]*data-code-value[^>]*>([^<]+)</code>", raw):
                code = m.group(1).strip()
                st = re.search(
                    r">\s*(active|expired|restricted|exhausted|unverified)\s*<",
                    raw[m.end():m.end() + 1500])
                if not st or code in HS_STOP:
                    continue
                if st.group(1) == "active":
                    act.add(code)
                elif st.group(1) == "expired":
                    exp.add(code)
            per_source[name] = act
            expired |= exp
        elif name == "WosTime":
            # Active 区卡片带 data-gift-card="码"（过期区没有），
            # 并标 Verified 日期/Claimed，属实测有效证据，单源先推；
            # 过期区文本格式: 码 \n Expired，记入过期集。
            act = {c.strip() for c in re.findall(
                r'data-gift-card="([^"]+)"', raw)
                if c.strip() not in HS_STOP
                and any(ch.isalpha() for ch in c)}
            if not act:  # 属性改版兜底: Active 段内码后跟 Copy
                seg = _hs_active_segment(
                    text, ["Active Gift Codes"], ["Recently Expired Codes"])
                act = {c for c in re.findall(
                    r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,20})\s*\n\s*Copy", seg)
                    if c not in HS_STOP and any(ch.isalpha() for ch in c)}
            exp = {c for c in re.findall(
                r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,20})\s*\n\s*Expired", text)
                if any(ch.isalpha() for ch in c)}
            per_source[name] = act - exp
            expired |= exp
        elif name == "WoSTools":
            # 列表格式: 码 \n Active / 码 \n Expired
            act = {c for c in re.findall(
                r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,20})\s*\n\s*Active", text)
                if any(ch.isalpha() for ch in c)}
            exp = {c for c in re.findall(
                r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,20})\s*\n\s*Expired", text)
                if any(ch.isalpha() for ch in c)}
            per_source[name] = act - HS_STOP
            expired |= exp
        else:
            per_source[name] = _hs_codes_in(
                _hs_active_segment(text, starts, ends))
            tail = text.lower().find(ends[0].lower())
            if tail >= 0:
                expired |= _hs_codes_in(text[tail:tail + 4000])
        print(f"[hanshuang] {name}: active={sorted(per_source[name])}")
        record_source_result(
            src_key, "ok" if per_source[name] else "empty",
            count=len(per_source[name]))
    from collections import Counter
    votes = Counter()
    for codes in per_source.values():
        votes.update({normalize_code(c): c for c in codes}.keys())
    raw_by_norm = {}
    for codes in per_source.values():
        for c in codes:
            raw_by_norm.setdefault(normalize_code(c), c)
    expired_norm = {normalize_code(c) for c in expired}
    found = []
    wos_norm = {normalize_code(c)
                for c in per_source.get("WoSTools", set())}
    wor_norm = {normalize_code(c)
                for c in per_source.get("WhiteoutRedeem", set())}
    wot_norm = {normalize_code(c)
                for c in per_source.get("WosTime", set())}
    for norm, n in votes.items():
        code = raw_by_norm[norm]
        if norm in wos_norm:
            # WoSTools 有实际兑换结果标记，实测有效即先推，不等第二家；
            # 其他源作互校/更正。另源标过期多为更新滞后。
            found.append({"game": "hanshuang", "code": code,
                          "channel": "global", "source": "WoSTools实测"})
        elif norm in wor_norm:
            # WhiteoutRedeem 的 active 是真实兑换成功证据（72h 新鲜窗），
            # 单源先推；另源标过期多为更新滞后，不拦。
            found.append({"game": "hanshuang", "code": code,
                          "channel": "global",
                          "source": "WhiteoutRedeem实测"})
        elif norm in wot_norm:
            # WosTime Active 卡片标 Verified/Claimed，实测有效单源先推，
            # 抢在互校源更新前；另源标过期多为滞后，不拦。
            found.append({"game": "hanshuang", "code": code,
                          "channel": "global",
                          "source": "WosTime实测"})
        elif n >= 2 and norm not in expired_norm:
            found.append({"game": "hanshuang", "code": code,
                          "channel": "global", "source": "双源互校"})
        elif norm in expired_norm:
            found.append({"game": "hanshuang", "code": code,
                          "channel": "global", "source": "单源待核对(另源标过期)"})
        else:
            found.append({"game": "hanshuang", "code": code,
                          "channel": "global", "source": "单源待核对"})
    return found


def _flush_deferred(live, state, now):
    """夜间静默攒下的码，早上静默结束补推（源帖可能已不在列表里）。"""
    if quiet_now():
        return
    for key, entry in list(state["pushed"].items()):
        if entry.get("status") != "deferred_quiet":
            continue
        game = entry.get("game")
        code = entry.get("code_raw") or key.split("|")[-1]
        revive = bool(entry.get("push_count"))
        if send_group(fmt_single(game, code, expiry=entry.get("expiry"),
                                 revive=revive),
                      live, game=game, code=code,
                      expiry=entry.get("expiry"), revive=revive):
            entry.update({"status": "pushed", "at": now,
                          "last_pushed_at": now,
                          "last_push_kind": "revive" if revive else "new"})
            entry["push_count"] = entry.get("push_count", 0) + 1
            print(f"[deferred pushed] {key}")
            if game in REDEEM_REGISTRY:
                auto_redeem(code, live, game)


def run_daily(live, state, cands_by_game=None, force=False):
    """cands_by_game 仅供测试注入候选。正常运行：cron 每 10 分钟唤醒，
    脚本内按 POLL_INTERVALS 判断各源到期，并行抓取，单源失败不拖住其他。"""
    migrate_state(state)
    state.setdefault("last_poll", {})
    state.setdefault("taptap_seen", [])
    pushed = state["pushed"]
    now = time.time()
    # 手动码最先扫: 群友先发就先兑+登记已发频道, 不等源抓到,
    # 后续推送/补推按频道去重不重发; 同码24h只兑一轮防重复
    scan_manual_codes(state, live)
    _flush_deferred(live, state, now)
    # 先并行抓所有到期来源
    fetched = {}
    if cands_by_game is None:
        tasks = []  # (poll_key, interval, game, fn, args)
        for game in ("genshin", "starrail", "zzz", "bh3"):
            tasks.append((game, POLL_INTERVALS[game], game,
                          poll_mys_official, (game,)))
            tasks.append((game + "_ann", POLL_INTERVALS[game], game,
                          poll_announcements, (game,)))
            tasks.append((game + "_search", POLL_INTERVALS["mys_search"],
                          game, poll_mys_search, (game,)))
            tasks.append((game + "_wiki", POLL_INTERVALS["wiki"], game,
                          poll_wiki, (game,)))
        tasks.append(("wujin", POLL_INTERVALS["wujin"], "wujin",
                      poll_taptap_wujin, (state,)))
        tasks.append(("hanshuang", POLL_INTERVALS["hanshuang"], "hanshuang",
                      poll_hanshuang, ()))
        due = [t for t in tasks if force or not live
               or now - state["last_poll"].get(t[0], 0) >= t[1]]
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(fn, *args): (key, game, fn)
                    for key, _iv, game, fn, args in due}
            for fut in as_completed(futs):
                key, game, fn = futs[fut]
                try:
                    result = fut.result()
                    fetched.setdefault(game, []).extend(result)
                    state["last_poll"][key] = now
                    # 寒霜三子源已在 poll_hanshuang 内逐个上报，
                    # 这里不再报聚合行，免得一个子源挂被聚合掩盖。
                    if key != "hanshuang":
                        record_source_result(
                            key, "ok" if result else "empty",
                            count=len(result))
                except Exception as e:
                    # 单源失败只记该源，其他源结果照常进推送流程；
                    # last_poll 不更新，下一轮守护巡检即重试该源。
                    print(f"{fn.__name__} {game} failed: {e}",
                          file=sys.stderr)
                    if key != "hanshuang":
                        record_source_error(key, e)
    for game in GAMES:
        cands = (cands_by_game.get(game, []) if cands_by_game is not None
                 else fetched.get(game, []))
        for c in cands:
            if "preview_title" in c:
                maybe_schedule(game, c, state, live)
                continue
            chan = c.get("channel") or GAMES[game].get("channel", "cn")
            key = code_key(game, c["code"], chan)
            entry = pushed.get(key)
            official = c["source"] in OFFICIAL_SOURCES
            # 已过期码（如 TapTap 旧帖）只建档不推
            if c.get("expiry") and c["expiry"][:10] < datetime.now(CST).strftime("%Y-%m-%d"):
                official = False
            if entry is None:
                entry = {"status": "candidate", "code_raw": c["code"],
                         "game": game, "channel": chan,
                         "first_seen_at": now, "last_seen_at": now,
                         "sources": [], "push_count": 0,
                         "last_pushed_at": None, "revive_count": 0}
                pushed[key] = entry
            entry["last_seen_at"] = now
            if c["source"] not in entry["sources"]:
                entry["sources"].append(c["source"])
            if c.get("expiry"):
                entry["expiry"] = c["expiry"]
            # 已推码过期时间已过 -> 进入 expired，等复活判定
            exp = entry.get("expiry")
            if exp and str(entry.get("status", "")).startswith("pushed") \
                    and exp[:10] < datetime.now(CST).strftime("%Y-%m-%d"):
                entry["status"] = "expired"
            if entry["status"] == "deferred_quiet" and official:
                action = "revive" if entry["push_count"] else "new"
            else:
                action = decide_push(entry if entry["push_count"] or
                                     entry["status"] != "candidate" else None,
                                     official, now)
            if action == "unconfirmed":
                if not entry["push_count"] and entry["status"] == "candidate":
                    entry["status"] = "seen_unconfirmed"
                elif entry["status"] == "expired":
                    entry["status"] = "candidate_revive"
                print(f"[seen unconfirmed] {key} via {c['source']}")
                continue
            if action == "silent":
                print(f"[dedup silent] {key} status={entry['status']}")
                continue
            # 夜间静默攒到早上补推；但今晚就过期的码破例立即推
            urgent = bool(exp) and exp[:10] <= datetime.now(CST).strftime(
                "%Y-%m-%d")
            if quiet_now() and not urgent:
                entry["status"] = "deferred_quiet"
                print(f"[quiet, deferred] {key}")
                continue
            revive = action == "revive"
            # 推送保留官方原样大小写
            if send_group(fmt_single(game, c["code"], expiry=exp,
                                     source=c["source"], revive=revive),
                          live, game=game, code=c["code"], expiry=exp,
                          revive=revive):
                entry.update({"status": "pushed", "source": c["source"],
                              "code_raw": c["code"], "at": now,
                              "last_pushed_at": now,
                              "last_push_kind": "revive" if revive else "new"})
                entry["push_count"] = entry.get("push_count", 0) + 1
                if revive:
                    entry["revive_count"] = entry.get("revive_count", 0) + 1
                if game in REDEEM_REGISTRY:
                    auto_redeem(c["code"], live, game)
    check_expiry(state, live)
    if cands_by_game is None and live:
        save_state(state)



MANUAL_CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{5,20})(?![A-Za-z0-9])")
MANUAL_GAME_WORDS = {"hanshuang": ("寒霜", "ホワサバ", "whiteout"),
                     "wujin": ("无尽",),
                     "genshin": ("原神",), "starrail": ("星铁", "星穹"),
                     # 绝区零/崩坏三已正式巡查, 路由群里手动码同样认
                     "zzz": ("绝区零",), "bh3": ("崩坏三", "崩三")}


def extract_manual_codes(text, games):
    """群友手动发的码 -> [(game, code)]。只认短消息或带兑换语境的
    字母+数字混合串(纯数字是玩家ID不认); 群推多款游戏时必须带游戏
    名才认, 不猜。"""
    t = (text or "").strip()
    if not t or len(t) > 200:
        return []
    ctx = any(k in t for k in ("兑换", "gift", "code", "コード", "交換"))
    if len(t) > 60 and not ctx:
        return []
    games = [g for g in games if g in REDEEM_REGISTRY]
    if not games:
        return []
    if len(games) > 1:
        games = [g for g in games
                 if any(w in t.lower() for w in MANUAL_GAME_WORDS[g])]
        if len(games) != 1:
            return []
    out = []
    for tok in MANUAL_CODE_RE.findall(t):
        if not (any(c.isalpha() for c in tok)
                and any(c.isdigit() for c in tok)):
            continue
        if tok.lower() in ("giftcode",):
            continue
        out.append((games[0], tok))
    return out


def scan_manual_codes(state, live):
    """有人在批准群/频道手动发兑换码(源还没抓到): 不补发码公告,
    直接给登记者尝试自动兑换, 结果合并回报。已知的码/24h内兑过的
    跳过; 每码只试一轮(state 记 manual_redeem)。"""
    migrate_state(state)
    seen = state.setdefault("manual_redeem", {})
    known = {normalize_code(v.get("code_raw") or k.split("|")[-1])
             for k, v in state["pushed"].items()}
    since = time.time() - 24 * 3600
    for g in load_routing():
        if g.get("no_push") or g.get("channel") not in ("qq", "discord"):
            continue
        for text in _chatlog_texts(g, since):
            for game, code in extract_manual_codes(text, g.get("games", [])):
                key = f"{game}|{normalize_code(code)}"
                _record_manual_posted(game, code, g)
                if normalize_code(code) in known or key in seen:
                    continue
                seen[key] = time.time()
                print(f"[manual-code] {g.get('name','')} 手动码 {code}"
                      f"({game}), 尝试自动兑换")
                auto_redeem(code, live, game)
    # 只留30天记录
    state["manual_redeem"] = {k: v for k, v in seen.items()
                               if time.time() - float(v or 0) < 30 * 86400}


def check_expiry(state, live):
    migrate_state(state)
    today = datetime.now(CST).strftime("%Y-%m-%d")
    tomorrow = (datetime.now(CST) + timedelta(days=1)).strftime("%Y-%m-%d")
    for key, v in state["pushed"].items():
        exp = v.get("expiry")
        if not exp:
            continue
        if exp[:10] < today and str(v.get("status", "")).startswith("pushed"):
            v["status"] = "expired"
            continue
        if exp[:10] == tomorrow and key not in state["reminded"] \
                and str(v.get("status", "")).startswith("pushed"):
            game = v.get("game") or key.split("|")[0]
            code = v.get("code_raw") or key.split("|")[-1]
            if game in GAMES and send_group(
                    f"⏰ {GAMES[game]['name']}兑换码明天过期，{GAMES[game]['audience']}们还没换的抓紧：{code}",
                    live, game=game, code=code, kind="expiry"):
                state["reminded"].append(key)


# ---------- 前瞻排期 ----------
def maybe_schedule(game, item, state, live):
    title = item["preview_title"]
    if any(s["title"] == title for s in state["schedule"]):
        return
    m = re.search(r"(\d{1,2})月(\d{1,2})日[^0-9]*(\d{1,2})[:：](\d{2})",
                  item.get("content", "") + title)
    when = None
    if m:
        now = datetime.now(CST)
        when = datetime(now.year, int(m.group(1)), int(m.group(2)),
                        int(m.group(3)), int(m.group(4)))
        if when < now - timedelta(days=30):
            when = when.replace(year=now.year + 1)
    state["schedule"].append({"game": game, "title": title,
                              "at": when.isoformat() if when else None,
                              "room_id": None, "notified": False,
                              "status": "scheduled"})
    notify_owner(f"已排期蹲守{GAMES[game]['name']}前瞻：{title}"
                 + (f"，{when:%m月%d日 %H:%M}开播，开播前10分钟启动弹幕监听。"
                    if when else "，时间待官方确认。"), live)


def _schedule_start(entry):
    if not entry.get("at"):
        return None
    try:
        return datetime.fromisoformat(entry["at"]).replace(tzinfo=CST)
    except Exception:
        return None


def maybe_start_preview_watch(live, state):
    """前瞻窗口到点自动启动独立蹲守进程，不堵日常巡检。"""
    if not live:
        return
    now = datetime.now(CST)
    for entry in state.get("schedule", []):
        if entry.get("status") not in (None, "scheduled"):
            continue
        start = _schedule_start(entry)
        if not start:
            continue
        if start - timedelta(minutes=10) <= now <= start + timedelta(
                minutes=90):
            entry["status"] = "watching"
            save_state(state)
            log = open(os.path.join(DATA, "preview_watch.log"), "a")
            subprocess.Popen(
                [sys.executable, os.path.abspath(__file__),
                 "--preview-watch", entry["game"],
                 "--preview-title", entry["title"]],
                stdout=log, stderr=log, start_new_session=True)
            print(f"[preview watch started] {entry['game']} {entry['title']}")
            _exp = GAMES[entry["game"]].get("preview_expected", 3)
            notify_owner(f"已开始蹲守{GAMES[entry['game']]['name']}前瞻兑换码，"
                         + ("第1、2个单独发，第3个汇总。" if _exp > 1
                            else "拿到就单独发。"), live)


def preview_watch(game, title):
    """蹲守循环：45 秒一轮查米游社官方帖 + 搜索共识（≥2 帖同码），
    国际服码只作放码信号记录。集齐 3 个或开播+90 分钟停。"""
    state = load_state()
    entry = next((s for s in state.get("schedule", [])
                  if s.get("title") == title), {})
    start = _schedule_start(entry) or datetime.now(CST)
    deadline = start + timedelta(minutes=90)
    expected = GAMES[game].get("preview_expected", 3)
    pusher = PreviewPusher(game, live=True, state=state)
    print(f"[preview watch] {game} {title} deadline {deadline}",
          flush=True)
    while datetime.now(CST) < deadline and len(pusher.cn) < expected:
        try:
            for c in poll_mys_official(game):
                if c.get("code"):
                    pusher.on_code(c["code"], users=99)
            from collections import Counter
            counts = Counter(c["code"] for c in poll_mys_search(game)
                             if c.get("code"))
            for code, n in counts.items():
                if n >= 2:
                    pusher.on_code(code, users=n)
        except Exception as e:
            print(f"[preview watch] poll failed: {e}", flush=True)
        if len(pusher.cn) < expected:
            time.sleep(45)
    state = load_state()
    for s in state.get("schedule", []):
        if s.get("title") == title:
            s["status"] = "done"
            s["codes_found"] = pusher.cn
    save_state(state)
    notify_owner(f"{GAMES[game]['name']}前瞻蹲守结束，拿到 "
                 f"{len(pusher.cn)} 个国服码：{'、'.join(pusher.cn) or '无'}",
                 True)
    print(f"[preview watch done] {game} codes={pusher.cn}", flush=True)


# ---------- B站弹幕监听（自研 WS 客户端，经现有代理） ----------
def danmu_conf(room_id):
    d = json.loads(fetch(
        f"https://api.live.bilibili.com/room/v1/Danmu/getConf?room_id={room_id}&platform=pc&player=web"))
    data = d["data"]
    host = data["host_server_list"][0]["host"]
    return host, data.get("token", "")


def anon_buvid_cookie():
    """匿名设备标识（非账号凭证），游客弹幕常需要。"""
    try:
        d = json.loads(fetch("https://api.bilibili.com/x/frontend/finger/spi"))
        return f"buvid3={d['data']['b_3']}; buvid4={d['data']['b_4']}"
    except Exception:
        return ""


def ws_connect(host):
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if proxy:
        from urllib.parse import urlparse, unquote
        u = urlparse(proxy if "://" in proxy else "http://" + proxy)
        sock = socket.create_connection((u.hostname, u.port or 80), timeout=15)
        auth = ""
        if u.username:
            cred = f"{unquote(u.username)}:{unquote(u.password or '')}"
            auth = ("Proxy-Authorization: Basic "
                    + base64.b64encode(cred.encode()).decode() + "\r\n")
        sock.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n{auth}\r\n".encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(4096)
            if not chunk:
                raise IOError("proxy CONNECT closed")
            resp += chunk
        if b" 200" not in resp.split(b"\r\n")[0]:
            raise IOError(f"proxy CONNECT failed: {resp[:80]!r}")
    else:
        sock = socket.create_connection((host, 443), timeout=15)
    ctx = ssl.create_default_context()
    sock = ctx.wrap_socket(sock, server_hostname=host)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.settimeout(15)
    sock.sendall((f"GET /sub HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  f"Sec-WebSocket-Version: 13\r\n"
                  f"Origin: https://live.bilibili.com\r\n"
                  f"User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36\r\n"
                  f"Cookie: {anon_buvid_cookie()}\r\n"
                  f"\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        resp += sock.recv(4096)
    if b" 101" not in resp.split(b"\r\n")[0]:
        raise IOError(f"ws handshake failed: {resp[:80]!r}")
    return sock


def ws_send(sock, payload):
    mask = os.urandom(4)
    header = bytearray([0x82])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126); header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127); header += struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + mask + masked)


def ws_recv(sock, buf):
    while len(buf) < 2:
        chunk = sock.recv(65536)
        if not chunk:
            raise IOError("ws closed")
        buf += chunk
    ln = buf[1] & 0x7F
    off = 2
    if ln == 126:
        while len(buf) < 4: buf += sock.recv(65536)
        ln = struct.unpack(">H", buf[2:4])[0]; off = 4
    elif ln == 127:
        while len(buf) < 10: buf += sock.recv(65536)
        ln = struct.unpack(">Q", buf[2:10])[0]; off = 10
    while len(buf) < off + ln:
        chunk = sock.recv(65536)
        if not chunk:
            raise IOError("ws closed")
        buf += chunk
    return buf[off:off + ln], buf[off + ln:]


def bili_packet(op, body):
    return struct.pack(">IHHII", 16 + len(body), 16, 1, op, 1) + body


def parse_bili(data):
    msgs = []
    while len(data) >= 16:
        total, _hl, ver, op, _seq = struct.unpack(">IHHII", data[:16])
        body = data[16:total]
        data = data[total:]
        if op == 5:
            if ver == 2:
                msgs += parse_bili(zlib.decompress(body))
            elif ver in (0, 1):
                try:
                    msgs.append(json.loads(body))
                except Exception:
                    pass
    return msgs


def danmaku_listen(room_id, seconds, on_code=None):
    """只读弹幕。on_code(candidate, users) 在共识达成时回调。返回统计。"""
    host, token = danmu_conf(room_id)
    sock = ws_connect(host)
    auth = json.dumps({"uid": 0, "roomid": int(room_id), "protover": 2,
                       "platform": "web", "type": 2, "key": token}).encode()
    ws_send(sock, bili_packet(7, auth))
    sock.settimeout(5)
    buf, seen, stats = b"", {}, {"danmu": 0, "cmds": {}}
    deadline = time.time() + seconds
    last_hb = 0
    while time.time() < deadline:
        if time.time() - last_hb > 25:
            ws_send(sock, bili_packet(2, b""))
            last_hb = time.time()
        try:
            payload, buf = ws_recv(sock, buf)
        except socket.timeout:
            continue
        for msg in parse_bili(payload):
            cmd = msg.get("cmd", "")
            stats["cmds"][cmd] = stats["cmds"].get(cmd, 0) + 1
            if cmd.startswith("DANMU_MSG"):
                stats["danmu"] += 1
                info = msg.get("info") or []
                text = info[1] if len(info) > 1 else ""
                uid = (info[2] or [0])[0] if len(info) > 2 else 0
                for cand in CODE_RE.findall(text) + CN_CODE_RE.findall(text):
                    if cand in STOPWORDS or len(cand) < 4:
                        continue
                    users = seen.setdefault(cand, {})
                    users[uid] = time.time()
                    users = {u: t for u, t in users.items()
                             if time.time() - t <= 60}
                    seen[cand] = users
                    if len(users) >= 5 and on_code:
                        on_code(cand, len(users))
                        seen[cand] = {}
    sock.close()
    return stats


class PreviewPusher:
    """前瞻节奏: 原铁第1、2个国服码单独发, 第3个发汇总(含国际服标注);
    绝区零/崩坏三一期通常1个码, 拿到单独发不凑汇总。"""
    def __init__(self, game, live, state):
        self.game, self.live, self.state = game, live, state
        self.cn = []
        self.started_at = time.time()

    def on_code(self, code, users=5):
        migrate_state(self.state)
        key = code_key(self.game, code)
        existing = self.state["pushed"].get(key)
        if normalize_code(code) in [normalize_code(c) for c in self.cn]:
            return
        if existing and existing.get("push_count"):
            return  # 已推过（含大小写/全角变体）不重复进前瞻节奏
        self.cn.append(code)
        idx = len(self.cn)
        expected = GAMES[self.game].get("preview_expected", 3)
        print(f"[preview] code {idx}: {code} (consensus {users})")
        if idx < expected or expected == 1:
            # 尽量秒发, 不等待: 只在发之前瞬间查群记录,
            # 已有人发过就不重复发(项目口径)
            send_group(fmt_preview_single(self.game, code, idx), self.live,
                       game=self.game, code=code,
                       skip_posted_codes=[code], since=self.started_at - 3600)
        elif idx == expected:
            intl = poll_intl(self.game)
            # 汇总照常发, 除非群里已有同样详细的汇总
            send_group(fmt_preview_summary(self.game, self.cn, intl), self.live,
                       game=self.game, code=code,
                       skip_posted_codes=list(self.cn), skip_detailed=True,
                       since=self.started_at - 3600)
        now = time.time()
        self.state["pushed"][key] = {
            "status": "pushed_preview", "source": "弹幕共识", "at": now,
            "code_raw": code, "game": self.game, "channel": "cn",
            "first_seen_at": now, "last_seen_at": now,
            "sources": ["弹幕共识"], "push_count": 1,
            "last_pushed_at": now, "last_push_kind": "preview",
            "revive_count": 0}
        if self.live:
            save_state(self.state)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="真发（默认 dry-run）")
    ap.add_argument("--danmaku-test", type=int, metavar="ROOM_ID")
    ap.add_argument("--danmaku-seconds", type=int, default=30)
    ap.add_argument("--simulate-preview", choices=list(GAMES))
    ap.add_argument("--seed-baseline", action="store_true",
                    help="把当前候选码建档为已推基线不发送（首次启用防刷旧码）")
    ap.add_argument("--simulate-routing", action="store_true",
                    help="打印六款文案样例与路由目标（dry-run，不发不入队）")
    ap.add_argument("--force", action="store_true",
                    help="忽略巡检间隔，全部来源立即查一轮")
    ap.add_argument("--preview-watch", choices=list(GAMES),
                    help="前瞻蹲守进程（由排期自动启动）")
    ap.add_argument("--preview-title", default="")
    ap.add_argument("--resume-push", metavar="群名或group_openid",
                    help="主人明确说开：清该 QQ 群推送暂停，下次推送试发一次")
    args = ap.parse_args()
    if args.resume_push:
        hit = resume_push(args.resume_push)
        print(f"已恢复推送试发: {hit}" if hit
              else f"路由里没找到 QQ 群: {args.resume_push}")
        return
    if args.simulate_routing:
        samples = {"genshin": "模拟旅行者码", "starrail": "模拟开拓者码",
                   "zzz": "模拟绳匠码", "bh3": "模拟舰长码",
                   "wujin": "模拟无尽码", "hanshuang": "SIMCODE2026"}
        for game, code in samples.items():
            route_push(game, fmt_single(game, code, expiry="2026-12-20"), False,
                       code=code, expiry="2026-12-20")
        route_push("wujin", fmt_single("wujin", "FM666", revive=True), False)
        return
    state = load_state()
    if args.preview_watch:
        preview_watch(args.preview_watch, args.preview_title)
        return
    if args.danmaku_test:
        stats = danmaku_listen(args.danmaku_test, args.danmaku_seconds)
        print(json.dumps(stats, ensure_ascii=False))
        return
    if args.simulate_preview:
        # 模拟节奏验证（假码，只 dry-run 打印，不写真实状态）
        sim_state = {"pushed": {}, "schedule": [], "reminded": []}
        p = PreviewPusher(args.simulate_preview, live=False, state=sim_state)
        for code in ["模拟国服码一", "模拟国服码二", "模拟国服码三"]:
            p.on_code(code)
        return
    if args.seed_baseline:
        # dry-run 逻辑跑一遍收集候选，再把可推的标为基线已推并保存
        run_daily(False, state, force=True)
        now = time.time()
        for e in state["pushed"].values():
            if e.get("game") in ("wujin", "hanshuang", "zzz", "bh3") \
                    and not e.get("push_count") and e.get("status") in (
                    "candidate", "seen_unconfirmed"):
                e.update({"status": "pushed", "push_count": 1,
                          "last_pushed_at": now, "last_push_kind": "seed"})
        save_state(state)
        print("baseline seeded (no messages sent)")
        return
    run_daily(args.live, state, force=args.force or not args.live)
    maybe_start_preview_watch(args.live, state)
    if args.live:
        save_state(state)
    print(f"done. pushed={len(state['pushed'])} schedule={len(state['schedule'])}")


if __name__ == "__main__":
    main()
