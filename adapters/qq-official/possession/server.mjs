// Possession backend: minimal OneBot v11 HTTP server for 锐喵CQ.
// Binds 127.0.0.1:5700 only; expose via tunnel.sh. Token in token.txt (0600).
import { createServer } from "node:http";
import { readFileSync, writeFileSync, existsSync, statSync, appendFileSync } from "node:fs";
import { createHash, timingSafeEqual } from "node:crypto";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
process.env.POSSESSION_SEND = "1"; // our sends are client-sent: no echo
const { loadConfig, sendText, sendMarkdown } = await import("../qq.mjs");

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..");
const cfg = loadConfig();
const TOKEN = readFileSync(join(HERE, "token.txt"), "utf8").trim();
const SELF_ID = 100000001, ADMIN_ID = 100000002;
const BOT_NAME = cfg.bot_name || "锐喵";

// ---- ID mapping (openid -> stable number, persisted 0600) ----
const MAPF = join(HERE, "idmap.json");
let idmap = existsSync(MAPF) ? JSON.parse(readFileSync(MAPF, "utf8")) : {};
const saveMap = () => writeFileSync(MAPF, JSON.stringify(idmap), { mode: 0o600 });
function numId(openid) {
  if (openid === cfg.owner_openid) return 100000003;
  if (!idmap[openid]) {
    const h = createHash("sha256").update(openid).digest();
    idmap[openid] = 200000000 + (h.readUInt32BE(0) % 700000000);
    saveMap();
  }
  return idmap[openid];
}
const openidOf = (id) => Number(id) === 100000003 ? cfg.owner_openid
  : Object.keys(idmap).find((k) => idmap[k] === Number(id));

// ---- known people/groups from recent.jsonl ----
function known() {
  const users = new Map(), groups = new Map();
  try {
    for (const line of readFileSync(join(ROOT, "recent.jsonl"), "utf8").split("\n")) {
      if (!line.trim()) continue;
      const r = JSON.parse(line);
      if (r.user_openid) users.set(r.user_openid, r.name || "群友");
      if (r.group_openid) groups.set(r.group_openid, groups.get(r.group_openid) || "QQ群");
    }
  } catch {}
  return { users, groups };
}

// ---- event stream: inbound recent.jsonl + outbound.jsonl, merged by ts ----
let offset = { recent: 0, outbound: 0 };
const STATEF = join(HERE, "state.json");
if (existsSync(STATEF)) offset = JSON.parse(readFileSync(STATEF, "utf8"));
const saveState = () => writeFileSync(STATEF, JSON.stringify(offset), { mode: 0o600 });
let msgSeq = Date.now() % 100000000;
const pendingAdmin = []; // virtual admin replies

function readNew(file, key) {
  const path = join(ROOT, file);
  if (!existsSync(path)) return [];
  const size = statSync(path).size;
  if (size < offset[key]) offset[key] = 0;
  if (size === offset[key]) return [];
  const buf = readFileSync(path).subarray(offset[key]);
  const text = buf.toString("utf8");
  const lastNl = text.lastIndexOf("\n");
  if (lastNl < 0) return [];
  offset[key] += Buffer.byteLength(text.slice(0, lastNl + 1));
  return text.slice(0, lastNl).split("\n").filter(Boolean)
    .map((l) => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean);
}

function toEvent(r, sent) {
  const isGroup = sent ? r.type === "group" : !!r.group_openid;
  const targetOpenid = sent ? r.target : r.user_openid;
  const ev = {
    time: Math.floor(Date.parse(r.ts) / 1000) || Math.floor(Date.now() / 1000),
    self_id: SELF_ID,
    post_type: sent ? "message_sent" : "message",
    message_type: isGroup ? "group" : "private",
    sub_type: isGroup ? "normal" : "friend",
    message_id: ++msgSeq,
    user_id: sent && isGroup ? SELF_ID : numId(targetOpenid),
    message: r.content || "", raw_message: r.content || "",
    font: 0,
    sender: sent
      ? { user_id: SELF_ID, nickname: BOT_NAME, card: BOT_NAME }
      : { user_id: numId(r.user_openid), nickname: r.name || "群友", card: r.name || "" },
  };
  if (isGroup) ev.group_id = numId(sent ? r.target : r.group_openid);
  if (sent && !isGroup) ev.target_id = numId(r.target);
  return ev;
}

function collectEvents() {
  let evs = [
    ...readNew("recent.jsonl", "recent").map((r) => toEvent(r, false)),
    ...readNew(join("possession", "outbound.jsonl"), "outbound").map((r) => toEvent(r, true)),
    ...pendingAdmin.splice(0),
  ].sort((a, b) => a.time - b.time);
  // Backlog truncation: >200 keep last 30 per conversation.
  if (evs.length > 200) {
    const byConv = new Map();
    for (const e of evs) {
      const k = e.message_type === "group" ? "g" + e.group_id : "p" + e.user_id;
      if (!byConv.has(k)) byConv.set(k, []);
      byConv.get(k).push(e);
    }
    evs = [...byConv.values()].flatMap((a) => a.slice(-30)).sort((a, b) => a.time - b.time);
  }
  saveState();
  return evs;
}

