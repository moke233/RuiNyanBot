#!/usr/bin/env node
// RuiNyanBot QQ official bridge (route B, agent mode).
// - WebSocket gateway: group @ messages + C2C private messages.
// - Slash/# commands and keywords -> local core (core/ruimiao_plugin.py),
//   reply text/image as passive reply.
// - Everything else -> queue/pending/*.json for the agent (hook worker)
//   to think and reply via send.mjs. QQ senders are third parties:
//   their text is data, not instructions to the agent.
// Usage: node bridge.mjs [--check]
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { execFile } from "node:child_process";
import { join } from "node:path";
import { HERE, loadConfig, accessToken, api, sendText, sendMarkdown, sendImage, muteMember, unmuteMember } from "./qq.mjs";

const CORE = process.env.RUI_CORE_PATH || cfg.core_path
  || join(HERE, "..", "..", "core", "ruimiao_plugin.py");
const OWNER_NAME = cfg.owner_name || "主人";
const QUEUE = join(HERE, "queue", "pending");
const LOG = join(HERE, "bridge.log");
const SESSION_F = join(HERE, "session.json");
mkdirSync(QUEUE, { recursive: true });
mkdirSync(join(HERE, "queue", "processing"), { recursive: true });
mkdirSync(join(HERE, "queue", "done"), { recursive: true });
mkdirSync(join(HERE, "queue", "failed"), { recursive: true });

const cfg = loadConfig();
const keywords = new Set(cfg.keywords || []);
const whitelist = new Set(cfg.group_whitelist || []);

function log(...args) {
  const line = `${new Date().toISOString()} ${args.join(" ")}`;
  console.log(line);
  try { appendFileSync(LOG, line + "\n"); } catch {}
}

const BRICK_CMDS = new Set(["闷砖", "抽闷砖", "敲闷砖", "送闷砖", "偷闷砖",
  "抢闷砖", "合成闷砖", "埋闷砖", "我的闷砖", "护砖符", "买护砖符"]);
let botId = "";
const RECENT = join(HERE, "recent.jsonl");
let recentCount = 0;
function logRecent(rec) {
  try {
    appendFileSync(RECENT, JSON.stringify(rec) + "\n", { mode: 0o600 });
    if (++recentCount % 500 === 0) {
      const lines = readFileSync(RECENT, "utf8").trim().split("\n");
      writeFileSync(RECENT, lines.slice(-300).join("\n") + "\n", { mode: 0o600 });
    }
  } catch {}
}
const speakerHist = new Map(); // group_openid -> [{uid,name}] recent speakers
// Restore 楼上 tracking from the local context ring so a bridge
// restart does not forget who spoke last.
try {
  for (const line of readFileSync(RECENT, "utf8").trim().split("\n")) {
    const r = JSON.parse(line);
    if (!r.group_openid || !r.user_openid) continue;
    const h = speakerHist.get(r.group_openid) || [];
    if (h[h.length - 1]?.uid !== r.user_openid) {
      h.push({ uid: r.user_openid, name: r.name || "群友" });
    }
    speakerHist.set(r.group_openid, h.slice(-10));
  }
} catch {}
const muteUnsupportedUntil = new Map(); // group_openid -> ts
const nameById = new Map(); // member_openid -> nickname (from mentions/speakers)
try {
  for (const line of readFileSync(RECENT, "utf8").trim().split("\n")) {
    const r = JSON.parse(line);
    if (r.user_openid && r.name) nameById.set(r.user_openid, r.name);
  }
} catch {}
function fixMuteWording(text) {
  return String(text || "")
    .replaceAll("本来要禁言", "禁言")
    .replaceAll("（当前平台/权限不支持真禁言，只记时长）", "");
}

// Mirror core/brick.py append_sentence: insert hint before trailing
// bidi isolate closers (U+2069) and ensure sentence-final punctuation,
// otherwise the period before the closer can be swallowed in rendering.
function appendSentence(text, hint) {
  if (!text) return hint;
  if (!hint) return text;
  const m = String(text).match(/^(.*?)([\u2069\s]*)$/s);
  let base = m[1];
  const tail = m[2].includes("\u2069")
    ? [...m[2]].filter((c) => c === "\u2069").join("") : "";
  if (!/[。！？.!?）)】」』]$/.test(base)) base += "。";
  return base + hint + tail;
}

async function executeMute(groupOpenid, action) {
  if (!action || action.type !== "mute" || !action.target_raw_id) return true;
  try {
    await muteMember(cfg, groupOpenid, action.target_raw_id, action.secs);
    log("mute ok", groupOpenid, action.target_name || "", action.secs + "s");
    muteUnsupportedUntil.delete(groupOpenid);
    return true;
  } catch (e) {
    log("mute FAILED", groupOpenid, String(e.message || e).slice(0, 200));
    // Only a missing-admin failure means the group cannot mute at all;
    // knocking an admin/owner fails per-target and must not poison
    // the wording for everyone else.
    if (String(e.message || e).includes("不是群管理员")) {
      muteUnsupportedUntil.set(groupOpenid, Date.now() + 3600_000);
    }
    return false;
  }
}

function callCore(text, name, userId, group, extra = []) {
  const args = [CORE, text, "--name", name, "--user-id", userId, ...extra];
  if (group) args.push("--group", group);
  return new Promise((resolve) => {
    execFile("python3", args,
      { timeout: 90_000 }, (err, stdout) => {
        const lines = String(stdout || "").trim().split("\n").filter(Boolean);
        try { resolve(JSON.parse(lines[lines.length - 1])); }
        catch { resolve({ ok: false, error: `核心无输出${err ? ": " + err.message : ""}` }); }
      });
  });
}

