#!/usr/bin/env python3
"""统一订阅中心轮询脚本（第二批模块D-1 配套）。

协调者决定调度（本脚本不自加 cron、不重启桥、不直接发群）:
  python3 subscription_poll.py [--dry-run] [--source <id>] [--sim]
                               [--flush-digest] [--push-first]
流程: 读 data/batch2/sub_state.json -> 只抓有群订阅开启的源（短超时6s）
  -> 内容ID去重（首次抓取只建基线不推历史，--push-first 除外）
  -> 防吵过滤（分开关/直播只推开播+1h冷却/夜间静默按群时区攒摘要、
     直播静默期丢弃、地震预警绕静默、单源每小时<=3、单群每日<=10 超量进摘要）
  -> 写待推队列 data/batch2/sub_push_queue.jsonl（桥消费由协调者接，
     队列条目 {id,ts,platform,group_key,group_kind,lang,source_id,
     source_name,kind,text,link,status:pending,dedupe_key}，同 id 不重复入队）
源挂/412/缺凭证: 只记 health 状态静默降级，不在群报错、不刷队列。
--sim: 不联网，用假条目跑通去重/静默/队列全流程（自测用，配 BATCH2_STATE/
  BATCH2_QUEUE 指向临时文件）。
"""
import argparse, fcntl, hashlib, json, os, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batch2_sub as sub

HOURLY_CAP = 3     # 单源单群每小时
DAILY_CAP = 10     # 单群每日主动推（摘要算1条由桥侧计，这里只控入队）
LIVE_COOLDOWN = 3600


def queue_existing_ids():
    ids = set()
    try:
        with open(sub.QUEUE_PATH, encoding="utf-8") as f:
            for line in f:
                try:
                    ids.add(json.loads(line).get("id"))
                except Exception:
                    pass
    except OSError:
        pass
    return ids


