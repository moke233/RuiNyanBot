#!/usr/bin/env node
// Minimal go-cqhttp-compatible HTTP API (OneBot v11 subset) gateway for
// the owner's own client （锐喵CQ possession). No dependencies.
// Multi-platform (2026-12-22): QQ events come from onebot_events.jsonl
// (qq.mjs); TG/DC events are synthesized here from each bridge's
// data/chatlog.jsonl. Platform mode (qq/tg/dc/合并/qq+dc...) lives in
// data/onebot_platform_mode.json, shared with possession.py; default qq.
// Disabled platforms keep accumulating in their chatlog; on re-enable the
// catch-up is trimmed to the most recent 30 events per conversation.
// Sends route by numeric-id registry: QQ direct API, DC via
// discord.mjs send-channel/send-dm, TG via telegram.py send-chat; only
// approved groups/channels, private only the owner. ONEBOT_SEND_DRY_RUN=1
// validates routing without sending (isolated tests).
//
// Inbound events are produced by qq.mjs into data/onebot_events.jsonl and
// served here via long-polling /get_updates (go-cqhttp extension).
// Outbound sends map numeric ids back to openids via data/onebot_idmap.json
// and call the official QQ Bot API directly.
//
// Security: binds 127.0.0.1 only. Every request needs the access token from
// data/onebot_token.txt (generated 0600 on first run), via
// "Authorization: Bearer <token>" or ?access_token=<token>.
// Private sends are restricted to the bound owner / users who have C2C'd
// the bot; group sends to owner-approved groups only. To expose this beyond
// localhost, put a tunnel/reverse proxy in front — do not bind 0.0.0.0.
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import { spawn, spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const DATA = process.env.QQ_DATA_DIR || path.join(ROOT, "..", "..", "data");
const CRED = path.join(DATA, "credentials.json");
const STATE = path.join(DATA, "state.json");
const ALLOW = path.join(DATA, "allow.json");
const CHATLOG = path.join(DATA, "chatlog.jsonl");
const EVENTS = path.join(DATA, "onebot_events.jsonl");
const IDMAP = path.join(DATA, "onebot_idmap.json");
const OFFSET_FILE = path.join(DATA, "onebot_offset.json");
const TOKEN_FILE = path.join(DATA, "onebot_token.txt");
const PROFILES = path.join(DATA, "onebot_profiles.json");
const SENT_MESSAGES = path.join(DATA, "sent_messages.jsonl");
// Bot's own avatar (锐喵 character art the owner provided); served by
// /get_avatar for self_id. Falls back to a generated initial avatar.
const SELF_AVATAR_CANDIDATES = [
  process.env.ONEBOT_SELF_AVATAR,
  path.join(DATA, "menu", "ruimiao-menu.png"),
].filter(Boolean);
// Known display names for seeding profiles before any inbound event.
// The official API exposes neither group names nor nicknames up front, so:
// owner nickname defaults to 主人 (owner's QQ nickname, ONEBOT_OWNER_NAME
// overrides); when exactly one group is approved its known name is used
// (ONEBOT_GROUP_NAME overrides), otherwise a 群<id> placeholder. Real
// sender nicknames from inbound events overwrite these seeds.
const OWNER_NAME = process.env.ONEBOT_OWNER_NAME || "主人";  // 部署方改自己的昵称
const KNOWN_GROUP_NAME = process.env.ONEBOT_GROUP_NAME || "示例群";  // 部署方改自己的群名
const HOST = "127.0.0.1";
const PORT = Number(process.env.ONEBOT_PORT) || 5700;
const NICKNAME = process.env.ONEBOT_NICKNAME || "锐喵";
// Virtual admin contact (2026-12-20): a fake friend in the client list.
// Messages sent to it are intercepted locally as owner admin commands
// (whitelist only, never arbitrary shell) and answered by injecting a
// private message event from this contact. ID 10000 is reserved: hash
// mappings live in 1..0x7fffffff but in practice are large; assign()
// below and qq.mjs numericIdFor() both skip this id so it cannot collide
// with a mapped user/group or the bot self_id (10-digit app_id).
const ADMIN_ID = 10000;
const ADMIN_NAME = process.env.ONEBOT_ADMIN_NAME || "锐喵管理";
const ADMIN_LOG = path.join(DATA, "onebot_admin.log");
const ADMIN_DRY_RUN = process.env.ONEBOT_ADMIN_DRY_RUN === "1";
// Multi-platform possession. TG/DC bridge dirs default to siblings of
// the repo root; point ONEBOT_DC_DIR / ONEBOT_TG_DIR at your own bridge
// checkouts (each holding data/allow.json, data/chatlog.jsonl and the
// send entry: discord.mjs / telegram.py). Env overrides also serve
// isolated dry-run tests with fixture dirs.
const DC_DIR = process.env.ONEBOT_DC_DIR || path.join(ROOT, "..", "..", "..", "discord-bridge");
const TG_DIR = process.env.ONEBOT_TG_DIR || path.join(ROOT, "..", "..", "..", "telegram-bridge");
const PLATFORM_MODE_FILE = path.join(DATA, "onebot_platform_mode.json");
const PLATFORM_SESSION_FILE = path.join(DATA, "onebot_platform_session.json");
const PLATFORM_IDMAP = path.join(DATA, "onebot_platform_idmap.json");
const PLATFORM_NAMES = path.join(DATA, "onebot_platform_names.json");
const ADMIN_EVENTS = path.join(DATA, "onebot_admin_events.jsonl");
const SEND_DRY_RUN = process.env.ONEBOT_SEND_DRY_RUN === "1";
const PLATFORMS = ["qq", "tg", "dc"];
const PLATFORM_LABEL = { qq: "QQ", tg: "TG", dc: "DC" };
// TG/DC numeric ids live in high segments still inside signed int32
// (the client may not handle >2^31). QQ legacy hash ids scatter
// over 1..2^31-1, so the segment is a routing hint only: the persisted
// registry is authoritative and assignment checks every taken id.
// qq.mjs numericIdFor() and seedIdmap() below skip >= TG base for new
// QQ ids so the segments stay clean going forward.
const SEGMENT = {
  tg: { base: 2050000000, span: 0x1000000 },
  dc: { base: 2100000000, span: 0x1000000 },
};

const now = () => Math.floor(Date.now() / 1000);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function ensureData() {
  fs.mkdirSync(DATA, { recursive: true, mode: 0o700 });
}
function readJson(file, dflt = null) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return dflt;
  }
}
function writeJson(file, obj) {
  ensureData();
  const tmp = file + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(obj), { mode: 0o600 });
  fs.renameSync(tmp, file);
}

function loadToken() {
  ensureData();
  try {
    const t = fs.readFileSync(TOKEN_FILE, "utf8").trim();
    if (t) {
      try {
        fs.chmodSync(TOKEN_FILE, 0o600);
      } catch {}
      return t;
    }
  } catch {}
  const t = crypto.randomBytes(24).toString("hex");
  fs.writeFileSync(TOKEN_FILE, t + "\n", { mode: 0o600 });
  return t;
}
const ACCESS_TOKEN = loadToken();

function tokenOk(given) {
  if (!given || typeof given !== "string") return false;
  const a = Buffer.from(given);
  const b = Buffer.from(ACCESS_TOKEN);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// ------------------------------------------------------------ QQ API send

let tokenCache = { value: null, exp: 0 };
async function accessToken() {
  if (tokenCache.value && tokenCache.exp > now() + 60) return tokenCache.value;
  const cred = readJson(CRED);
  if (!cred) throw new Error("not_bound");
  const res = await fetch("https://bots.qq.com/app/getAppAccessToken", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ appId: cred.app_id, clientSecret: cred.app_secret }),
    signal: AbortSignal.timeout(12000),
  });
  const json = await res.json().catch(() => ({}));
  if (!json.access_token) throw new Error(`token failed HTTP ${res.status}`);
  tokenCache = { value: json.access_token, exp: now() + (Number(json.expires_in) || 7200) };
  return tokenCache.value;
}

async function qqSend(pathname, content) {
  const token = await accessToken();
  const base = readJson(STATE, {}).api_base || "https://api.sgroup.qq.com";
  const res = await fetch(base + pathname, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `QQBot ${token}` },
    body: JSON.stringify(/<qqbot-at-(user|everyone)\b/.test(content)
      ? { msg_type: 2, markdown: { content } }
      : { content, msg_type: 0 }),
    signal: AbortSignal.timeout(30000),
  });
  const json = await res.json().catch(() => ({}));
  if (res.status >= 400 || (json.code && json.code !== 0)) {
    const err = new Error(json.message || `HTTP ${res.status}`);
    err.qqCode = json.code ?? null;
    throw err;
  }
  return json;
}

// ------------------------------------------------------------ id mapping

// Pre-seed mappings for the owner and approved groups so the client can
// send before those peers' next inbound message creates the mapping.
function seedIdmap() {
  const allow = readJson(ALLOW, {});
  const idmap = readJson(IDMAP, { users: {}, groups: {}, seen_msg_ids: [] });
  idmap.users = idmap.users || {};
  idmap.groups = idmap.groups || {};
  idmap.seen_msg_ids = Array.isArray(idmap.seen_msg_ids) ? idmap.seen_msg_ids : [];
  const assign = (table, openid, extra = {}) => {
    if (!openid) return;
    if (table[openid] && Number.isInteger(table[openid].id)) {
      Object.assign(table[openid], extra);
      return;
    }
    const taken = new Set(Object.values(table).map((v) => v && v.id));
    taken.add(ADMIN_ID); // reserved for the virtual admin contact
    let id =
      parseInt(crypto.createHash("sha256").update(String(openid)).digest("hex").slice(0, 8), 16) &
      0x7fffffff;
    if (!id || id >= SEGMENT.tg.base) id = (id % (SEGMENT.tg.base - 1)) + 1;
    while (taken.has(id)) id = id >= SEGMENT.tg.base - 1 ? 1 : id + 1;
    table[openid] = { ...(table[openid] || {}), id, ...extra };
  };
  for (const openid of allow.owner_openids || []) assign(idmap.users, openid, { c2c: true });
  for (const g of allow.approved_groups || []) assign(idmap.groups, g);
  writeJson(IDMAP, idmap);
}
seedIdmap();

function reverseLookup(kind, numericId) {
  const idmap = readJson(IDMAP, { users: {}, groups: {} });
  const table = kind === "group" ? idmap.groups || {} : idmap.users || {};
  for (const [openid, v] of Object.entries(table)) {
    if (v && v.id === numericId) return { openid, meta: v };
  }
  return null;
}


// ------------------------------------------------------------ profiles

function loadProfiles() {
  const p = readJson(PROFILES, null);
  if (p && typeof p === "object") {
    p.users = p.users || {};
    p.groups = p.groups || {};
    return p;
  }
  return { users: {}, groups: {} };
}