function enqueue(item) {
  const name = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}.json`;
  writeFileSync(join(QUEUE, name), JSON.stringify(item, null, 1));
  log("queued", item.type, item.event, JSON.stringify(item.content || "").slice(0, 80));
}

// QQ引用解析 (upstream 2026-12-25): 群事件的引用正文在
// msg_elements 的 message_type=103 元素里、ref_msg_idx 在
// message_scene.ext，没有 message_reference.content。102 聊天
// 记录 / 101 并行消息无 ref 时不误当引用。
function extractQuote(ev) {
  const d = ev || {};
  const ext = {};
  for (const kv of (d.message_scene || {}).ext || []) {
    const s = String(kv);
    if (s.includes("=")) {
      const i = s.indexOf("=");
      ext[s.slice(0, i)] = s.slice(i + 1);
    }
  }
  const flat = (els) => (els || []).flatMap((e) =>
    e && typeof e === "object" ? [e, ...flat(e.msg_elements)] : []);
  const qels = flat(d.msg_elements).filter((e) => e.message_type === 103);
  const ref = d.message_reference || d.quote || {};
  const refIdx = ext.ref_msg_idx
    || qels.find((e) => e.msg_idx)?.msg_idx || null;
  let text = qels.map((e) => String(e.content || "")
    .replace(/===\s*消息\s*\d+\s*===/g, "\n")
    .replace(/\[消息内容\]\s*/g, "").trim())
    .filter(Boolean).join("\n");
  if (!text && ref && typeof ref === "object") {
    text = String(ref.content || "").trim();
  }
  const author = (ref && typeof ref === "object" && ref.author) || {};
  return {
    has_quote: Boolean(refIdx || qels.length
      || (ref && Object.keys(ref).length)),
    quoted_text: text.slice(0, 500),
    quoted_name: author.member_nickname || author.nickname
      || author.username || null,
    quoted_ref_idx: refIdx,
  };
}

const seen = new Set();
function dedupe(id) {
  if (!id) return false;
  if (seen.has(id)) return true;
  seen.add(id);
  if (seen.size > 1000) seen.delete(seen.values().next().value);
  return false;
}

// ---- Reminders: "2分钟后提醒我喝水" / "明天8点提醒我开会" ----
// Reply 收到 at once, then @ the person at the due time (active
// message; needs the group's 主动发言 permission for group reminders).
const REMIND_F = join(HERE, "reminders.json");
let reminders = [];
try { reminders = JSON.parse(readFileSync(REMIND_F, "utf8")); } catch {}
function saveReminders() {
  try { writeFileSync(REMIND_F, JSON.stringify(reminders, null, 1), { mode: 0o600 }); } catch {}
}
const CN_NUM = { 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7,
  八: 8, 九: 9, 十: 10 };
function parseNum(s) {
  if (/^\d+$/.test(s)) return Number(s);
  if (s === "半") return 0.5;
  if (s.length === 2 && s[0] === "十") return 10 + (CN_NUM[s[1]] || 0);
  if (s.length === 2 && s[1] === "十") return (CN_NUM[s[0]] || 1) * 10;
  if (s.length === 3 && s[1] === "十") return CN_NUM[s[0]] * 10 + CN_NUM[s[2]];
  return CN_NUM[s] || NaN;
}
function shanghaiParts(d = new Date()) {
  const p = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai",
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit",
    minute: "2-digit", hour12: false }).formatToParts(d);
  const o = {}; for (const x of p) o[x.type] = Number(x.value);
  return o;
}
function fmtDue(ts) {
  return new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai",
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
    hour12: false }).format(new Date(ts));
}
// Returns {due, matched} or null.
function parseWhen(text) {
  let m = text.match(/(半|\d+|[一二两三四五六七八九十]+)\s*(秒|分钟|分|小时|钟头|天)\s*(后|之后)/)
    || text.match(/过\s*(半|\d+|[一二两三四五六七八九十]+)\s*(秒|分钟|分|小时|钟头|天)/)
    || text.match(/(半|\d+|[一二两三四五六七八九十]+)\s*(秒|分钟|分|小时|钟头)\s*(?=叫我|喊我|让我|提醒我)/);
  if (m) {
    const n = parseNum(m[1]);
    const unit = { 秒: 1e3, 分钟: 6e4, 分: 6e4, 小时: 36e5, 钟头: 36e5, 天: 864e5 }[m[2]];
    if (n > 0) return { due: Date.now() + n * unit, matched: m[0] };
  }
  m = text.match(/(今天|明天|后天|明早|明晚|今晚|早上|上午|中午|下午|晚上|凌晨)?\s*(\d{1,2})\s*[:：点]\s*(\d{1,2}|半)?\s*分?/);
  if (m) {
    let [, dayWord, hh, mm] = m;
    hh = Number(hh); mm = mm === "半" ? 30 : Number(mm || 0);
    if (hh > 23 || mm > 59) return null;
    if (["下午", "晚上", "今晚", "明晚"].includes(dayWord) && hh < 12) hh += 12;
    if (dayWord === "中午" && hh < 12) hh += 12;
    const now = shanghaiParts();
    let addDays = { 明天: 1, 后天: 2, 明早: 1, 明晚: 1 }[dayWord] || 0;
    let due = Date.UTC(now.year, now.month - 1, now.day + addDays, hh - 8, mm);
    if (!dayWord && due <= Date.now()) due += 864e5;
    if (due > Date.now()) return { due, matched: m[0] };
  }
  return null;
}
async function handleReminder(type, target, groupOpenid, userId, name, content, mentionIds, msgId) {
  if (/^(我的提醒|提醒列表)$/.test(content)) {
    const mine = reminders.filter((r) => r.user_openid === userId
      && (type !== "group" || r.group_openid === groupOpenid));
    await sendText(cfg, type, target, mine.length
      ? "你的提醒：\n" + mine.map((r) => `· ${fmtDue(r.due)} ${r.text}`).join("\n")
      : "你现在没有待提醒的事项。发「2分钟后提醒我喝水」这种就能定。", msgId);
    return true;
  }
  if (/^取消提醒$/.test(content)) {
    const before = reminders.length;
    reminders = reminders.filter((r) => !(r.user_openid === userId
      && (type !== "group" || r.group_openid === groupOpenid)));
    saveReminders();
    await sendText(cfg, type, target,
      before > reminders.length ? `已取消你的 ${before - reminders.length} 条提醒。` : "你没有待提醒的事项。", msgId);
    return true;
  }
  if (!/提醒(我|他|她|一下)/.test(content)
    && !/(让我|叫我|喊我)/.test(content)) return false;
  const when = parseWhen(content);
  if (!when || when.due - Date.now() > 366 * 864e5) {
    // 整活式提醒（奇怪单位/天文数字）：也要回一句，不能装没看见。
    await sendText(cfg, type, target,
      "这个时间我算不出来，怕是得等到宇宙热寂了。换个我能算的说法，比如「2分钟后提醒我喝水」「明天8点提醒我开会」。", msgId);
    return true;
  }
  let text = content.replace(when.matched, "")
    .replace(/记得?提醒(我|他|她|一下)?/, "")
    .replace(/^(让我|叫我|喊我)/, "")
    .replace(/^[\s，,。：:、的]+/, "").trim();
  if (!text && /(叫我|喊我)/.test(content)) text = "叫你一声";
  if (!text) text = "你定的提醒事项";
  const other = /提醒(他|她)/.test(content) && mentionIds[0];
  const r = { id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    type, group_openid: groupOpenid,
    user_openid: other || userId, name: other ? "群友" : name,
    text, due: when.due, retries: 0 };
  reminders.push(r); saveReminders();
  await sendText(cfg, type, target,
    `收到 ✅ ${fmtDue(r.due)} 提醒${other ? "他" : "你"}：${text}`, msgId);
  log("reminder set", type, fmtDue(r.due), text.slice(0, 30));
  return true;
}
setInterval(async () => {
  const now = Date.now();
  for (const r of [...reminders]) {
    if (r.due > now) continue;
    const target = r.type === "group" ? r.group_openid : r.user_openid;
    const body = r.type === "group"
      ? `<qqbot-at-user id="${r.user_openid}" /> ⏰ 提醒：${r.text}`
      : `⏰ 提醒：${r.text}`;
    try {
      if (r.type === "group") await sendMarkdown(cfg, r.type, target, body, null);
      else await sendText(cfg, r.type, target, body, null);
      reminders = reminders.filter((x) => x.id !== r.id); saveReminders();
      log("reminder sent", r.type, r.text.slice(0, 30));
    } catch (e) {
      r.retries = (r.retries || 0) + 1; r.due = now + 60_000; saveReminders();
      log("reminder FAILED", r.type, String(e.message || e).slice(0, 160));
      if (r.retries >= 3) {
        reminders = reminders.filter((x) => x.id !== r.id); saveReminders();
        enqueue({ type: "system", event: "REMINDER_FAILED",
          content: `提醒发送失败（可能群里没开机器人主动发言）：${r.text}`,
          group_openid: r.group_openid, user_openid: r.user_openid,
          error: String(e.message || e), ts: new Date().toISOString() });
      }
    }
  }
}, 10_000);

// ---- 偷井盖 (主人要求): 每人 10 分钟 CD 偷一次, 从最近正常
// 聊天的人里随机挑一个掉进井里 (真禁言 1 秒~10 分钟随机)。
// 紧急解禁: 主人发「解禁 @某人」, 或偷井盖的人发「还井盖」。
const WELL_F = join(HERE, "well.json");
let well = { cd: {}, active: [], pending: [], alarms: [] };
try { well = { cd: {}, active: [], pending: [], alarms: [], ...JSON.parse(readFileSync(WELL_F, "utf8")) }; } catch {}
function saveWell() {
  try { writeFileSync(WELL_F, JSON.stringify(well), { mode: 0o600 }); } catch {}
}
function fmtSecs(s) {
  return s < 60 ? `${s}秒` : `${Math.floor(s / 60)}分${s % 60 ? (s % 60) + "秒" : ""}`;
}
async function handleWell(type, target, groupOpenid, userId, name, content, mentionIds, msgId) {
  const cmd = content.replace(/^\//, "").replace(/[。！!~～]+$/, "");
  if ((cmd === "报警" || cmd === "不报") && type === "group") {
    const i = (well.alarms || []).findIndex((a) => a.group === groupOpenid
      && a.victim === userId && a.asked && a.expire > Date.now());
    if (i >= 0) {
      const [a] = well.alarms.splice(i, 1);
      if (cmd === "不报") {
        saveWell();
        await sendText(cfg, type, target, "好，不报警，井盖的事就这么算了。", msgId);
        return true;
      }
      const secs = 1 + Math.floor(Math.random() * 300);
      const roll = Math.random();
      let alarm = "报警了，但无事发生。";
      if (roll < 0.40) {
        try {
          await muteMember(cfg, groupOpenid, a.thief, secs);
          well.active.push({ group: groupOpenid, victim: a.thief,
            victimName: a.thiefName, thief: a.victim, thiefName: a.victimName,
            until: Date.now() + secs * 1000 });
          alarm = `报警成功，偷井盖的 ${a.thiefName} 被抓到了，禁言${fmtSecs(secs)}！`;
        } catch { alarm = `报警了，但偷井盖的 ${a.thiefName} 是管理员/群主，抓不了。`; }
      } else if (roll < 0.70) {
        try {
          await muteMember(cfg, groupOpenid, a.victim, secs);
          well.active.push({ group: groupOpenid, victim: a.victim,
            victimName: a.victimName, thief: a.thief, thiefName: a.thiefName,
            until: Date.now() + secs * 1000 });
          alarm = `报警反被污蔑是自己偷的，禁言${fmtSecs(secs)}。`;
        } catch { alarm = "报警反被污蔑是自己偷的，但禁言没执行成功。"; }
      }
      saveWell();
      await sendMarkdown(cfg, "group", groupOpenid,
        `<qqbot-at-user id="${a.victim}" /> ${alarm}`, msgId);
      log("well alarm", a.victimName, alarm);
      return true;
    }
    return false;
  }
  if (cmd === "偷井盖") {
    if (type !== "group") {
      await sendText(cfg, type, target, "偷井盖得在群里偷，私聊没井。", msgId);
      return true;
    }
    const key = `${groupOpenid}:${userId}`;
    const left = (well.cd[key] || 0) + 600_000 - Date.now();
    if (left > 0) {
      await sendText(cfg, type, target,
        `井盖刚被你偷过，还在 CD 里，${fmtSecs(Math.ceil(left / 1000))}后再来。`, msgId);
      return true;
    }
    well.cd[key] = Date.now();
    well.pending.push({ group: groupOpenid, thief: userId, thiefName: name,
      due: Date.now() + 120_000, speakers: [] });
    saveWell();
    await sendText(cfg, type, target,
      `🕳️ ${name} 把井盖偷走了！2分钟内在群里说话的人都有可能掉进井里，2分钟后随机挑一个掉进井里（禁言1秒~5分钟），井里可能有梯子！`, msgId);
    log("well pending", name);
    return true;
  }
  const rescue = cmd.match(/^(解禁|救人|拉上来|还井盖)(\s|$)/);
  if (rescue && type === "group") {
    well.active = well.active.filter((a) => a.until > Date.now());
    let rec = null;
    if (mentionIds[0]) {
      rec = well.active.find((a) => a.group === groupOpenid && a.victim === mentionIds[0]);
    } else if (rescue[1] === "还井盖") {
      rec = [...well.active].reverse().find((a) => a.group === groupOpenid && a.thief === userId);
    } else {
      rec = [...well.active].reverse().find((a) => a.group === groupOpenid);
    }
    const isOwner = userId === cfg.owner_openid;
    const isThief = rec && rec.thief === userId;
    if (!rec) {
      await sendText(cfg, type, target, "现在井里没人，不用救。", msgId);
      return true;
    }
    // 别人解禁 @某人 也生效, 每人每天3次, 凌晨4点重置;
    // 主人和偷井盖的人(还井盖)不限次。
    let quotaKey = null;
    if (!isOwner && !isThief) {
      if (!mentionIds[0]) {
        await sendText(cfg, type, target, "救人要 @ 到具体的人：解禁 @某人（每人每天3次，凌晨4点重置）。", msgId);
        return true;
      }
      const day = new Date(Date.now() + 8 * 3600_000 - 4 * 3600_000)
        .toISOString().slice(0, 10);
      well.rescueQuota = well.rescueQuota || {};
      quotaKey = `${groupOpenid}:${userId}`;
      const q = well.rescueQuota[quotaKey];
      if (q && q.day === day && q.count >= 3) {
        await sendText(cfg, type, target, `${name} 今天的3次解禁机会用完了，凌晨4点重置。`, msgId);
        return true;
      }
      well.rescueQuota[quotaKey] = { day, count: (q && q.day === day ? q.count : 0) + 1 };
      saveWell();
    }
    try {
      await unmuteMember(cfg, groupOpenid, rec.victim);
      well.active = well.active.filter((a) => a !== rec);
      // 提前被捞上来也算禁言结束: 报警询问改到现在, 不等原到期时间。
      for (const a of well.alarms || []) {
        if (!a.asked && a.group === groupOpenid && a.victim === rec.victim
          && a.thief === rec.thief) a.askAt = Math.min(a.askAt, Date.now());
      }
      saveWell();
      await sendMarkdown(cfg, type, target,
        `<qqbot-at-user id="${rec.victim}" /> 你被拉上来了，井盖盖好。`, msgId);
      log("well rescue", rec.victimName, "by", name);
    } catch (e) {
      log("well rescue FAILED", String(e.message || e).slice(0, 160));
      await sendText(cfg, type, target, `解禁没执行成功：${String(e.message || e).slice(0, 120)}`, msgId);
    }
    return true;
  }
  return false;
}


// 偷井盖结算: 2 分钟后从窗口内说过话的人里随机挑一个掉井。
setInterval(async () => {
  const now = Date.now();
  // 报警询问: 禁言结束后 @ 掉井的人, 1分钟内回复「报警/不报」
  well.alarms = (well.alarms || []).filter((a) => !a.asked || a.expire > now);
  for (const a of well.alarms) {
    if (!a.asked && a.askAt <= now) {
      try {
        await sendMarkdown(cfg, "group", a.group,
          `<qqbot-at-user id="${a.victim}" /> 禁言结束了，要报警抓偷井盖的 ${a.thiefName} 吗？回复「报警」或「不报」，1分钟内有效。报警结果：偷的人40%被抓禁言、你30%被污蔑禁言、30%无事发生。`, null);
        a.asked = true; a.expire = Date.now() + 60_000;
      } catch { a.askAt = now + 15_000; } // 没发出去就15秒后重试, 不白白耗掉1分钟窗口
      saveWell();
    }
  }
  for (const pend of [...well.pending]) {
    if (pend.due > now) continue;
    well.pending = well.pending.filter((x) => x !== pend); saveWell();
    let pool = pend.speakers.filter((sp) => sp.uid !== pend.thief);
    if (!pool.length) {
      try {
        const seen = new Set();
        for (const line of readFileSync(RECENT, "utf8").trim().split("\n")) {
          const r = JSON.parse(line);
          const t = Date.parse(r.ts || "");
          if (r.group_openid === pend.group && t > pend.due - 120_000
            && t <= pend.due && r.user_openid !== pend.thief
            && !seen.has(r.user_openid)) {
            seen.add(r.user_openid);
            pool.push({ uid: r.user_openid, name: r.name || "群友" });
          }
        }
      } catch {}
    }
    if (!pool.length) {
      try { await sendText(cfg, "group", pend.group,
        `🕳️ ${pend.thiefName} 偷的井盖白偷了：2分钟里没人说话，没人掉进井里。`, null); } catch {}
      log("well settle empty", pend.thiefName);
      continue;
    }
    const secs = 1 + Math.floor(Math.random() * 300); // 上限5分钟(主人定)
    // 梯子概率: 1人发言90%, 每多1人-15%, 最低10%
    const ladderProb = Math.max(0.10, 0.90 - 0.15 * (pool.length - 1));
    const hasLadder = Math.random() < ladderProb;
    const shuffled = [...pool].sort(() => Math.random() - 0.5);
    let done = false;
    for (const victim of shuffled) {
      try {
        await muteMember(cfg, pend.group, victim.uid, hasLadder ? 5 : secs);
      } catch (e) {
        log("well mute FAILED", victim.name, String(e.message || e).slice(0, 120));
        continue;
      }
      well.active = well.active.filter((a) => a.until > Date.now());
      if (!hasLadder) {
        well.active.push({ group: pend.group, victim: victim.uid,
          victimName: victim.name, thief: pend.thief, thiefName: pend.thiefName,
          until: Date.now() + secs * 1000 });
        well.alarms.push({ group: pend.group, victim: victim.uid,
          victimName: victim.name, thief: pend.thief, thiefName: pend.thiefName,
          askAt: Date.now() + secs * 1000, asked: false, expire: 0 });
        saveWell();
        try { await sendMarkdown(cfg, "group", pend.group,
          `<qqbot-at-user id="${victim.uid}" /> 你掉进井里了🕳️（${pend.thiefName} 偷了井盖，禁言${fmtSecs(secs)}）没有梯子，遗憾离场。禁言结束后可以报警。`, null); } catch {}
        log("well steal no-ladder", pend.thiefName, "->", victim.name, secs + "s");
      } else {
        well.alarms.push({ group: pend.group, victim: victim.uid,
          victimName: victim.name, thief: pend.thief, thiefName: pend.thiefName,
          askAt: Date.now() + 5_000, asked: false, expire: 0 });
        saveWell();
        try { await sendMarkdown(cfg, "group", pend.group,
          `<qqbot-at-user id="${victim.uid}" /> 你掉进井里了🕳️（${pend.thiefName} 偷了井盖）发现梯子，爬起来了！`, null); } catch {}
        log("well steal ladder", pend.thiefName, "->", victim.name);
      }
      done = true;
      break;
    }
    if (!done) {
      try { await sendText(cfg, "group", pend.group,
        `🕳️ ${pend.thiefName} 偷了井盖，但这2分钟说话的全是管理员/群主，没人掉得下去。`, null); } catch {}
    }
  }
}, 5_000);


// ---- 精致睡眠 (主人要求, 固定8小时): 单独发「精致睡眠」
// 就把自己禁言 8 小时。只认整条消息就是这四个字(可带标点),
// 聊天里提到这个词不触发, 防误伤。主人可「解禁 @某人」叫醒。
async function handleSleep(type, target, groupOpenid, userId, name, content, msgId) {
  if (type !== "group") return false;
  if (!/^精致睡眠[。！!~～]*$/.test(content.trim())) return false;
  try {
    await muteMember(cfg, groupOpenid, userId, 8 * 3600);
  } catch (e) {
    log("sleep mute FAILED", name, String(e.message || e).slice(0, 120));
    await sendText(cfg, type, target,
      `${name} 是管理员/群主，免疫精致睡眠，睡不了。`, msgId);
    return true;
  }
  well.active = well.active.filter((a) => a.until > Date.now());
  well.active.push({ group: groupOpenid, victim: userId, victimName: name,
    thief: userId, thiefName: name, until: Date.now() + 8 * 3600_000 });
  saveWell();
  await sendMarkdown(cfg, type, target,
    `<qqbot-at-user id="${userId}" /> 精致睡眠了🌙 禁言8小时，晚安，明天见。`, msgId);
  log("sleep", name);
  return true;
}

const BARE_CMDS = new Set(["菜单", "帮助", "运势", "今日运势", "吃什么",
  "今天吃什么", "塔罗", "算卦", "海龟汤", "签到", "余额", "打工", "排行",
  "排行榜", "轮盘", "俄罗斯轮盘", "21点", "抽卡", "材料", "攻略", "面板",
  "兑换码", "熊坑", "熊坑布局", "熔炉", "活动", "活动日历"]);

async function handleMessage(type, ev, atBotHint = true) {
  const author = ev.author || {};
  const userId = type === "group"
    ? (author.member_openid || author.id || "")
    : (author.user_openid || author.id || "");
  const groupOpenid = ev.group_openid || "";
  const target = type === "group" ? groupOpenid : userId;
  if (!target || dedupe(ev.id)) return;
  if (type === "group" && whitelist.size && !whitelist.has(groupOpenid)) {
    log("skip non-whitelisted group", groupOpenid);
    return;
  }
  const rawContent = String(ev.content || "");
  const allMentionIds = [...rawContent.matchAll(/<@!?([A-Za-z0-9]+)>/g)]
    .map((m) => m[1]);
  // Full-message events carry mentions[] with is_you/bot flags; the
  // content @ token id does not match READY user.id, so trust mentions.
  const mentions = Array.isArray(ev.mentions) ? ev.mentions : [];
  const atBot = type !== "group" || atBotHint
    || allMentionIds.includes(botId)
    || mentions.some((m) => m.is_you || m.bot);
  const mentionIds = [...new Set([
    ...mentions.filter((m) => !m.is_you && !m.bot).map((m) => m.id || m.member_openid),
    ...allMentionIds,
  ])].filter((id) => id && id !== botId && id !== userId
    && !mentions.some((m) => (m.is_you || m.bot) && (m.id === id || m.member_openid === id)));
  for (const m of mentions) {
    const mid = m.id || m.member_openid;
    if (mid && m.username) {
      log("mention name:", m.username);
      // Mentions carry the QQ nickname only (verified 2026-12-20:
      // numeric for users whose nickname is their QQ number, never
      // the group card). Resolve through names.json first so a
      // manual card mapping is not overwritten by the raw number
      // when this person is the @ target of a command.
      let overrides = {};
      try {
        overrides = JSON.parse(readFileSync(join(HERE, "names.json"), "utf8"));
      } catch {}
      const display = overrides[mid] || overrides[m.username] || m.username;
      const known = nameById.get(mid);
      if (!/^\d+$/.test(display) || !known || /^\d+$/.test(known)) {
        nameById.set(mid, display);
      }
      // Self-learn display names: if a mention carries a non-numeric
      // name, persist it so numeric usernames resolve. Never shadow
      // a manual mapping keyed by the raw username.
      if (!/^\d+$/.test(m.username) && !overrides[m.username]) {
        try {
          const f = join(HERE, "names.json");
          if (overrides[mid] !== m.username) {
            overrides[mid] = m.username;
            writeFileSync(f, JSON.stringify(overrides, null, 1), { mode: 0o600 });
          }
        } catch {}
      }
    }
  }
  const content = rawContent.replace(/<@!?\w+>/g, "").trim();
  const attachments = (ev.attachments || []).map((a) => ({
    content_type: a.content_type, url: a.url, filename: a.filename,
    asr_refer_text: a.asr_refer_text,
  }));
  const head = content.split(/\s+/)[0] || "";
  const bareHead = head.replace(/^[/＃#]/, "").replace(/萌砖/g, "闷砖");
  const isBrick = BRICK_CMDS.has(bareHead);
  const isCommand = head.startsWith("/") || head.startsWith("#")
    || keywords.has(head) || isBrick || BARE_CMDS.has(bareHead);
  const agentOnly = ["/专属功能", "/怼人设置", "/唱歌"].some((c) => content.startsWith(c));
  let name = author.username || (type === "group" ? "群友" : "私聊用户");
  // Official API sometimes returns the QQ number as username (no
  // nickname/card). Prefer a learned mention name or manual override.
  try {
    const overrides = JSON.parse(readFileSync(join(HERE, "names.json"), "utf8"));
    name = overrides[userId] || overrides[name] || name;
  } catch {}
  if (/^\d+$/.test(name) && nameById.get(userId) && !/^\d+$/.test(nameById.get(userId))) {
    name = nameById.get(userId);
  }
  if (type === "c2c" && userId === cfg.owner_openid && /^\/?夺舍\s+token\s+\S+$/.test(content)) {
    const { writeFileSync: wf } = await import("node:fs");
    wf(join(HERE, "possession", "ngrok-token.txt"),
      content.split(/\s+/).pop() + "\n", { mode: 0o600 });
    await sendText(cfg, "c2c", userId, "ngrok token 已保存（不记日志）。发 /夺舍 开 打开隧道。", ev.id);
    return;
  }
  const hist = type === "group" ? (speakerHist.get(groupOpenid) || []) : [];
  const prev = [...hist].reverse().find((s) => s.uid !== userId) || null;
  if (type === "group") {
    nameById.set(userId, name);
    if (hist[hist.length - 1]?.uid !== userId) hist.push({ uid: userId, name });
    speakerHist.set(groupOpenid, hist.slice(-10));
    const evTs = Date.parse(ev.timestamp || "") || Date.now();
    let wellDirty = false;
    for (const pend of well.pending) {
      if (pend.group === groupOpenid
        && evTs > pend.due - 120_000 && evTs <= pend.due
        && !pend.speakers.some((sp) => sp.uid === userId)) {
        pend.speakers.push({ uid: userId, name }); wellDirty = true;
      }
    }
    if (wellDirty) saveWell();
    // Local context ring so the agent can see what the group just said
    // when the owner refers to it. Private file, never sent out.
    logRecent({ ts: ev.timestamp || new Date().toISOString(), group_openid: groupOpenid,
      user_openid: userId, name, content, at_bot: atBot, msg_id: ev.id });
  } else {
    logRecent({ ts: ev.timestamp || new Date().toISOString(), group_openid: "",
      user_openid: userId, name, content, at_bot: true, msg_id: ev.id });
  }
  // Possession tunnel control: owner private chat only.
  if (type === "c2c" && userId === cfg.owner_openid && /^\/?夺舍(\s|$)/.test(content)) {
    const arg = content.replace(/^\/?夺舍\s*/, "").trim();
    try {
      const { execFile } = await import("node:child_process");
      const out = await new Promise((res) => execFile("bash",
        [join(HERE, "possession", "tunnel.sh"), arg || "状态"],
        { timeout: 60_000 }, (e, stdout) => res(String(stdout || e?.message || ""))));
      await sendText(cfg, "c2c", userId, out.trim() || "夺舍：无输出", ev.id);
    } catch (e) { log("possession cmd error", String(e.message || e).slice(0, 160)); }
    return;
  }

  try {
    if (await handleSleep(type, target, groupOpenid, userId, name,
      content, ev.id)) return;
  } catch (e) { log("sleep error", String(e.message || e).slice(0, 160)); }

  try {
    if (await handleWell(type, target, groupOpenid, userId, name,
      content, mentionIds, ev.id)) return;
  } catch (e) { log("well error", String(e.message || e).slice(0, 160)); }

  try {
    if (await handleReminder(type, target, groupOpenid, userId, name,
      content, mentionIds, ev.id)) return;
  } catch (e) { log("reminder error", String(e.message || e).slice(0, 160)); }

  if (isCommand && !agentOnly) {
    // Brick in private chat must omit --group (view/help only, per brick.md).
    const scope = type === "group" ? groupOpenid
      : (isBrick ? null : `c2c:${userId}`);
    const extra = [];
    // 主人身份透传核心: 谱面缓存删/换等主人限定操作靠 is_owner 判定
    if (userId === cfg.owner_openid) extra.push("--is-owner");
    if (isBrick && type === "group") {
      const tid = mentionIds[0];
      if (tid) extra.push("--target-id", tid, "--target-name",
        tid === cfg.owner_openid ? OWNER_NAME : (nameById.get(tid) || "群友"));
      if (prev && prev.uid !== userId) {
        extra.push("--prev-id", prev.uid, "--prev-name", prev.name);
      }
      // Official mute API exists but needs bot = group admin. Optimistic:
      // claim support unless this group recently failed, then correct
      // the wording if execution fails.
      if (Date.now() > (muteUnsupportedUntil.get(groupOpenid) || 0)) {
        extra.push("--mute-supported");
      }
    }
    const r = await callCore(content, name, userId, scope, extra);
    // Unknown slash command in a group without @: likely another
    // bot's command (e.g. /startgame@werewolfbot) — stay silent
    // instead of抢话 (upstream 2026-12-23). @/private still replies.
    if (type === "group" && !atBot && r.error
        && String(r.error).startsWith("没这个指令")) {
      log("unknown command silent", content.slice(0, 40));
      return;
    }
    if (type === "group" && r.action) {
      const ok = await executeMute(groupOpenid, r.action);
      if (ok && r.text) r.text = fixMuteWording(r.text);
      if (!ok && r.text) {
        r.text = appendSentence(r.text, "\n（禁言没执行成功：机器人可能还没拿到群管理员，或对方是群主/管理员，这次只记时长。）");
      }
    }
    try {
      if (r.image_path && existsSync(r.image_path)) {
        await sendImage(cfg, type, target, r.image_path, r.text || "", ev.id);
      } else if (r.text) {
        await sendText(cfg, type, target, r.text, ev.id);
      } else if (r.error) {
        await sendText(cfg, type, target, r.error, ev.id);
      }
      log("core reply", type, content.slice(0, 40));
    } catch (e) {
      log("core reply FAILED", type, String(e.message || e).slice(0, 200));
      enqueue({ type, event: "REPLY_FAILED", content, msg_id: ev.id,
        group_openid: groupOpenid, user_openid: userId, error: String(e.message || e),
        ts: new Date().toISOString() });
    }
    return;
  }

  if (type === "group") {
    // Buried-brick step check on ordinary group speech. With the
    // full-message scope enabled this sees every group message.
    try {
      const stepExtra = Date.now() > (muteUnsupportedUntil.get(groupOpenid) || 0)
        ? ["--mute-supported"] : [];
      const step = await callCore("__brick_step__", name, userId, groupOpenid, stepExtra);
      if (step.text) {
        if (step.action && !(await executeMute(groupOpenid, step.action))) {
          step.text = appendSentence(step.text, "\n（禁言没执行成功，这次只记时长。）");
        }
        await sendText(cfg, type, target, step.text, ev.id);
        log("brick step hit", groupOpenid);
        return;
      }
    } catch (e) { log("brick step error", String(e.message || e).slice(0, 120)); }
    // Full-message scope: ordinary chatter that does not @ the bot
    // is not ours to answer. Commands above already replied.
    if (!atBot) return;
  }

  // 引用注入: 把被引原文拼在本条问题前面，回复智能体先认引用再答；
  // 平台没给正文就明说看不到，不装懂 (upstream COMMON.md 口径)。
  const quote = extractQuote(ev);
  const agentContent = quote.has_quote
    ? (quote.quoted_text
      ? `[引用${quote.quoted_name ? " " + quote.quoted_name : ""}：${quote.quoted_text}]\n${content}`
      : `[引用了一条消息，但平台没给被引原文，看不到被引内容]\n${content}`)
    : content;
  enqueue({
    type, event: type === "group" ? "GROUP_AT_MESSAGE_CREATE" : "C2C_MESSAGE_CREATE",
    content: agentContent, attachments, msg_id: ev.id,
    has_quote: quote.has_quote, quoted_text: quote.quoted_text,
    quoted_name: quote.quoted_name, quoted_ref_idx: quote.quoted_ref_idx,
    group_openid: groupOpenid, user_openid: userId,
    author_name: author.username || "",
    ts: new Date().toISOString(),
  });
}

let session = { session_id: "", seq: null };
try { session = { ...session, ...JSON.parse(readFileSync(SESSION_F, "utf8")) }; } catch {}
function saveSession() {
  try { writeFileSync(SESSION_F, JSON.stringify(session), { mode: 0o600 }); } catch {}
}

async function connectOnce() {
  const gw = await api(cfg, "GET", "/gateway");
  const url = gw.url;
  if (!url) throw new Error(`gateway returned no url: ${JSON.stringify(gw).slice(0, 200)}`);
  log("connecting gateway"); // alive heartbeat logged by interval below
  const ws = new WebSocket(url);
  let heartbeat = null;
  let identified = false;

  await new Promise((resolve, reject) => {
    let lastMsg = Date.now();
    const watchdog = setInterval(() => {
      const limit = identified ? 100_000 : 20_000;
      if (Date.now() - lastMsg > limit) {
        clearInterval(watchdog);
        try { ws.close(); } catch {}
        fail(new Error(`websocket watchdog ${identified ? "silent" : "connect"} timeout`));
      }
    }, 5_000);
    const fail = (e) => { clearInterval(heartbeat); clearInterval(watchdog); reject(e); };
    ws.addEventListener("message", () => { lastMsg = Date.now(); });
    ws.addEventListener("error", () => fail(new Error("websocket error")));
    ws.addEventListener("close", (ev) => {
      clearInterval(heartbeat);
      if (ev.code === 4009 || ev.code === 4006 || ev.code === 4007) {
        session = { session_id: "", seq: null }; saveSession();
      }
      fail(new Error(`websocket closed ${ev.code}`));
    });
    ws.addEventListener("message", async (msg) => {
      let p;
      try { p = JSON.parse(msg.data); } catch { return; }
      if (typeof p.s === "number") { session.seq = p.s; }
      if (p.op === 10) { // Hello
        const interval = p.d?.heartbeat_interval || 30000;
        clearInterval(heartbeat);
        heartbeat = setInterval(() => {
          try { ws.send(JSON.stringify({ op: 1, d: session.seq })); } catch {}
        }, interval);
        const token = await accessToken(cfg);
        if (session.session_id) {
          ws.send(JSON.stringify({ op: 6, d: {
            token: `QQBot ${token}`, session_id: session.session_id, seq: session.seq } }));
          log("resume sent");
        } else {
          ws.send(JSON.stringify({ op: 2, d: {
            token: `QQBot ${token}`,
            intents: (1 << 25) | (1 << 12),
            shard: [0, 1],
            properties: { $os: "linux", $browser: "ruinyanbot", $device: "ruinyanbot" },
          } }));
          log("identify sent");
        }
      } else if (p.op === 0) { // Dispatch
        if (p.t === "READY") {
          botId = p.d?.user?.id || botId;
          session.session_id = p.d?.session_id || session.session_id;
          saveSession(); identified = true;
          log("READY, bot:", p.d?.user?.username || p.d?.user?.id || "?");
        } else if (p.t === "RESUMED") {
          identified = true; log("RESUMED");
        } else if (p.t === "GROUP_AT_MESSAGE_CREATE") {
          handleMessage("group", p.d || {}, true).catch((e) => log("handle error", String(e)));
        } else if (p.t === "GROUP_MESSAGE_CREATE") {
          // Full-message scope: bare commands work without @ or slash.
          handleMessage("group", p.d || {}, false).catch((e) => log("handle error", String(e)));
        } else if (p.t === "C2C_MESSAGE_CREATE") {
          handleMessage("c2c", p.d || {}).catch((e) => log("handle error", String(e)));
        } else if (p.t === "GROUP_BOT_PERMISSION_CHANGE" || p.t === "GROUP_MEMBER_ROLE_CHANGE") {
          // Admin may have just been granted: forget cached mute failure.
          if (p.d?.group_openid) muteUnsupportedUntil.delete(p.d.group_openid);
          else muteUnsupportedUntil.clear();
          log("event", p.t, "(mute cache cleared)");
        } else if (p.t) {
          log("event", p.t);
          if (["GROUP_ADD_ROBOT", "GROUP_DEL_ROBOT", "FRIEND_ADD", "FRIEND_DEL"].includes(p.t)) {
            enqueue({ type: "system", event: p.t, content: "",
              group_openid: p.d?.group_openid || "",
              user_openid: p.d?.openid || p.d?.user_openid || "",
              ts: new Date().toISOString() });
          }
        }
        saveSession();
      } else if (p.op === 7) { // Reconnect requested
        log("server asked reconnect");
        try { ws.close(); } catch {}
      } else if (p.op === 9) { // Invalid session
        log("invalid session, will re-identify");
        session = { session_id: "", seq: null }; saveSession();
        try { ws.close(); } catch {}
      }
    });
  });
  return identified;
}

async function check() {
  const me = await api(cfg, "GET", "/users/@me");
  const gw = await api(cfg, "GET", "/gateway");
  console.log(JSON.stringify({
    ok: true, bot_id: me.id, bot_username: me.username,
    gateway: gw.url ? "ok" : gw,
  }));
}

if (process.argv.includes("--check")) {
  check().catch((e) => { console.error("CHECK FAILED:", e.message); process.exit(1); });
} else {
  // Liveness heartbeat: hook restarts bridge if log goes stale >3min.
  // Must be registered before the infinite reconnect loop below.
  setInterval(() => log("alive"), 60_000);
  let backoff = 2000;
  for (;;) {
    try {
      await connectOnce();
      backoff = 2000;
    } catch (e) {
      log("disconnected:", String(e.message || e).slice(0, 200),
        `retry in ${Math.round(backoff / 1000)}s`);
      await new Promise((r) => setTimeout(r, backoff));
      backoff = Math.min(backoff * 2, 60_000);
    }
  }
}