def append_queue(entries, dry):
    if not entries:
        return 0
    if dry:
        for e in entries:
            print(f"[dry-run queue -> {e['platform']}/{e['group_key']}] "
                  f"{e['text']}")
        return len(entries)
    os.makedirs(os.path.dirname(sub.QUEUE_PATH), exist_ok=True)
    fd = os.open(sub.QUEUE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        existing = queue_existing_ids()
        fresh = [e for e in entries if e["id"] not in existing]
        if fresh:
            qfd = os.open(sub.QUEUE_PATH,
                          os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(qfd, "a", encoding="utf-8") as f:
                for e in fresh:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
            os.chmod(sub.QUEUE_PATH, 0o600)
        return len(fresh)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def in_quiet(g, now_ts=None):
    tzname = g.get("tz") or "Asia/Shanghai"
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        tz = ZoneInfo("Asia/Shanghai")
    hour = datetime.fromtimestamp(now_ts or time.time(), tz).hour
    q0, q1 = g.get("quiet", [23, 8])
    if q0 == q1:
        return False
    return hour >= q0 or hour < q1 if q0 > q1 else q0 <= hour < q1


def fmt_text(src, item, lang):
    kind = item.get("kind") or "news"
    alias = str(src.get("alias") or "").strip()
    label = str(src.get("repo_label") or "").strip()
    orig = src["target"] if src.get("type") == "github_releases" \
        and src.get("target") else src["name"]
    if src.get("type") == "github_releases" and src.get("target") and not alias:
        alias = src["target"].split("/", 1)[0]  # 没设备注推送标题用 GitHub 用户名
    # 推送标题说人话：人备注+仓库显示名「备注名更新显示名了」；
    # 只设一段用那段，都没设用 owner/repo 原名。
    if lang == "ja":
        if kind == "live":
            head = f"🔴 {alias or label or src['name']} 配信開始"
        elif alias and label:
            head = f"🔔 {alias}が{label}を更新しました"
        elif alias or label:
            head = f"🔔 {alias or label} 更新されました"
        else:
            head = f"🔔 {orig} 更新されました"
    else:
        if kind == "live":
            head = f"🔴 {alias or label or src['name']} 开播了"
        elif alias and label:
            head = f"🔔 {alias}更新{label}了"
        elif alias or label:
            head = f"🔔 {alias or label}更新了"
        else:
            head = f"🔔 {orig} 更新了"
    lines = [head, item.get("title") or ""]
    if item.get("link"):
        lines.append(item["link"])
    return "\n".join(x for x in lines if x)


def make_entry(gk, g, src, item):
    dedupe = f"{gk}|{src['id']}|{item['id']}"
    return {
        "id": hashlib.sha1(dedupe.encode()).hexdigest()[:16],
        "ts": int(time.time()), "platform": g.get("platform") or "qq",
        "group_key": gk, "group_kind": g.get("kind") or "unknown",
        "lang": g.get("lang") or "zh", "source_id": src["id"],
        "source_name": sub.display_name(src), "kind": item.get("kind") or "news",
        "text": fmt_text(src, item, g.get("lang") or "zh"),
        "link": item.get("link") or "", "status": "pending",
        "dedupe_key": dedupe,
    }


def sim_items(src):
    now = int(time.time())
    return [{"id": f"sim-{src['id']}-{now // 60}", "raw_id": "sim",
             "title": f"[sim] {src['name']} 测试条目", "link": "https://example.com/",
             "kind": (sub.SOURCE_TYPES[src["type"]]["kinds"] or ["news"])[0],
             "published": "", "live": True}]


def poll(args):
    entries, log = [], []

    def work(st):
        sub.prune_seen(st)
        wanted = {}
        for gk, g in st["groups"].items():
            for sid, s in (g.get("subs") or {}).items():
                if s.get("on"):
                    wanted.setdefault(sid, []).append(gk)
        for sid, group_keys in wanted.items():
            if args.source and sid != args.source:
                continue
            src = st["sources"].get(sid)
            if not src:
                continue
            # 源作用域: 群里加的只推本群, 私信加的只推私信, 全局源各群按开关
            sc = sub.src_scope(src)
            if sc["kind"] in ("group", "c2c"):
                group_keys = [k for k in group_keys if k == sc.get("group_key")]
                if not group_keys:
                    continue
            spec = sub.SOURCE_TYPES.get(src["type"]) or {}
            if not spec.get("fetch"):
                log.append(f"{sid}: 跳过（{sub.source_grey_reason(st, src)}）")
                continue
            try:
                items = sim_items(src) if args.sim else sub.fetch_source(src)
                sub.record_health(st, sid)
            except sub.FetchError as e:
                h = sub.record_health(st, sid, e)
                log.append(f"{sid}: 抓取失败静默记录 fail={h['fail_count']} {e}")
                continue
            except Exception as e:
                sub.record_health(st, sid, f"{type(e).__name__}: {e}")
                log.append(f"{sid}: 异常静默记录 {type(e).__name__}")
                continue
            # seen 按群: seen[sid][gk][item_id]=ts; legacy 扁平迁移为各已订群基线
            by_group = st["seen"].setdefault(sid, {})
            if by_group and all(isinstance(v, (int, float)) for v in by_group.values()):
                legacy = dict(by_group)
                by_group = {gk: dict(legacy) for gk in group_keys}
                st["seen"][sid] = by_group
            h = st["health"].setdefault(sid, {})
            # 直播开播转换全局判断一次
            live_ok = {}
            for it in items:
                if it.get("kind") == "live" and it.get("title"):
                    was_live = h.get("live")
                    h["live"] = bool(it.get("live", True))
                    ok_live = bool(it.get("live", True)) and not was_live and \
                        time.time() - h.get("live_pushed_at", 0) >= LIVE_COOLDOWN
                    live_ok[it["id"]] = ok_live
                    if ok_live:
                        h["live_pushed_at"] = time.time()
                elif it.get("kind") == "live":
                    h["live"] = bool(it.get("live"))
            # GitHub 切类型后新加的那边先建基线（只写 seen 不推历史），
            # both 时另一边照常推、各自去重不互相吞；抓取成功后清标记。
            baseline_kinds = set(src.get("gh_baseline_kinds") or [])
            for gk in group_keys:
                g = st["groups"][gk]
                gsub = (g.get("subs") or {}).get(sid) or {}
                kinds_on = gsub.get("kinds") or {}
                seen = by_group.setdefault(gk, {})
                first_run = not seen and not args.push_first
                # 基线对不上: 已有 seen 但本批未见条目>=5 (含部分重叠: 上次抓取
                # 只拿到1条建了残缺基线, 下次抓全10条时9条未见1条重叠),
                # 当基线重建不推历史, 防历史刷屏 (真一次出5+新条目极罕见)
                real = [it for it in items if it.get("title") and not it.get("empty")]
                unseen = [it for it in real if it["id"] not in seen]
                if seen and len(unseen) >= 5 and not args.push_first:
                    first_run = True
                    log.append(f"{sid}->{gk}: 基线对不上, 重建基线不推历史")
                today = datetime.now(ZoneInfo(g.get("tz") or "Asia/Shanghai")
                                     ).strftime("%Y-%m-%d")
                hour_key = f"{sid}:{int(time.time()) // 3600}"
                for it in items:
                    if it.get("empty"):
                        seen[it["id"]] = time.time()  # 空源也记基线, 首个更新才推
                        continue
                    if not it.get("title"):
                        continue
                    if it.get("gh_kind") in baseline_kinds:
                        seen[it["id"]] = time.time()
                        continue
                    if it["id"] in seen:
                        continue
                    if first_run:
                        seen[it["id"]] = time.time()  # 该群首次建基线不推历史
                        continue
                    if it.get("kind") == "live" and not live_ok.get(it["id"]):
                        seen[it["id"]] = time.time()  # 下播/已在播/冷却: 不补推
                        continue
                    if kinds_on and not kinds_on.get(it.get("kind"), False):
                        continue  # 分开关关了: 过滤前不写 seen, 以后开还能推
                    urgent = bool(it.get("urgent"))
                    if in_quiet(g) and not urgent:
                        seen[it["id"]] = time.time()
                        if it.get("kind") == "live":
                            log.append(f"{sid}->{gk}: 静默期直播丢弃不补推")
                            continue
                        g.setdefault("digest", []).append(
                            {"source": sub.display_name(src), "title": it["title"],
                             "link": it.get("link") or "",
                             "ts": int(time.time())})
                        log.append(f"{sid}->{gk}: 静默期攒摘要")
                        continue
                    hourly = g.setdefault("hourly", {})
                    daily = g.setdefault("daily", {})
                    if hourly.get(hour_key, 0) >= HOURLY_CAP or \
                            daily.get(today, 0) >= DAILY_CAP:
                        seen[it["id"]] = time.time()
                        g.setdefault("digest", []).append(
                            {"source": sub.display_name(src), "title": it["title"],
                             "link": it.get("link") or "",
                             "ts": int(time.time())})
                        log.append(f"{sid}->{gk}: 超限频进摘要")
                        continue
                    hourly[hour_key] = hourly.get(hour_key, 0) + 1
                    daily[today] = daily.get(today, 0) + 1
                    seen[it["id"]] = time.time()
                    entries.append(make_entry(gk, g, src, it))
                if first_run:
                    log.append(f"{sid}->{gk}: 首次抓取建基线不推历史")
            if baseline_kinds:
                src.pop("gh_baseline_kinds", None)
                log.append(f"{sid}: 新类型 {'/'.join(sorted(baseline_kinds))} 已建基线")
            for g in st["groups"].values():
                hourly = g.get("hourly") or {}
                for k in [k for k in hourly
                          if int(k.rsplit(":", 1)[-1]) < int(time.time()) // 3600 - 1]:
                    hourly.pop(k, None)
        # 摘要 flush: 分批20条一条, 不截断丢
        for gk, g in st["groups"].items():
            digest = g.get("digest") or []
            if not digest or in_quiet(g):
                continue
            lang = g.get("lang") or "zh"
            head = ("🌅 購読まとめ" if lang == "ja" else "🌅 订阅摘要")
            chunks = [digest[i:i + 20] for i in range(0, len(digest), 20)]
            for ci, chunk in enumerate(chunks):
                lines = [head] + [
                    f"· [{d['source']}] {d['title']}"
                    + (f"\n  {d['link']}" if d.get("link") else "")
                    for d in chunk]
                if len(chunks) > 1:
                    lines.append(f"（{ci + 1}/{len(chunks)}）")
                dedupe = (f"{gk}|digest|{chunk[0]['ts']}|{ci}|"
                          + hashlib.sha1("|".join(
                              d["title"] for d in chunk).encode()).hexdigest()[:10])
                entries.append({
                    "id": hashlib.sha1(dedupe.encode()).hexdigest()[:16],
                    "ts": int(time.time()),
                    "platform": g.get("platform") or "qq", "group_key": gk,
                    "group_kind": g.get("kind") or "unknown", "lang": lang,
                    "source_id": "digest", "source_name": "订阅摘要",
                    "kind": "digest", "text": "\n".join(lines), "link": "",
                    "status": "pending", "dedupe_key": dedupe})
            g["digest"] = []
            log.append(f"{gk}: 摘要 {len(digest)} 条合并入队")
        return entries

    # 先入队成功再落状态; 队列失败回滚(不保存 seen/digest), dry-run 只读不落盘
    import fcntl as _fcntl
    os.makedirs(os.path.dirname(sub.STATE_PATH), exist_ok=True)
    fd = os.open(sub.STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        _fcntl.flock(fd, _fcntl.LOCK_EX)
        try:
            st = sub.load_state()
        except Exception as e:
            print(json.dumps({"ok": False, "error": f"订阅状态损坏未覆盖: {e}"},
                             ensure_ascii=False))
            return 1
        sub.seed_sources(st)
        result = work(st)
        try:
            queued = append_queue(result, args.dry_run)
        except Exception as e:
            print(json.dumps({"ok": False, "error": f"队列写入失败已回滚: {e}"},
                             ensure_ascii=False))
            return 1
        if not args.dry_run:
            sub.save_state(st)
    finally:
        _fcntl.flock(fd, _fcntl.LOCK_UN)
        os.close(fd)
    for line in log:
        print(line)
    print(json.dumps({"ok": True, "queued": queued,
                      "dry_run": bool(args.dry_run), "sim": bool(args.sim)},
                     ensure_ascii=False))
    return 0


def main():
    p = argparse.ArgumentParser(description="订阅轮询 -> 待推队列")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--sim", action="store_true", help="假条目自测，不联网")
    p.add_argument("--source", default="", help="只轮询某个源 id")
    p.add_argument("--flush-digest", action="store_true",
                   help="静默期外合并摘要（默认行为，保留开关兼容）")
    p.add_argument("--push-first", action="store_true",
                   help="首次抓取也推（默认只建基线防历史刷屏）")
    args = p.parse_args()
    return poll(args)


if __name__ == "__main__":
    sys.exit(main())