// Seed owner + approved groups (and backfill from past events) so the
// client's friend/group lists are non-empty before the next message.
function seedProfiles() {
  const allow = readJson(ALLOW, {});
  const idmap = readJson(IDMAP, { users: {}, groups: {} });
  const profiles = loadProfiles();
  const t = now();
  // Virtual admin contact: always in the friend list.
  profiles.users[ADMIN_ID] = {
    ...(profiles.users[ADMIN_ID] || {}),
    nickname: ADMIN_NAME,
    name_source: "virtual-admin",
    friend: true,
    last_seen: profiles.users[ADMIN_ID]?.last_seen || t,
  };
  for (const openid of allow.owner_openids || []) {
    const id = idmap.users?.[openid]?.id;
    if (!id) continue;
    const u = profiles.users[id] || {};
    profiles.users[id] = {
      ...u,
      nickname: u.nickname || OWNER_NAME,
      name_source: u.name_source || "seed-owner-default",
      friend: true,
      last_seen: u.last_seen || t,
    };
  }
  const approved = allow.approved_groups || [];
  for (const openid of approved) {
    const id = idmap.groups?.[openid]?.id;
    if (!id) continue;
    const g = profiles.groups[id] || {};
    const seeded = approved.length === 1;
    profiles.groups[id] = {
      ...g,
      name: g.name && g.name_source !== "placeholder" ? g.name : seeded ? KNOWN_GROUP_NAME : g.name || `群${id}`,
      name_source: g.name_source && g.name_source !== "placeholder" ? g.name_source : seeded ? "seed-known-single-approved-group" : "placeholder",
      members: g.members || {},
      last_seen: g.last_seen || t,
    };
  }
  // Backfill users/members from already-recorded events (sender nicknames).
  try {
    for (const line of fs.readFileSync(EVENTS, "utf8").split("\n")) {
      if (!line.trim()) continue;
      let ev;
      try { ev = JSON.parse(line); } catch { continue; }
      const uid = ev.user_id;
      if (!uid) continue;
      const nick = ev.sender?.nickname || "";
      const u = profiles.users[uid] || {};
      profiles.users[uid] = {
        ...u,
        nickname: nick || u.nickname || `QQ用户${uid}`,
        ...(ev.message_type === "private" ? { friend: true } : {}),
        last_seen: Math.max(u.last_seen || 0, ev.time || 0),
      };
      if (ev.message_type === "group" && ev.group_id) {
        const g = profiles.groups[ev.group_id] || { name: ev.group_name || `群${ev.group_id}`, members: {} };
        g.members = g.members || {};
        const m = g.members[uid] || {};
        g.members[uid] = {
          ...m,
          nickname: nick || m.nickname || profiles.users[uid].nickname,
          card: ev.sender?.card || nick || m.card || "",
          role: ev.sender?.role || m.role || "member",
          last_seen: Math.max(m.last_seen || 0, ev.time || 0),
        };
        if (ev.group_name && (!g.name || g.name_source === "placeholder")) g.name = ev.group_name;
        g.last_seen = Math.max(g.last_seen || 0, ev.time || 0);
        profiles.groups[ev.group_id] = g;
      }
    }
  } catch {}
  writeJson(PROFILES, profiles);
}
seedProfiles();
seedPlatform("tg");
seedPlatform("dc");

function profileUser(id) {
  return loadProfiles().users[id] || null;
}
function profileGroup(id) {
  return loadProfiles().groups[id] || null;
}
function memberInfo(groupId, userId, m) {
  return {
    group_id: groupId,
    user_id: userId,
    nickname: m.nickname || `QQ用户${userId}`,
    card: m.card || "",
    sex: "unknown",
    age: 0,
    area: "",
    join_time: 0,
    last_sent_time: m.last_seen || 0,
    level: "",
    role: m.role || "member",
    unfriendly: false,
    title: "",
    title_expire_time: 0,
    card_changeable: false,
  };
}

// ------------------------------------------------------------ avatars
// Numeric ids here are hash mappings, NOT real QQ numbers, so the usual
// q1.qlogo.cn/g?b=qq&nk=<id> avatar URL would show a stranger's avatar.
// /get_avatar serves a locally generated initial-letter PNG instead
// (bot self_id gets the real 锐喵 artwork when present).

const AVATAR_COLORS = [
  [0x5b, 0x8d, 0xef], [0xef, 0x7d, 0x5b], [0x3f, 0xb8, 0x7f], [0x9b, 0x6d, 0xd6],
  [0xe0, 0x5a, 0x8a], [0x2f, 0xa8, 0xa0], [0xd9, 0x8a, 0x2b], [0x6b, 0x7f, 0xd9],
];

function initialAvatarPng(name, numericId, size) {
  const label = [...String(name || "?").trim()][0] || "?";
  const [r, g, b] = AVATAR_COLORS[Math.abs(numericId) % AVATAR_COLORS.length];
  // PIL renders the CJK initial properly; fall back to a plain colour
  // block PNG (pure Node, below) if python3/PIL is unavailable.
  const script = `
import sys, io
from PIL import Image, ImageDraw, ImageFont
label, size = sys.argv[1], int(sys.argv[2])
r, g, b = int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
img = Image.new("RGB", (size, size), (r, g, b))
d = ImageDraw.Draw(img)
font = None
for path in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
    try:
        font = ImageFont.truetype(path, int(size * 0.52)); break
    except Exception:
        pass
if font is None:
    font = ImageFont.load_default()
box = d.textbbox((0, 0), label, font=font)
d.text(((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1]),
       label, font=font, fill=(255, 255, 255))
buf = io.BytesIO(); img.save(buf, "PNG"); sys.stdout.buffer.write(buf.getvalue())
`;
  try {
    const out = spawnSync("python3", ["-c", script, label, String(size), String(r), String(g), String(b)],
      { maxBuffer: 4 * 1024 * 1024, timeout: 10000 });
    if (out.status === 0 && out.stdout?.length > 8) return out.stdout;
  } catch {}
  return solidPng(size, r, g, b);
}

// Minimal PNG encoder (solid colour) as avatar fallback.
function solidPng(size, r, g, b) {
  const crcTable = [];
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    crcTable[n] = c >>> 0;
  }
  const crc32 = (buf) => {
    let c = 0xffffffff;
    for (const byte of buf) c = crcTable[(c ^ byte) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body));
    return Buffer.concat([len, body, crc]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0); ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; ihdr[9] = 2; // 8-bit RGB
  const row = Buffer.alloc(1 + size * 3);
  for (let x = 0; x < size; x++) { row[1 + x * 3] = r; row[2 + x * 3] = g; row[3 + x * 3] = b; }
  const raw = Buffer.concat(Array.from({ length: size }, () => row));
  // zlib stored (uncompressed) blocks
  const blocks = [];
  for (let off = 0; off < raw.length; off += 65535) {
    const part = raw.subarray(off, off + 65535);
    const head = Buffer.alloc(5);
    head[0] = off + part.length >= raw.length ? 1 : 0;
    head.writeUInt16LE(part.length, 1);
    head.writeUInt16LE(0xffff - part.length, 3);
    blocks.push(head, part);
  }
  let a = 1, bb = 0;
  for (const byte of raw) { a = (a + byte) % 65521; bb = (bb + a) % 65521; }
  const adlerBuf = Buffer.alloc(4); adlerBuf.writeUInt32BE(((bb << 16) | a) >>> 0);
  const idat = Buffer.concat([Buffer.from([0x78, 0x01]), ...blocks, adlerBuf]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr), chunk("IDAT", idat), chunk("IEND", Buffer.alloc(0)),
  ]);
}

function sendPng(res, buf) {
  res.writeHead(200, { "Content-Type": "image/png", "Content-Length": buf.length, "Cache-Control": "max-age=86400" });
  res.end(buf);
}

// ------------------------------------------------------------ message text