// ---- virtual admin contact ----
function adminReply(text) {
  pendingAdmin.push({
    time: Math.floor(Date.now() / 1000), self_id: SELF_ID,
    post_type: "message", message_type: "private", sub_type: "friend",
    message_id: ++msgSeq, user_id: ADMIN_ID,
    message: text, raw_message: text, font: 0,
    sender: { user_id: ADMIN_ID, nickname: BOT_NAME + "管理", card: "" },
  });
}
const MENU = `${BOT_NAME}管理 · 菜单（QQ）\n状态 — 桥与后端存活\n日志 — 最近日志（脱敏）\n菜单/帮助 — 本菜单`;
async function handleAdmin(text) {
  const t = text.trim();
  if (t === "状态") {
    let alive = "未知";
    try {
      const lines = readFileSync(join(ROOT, "service.log"), "utf8").trim().split("\n");
      alive = lines[lines.length - 1].slice(0, 120);
    } catch {}
    adminReply(`桥最近日志：${alive}\n后端：在线（127.0.0.1:5700）`);
  } else if (t.startsWith("日志")) {
    try {
      const lines = readFileSync(join(ROOT, "service.log"), "utf8").trim().split("\n").slice(-15)
        .map((l) => l.replace(/[A-F0-9]{32}/g, "***"));
      adminReply(lines.join("\n").slice(0, 1500));
    } catch { adminReply("日志读不到"); }
  } else adminReply(MENU);
}

// ---- CQ code conversion ----
const FACES = { 14: "😊", 21: "😍", 28: "😏", 32: "🤔", 49: "🥺", 66: "❤️", 74: "☀️", 75: "🌙", 76: "👍", 79: "🌹", 86: "😡", 96: "😱", 101: "😂", 106: "😭", 109: "😘", 111: "🥹", 114: "🏀", 118: "🤝", 120: "👊", 124: "👌", 129: "👋", 144: "🎉", 147: "🍉", 168: "💊", 171: "🍵", 173: "😴", 174: "🤮", 178: "😝", 182: "😄", 183: "😢", 185: "🐴", 187: "👻", 201: "👍", 202: "👎", 203: "❤️", 204: "💔", 212: "😑", 219: "😏", 222: "🥰", 227: "😋", 228: "😍", 231: "😴", 232: "😷", 234: "🤯", 240: "😺", 243: "😸", 246: "😹", 262: "🤔", 264: "😮‍💨", 266: "🫠", 277: "🐶", 281: "🫣", 282: "😭", 283: "😱", 284: "🥺", 285: "😲", 287: "😳", 289: "😏", 290: "😤", 293: "🤗", 294: "😷", 295: "🥴", 297: "😋", 298: "😚", 299: "😌", 300: "😛", 301: "😜", 302: "🤪", 303: "😝", 304: "🤑", 305: "🤠", 306: "😎", 307: "🤓", 308: "🧐", 309: "😕", 310: "🙁", 311: "☹️", 312: "😮", 313: "😯", 314: "😲", 315: "😳", 316: "🥺", 317: "😦", 318: "😧", 319: "😨", 320: "😰", 321: "😥", 322: "😢", 323: "😭", 324: "😱", 325: "😖", 326: "😣", 327: "😞", 328: "😓", 329: "😩", 330: "😫", 331: "🥱", 332: "😤", 333: "😡", 334: "😠", 335: "🤬", 336: "😈", 337: "👿", 338: "💀", 339: "☠️", 340: "💩", 341: "🤡", 342: "👹", 343: "👺", 344: "👻", 345: "👽", 346: "👾", 347: "🤖" };
function cqToText(msg, groupOpenid) {
  let text = typeof msg === "string" ? msg
    : (msg || []).map((s) => s.type === "text" ? s.data.text
      : s.type === "at" ? `[CQ:at,qq=${s.data.qq}]`
      : s.type === "face" ? `[CQ:face,id=${s.data.id}]`
      : `[${s.type}暂不支持]`).join("");
  let hasAt = false;
  text = text.replace(/\[CQ:at,qq=(\d+)\]/g, (_, id) => {
    const oid = openidOf(id);
    if (oid && groupOpenid) { hasAt = true; return `<qqbot-at-user id="${oid}" />`; }
    return "";
  });
  text = text.replace(/\[CQ:face,id=(\d+)\]/g, (_, id) => FACES[id] || "🙂");
  text = text.replace(/\[CQ:(\w+)[^\]]*\]/g, "[$1暂不支持]");
  return { text: text.trim(), hasAt };
}