function cqUnescape(s) {
  return String(s)
    .replace(/&#91;/g, "[")
    .replace(/&#93;/g, "]")
    .replace(/&#44;/g, ",")
    .replace(/&amp;/g, "&");
}

// Classic QQ face id -> Unicode emoji. The official bot API has no face
// segment, so [CQ:face,id=N] from 锐喵CQ becomes the closest
// emoji instead of a "[face暂不支持]" placeholder in the group.
const QQ_FACE_EMOJI = {
  0: "🙂", 1: "😕", 2: "😍", 3: "😳", 4: "😎", 5: "😢", 6: "😊",
  7: "🤐", 8: "😴", 9: "😭", 10: "😅", 11: "😡", 12: "😜", 13: "😁",
  14: "😮", 15: "😞", 16: "🆒", 17: "😰", 18: "😱", 19: "🤮", 20: "🤭",
  21: "🥰", 22: "🙄", 23: "😤", 24: "🤤", 25: "🥱", 26: "😨", 27: "😓",
  28: "😄", 29: "🪖", 30: "💪", 31: "🤬", 32: "❓", 33: "🤫", 34: "😵",
  35: "😖", 36: "😩", 37: "💀", 38: "🔨", 39: "👋", 40: "😅", 41: "👃",
  42: "👏", 43: "😳", 44: "😏", 45: "😤", 46: "😤", 47: "🥱", 48: "👎",
  49: "🥺", 50: "😢", 51: "😈", 52: "😘", 53: "😱", 54: "🥺", 55: "🔪",
  56: "🍉", 57: "🍺", 58: "🏀", 59: "🏓", 60: "☕", 61: "🍚", 62: "🐷",
  63: "🌹", 64: "🥀", 65: "💋", 66: "❤️", 67: "💔", 68: "🎂", 69: "⚡",
  70: "💣", 71: "🔪", 72: "⚽", 73: "🐞", 74: "💩", 75: "🌙", 76: "☀️",
  77: "🎁", 78: "🤗", 79: "👍", 80: "👎", 81: "🤝", 82: "✌️", 83: "🙏",
  84: "🫰", 85: "✊", 86: "👎", 87: "🫶", 88: "🙅", 89: "👌", 90: "💕",
  91: "😘", 92: "🤸", 93: "🥶", 94: "😡", 95: "🔄", 96: "🙇", 97: "↩️",
  98: "🪢", 99: "👋", 100: "🤩", 101: "🕺", 102: "💋", 103: "☯️", 104: "☯️",
};

function faceText(id) {
  try { fs.appendFileSync(path.join(DATA, "onebot_face.log"), `${new Date().toISOString()} face id=${id}\n`); } catch {}
  return QQ_FACE_EMOJI[Number(id)] || "🙂";
}

// Convert an OneBot message (CQ string or segment array) to plain text the
// official API accepts. at-segments become <qqbot-at-user> mentions
// (markdown, group only renders that form) when the
// numeric id is known; face segments become Unicode emoji; other segment
// types (image/record/...) are dropped with a placeholder so the sender
// notices they did not go through.
function messageToText(message, autoEscape, platform = "qq") {
  if (Array.isArray(message)) {
    let out = "";
    for (const seg of message) {
      const type = seg?.type;
      const data = seg?.data || {};
      if (type === "text") out += String(data.text || "");
      else if (type === "at") out += atText(data.qq, platform);
      else if (type === "face") out += faceText(data.id);
      else if (type) out += `[${type}暂不支持]`;
    }
    return out.trim();
  }
  const raw = String(message ?? "");
  if (autoEscape) return raw.trim();
  let out = "";
  let last = 0;
  const re = /\[CQ:([a-zA-Z0-9_-]+)((?:,[^\]]*)?)\]/g;
  let m;
  while ((m = re.exec(raw))) {
    out += cqUnescape(raw.slice(last, m.index));
    const type = m[1];
    const params = {};
    for (const pair of (m[2] || "").split(",").filter(Boolean)) {
      const i = pair.indexOf("=");
      if (i > 0) params[pair.slice(0, i)] = cqUnescape(pair.slice(i + 1));
    }
    if (type === "at") out += atText(params.qq, platform);
    else if (type === "face") out += faceText(params.id);
    else out += `[${type}暂不支持]`;
    last = m.index + m[0].length;
  }
  out += cqUnescape(raw.slice(last));
  return out.trim();
}

function atText(qq, platform = "qq") {
  if (String(qq) === "all") {
    return platform === "qq" ? "<qqbot-at-everyone /> " : "@everyone ";
  }
  const numericId = Number(qq);
  if (platform === "dc" || platform === "tg") {
    // Real platform ids are only known for the owner and recent
    // speakers (chatlog sender_uid is a hash). Known DC id -> <@id>
    // (send-channel keeps allowed_mentions parse:[] so it renders
    // without pinging); known TG username -> @username. Otherwise an
    // honest plain-text @nickname placeholder, never a fabricated id.
    const hit = findPlatformEntry(platform, "user", numericId);
    if (platform === "dc" && hit?.meta.raw_id) return `<@${hit.meta.raw_id}> `;
    if (platform === "tg" && hit?.meta.username) return `@${hit.meta.username} `;
    return `@${hit?.meta.nickname || qq} `;
  }
  const hit = reverseLookup("user", numericId);
  return hit ? `<qqbot-at-user id="${hit.openid}" /> ` : `@${qq} `;
}

function cqEscape(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/\[/g, "&#91;")
    .replace(/\]/g, "&#93;");
}

// ------------------------------------------------------------ platform mode
// Mode state shared with possession.py (QQ private /夺舍 submenu) and the
// virtual admin contact: {mode, platforms, updated_at, updated_by} in
// onebot_platform_mode.json (0600). Default qq. The gateway re-reads it
// on every poll/send, so switching is hot, no restart.

function parsePlatformMode(raw) {
  const s = String(raw || "").trim().toLowerCase().replace(/\s+/g, "");
  if (["合并", "全部", "all", "qq+tg+dc"].includes(s)) return PLATFORMS.slice();
  const parts = s.split("+").filter(Boolean);
  if (!parts.length || parts.some((p) => !PLATFORMS.includes(p))) return null;
  return PLATFORMS.filter((p) => parts.includes(p));
}
function modeKey(platforms) {
  return platforms.length === 3 ? "all" : platforms.join("+");
}
function modeLabel(platforms) {
  return platforms.length === 3
    ? "合并"
    : platforms.map((p) => PLATFORM_LABEL[p]).join("+");
}
// 默认平台 (永久, 仅「默认 dc」类指令改) 与本次临时平台分离
// (2026-12-22): 发平台名只切本次隧道会话, 关隧道/单次到期后
// 回默认; /夺舍 开 永远按默认开.
function loadDefaultPlatformMode() {
  const d = readJson(PLATFORM_MODE_FILE, {});
  const raw = Array.isArray(d.platforms) ? d.platforms.join("+") : d.mode;
  return parsePlatformMode(raw) || ["qq"];
}
function savePlatformMode(platforms, by) {
  writeJson(PLATFORM_MODE_FILE, {
    mode: modeKey(platforms),
    platforms,
    updated_at: now(),
    updated_by: by || "",
  });
}
function loadSessionPlatform() {
  const d = readJson(PLATFORM_SESSION_FILE, {});
  const raw = Array.isArray(d.platforms) ? d.platforms.join("+") : d.mode;
  const platforms = parsePlatformMode(raw);
  if (!platforms) return null;
  const st = readJson(path.join(DATA, "onebot_tunnel_mode.json"), {});
  if (!st || !["single", "continuous"].includes(st.mode)) return null;
  if (d.expires_at && now() > d.expires_at) return null;
  return platforms;
}
function saveSessionPlatform(platforms, by) {
  const st = readJson(path.join(DATA, "onebot_tunnel_mode.json"), {});
  const d = {
    mode: modeKey(platforms), platforms,
    updated_at: now(), updated_by: by || "",
  };
  if (st.mode === "single" && st.expires_at) d.expires_at = st.expires_at;
  writeJson(PLATFORM_SESSION_FILE, d);
}
function clearSessionPlatform() {
  try { fs.unlinkSync(PLATFORM_SESSION_FILE); } catch {}
}
function loadPlatformMode() {
  return loadSessionPlatform() || loadDefaultPlatformMode();
}
function platformStatusText() {
  const sess = loadSessionPlatform();
  const def = loadDefaultPlatformMode();
  return sess
    ? `本次 ${modeLabel(sess)}（临时，关隧道后回默认 ${modeLabel(def)}）`
    : `${modeLabel(def)}（默认）`;
}

// ------------------------------------------------------------ TG/DC registry
// Numeric-id registry for TG/DC in onebot_platform_idmap.json (0600):
// {tg:{users:{<sender_uid hash>:{id,nickname,raw_id?,username?,friend?,
// owner?}}, groups:{<chat_id>:{id,name,members}}}, dc:{...}}.
// raw_id (real platform id) is learned only from allow/credentials owner
// fields and each bridge's recent_speakers.json; chatlog sender_uid is a
// one-way hash. Raw ids never leave this machine except as a DC <@id>
// mention inside a message the owner themselves sends.

function loadPlatformIdmap() {
  const d = readJson(PLATFORM_IDMAP, {});
  for (const p of ["tg", "dc"]) {
    d[p] = d[p] && typeof d[p] === "object" ? d[p] : {};
    d[p].users = d[p].users || {};
    d[p].groups = d[p].groups || {};
  }
  return d;
}
function savePlatformIdmap(reg) {
  const { _dirty, ...clean } = reg;
  writeJson(PLATFORM_IDMAP, clean);
}
function takenIds(reg) {
  const taken = new Set([ADMIN_ID, selfId()]);
  const qq = readJson(IDMAP, { users: {}, groups: {} });
  for (const table of [qq.users || {}, qq.groups || {}]) {
    for (const v of Object.values(table)) if (v && v.id) taken.add(v.id);
  }
  for (const p of ["tg", "dc"]) {
    for (const table of [reg[p].users, reg[p].groups]) {
      for (const v of Object.values(table)) if (v && v.id) taken.add(v.id);
    }
  }
  return taken;
}
function assignPlatformId(reg, platform, kind, key, extra = {}) {
  const table = kind === "group" ? reg[platform].groups : reg[platform].users;
  const k = String(key);
  const existing = table[k];
  if (existing && Number.isInteger(existing.id)) {
    for (const [f, v] of Object.entries(extra)) {
      if (v !== undefined && v !== null && v !== "" && existing[f] !== v) {
        existing[f] = v;
        reg._dirty = true;
      }
    }
    return existing.id;
  }
  const seg = SEGMENT[platform];
  const taken = takenIds(reg);
  let off =
    parseInt(
      crypto.createHash("sha256").update(`${platform}:${kind}:${k}`).digest("hex").slice(0, 8),
      16
    ) &
    (seg.span - 1);
  while (taken.has(seg.base + off)) off = (off + 1) & (seg.span - 1);
  table[k] = { ...(existing || {}), id: seg.base + off, ...extra };
  reg._dirty = true;
  return table[k].id;
}
function findPlatformEntry(platform, kind, numericId) {
  const reg = loadPlatformIdmap();
  const table = kind === "group" ? reg[platform].groups : reg[platform].users;
  for (const [key, meta] of Object.entries(table)) {
    if (meta && meta.id === numericId) return { key, meta };
  }
  return null;
}
// Which platform owns this numeric id? Registry first (authoritative),
// QQ idmap last. Returns "qq"|"tg"|"dc"|null.
function platformOfId(numericId, kind) {
  for (const p of ["tg", "dc"]) {
    if (findPlatformEntry(p, kind, numericId)) return p;
  }
  if (reverseLookup(kind, numericId)) return "qq";
  return null;
}

function dcAllow() {
  return readJson(path.join(DC_DIR, "data", "allow.json"), {});
}
function tgAllow() {
  return readJson(path.join(TG_DIR, "data", "allow.json"), {});
}
function dcOwnerId() {
  const v = dcAllow().owner_id;
  return v === undefined || v === null ? null : String(v);
}
function tgOwnerId() {
  // Only owner_id is read; the bot token in the same file is never used
  // or logged here (sending goes through telegram.py).
  const v = readJson(path.join(TG_DIR, "data", "credentials.json"), {}).owner_id;
  return v === undefined || v === null ? null : String(v);
}
function hashUid(raw) {
  return crypto.createHash("sha256").update(String(raw)).digest("hex").slice(0, 16);
}
function platformChatlog(platform) {
  return path.join(platform === "dc" ? DC_DIR : TG_DIR, "data", "chatlog.jsonl");
}
function approvedChats(platform) {
  const list =
    platform === "dc"
      ? dcAllow().approved_channels || []
      : tgAllow().approved_chats || [];
  return list.map(String);
}
// Display names must not collide across servers/groups (2026-12-22):
// DC shows "<server>·<channel>" (e.g. 甲服·闲聊 / 乙服·闲聊) using
// discord-bridge data/channel_guild.json + channel_names.json (the
// bridge persists names for approved channels on GUILD_CREATE); TG
// shows "<title>·…<id tail>" from telegram-bridge data/chat_names.json.
// Unknown names fall back to id tails, never fabricated. Owner-edited
// overrides in onebot_platform_names.json win:
// {"dc:<channel>":"full name","guild:<guild>":"server","dc-name:<channel>":"channel","tg:<chat>":"full name","tg-name:<chat>":"title"}
function groupDisplayName(platform, chatKey, storedName) {
  const names = readJson(PLATFORM_NAMES, {});
  const named = names[`${platform}:${chatKey}`];
  if (named) return String(named);
  const tail = String(chatKey).replace(/\D/g, "").slice(-4);
  if (platform === "dc") {
    const guildId = readJson(path.join(DC_DIR, "data", "channel_guild.json"), {})[String(chatKey)];
    const cn = readJson(path.join(DC_DIR, "data", "channel_names.json"), {});
    const chanName = names[`dc-name:${chatKey}`] || cn.channels?.[String(chatKey)];
    const chanPart = chanName ? String(chanName) : `DC频道…${tail}`;
    if (!guildId) return chanPart;
    const guildName = names[`guild:${guildId}`] || cn.guilds?.[String(guildId)];
    const guildPart = guildName
      ? String(guildName)
      : `服…${String(guildId).replace(/\D/g, "").slice(-4)}`;
    return `${guildPart}·${chanPart}`;
  }
  const titles = readJson(path.join(TG_DIR, "data", "chat_names.json"), {});
  const title = names[`tg-name:${chatKey}`] || titles[String(chatKey)];
  return title ? `${title}·…${tail}` : `TG群…${tail}`;
}

// Seed owner + approved groups and learn nicknames/members/raw ids from
// recent_speakers and the chatlog tail, so lists and @ conversion work
// before the next message. Never advances consumer offsets.
function seedPlatform(platform) {
  try {
    const reg = loadPlatformIdmap();
    const ownerRaw = platform === "dc" ? dcOwnerId() : tgOwnerId();
    if (ownerRaw) {
      assignPlatformId(reg, platform, "user", hashUid(ownerRaw), {
        raw_id: ownerRaw,
        nickname: OWNER_NAME,
        friend: true,
        owner: true,
      });
    }
    for (const chatKey of approvedChats(platform)) {
      const id = assignPlatformId(reg, platform, "group", chatKey, {});
      const g = reg[platform].groups[chatKey];
      if (!g.name) {
        g.name = groupDisplayName(platform, chatKey, null);
        reg._dirty = true;
      }
      g.members = g.members || {};
      void id;
    }
    const speakers = readJson(
      path.join(platform === "dc" ? DC_DIR : TG_DIR, "data", "recent_speakers.json"),
      {}
    );
    for (const [chatKey, items] of Object.entries(speakers)) {
      if (!Array.isArray(items)) continue;
      for (const it of items) {
        if (!it || !it.uid) continue;
        const uid = assignPlatformId(reg, platform, "user", it.uid, {
          raw_id: it.raw_id ? String(it.raw_id) : undefined,
          username: it.username || undefined,
          nickname: it.name || undefined,
          ...(it.owner ? { owner: true, friend: true } : {}),
        });
        const g = reg[platform].groups[String(chatKey)];
        if (g) {
          g.members = g.members || {};
          if (!g.members[uid]) {
            g.members[uid] = { nickname: it.name || "", card: "", role: "member", last_seen: 0 };
            reg._dirty = true;
          }
        }
      }
    }
    // Learn speaker nicknames/members from the chatlog tail.
    try {
      const file = platformChatlog(platform);
      const size = fs.statSync(file).size;
      const len = Math.min(size, 256 * 1024);
      const fd = fs.openSync(file, "r");
      let raw = "";
      try {
        const buf = Buffer.alloc(len);
        fs.readSync(fd, buf, 0, len, size - len);
        raw = buf.toString("utf8");
      } finally {
        fs.closeSync(fd);
      }
      for (const line of raw.split("\n").slice(1)) {
        if (!line.trim()) continue;
        let row;
        try { row = JSON.parse(line); } catch { continue; }
        if (row.role !== "user" || !row.sender_uid) continue;
        const uid = assignPlatformId(reg, platform, "user", row.sender_uid, {
          nickname: row.sender_name || undefined,
        });
        const chatKey = platform === "dc" ? row.channel_id : row.chat_id;
        const g = chatKey != null ? reg[platform].groups[String(chatKey)] : null;
        if (g) {
          g.members = g.members || {};
          const m = g.members[uid] || {};
          const nick = row.sender_name || m.nickname || "";
          if (m.nickname !== nick || (row.at || 0) > (m.last_seen || 0)) {
            g.members[uid] = { nickname: nick, card: "", role: "member", last_seen: row.at || m.last_seen || 0 };
            reg._dirty = true;
          }
        }
      }
    } catch {}
    if (reg._dirty) savePlatformIdmap(reg);
  } catch {}
}

// ------------------------------------------------------------ TG/DC events
// Convert one chatlog row to a OneBot event, or null to skip:
// - assistant rows the possession gateway itself sent (onebot:true):
//   no echo, the client already shows its own message;
// - assistant group rows without channel/chat id: unattributable to a
//   conversation (older send paths), skipped rather than guessed;
// - inbound group rows from unapproved chats, private rows not from
//   the owner: defense in depth, bridges already filter these.
function convertRow(platform, row, byteOffset, reg) {
  if (!row || typeof row !== "object") return null;
  const text = String(row.text || "").trim();
  if (!text) return null;
  const via = String(row.via || "");
  const isGroup =
    platform === "dc"
      ? row.is_group === true || via.startsWith("discord-group")
      : via.startsWith("telegram-group");
  const chatKeyRaw = platform === "dc" ? row.channel_id : row.chat_id;
  const chatKey = chatKeyRaw === undefined || chatKeyRaw === null ? null : String(chatKeyRaw);
  const time = Number(row.at) > 0 ? Math.floor(Number(row.at)) : now();
  const messageId =
    (parseInt(
      crypto.createHash("sha256")
        .update(`${platform}:${byteOffset}:${time}:${text.slice(0, 64)}`)
        .digest("hex").slice(0, 8),
      16
    ) & 0x7fffffff) || 1;
  const escaped = cqEscape(text);

  if (row.role === "assistant") {
    if (row.onebot) return null;
    // Bare assistant rows (no via) come from older send paths and
    // cannot be attributed to group vs DM; skip rather than guess.
    if (platform === "dc" && !via.startsWith("discord-")) return null;
    if (platform === "tg" && !via.startsWith("telegram-")) return null;
    if (isGroup && !chatKey) return null;
    if (isGroup && !approvedChats(platform).includes(chatKey)) return null;
    const ownerRaw = platform === "dc" ? dcOwnerId() : tgOwnerId();
    const ownerNumeric = ownerRaw
      ? assignPlatformId(reg, platform, "user", hashUid(ownerRaw), {
          raw_id: ownerRaw, nickname: OWNER_NAME, friend: true, owner: true,
        })
      : null;
    const groupId = isGroup ? assignPlatformId(reg, platform, "group", chatKey, {}) : null;
    return {
      _platform: platform,
      time,
      self_id: selfId(),
      post_type: "message_sent",
      message_type: isGroup ? "group" : "private",
      sub_type: isGroup ? "normal" : "friend",
      message_id: messageId,
      user_id: selfId(),
      target_id: isGroup ? groupId : ownerNumeric,
      ...(isGroup
        ? {
            group_id: groupId,
            group_name: groupDisplayName(platform, chatKey, reg[platform].groups[chatKey]?.name),
          }
        : {}),
      message: escaped,
      raw_message: escaped,
      font: 0,
      sender: { user_id: selfId(), nickname: NICKNAME, card: "", sex: "unknown", age: 0 },
    };
  }
  if (row.role !== "user") return null;
  if (isGroup) {
    if (!chatKey || !approvedChats(platform).includes(chatKey)) return null;
  }
  const ownerRaw = platform === "dc" ? dcOwnerId() : tgOwnerId();
  const ownerHash = ownerRaw ? hashUid(ownerRaw) : null;
  let senderKey = row.sender_uid ? String(row.sender_uid) : null;
  if (!senderKey) {
    // A few old rows lack sender_uid; private ones are the owner,
    // group ones key by display name (stable enough for a placeholder).
    senderKey = !isGroup && ownerHash ? ownerHash : `name:${row.sender_name || "unknown"}`;
  }
  if (!isGroup && ownerHash && senderKey !== ownerHash) return null;
  const nickname = row.sender_name || (senderKey === ownerHash ? OWNER_NAME : "群友");
  const userId = assignPlatformId(reg, platform, "user", senderKey, {
    nickname,
    ...(senderKey === ownerHash ? { raw_id: ownerRaw, friend: true, owner: true } : {}),
    ...(!isGroup ? { friend: true } : {}),
  });
  let groupId = null;
  let groupName = null;
  if (isGroup) {
    groupId = assignPlatformId(reg, platform, "group", chatKey, {});
    const g = reg[platform].groups[chatKey];
    g.members = g.members || {};
    const m = g.members[userId] || {};
    if (m.nickname !== nickname || time > (m.last_seen || 0)) {
      g.members[userId] = { nickname, card: "", role: "member", last_seen: time };
      reg._dirty = true;
    }
    groupName = groupDisplayName(platform, chatKey, g.name);
  }
  return {
    _platform: platform,
    time,
    self_id: selfId(),
    post_type: "message",
    message_type: isGroup ? "group" : "private",
    sub_type: isGroup ? "normal" : "friend",
    message_id: messageId,
    user_id: userId,
    ...(isGroup ? { group_id: groupId, group_name: groupName } : {}),
    message: escaped,
    raw_message: escaped,
    font: 0,
    sender: { user_id: userId, nickname, card: nickname, sex: "unknown", age: 0 },
  };
}

// ------------------------------------------------------------ get_updates
// Consumer state, persisted in onebot_offset.json so a restart does not
// replay old events. Single-consumer semantics, like go-cqhttp's
// long-polling: whoever polls first gets the events. Each platform has
// an independent byte offset + pending queue; a disabled platform is
// simply not collected, so its chatlog keeps accumulating. The virtual
// admin contact has its own event file and is always collected, in any
// mode. Legacy top-level offset/pending mirror the QQ slot.
//   offset:  byte position already consumed (null = never enabled yet)
//   pending: events kept by a backlog trim, not yet handed out
//   trim:    platform was just re-enabled; next catch-up is capped at
//            BACKLOG_PER_CHAT per conversation

const BACKLOG_THRESHOLD =
  Number(process.env.ONEBOT_BACKLOG_THRESHOLD) > 0
    ? Number(process.env.ONEBOT_BACKLOG_THRESHOLD) : 200;
const BACKLOG_PER_CHAT =
  Number(process.env.ONEBOT_BACKLOG_PER_CHAT) > 0
    ? Number(process.env.ONEBOT_BACKLOG_PER_CHAT) : 30;

function loadConsumerState() {
  const o = readJson(OFFSET_FILE, {});
  const slot = (name, legacyOffset, legacyPending, dfltOffset) => {
    const s = o[name] && typeof o[name] === "object" ? o[name] : {};
    return {
      offset: Number.isInteger(s.offset) && s.offset >= 0
        ? s.offset
        : Number.isInteger(legacyOffset) && legacyOffset >= 0
          ? legacyOffset
          : dfltOffset,
      pending: Array.isArray(s.pending) ? s.pending
        : Array.isArray(legacyPending) ? legacyPending : [],
      trim: !!s.trim,
    };
  };
  return {
    qq: slot("qq", o.offset, o.pending, 0),
    tg: slot("tg", null, null, null),
    dc: slot("dc", null, null, null),
    admin: slot("admin", null, null, 0),
    last_platforms: Array.isArray(o.last_platforms) ? o.last_platforms : null,
    _dirty: false,
  };
}
function saveConsumerState(state) {
  writeJson(OFFSET_FILE, {
    offset: state.qq.offset,
    pending: state.qq.pending,
    qq: state.qq,
    tg: state.tg,
    dc: state.dc,
    admin: state.admin,
    last_platforms: state.last_platforms,
  });
  state._dirty = false;
}
function loadOffset() {
  return loadConsumerState().qq.offset;
}

function chatKey(ev) {
  if (ev.message_type === "group") return `g:${ev.group_id}`;
  if (ev.message_type === "private") {
    // Inbound private: peer is user_id. message_sent private: user_id
    // is the bot itself, peer is target_id. Pair them in one chat.
    const peer = ev.post_type === "message_sent"
      ? (ev.target_id ?? ev.user_id) : ev.user_id;
    return `p:${peer}`;
  }
  return `x:${ev.post_type || "unknown"}`;
}

// Backlog trim (2026-12-20 owner rule, extended to all platforms
// 2026-12-22): keep only the most recent BACKLOG_PER_CHAT events per
// conversation (busy groups are cut, quiet chats keep everything; not
// time-based). Applied when the backlog exceeds BACKLOG_THRESHOLD, on
// first enable, and on re-enable after being off. Source files are
// never rewritten; kept events move into the persisted pending queue
// and the offset advances past the whole snapshot.
function trimBacklog(events) {
  const counts = new Map();
  const kept = [];
  for (let i = events.length - 1; i >= 0; i--) {
    const key = chatKey(events[i]);
    const n = (counts.get(key) || 0) + 1;
    counts.set(key, n);
    if (n <= BACKLOG_PER_CHAT) kept.push(events[i]);
  }
  return kept.reverse();
}

// Read every complete line starting at `offset` as {obj, end, start}
// entries (obj null for blank/unparseable lines, which still consume
// bytes). A trailing partial line is left for later.
function readEntries(file, offset) {
  let size;
  try {
    size = fs.statSync(file).size;
  } catch {
    return { entries: [], nextOffset: 0, reset: offset !== 0 };
  }
  let reset = false;
  if (size < offset) { offset = 0; reset = true; }
  if (size === offset) return { entries: [], nextOffset: offset, reset };
  const fd = fs.openSync(file, "r");
  try {
    const buf = Buffer.alloc(size - offset);
    fs.readSync(fd, buf, 0, buf.length, offset);
    const lines = buf.toString("utf8").split("\n");
    const complete = lines.slice(0, -1);
    const entries = [];
    let pos = offset;
    for (const line of complete) {
      const start = pos;
      pos += Buffer.byteLength(line, "utf8") + 1;
      let obj = null;
      if (line.trim()) {
        try { obj = JSON.parse(line); } catch {}
      }
      entries.push({ obj, start, end: pos });
    }
    return { entries, nextOffset: pos, reset };
  } finally {
    fs.closeSync(fd);
  }
}

// Collect up to `limit` events for one platform ("qq"|"tg"|"dc"|"admin"),
// advancing its persisted slot in `state` (caller saves).
function collectPlatform(state, platform, limit, reg) {
  const st = state[platform];
  if (st.pending.length) {
    const batch = st.pending.slice(0, limit);
    st.pending = st.pending.slice(batch.length);
    state._dirty = true;
    return batch;
  }
  const file = platform === "qq" ? EVENTS : platform === "admin" ? ADMIN_EVENTS : platformChatlog(platform);
  const firstEnable = st.offset === null;
  const { entries, nextOffset, reset } = readEntries(file, firstEnable ? 0 : st.offset);
  if (reset) { st.offset = 0; state._dirty = true; }
  const toEvent = (e) => {
    if (!e.obj) return null;
    if (platform === "qq" || platform === "admin") return e.obj;
    return convertRow(platform, e.obj, e.start, reg);
  };
  const events = [];
  for (const e of entries) {
    const ev = toEvent(e);
    if (ev) events.push(ev);
  }
  if (firstEnable || st.trim || events.length > BACKLOG_THRESHOLD) {
    // Whole-snapshot catch-up, capped per conversation. Below the cap
    // nothing is dropped, so a short absence loses nothing.
    st.pending = trimBacklog(events);
    st.offset = nextOffset;
    st.trim = false;
    state._dirty = true;
    const batch = st.pending.slice(0, limit);
    st.pending = st.pending.slice(batch.length);
    return batch;
  }
  if (events.length) {
    const batch = [];
    let walkedEnd = st.offset;
    for (const e of entries) {
      if (batch.length >= limit) break;
      walkedEnd = e.end;
      const ev = toEvent(e);
      if (ev) batch.push(ev);
    }
    st.offset = walkedEnd;
    state._dirty = true;
    return batch;
  }
  if (nextOffset !== st.offset) {
    st.offset = nextOffset;
    state._dirty = true;
  }
  return [];
}

// Strip internal fields and, in multi-platform modes, tag names with
// [QQ]/[TG]/[DC] so same-named people/chats do not blur together. The
// virtual admin contact is never tagged.
function presentEvents(events, mode) {
  const multi = mode.length > 1;
  return events.map((ev) => {
    const { _platform, ...rest } = ev;
    if (!multi || rest.user_id === ADMIN_ID) return rest;
    const tag = `[${PLATFORM_LABEL[_platform || "qq"]}]`;
    if (rest.sender && rest.sender.nickname && !rest.sender.nickname.endsWith(tag)) {
      rest.sender = {
        ...rest.sender,
        nickname: rest.sender.nickname + tag,
        card: rest.sender.card ? rest.sender.card + tag : rest.sender.card,
      };
    }
    if (rest.group_name && !rest.group_name.endsWith(tag)) {
      rest.group_name = rest.group_name + tag;
    }
    return rest;
  });
}

// Serialize long-polls so concurrent clients cannot double-consume.
let pollChain = Promise.resolve();
function getUpdates(timeoutSecs, limit) {
  const run = async () => {
    const state = loadConsumerState();
    const deadline = Date.now() + timeoutSecs * 1000;
    for (;;) {
      const mode = loadPlatformMode();
      if (state.last_platforms) {
        for (const p of mode) {
          if (!state.last_platforms.includes(p) && !state[p].trim) {
            state[p].trim = true;
            state._dirty = true;
            if (p !== "qq") seedPlatform(p);
          }
        }
      }
      if (JSON.stringify(state.last_platforms) !== JSON.stringify(mode)) {
        state.last_platforms = mode;
        state._dirty = true;
      }
      const reg = loadPlatformIdmap();
      let merged = [];
      for (const p of [...mode, "admin"]) {
        for (const ev of collectPlatform(state, p, limit, reg)) {
          merged.push({ platform: p, ev });
        }
      }
      if (reg._dirty) savePlatformIdmap(reg);
      if (merged.length > limit) {
        merged.sort((a, b) => (a.ev.time || 0) - (b.ev.time || 0));
        const excess = merged.slice(limit);
        merged = merged.slice(0, limit);
        // Push the tail back to each platform's pending front, in order.
        const byPlatform = new Map();
        for (const item of excess) {
          if (!byPlatform.has(item.platform)) byPlatform.set(item.platform, []);
          byPlatform.get(item.platform).push(item.ev);
        }
        for (const [p, evs] of byPlatform) {
          state[p].pending = [...evs, ...state[p].pending];
        }
        state._dirty = true;
      } else {
        merged.sort((a, b) => (a.ev.time || 0) - (b.ev.time || 0));
      }
      if (state._dirty) saveConsumerState(state);
      if (merged.length) return presentEvents(merged.map((m) => m.ev), mode);
      if (Date.now() >= deadline) return [];
      await sleep(250);
    }
  };
  const p = pollChain.then(run, run);
  pollChain = p.catch(() => {});
  return p;
}

// ------------------------------------------------------------ admin contact
// Owner-only management window inside the client: messages to ADMIN_ID
// never reach QQ. Commands are a fixed whitelist; there is deliberately
// no arbitrary command execution. Replies are injected into the event
// stream as private messages from the virtual contact, so the client
// receives them via get_updates like any friend's message. qq.mjs only
// appends inbound events to the same file and never reads admin commands,
// so this cannot trigger the bot's chat logic.

const BRIDGES = {
  qq: {
    label: "QQ桥", unit: "qq-bridge",
    log: path.join(DATA, "daemon.log"),
    state: STATE,
  },
  tg: {
    label: "Telegram桥", unit: "telegram-bridge",
    log: path.join(TG_DIR, "data", "daemon.log"),
    state: path.join(TG_DIR, "data", "state.json"),
  },
  dc: {
    label: "Discord桥", unit: "discord-bridge",
    log: path.join(DC_DIR, "data", "daemon.log"),
    state: path.join(DC_DIR, "data", "state.json"),
  },
  onebot: {
    label: "夺舍后端", unit: "onebot-http",
    log: path.join(DATA, "onebot_http.log"),
    state: null,
  },
};
const BRIDGE_ALIASES = {
  qq: "qq", telegram: "tg", tg: "tg", discord: "dc", dc: "dc",
  onebot: "onebot", "夺舍": "onebot",
};

function auditAdmin(command, detail, result) {
  try {
    ensureData();
    fs.appendFileSync(ADMIN_LOG,
      JSON.stringify({ at: now(), command, detail, result }) + "\n",
      { mode: 0o600 });
    try { fs.chmodSync(ADMIN_LOG, 0o600); } catch {}
  } catch {}
}

// Strip anything credential-shaped before log text leaves this machine.
function sanitizeLogText(text) {
  let out = String(text || "");
  if (ACCESS_TOKEN) out = out.split(ACCESS_TOKEN).join("<redacted>");
  out = out
    .replace(/ROBOT1\.0_[A-Za-z0-9_\-]+/g, "<openid>")
    .replace(/\b[0-9A-Fa-f]{32}\b/g, "<openid>")
    .replace(/(access_token|app_secret|client_secret|token|secret|password|cookie|authkey|authorization)\s*[:=]\s*\S+/gi,
      "$1=<redacted>")
    .replace(/Bearer\s+\S+/gi, "Bearer <redacted>")
    .replace(/QQBot\s+\S+/gi, "QQBot <redacted>")
    .replace(/([?&](?:access_token|token|key)=)[^&\s]+/gi, "$1<redacted>");
  return out;
}

function unitActive(unit) {
  try {
    const r = spawnSync("systemctl", ["is-active", unit],
      { encoding: "utf8", timeout: 5000 });
    return (r.stdout || "").trim() || "unknown";
  } catch {
    return "unknown";
  }
}

function heartbeatAge(stateFile) {
  if (!stateFile) return null;
  const s = readJson(stateFile, {});
  return s.daemon_heartbeat_at ? now() - s.daemon_heartbeat_at : null;
}

// 夺舍隧道单次/持续 (2026-12-20): 模式文件与 possession.py 共用.
// 单次默认到期自动关不推新地址; 持续才自动重连推新地址.
const TUNNEL_MODE_FILE = path.join(DATA, "onebot_tunnel_mode.json");
function tunnelMode() {
  const d = readJson(TUNNEL_MODE_FILE, {});
  return d && ["single", "continuous", "off"].includes(d.mode) ? d : { mode: "off" };
}
function saveTunnelMode(mode, openedAt, expiresAt) {
  const d = { mode };
  if (openedAt) d.opened_at = openedAt;
  if (expiresAt) d.expires_at = expiresAt;
  writeJson(TUNNEL_MODE_FILE, d);
  return d;
}
function tunnelStatusText() {
  const active = unitActive("onebot-pinggy") === "active";
  if (!active) return "隧道关";
  const st = tunnelMode();
  if (st.mode === "continuous") return "隧道开（持续，过期自动换地址）";
  const mins = st.expires_at
    ? Math.max(0, Math.round((st.expires_at - now()) / 60)) : 60;
  return `隧道开（单次，约${mins}分钟后自动关）`;
}
function adminTunnelCmd(rest) {
  // rest: "开" | "开 持续" | "关"
  const active = unitActive("onebot-pinggy") === "active";
  if (rest === "关" || rest === "关闭") {
    // 关隧道会断开当前连接: 回复先注入队列, 延时5秒再停,
    // 给客户端拉到回执的机会.
    if (!ADMIN_DRY_RUN) {
      setTimeout(() => {
        spawnSync("systemctl", ["stop", "onebot-pinggy"],
          { encoding: "utf8", timeout: 30000 });
        saveTunnelMode("off");
        clearSessionPlatform();
      }, 5000);
    }
    return "夺舍隧道马上关，连接会断开。想再用去 QQ 私聊发 /夺舍 开。";
  }
  const mode = (rest === "开 持续" || rest === "持续") ? "continuous" : "single";
  const st = tunnelMode();
  const opened = st.opened_at || now();
  const exp = st.expires_at || opened + 3600;
  if (active) {
    // 已开着只切模式; 单次到期由 run_pinggy.sh 读模式文件自行停,
    // 另设 systemd-run 定时停作保险 (与 possession.py 同名 timer).
    if (!ADMIN_DRY_RUN) {
      saveTunnelMode(mode, opened, exp);
      spawnSync("systemctl", ["stop", "onebot-tunnel-single-stop.timer"],
        { encoding: "utf8", timeout: 10000 });
      if (mode === "single") {
        spawnSync("systemd-run",
          ["--unit=onebot-tunnel-single-stop",
           `--on-active=${Math.max(1, exp - now())}s`,
           "systemctl", "stop", "onebot-pinggy"],
          { encoding: "utf8", timeout: 15000 });
      }
    }
    return mode === "single"
      ? `已切单次模式，约${Math.max(0, Math.round((exp - now()) / 60))}分钟后自动关，不会再推新地址。`
      : "已切持续模式，过期会自动换新地址推你 QQ 私聊，发「隧道 关」停。";
  }
  // 隧道关着时管理联系人本就连不上, 走到这里多半是本地调用;
  // 真开隧道去 QQ 私聊 /夺舍 开, 地址回执在那边.
  return "隧道现在关着，去 QQ 私聊发 /夺舍 开（单次）或 /夺舍 开 持续，地址会发到私聊。";
}

function adminStatusText() {
  const mode = loadPlatformMode();
  const lines = [`${ADMIN_NAME} · 状态`, `夺舍模式: ${modeLabel(mode)}`];
  for (const [key, b] of Object.entries(BRIDGES)) {
    const active = unitActive(b.unit);
    const age = heartbeatAge(b.state);
    lines.push(`${b.label}(${key}): ${active}` +
      (age !== null ? `，心跳 ${age} 秒前` : ""));
  }
  const tunnel = unitActive("onebot-pinggy");
  let addrAge = null;
  try {
    addrAge = now() - Math.floor(
      fs.statSync(path.join(DATA, "onebot_pinggy_addr.txt")).mtimeMs / 1000);
  } catch {}
  lines.push(`平台: ${platformStatusText()}`);
  lines.push(`夺舍隧道: ${tunnel}，${tunnelStatusText()}` +
    (addrAge !== null ? `，地址 ${addrAge} 秒前更新` : "，暂无地址记录"));
  const state = loadConsumerState();
  for (const p of PLATFORMS) {
    const file = p === "qq" ? EVENTS : platformChatlog(p);
    let backlog = 0;
    try {
      backlog = Math.max(0, fs.statSync(file).size - (state[p].offset ?? 0));
    } catch {}
    lines.push(`${PLATFORM_LABEL[p]}积压: ${backlog} 字节` +
      (state[p].pending.length ? `，待发队列 ${state[p].pending.length} 条` : "") +
      (mode.includes(p) ? "" : "（当前模式未开，继续攒）"));
  }
  return lines.join("\n");
}

function adminLogText(key) {
  const b = BRIDGES[key];
  let raw = "";
  try {
    const size = fs.statSync(b.log).size;
    const fd = fs.openSync(b.log, "r");
    try {
      const len = Math.min(size, 64 * 1024);
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, size - len);
      raw = buf.toString("utf8");
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    return `${b.label} 日志暂时读不到。`;
  }
  const lines = raw.split("\n").filter(Boolean).slice(-25)
    .map((l) => sanitizeLogText(l).slice(0, 300));
  const body = lines.join("\n").slice(-3500);
  return `${b.label} 最近日志（已脱敏）：\n${body || "（空）"}`;
}

function adminMenuText(view, current) {
  const lines = [
    `${ADMIN_NAME} · 菜单（${modeLabel(view)}）` +
      (modeKey(view) !== modeKey(current) ? `，当前模式仍是 ${modeLabel(current)}` : ""),
    "qq/tg/dc/合并/qq+dc — 本次临时切平台（不改默认，关隧道后回默认）",
    "默认 qq/tg/dc/合并 — 改默认平台（永久，下次开生效）",
    "状态 — 三桥+夺舍后端+隧道存活与心跳",
  ];
  for (const p of view) {
    lines.push(`日志 ${p} — ${BRIDGES[p].label}最近日志（脱敏）`);
    lines.push(`重启 ${p} — 重启${BRIDGES[p].label}（需回「确认」）`);
  }
  lines.push("日志 onebot — 夺舍后端最近日志（脱敏）");
  lines.push("隧道 开 / 隧道 开 持续 / 隧道 关 — 单次默认，持续才推新地址");
  lines.push("菜单 tg / 菜单 dc / 菜单 合并 — 看其他平台菜单（不切模式）");
  return lines.join("\n");
}

const ADMIN_WELCOME = [
  `我是${ADMIN_NAME}，夺舍后端的虚拟联系人，不是真人。`,
  "直接给我发指令就行：",
  "状态 — 看三桥和隧道活没活",
  "日志 qq / 日志 tg / 日志 dc / 日志 onebot — 最近日志",
  "重启 qq / 重启 tg / 重启 dc — 重启桥（会先让你确认）",
  "qq/tg/dc/合并/qq+dc — 本次临时切平台；默认 dc — 改默认平台",
  "菜单 — 看全部指令",
].join("\n");
const ADMIN_WELCOMED = path.join(DATA, "onebot_admin_welcomed");

let pendingRestart = null; // {key, expires}

function injectAdminReply(text) {
  ensureData();
  const event = {
    time: now(),
    self_id: selfId(),
    post_type: "message",
    message_type: "private",
    sub_type: "friend",
    message_id:
      parseInt(crypto.createHash("sha256")
        .update(`admin:${Date.now()}:${crypto.randomBytes(4).toString("hex")}`)
        .digest("hex").slice(0, 8), 16) & 0x7fffffff,
    user_id: ADMIN_ID,
    message: text,
    raw_message: text,
    font: 0,
    sender: {
      user_id: ADMIN_ID, nickname: ADMIN_NAME, card: "",
      sex: "unknown", age: 0,
    },
  };
  fs.appendFileSync(ADMIN_EVENTS, JSON.stringify(event) + "\n", { mode: 0o600 });
  try { fs.chmodSync(ADMIN_EVENTS, 0o600); } catch {}
  return event.message_id;
}

// Proactively introduce the admin contact once (2026-12-20 owner request):
// on first startup after this feature lands, inject one welcome message so
// the client sees an explanation instead of a silent fake friend. Marker
// file in DATA prevents repeats across restarts.
function maybeAdminWelcome() {
  try {
    if (fs.existsSync(ADMIN_WELCOMED)) return;
    injectAdminReply(ADMIN_WELCOME);
    fs.writeFileSync(ADMIN_WELCOMED, String(now()) + "\n", { mode: 0o600 });
  } catch {}
}

function handleAdminSend(res, params) {
  const text = messageToText(params.message,
    params.auto_escape === true || params.auto_escape === "true").trim();
  const cmd = text.replace(/^\//, "").trim();
  const [head, argRaw] = cmd.split(/\s+/, 2);
  const arg = (argRaw || "").toLowerCase();
  let replyText;
  let auditResult = "ok";

  if (cmd === "确认" && pendingRestart && now() <= pendingRestart.expires) {
    const { key } = pendingRestart;
    pendingRestart = null;
    const b = BRIDGES[key];
    if (ADMIN_DRY_RUN) {
      replyText = `（演练模式）已模拟重启${b.label}，没有真执行。`;
      auditResult = "dry-run";
    } else {
      const r = spawnSync("systemctl", ["restart", b.unit],
        { encoding: "utf8", timeout: 30000 });
      replyText = r.status === 0
        ? `已重启${b.label}，当前状态 ${unitActive(b.unit)}。`
        : `重启${b.label}失败：${sanitizeLogText(r.stderr || r.stdout || "未知错误").slice(0, 200)}`;
      auditResult = r.status === 0 ? "restarted" : "restart-failed";
    }
    auditAdmin("重启确认", key, auditResult);
  } else if (cmd === "取消") {
    pendingRestart = null;
    replyText = "已取消。";
    auditAdmin("取消", "", "ok");
  } else if (["菜单", "帮助", "menu", "help"].includes(head.toLowerCase())) {
    pendingRestart = null;
    const current = loadPlatformMode();
    const view = arg ? parsePlatformMode(arg) : current;
    replyText = view
      ? adminMenuText(view, current)
      : `没这个平台「${arg.slice(0, 20)}」，可看 qq/tg/dc/合并。\n${adminMenuText(current, current)}`;
    auditAdmin("菜单", arg, "ok");
  } else if (["状态", "status"].includes(cmd.toLowerCase())) {
    pendingRestart = null;
    replyText = adminStatusText();
    auditAdmin("状态", "", "ok");
  } else if (head === "日志" && (BRIDGE_ALIASES[arg] || !arg)) {
    pendingRestart = null;
    const mode = loadPlatformMode();
    const key = BRIDGE_ALIASES[arg] || (mode.length === 1 ? mode[0] : null);
    replyText = key
      ? adminLogText(key)
      : `当前是${modeLabel(mode)}模式，日志要带平台名：日志 qq / 日志 tg / 日志 dc / 日志 onebot。`;
    auditAdmin("日志", key || "ambiguous", "ok");
  } else if (head === "默认" && arg) {
    pendingRestart = null;
    const platforms = parsePlatformMode(arg);
    if (!platforms) {
      replyText = `没这个夺舍模式「${arg.slice(0, 20)}」，默认可设 qq/tg/dc/合并/qq+dc。`;
      auditAdmin("默认平台", arg, "invalid");
    } else {
      if (!loadSessionPlatform()) saveSessionPlatform(loadPlatformMode(), "admin-contact");
      savePlatformMode(platforms, "admin-contact");
      replyText = `默认平台已改成 ${modeLabel(platforms)}，下次开隧道按这个开；本次${platformStatusText()}。`;
      auditAdmin("默认平台", modeKey(platforms), "ok");
    }
  } else if (["qq", "tg", "dc", "合并", "qq+dc", "qq+tg", "tg+dc", "全部"]
      .includes(cmd.toLowerCase())
      || ((head === "模式" || head === "平台") && arg)) {
    // 平台切换主形式直接发平台名 (2026-12-20), 模式/平台 作别名;
    // 与日志/重启靠指令头区分, 不冲突.
    pendingRestart = null;
    const want = (head === "模式" || head === "平台")
      ? arg : cmd.toLowerCase();
    const platforms = parsePlatformMode(want);
    if (!platforms) {
      replyText = `没这个夺舍模式「${want.slice(0, 20)}」，可切 qq/tg/dc/合并/qq+dc。`;
      auditAdmin("平台", want, "invalid");
    } else {
      saveSessionPlatform(platforms, "admin-contact");
      for (const p of platforms) if (p !== "qq") seedPlatform(p);
      replyText =
        `本次临时切到 ${modeLabel(platforms)}（默认仍 ${modeLabel(loadDefaultPlatformMode())}，关隧道后回默认）。` +
        "好友/群列表可能要断开重连才刷新；" +
        "关着期间攒的消息按每会话最近30条补进来。" +
        "发「菜单」看当前模式菜单。";
      auditAdmin("平台", modeKey(platforms), "ok");
    }
  } else if (head === "隧道") {
    pendingRestart = null;
    const rest = cmd.slice(head.length).trim();
    replyText = adminTunnelCmd(rest);
    auditAdmin("隧道", rest, "ok");
  } else if (head === "重启" && (BRIDGE_ALIASES[arg] || !arg)) {
    const mode = loadPlatformMode();
    const key = BRIDGE_ALIASES[arg] || (mode.length === 1 ? mode[0] : null);
    if (!key) {
      pendingRestart = null;
      replyText = `当前是${modeLabel(mode)}模式，重启要带平台名：重启 qq / 重启 tg / 重启 dc。`;
      auditAdmin("重启", "ambiguous", "ok");
    } else if (key === "onebot") {
      pendingRestart = null;
      replyText = "夺舍后端重启会断开当前连接，第一版不提供。发「状态」可看它是否活着。";
      auditResult = "refused-onebot";
    } else {
      pendingRestart = { key, expires: now() + 60 };
      replyText = `确定要重启${BRIDGES[key].label}吗？60 秒内回「确认」执行，回「取消」放弃。`;
      auditResult = "awaiting-confirm";
    }
    auditAdmin("重启", key, auditResult);
  } else {
    pendingRestart = null;
    replyText = `没听懂「${cmd.slice(0, 50)}」。\n${adminMenuText(loadPlatformMode(), loadPlatformMode())}`;
    auditAdmin("未知指令", cmd.slice(0, 50), "menu");
  }

  let messageId;
  try {
    messageId = injectAdminReply(replyText);
  } catch (e) {
    return fail(res, 500, 1500, `管理回复注入失败: ${e.message}`);
  }
  return ok(res, { message_id: messageId });
}

// ------------------------------------------------------------ HTTP server

function reply(res, httpStatus, status, retcode, data, extra = {}) {
  const body = JSON.stringify({ status, retcode, data, ...extra });
  res.writeHead(httpStatus, { "Content-Type": "application/json; charset=utf-8" });
  res.end(body);
}
const ok = (res, data) => reply(res, 200, "ok", 0, data);
const fail = (res, httpStatus, retcode, msg) =>
  reply(res, httpStatus, "failed", retcode, null, { msg, wording: msg });

function selfId() {
  const cred = readJson(CRED, {});
  return Number(cred.app_id) || 0;
}

// 自己发的消息落盘真实 id 供 qq.mjs recall-last 撤回 (2026-12-19),
// 与 qq.mjs recordSentMessage 同格式: 24小时/500条自动清理, 0600。
function recordSentMessage(isGroup, peerOpenid, messageId, text) {
  if (!messageId) return;
  try {
    ensureData();
    let entries = [];
    try {
      entries = fs.readFileSync(SENT_MESSAGES, "utf8").split("\n").filter(Boolean)
        .map((l) => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean);
    } catch {}
    const t = now();
    entries = entries.filter((e) => e.message_id && t - (e.at || 0) < 24 * 3600);
    entries.push({
      message_id: String(messageId), kind: isGroup ? "group" : "c2c",
      ...(isGroup ? { group_openid: peerOpenid } : { user_openid: peerOpenid }),
      at: t, msg_type: 0, type: "text", via: "onebot",
      summary: String(text || "").replace(/\s+/g, " ").trim().slice(0, 120),
    });
    entries = entries.slice(-500);
    const tmp = SENT_MESSAGES + ".tmp." + process.pid;
    fs.writeFileSync(tmp, entries.map((e) => JSON.stringify(e)).join("\n") + "\n",
      { mode: 0o600 });
    try { fs.chmodSync(tmp, 0o600); } catch {}
    fs.renameSync(tmp, SENT_MESSAGES);
  } catch {}
}

// Possession sends are audited (platform/kind/numeric id/result/length,
// never message text or raw platform ids) in onebot_admin.log.
function auditSend(platform, isGroup, numericId, result, textLen) {
  auditAdmin("发送", `${platform}:${isGroup ? "group" : "private"}:${numericId}:len=${textLen}`, result);
}

function runChild(cmd, args, input, extraEnv = {}) {
  return new Promise((resolve) => {
    const child = spawn(cmd, args, {
      env: { ...process.env, ...extraEnv },
      stdio: ["pipe", "pipe", "pipe"],
    });
    let out = "";
    let err = "";
    const timer = setTimeout(() => child.kill("SIGKILL"), 45000);
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { err += d; });
    child.on("error", (e) => { clearTimeout(timer); resolve({ status: -1, out, err: e.message }); });
    child.on("close", (status) => { clearTimeout(timer); resolve({ status, out, err }); });
    child.stdin.end(input);
  });
}

async function handleSend(res, params, isGroup) {
  const idParam = isGroup ? params.group_id : params.user_id;
  const numericId = Number(idParam);
  if (!Number.isInteger(numericId) || numericId <= 0) {
    return fail(res, 400, 1400, isGroup ? "group_id 无效" : "user_id 无效");
  }
  // Virtual admin contact: intercept, never send to any platform.
  if (!isGroup && numericId === ADMIN_ID) {
    return handleAdminSend(res, params);
  }
  const kind = isGroup ? "group" : "user";
  const platform = platformOfId(numericId, kind);
  if (!platform) {
    return fail(res, 404, 1404, "未知 ID：对方还没给机器人发过消息，映射表里没有");
  }
  const mode = loadPlatformMode();
  if (!mode.includes(platform)) {
    return fail(res, 403, 1403,
      `当前夺舍模式是 ${modeLabel(mode)}，不含 ${PLATFORM_LABEL[platform]}，先切模式再发`);
  }
  const autoEscape = params.auto_escape === true || params.auto_escape === "true";
  const text = messageToText(params.message, autoEscape, platform).slice(0, 4000);
  if (!text) return fail(res, 400, 1400, "message 为空或只有不支持的段类型");
  const dryResult = () => {
    auditSend(platform, isGroup, numericId, "dry-run", text.length);
    return ok(res, {
      message_id: (parseInt(crypto.createHash("sha256")
        .update(`dry:${platform}:${numericId}:${Date.now()}`).digest("hex").slice(0, 8), 16) & 0x7fffffff) || 1,
      dry_run: true,
      platform,
      text,
    });
  };

  if (platform === "qq") {
    const hit = reverseLookup(kind, numericId);
    const allow = readJson(ALLOW, {});
    if (isGroup) {
      if (!(allow.approved_groups || []).includes(hit.openid)) {
        return fail(res, 403, 1403, "该群未批准，拒绝发送");
      }
    } else {
      const isOwner = (allow.owner_openids || []).includes(hit.openid);
      if (!isOwner && !hit.meta.c2c) {
        return fail(res, 403, 1403, "只能私聊绑定者或曾私聊过机器人的人");
      }
    }
    if (SEND_DRY_RUN) return dryResult();
    const pathname = isGroup
      ? `/v2/groups/${encodeURIComponent(hit.openid)}/messages`
      : `/v2/users/${encodeURIComponent(hit.openid)}/messages`;
    let json;
    try {
      json = await qqSend(pathname, text);
    } catch (e) {
      auditSend(platform, isGroup, numericId, "failed", text.length);
      return fail(res, 502, 1500, `QQ API 发送失败: ${e.message}${e.qqCode ? ` (code=${e.qqCode})` : ""}`);
    }
    recordSentMessage(isGroup, hit.openid, json.id, text);
    try {
      fs.appendFileSync(
        CHATLOG,
        JSON.stringify({
          role: "assistant",
          via: isGroup ? "qq-group" : "qq-c2c",
          ...(isGroup ? { group_openid: hit.openid } : {}),
          text,
          at: now(),
          onebot: true,
        }) + "\n",
        { mode: 0o600 }
      );
    } catch {}
    auditSend(platform, isGroup, numericId, "sent", text.length);
    const messageId =
      parseInt(crypto.createHash("sha256").update(String(json.id || Date.now())).digest("hex").slice(0, 8), 16) &
      0x7fffffff;
    return ok(res, { message_id: messageId });
  }

  // TG/DC: seed first so allow/owner changes are fresh, then validate
  // against the bridge's own allow list (the child re-checks too).
  seedPlatform(platform);
  const entry = findPlatformEntry(platform, kind, numericId);
  if (!entry) return fail(res, 404, 1404, "未知 ID：映射表里没有");
  let cmd;
  let args;
  if (platform === "dc") {
    if (isGroup) {
      if (!approvedChats("dc").includes(entry.key)) {
        return fail(res, 403, 1403, "该频道未批准，拒绝发送");
      }
      cmd = process.execPath;
      args = [path.join(DC_DIR, "discord.mjs"), "send-channel", entry.key];
    } else {
      if (!entry.meta.raw_id || entry.meta.raw_id !== dcOwnerId()) {
        return fail(res, 403, 1403, "DC 私聊只许发主人本人");
      }
      cmd = process.execPath;
      args = [path.join(DC_DIR, "discord.mjs"), "send-dm", entry.meta.raw_id];
    }
  } else {
    // tg
    if (isGroup) {
      if (!approvedChats("tg").includes(entry.key)) {
        return fail(res, 403, 1403, "该群未批准，拒绝发送");
      }
      cmd = "python3";
      args = [path.join(TG_DIR, "telegram.py"), "send-chat", entry.key];
    } else {
      if (!entry.meta.raw_id || entry.meta.raw_id !== tgOwnerId()) {
        return fail(res, 403, 1403, "TG 私聊只许发主人本人");
      }
      cmd = "python3";
      args = [path.join(TG_DIR, "telegram.py"), "send-chat", entry.meta.raw_id];
    }
  }
  if (SEND_DRY_RUN) return dryResult();
  // ONEBOT_POSSESSION=1 tells the bridge to mark its chatlog row
  // onebot:true so convertRow does not echo our own send back.
  const r = await runChild(cmd, args, text, { ONEBOT_POSSESSION: "1" });
  let childJson = {};
  try {
    childJson = JSON.parse((r.out || "").trim().split("\n").pop() || "{}");
  } catch {}
  if (r.status !== 0 || !["sent", "dry_run"].includes(childJson.status)) {
    auditSend(platform, isGroup, numericId, "failed", text.length);
    const detail = sanitizeLogText(childJson.detail || r.err || r.out || "未知错误").slice(0, 200);
    return fail(res, 502, 1500,
      `${PLATFORM_LABEL[platform]} 发送失败: ${detail}` +
      (childJson.status === "send_uncertain" ? "（结果不确定，先看群里有没有，别重复发）" : ""));
  }
  auditSend(platform, isGroup, numericId, "sent", text.length);
  const messageId =
    (parseInt(crypto.createHash("sha256")
      .update(`${platform}-sent:${numericId}:${Date.now()}`).digest("hex").slice(0, 8), 16) & 0x7fffffff) || 1;
  return ok(res, { message_id: messageId });
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${HOST}:${PORT}`);
    const pathname = url.pathname.replace(/\/+$/, "") || "/";
    let params = Object.fromEntries(url.searchParams.entries());
    if (req.method === "POST") {
      const chunks = [];
      let total = 0;
      for await (const chunk of req) {
        total += chunk.length;
        if (total > 1024 * 1024) {
          return fail(res, 413, 1400, "请求体过大");
        }
        chunks.push(chunk);
      }
      const raw = Buffer.concat(chunks).toString("utf8");
      const ctype = req.headers["content-type"] || "";
      if (raw && ctype.includes("application/json")) {
        try {
          params = { ...params, ...JSON.parse(raw) };
        } catch {
          return fail(res, 400, 1400, "JSON 解析失败");
        }
      } else if (raw && ctype.includes("application/x-www-form-urlencoded")) {
        params = { ...params, ...Object.fromEntries(new URLSearchParams(raw).entries()) };
      }
    }
    const bearer = (req.headers.authorization || "").replace(/^Bearer\s+/i, "");
    if (!tokenOk(bearer) && !tokenOk(params.access_token)) {
      return fail(res, 401, 1401, "access_token 无效");
    }

    switch (pathname) {
      case "/get_updates": {
        const timeout = Math.min(60, Math.max(0, Number(params.timeout) || 0));
        const limit = Math.min(1000, Math.max(1, Number(params.limit) || 100));
        const events = await getUpdates(timeout, limit);
        return ok(res, events);
      }
      case "/send_group_msg":
        return await handleSend(res, params, true);
      case "/send_private_msg":
        return await handleSend(res, params, false);
      case "/send_msg": {
        const isGroup = params.message_type === "group" || (params.group_id && !params.user_id);
        return await handleSend(res, params, !!isGroup);
      }
      case "/get_login_info":
        return ok(res, { user_id: selfId(), nickname: NICKNAME });
      case "/get_status": {
        const mode = loadPlatformMode();
        const state = readJson(STATE, {});
        const heartbeatAge = state.daemon_heartbeat_at ? now() - state.daemon_heartbeat_at : null;
        const qqOnline = !!state.gateway_connected && heartbeatAge !== null && heartbeatAge < 180;
        const platformOnline = { qq: qqOnline };
        for (const p of ["tg", "dc"]) {
          const st = readJson(path.join(p === "dc" ? DC_DIR : TG_DIR, "data", "state.json"), {});
          const age = st.daemon_heartbeat_at ? now() - st.daemon_heartbeat_at : null;
          const pollAge = st.last_poll_at ? now() - st.last_poll_at : null;
          platformOnline[p] = age !== null && age < 180 &&
            !!(st.gateway_connected || st.connected || (pollAge !== null && pollAge < 180));
        }
        const online = mode.some((p) => platformOnline[p]);
        const consumer = loadConsumerState();
        const pendingBytes = {};
        for (const p of PLATFORMS) {
          const file = p === "qq" ? EVENTS : platformChatlog(p);
          try {
            pendingBytes[p] = Math.max(0, fs.statSync(file).size - (consumer[p].offset ?? 0));
          } catch {
            pendingBytes[p] = 0;
          }
        }
        return ok(res, {
          app_initialized: true,
          app_enabled: true,
          plugins_good: true,
          app_good: true,
          online,
          good: online,
          stat: { packet_received: 0, packet_sent: 0, packet_lost: 0, message_received: 0, message_sent: 0 },
          gateway_connected: !!state.gateway_connected,
          daemon_heartbeat_age_secs: heartbeatAge,
          events_pending_bytes: pendingBytes.qq,
          platform_mode: modeKey(mode),
          platforms: mode,
          platform_online: platformOnline,
          platform_pending_bytes: pendingBytes,
          send_dry_run: SEND_DRY_RUN,
        });
      }
      case "/get_version_info":
        return ok(res, {
          app_name: "onebot-http (multi-platform possession)",
          app_version: "1.1.0",
          protocol_version: "v11",
        });

      case "/get_friend_list": {
        const mode = loadPlatformMode();
        const multi = mode.length > 1;
        const tag = (name, p) => (multi ? `${name}[${PLATFORM_LABEL[p]}]` : name);
        const list = [];
        if (mode.includes("qq")) {
          const profiles = loadProfiles();
          // Exclude the bot itself: message_sent backfill marks self as a
          // private-chat "friend", which showed up as a second 锐喵 with
          // no owner in the list (2026-12-20). Owner display name is forced
          // to OWNER_NAME; the recorded sender nickname can collide with
          // the bot's name.
          const allowF = readJson(ALLOW, {});
          const idmapF = readJson(IDMAP, { users: {} });
          const ownerIds = new Set((allowF.owner_openids || [])
            .map((o) => idmapF.users?.[o]?.id).filter(Boolean));
          for (const [id, u] of Object.entries(profiles.users)) {
            if (!u.friend || Number(id) === ADMIN_ID || Number(id) === selfId()) continue;
            list.push({
              user_id: Number(id),
              nickname: tag(ownerIds.has(Number(id)) ? OWNER_NAME : u.nickname || `QQ用户${id}`, "qq"),
              remark: "",
            });
          }
        }
        for (const p of ["tg", "dc"]) {
          if (!mode.includes(p)) continue;
          seedPlatform(p);
          const reg = loadPlatformIdmap();
          for (const meta of Object.values(reg[p].users)) {
            if (!meta.friend) continue;
            list.push({
              user_id: meta.id,
              nickname: tag(meta.owner ? OWNER_NAME : meta.nickname || `${PLATFORM_LABEL[p]}用户${meta.id}`, p),
              remark: "",
            });
          }
        }
        list.sort((a, b) => a.user_id - b.user_id);
        list.unshift({ user_id: ADMIN_ID, nickname: ADMIN_NAME, remark: "" });
        return ok(res, list);
      }
      case "/get_group_list": {
        const mode = loadPlatformMode();
        const multi = mode.length > 1;
        const tag = (name, p) => (multi ? `${name}[${PLATFORM_LABEL[p]}]` : name);
        const list = [];
        if (mode.includes("qq")) {
          const profiles = loadProfiles();
          for (const [id, g] of Object.entries(profiles.groups)) {
            list.push({
              group_id: Number(id),
              group_name: tag(g.name || `群${id}`, "qq"),
              member_count: Object.keys(g.members || {}).length,
              max_member_count: 0,
            });
          }
        }
        for (const p of ["tg", "dc"]) {
          if (!mode.includes(p)) continue;
          seedPlatform(p);
          const reg = loadPlatformIdmap();
          for (const chatKey of approvedChats(p)) {
            const g = reg[p].groups[chatKey];
            if (!g) continue;
            list.push({
              group_id: g.id,
              group_name: tag(groupDisplayName(p, chatKey, g.name), p),
              member_count: Object.keys(g.members || {}).length,
              max_member_count: 0,
            });
          }
        }
        list.sort((a, b) => a.group_id - b.group_id);
        return ok(res, list);
      }
      case "/get_group_info": {
        const gid = Number(params.group_id);
        if (!Number.isInteger(gid) || gid <= 0) return fail(res, 400, 1400, "group_id 无效");
        const platform = platformOfId(gid, "group");
        if (!platform) return fail(res, 404, 1404, "未知群 ID");
        if (platform !== "qq") {
          seedPlatform(platform);
          const entry = findPlatformEntry(platform, "group", gid);
          return ok(res, {
            group_id: gid,
            group_name: groupDisplayName(platform, entry.key, entry.meta.name),
            member_count: Object.keys(entry.meta.members || {}).length,
            max_member_count: 0,
          });
        }
        const g = profileGroup(gid);
        return ok(res, {
          group_id: gid,
          group_name: g?.name || `群${gid}`,
          member_count: Object.keys(g?.members || {}).length,
          max_member_count: 0,
        });
      }
      case "/get_stranger_info": {
        const uid = Number(params.user_id);
        if (!Number.isInteger(uid) || uid <= 0) return fail(res, 400, 1400, "user_id 无效");
        if (uid === selfId()) {
          return ok(res, { user_id: uid, nickname: NICKNAME, sex: "unknown", age: 0, qid: "", level: 0, login_days: 0 });
        }
        if (uid === ADMIN_ID) {
          return ok(res, { user_id: uid, nickname: ADMIN_NAME, sex: "unknown", age: 0, qid: "", level: 0, login_days: 0 });
        }
        const platform = platformOfId(uid, "user");
        if (!platform) {
          const u = profileUser(uid);
          if (!u) return fail(res, 404, 1404, "未知用户 ID：还没见过这个人");
          return ok(res, {
            user_id: uid, nickname: u.nickname || `QQ用户${uid}`,
            sex: "unknown", age: 0, qid: "", level: 0, login_days: 0,
          });
        }
        if (platform !== "qq") {
          const entry = findPlatformEntry(platform, "user", uid);
          return ok(res, {
            user_id: uid,
            nickname: entry.meta.owner ? OWNER_NAME : entry.meta.nickname || `${PLATFORM_LABEL[platform]}用户${uid}`,
            sex: "unknown", age: 0, qid: "", level: 0, login_days: 0,
          });
        }
        const u = profileUser(uid);
        return ok(res, {
          user_id: uid,
          nickname: u?.nickname || `QQ用户${uid}`,
          sex: "unknown", age: 0, qid: "", level: 0, login_days: 0,
        });
      }
      case "/get_group_member_list": {
        const gid = Number(params.group_id);
        if (!Number.isInteger(gid) || gid <= 0) return fail(res, 400, 1400, "group_id 无效");
        const platform = platformOfId(gid, "group");
        if (!platform) return fail(res, 404, 1404, "未知群 ID");
        let members = {};
        if (platform !== "qq") {
          seedPlatform(platform);
          members = findPlatformEntry(platform, "group", gid)?.meta.members || {};
        } else {
          members = profileGroup(gid)?.members || {};
        }
        const list = Object.entries(members)
          .map(([id, m]) => memberInfo(gid, Number(id), m))
          .sort((a, b) => a.user_id - b.user_id);
        return ok(res, list);
      }
      case "/get_group_member_info": {
        const gid = Number(params.group_id);
        const uid = Number(params.user_id);
        if (!Number.isInteger(gid) || gid <= 0 || !Number.isInteger(uid) || uid <= 0) {
          return fail(res, 400, 1400, "group_id/user_id 无效");
        }
        const platform = platformOfId(gid, "group");
        if (!platform) return fail(res, 404, 1404, "未知群 ID");
        let m = null;
        let fallbackNick = null;
        if (platform !== "qq") {
          seedPlatform(platform);
          m = findPlatformEntry(platform, "group", gid)?.meta.members?.[uid];
          fallbackNick = findPlatformEntry(platform, "user", uid)?.meta.nickname;
        } else {
          m = profileGroup(gid)?.members?.[uid];
          fallbackNick = profileUser(uid)?.nickname;
        }
        if (!m) {
          if (!fallbackNick) return fail(res, 404, 1404, "还没见过这个群成员");
          return ok(res, memberInfo(gid, uid, { nickname: fallbackNick, card: "", role: "member", last_seen: 0 }));
        }
        return ok(res, memberInfo(gid, uid, m));
      }
      case "/get_msg": {
        const mid = Number(params.message_id);
        if (!Number.isInteger(mid)) return fail(res, 400, 1400, "message_id 无效");
        let found = null;
        for (const file of [EVENTS, ADMIN_EVENTS]) {
          try {
            for (const line of fs.readFileSync(file, "utf8").split("\n")) {
              if (!line.trim()) continue;
              try {
                const ev = JSON.parse(line);
                if (ev.message_id === mid) found = ev;
              } catch {}
            }
          } catch {}
        }
        if (!found) {
          const reg = loadPlatformIdmap();
          for (const p of ["tg", "dc"]) {
            const file = platformChatlog(p);
            try {
              if (fs.statSync(file).size > 8 * 1024 * 1024) continue;
            } catch { continue; }
            for (const e of readEntries(file, 0).entries) {
              if (!e.obj) continue;
              const ev = convertRow(p, e.obj, e.start, reg);
              if (ev && ev.message_id === mid) found = ev;
            }
            if (found) break;
          }
          if (reg._dirty) savePlatformIdmap(reg);
        }
        if (!found) return fail(res, 404, 1404, "查不到这条消息（可能已被清理或不是入站消息）");
        return ok(res, {
          message_id: found.message_id,
          real_id: found.message_id,
          message_type: found.message_type,
          ...(found.group_id ? { group_id: found.group_id } : {}),
          sender: {
            user_id: found.user_id,
            nickname: found.sender?.nickname || "",
            card: found.sender?.card || "",
          },
          time: found.time,
          message: found.message,
          raw_message: found.raw_message ?? found.message,
        });
      }
      case "/get_avatar": {
        const size = Math.min(640, Math.max(40, Number(params.size) || 100));
        if (params.group_id) {
          const gid = Number(params.group_id);
          const platform = platformOfId(gid, "group");
          if (!platform) return fail(res, 404, 1404, "未知群 ID");
          if (platform !== "qq") {
            const entry = findPlatformEntry(platform, "group", gid);
            return sendPng(res, initialAvatarPng(
              groupDisplayName(platform, entry.key, entry.meta.name), gid, size));
          }
          const g = profileGroup(gid);
          return sendPng(res, initialAvatarPng(g?.name || `群${gid}`, gid, size));
        }
        const uid = Number(params.user_id) || selfId();
        if (uid === selfId()) {
          for (const cand of SELF_AVATAR_CANDIDATES) {
            try {
              const buf = fs.readFileSync(cand);
              if (buf.length > 8) return sendPng(res, buf);
            } catch {}
          }
          return sendPng(res, initialAvatarPng(NICKNAME, uid, size));
        }
        if (uid === ADMIN_ID) {
          return sendPng(res, initialAvatarPng(ADMIN_NAME, uid, size));
        }
        const platform = platformOfId(uid, "user");
        if (platform && platform !== "qq") {
          const entry = findPlatformEntry(platform, "user", uid);
          return sendPng(res, initialAvatarPng(
            entry.meta.owner ? OWNER_NAME : entry.meta.nickname || "?", uid, size));
        }
        const u = profileUser(uid);
        if (!u && !platform) return fail(res, 404, 1404, "未知用户 ID：还没见过这个人");
        return sendPng(res, initialAvatarPng(u?.nickname || `QQ用户${uid}`, uid, size));
      }
      default:
        return fail(res, 404, 1404, `未知接口 ${pathname}`);
    }
  } catch (e) {
    console.error(new Date().toISOString(), "request error", e.message);
    if (!res.headersSent) fail(res, 500, 1500, "内部错误");
  }
});

server.listen(PORT, HOST, () => {
  maybeAdminWelcome();
  console.log(
    new Date().toISOString(),
    `onebot-http listening on http://${HOST}:${PORT} mode=${modeLabel(loadPlatformMode())}` +
      (SEND_DRY_RUN ? " send-dry-run" : "")
  );
});