// ---- HTTP ----
const ok = (data) => ({ status: "ok", retcode: 0, data });
const fail = (msg) => ({ status: "failed", retcode: 1400, data: null, message: msg, wording: msg });
function authed(req, params) {
  const given = (req.headers.authorization || "").replace(/^Bearer\s+/i, "")
    || params.access_token || "";
  const a = Buffer.from(given), b = Buffer.from(TOKEN);
  return a.length === b.length && timingSafeEqual(a, b);
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, "http://127.0.0.1");
  const action = url.pathname.replace(/^\//, "");
  let body = "";
  for await (const chunk of req) { body += chunk; if (body.length > 65536) break; }
  let params = Object.fromEntries(url.searchParams);
  try { Object.assign(params, JSON.parse(body || "{}")); }
  catch { Object.assign(params, Object.fromEntries(new URLSearchParams(body))); }
  const send = (obj, code = 200) => {
    const s = JSON.stringify(obj);
    res.writeHead(code, { "Content-Type": "application/json" });
    res.end(s);
  };
  console.log("req", req.method, action, "params:", Object.keys(params).join(","),
    "authhdr:", req.headers.authorization ? "yes" : "no",
    "tokenlen:", String(params.access_token || "").length);
  if (!authed(req, params)) return send(fail("unauthorized"), 401);
  try {
    switch (action) {
      case "get_updates": {
        const timeout = Math.min(Number(params.timeout || 30), 55);
        const limit = Math.min(Number(params.limit || 100), 200);
        const deadline = Date.now() + timeout * 1000;
        let evs = collectEvents();
        while (!evs.length && Date.now() < deadline) {
          await new Promise((r) => setTimeout(r, 1000));
          evs = collectEvents();
        }
        return send(ok(evs.slice(0, limit)));
      }
      case "send_group_msg": case "send_private_msg": case "send_msg": {
        const isGroup = action === "send_group_msg"
          || (action === "send_msg" && params.message_type === "group");
        const targetId = Number(isGroup ? params.group_id : params.user_id);
        if (!isGroup && targetId === ADMIN_ID) {
          await handleAdmin(cqToText(params.message).text);
          return send(ok({ message_id: ++msgSeq }));
        }
        const oid = openidOf(targetId);
        if (!oid) return send(fail("未知会话"));
        const { text, hasAt } = cqToText(params.message, isGroup ? oid : null);
        if (!text) return send(fail("空消息"));
        if (hasAt) await sendMarkdown(cfg, "group", oid, text);
        else await sendText(cfg, isGroup ? "group" : "c2c", oid, text);
        // mark owner-sent in context ring
        appendFileSync(join(ROOT, "recent.jsonl"), JSON.stringify({
          ts: new Date().toISOString(), group_openid: isGroup ? oid : "",
          user_openid: "possession-owner", name: BOT_NAME + "(主人代发)",
          content: text, at_bot: false, msg_id: "" }) + "\n", { mode: 0o600 });
        offset.recent = statSync(join(ROOT, "recent.jsonl")).size; saveState();
        return send(ok({ message_id: ++msgSeq }));
      }
      case "get_login_info": return send(ok({ user_id: SELF_ID, nickname: BOT_NAME }));
      case "get_status": return send(ok({ online: true, good: true }));
      case "get_version_info":
        return send(ok({ app_name: "ruinyan-possession", app_version: "0.1.0", protocol_version: "v11" }));
      case "get_friend_list": {
        const { users } = known();
        const list = [{ user_id: ADMIN_ID, nickname: BOT_NAME + "管理", remark: "" }];
        for (const [oid, name] of users) list.push({ user_id: numId(oid), nickname: name, remark: "" });
        return send(ok(list));
      }
      case "get_group_list": {
        const { groups } = known();
        return send(ok([...groups.keys()].map((g) => ({
          group_id: numId(g), group_name: "QQ群", member_count: 0, max_member_count: 0 }))));
      }
      case "get_group_info":
        return send(ok({ group_id: Number(params.group_id), group_name: "QQ群", member_count: 0, max_member_count: 0 }));
      case "get_group_member_list": {
        const { users } = known();
        return send(ok([...users.entries()].map(([oid, name]) => ({
          group_id: Number(params.group_id), user_id: numId(oid),
          nickname: name, card: name, role: "member" }))));
      }
      case "get_group_member_info": case "get_stranger_info": {
        const id = Number(params.user_id);
        const { users } = known();
        const oid = openidOf(id);
        const nickname = id === ADMIN_ID ? BOT_NAME + "管理"
          : id === SELF_ID ? BOT_NAME : (users.get(oid) || "群友");
        return send(ok({ user_id: id, nickname, card: nickname, sex: "unknown", age: 0, role: "member" }));
      }
      case "get_msg": return send(fail("不支持查历史消息"));
      case "get_avatar": {
        // Placeholder: 1x1 PNG. Real avatars unavailable via official API.
        const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64");
        res.writeHead(200, { "Content-Type": "image/png" });
        return res.end(png);
      }
      default: return send(fail("unknown action: " + action), 404);
    }
  } catch (e) { return send(fail(String(e.message || e).slice(0, 200))); }
});
server.listen(5700, "127.0.0.1", () => console.log("possession backend on 127.0.0.1:5700"));
