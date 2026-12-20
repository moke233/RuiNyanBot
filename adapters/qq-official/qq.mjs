// Shared QQ official bot API helpers. Config (with secret) lives in
// config.json next to this file, mode 0600, never committed.
import { readFileSync, existsSync, appendFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const HERE = dirname(fileURLToPath(import.meta.url));
export const API = "https://api.sgroup.qq.com";

export function loadConfig() {
  const cfg = JSON.parse(readFileSync(join(HERE, "config.json"), "utf8"));
  if (!cfg.app_id || !cfg.app_secret) throw new Error("config.json missing app_id/app_secret");
  return cfg;
}

let tokenCache = { value: "", expiresAt: 0 };

export async function accessToken(cfg) {
  if (tokenCache.value && Date.now() < tokenCache.expiresAt - 60_000) return tokenCache.value;
  const r = await fetch("https://bots.qq.com/app/getAppAccessToken", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ appId: String(cfg.app_id), clientSecret: cfg.app_secret }),
    signal: AbortSignal.timeout(15_000),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.access_token) {
    throw new Error(`getAppAccessToken failed: HTTP ${r.status} ${JSON.stringify(d).slice(0, 200)}`);
  }
  tokenCache = { value: d.access_token, expiresAt: Date.now() + Number(d.expires_in || 7200) * 1000 };
  return tokenCache.value;
}

export async function api(cfg, method, path, body) {
  const token = await accessToken(cfg);
  const r = await fetch(API + path, {
    method,
    headers: { "Content-Type": "application/json", Authorization: `QQBot ${token}` },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(15_000),
  });
  const text = await r.text();
  let d = {};
  try { d = JSON.parse(text); } catch { d = { raw: text.slice(0, 300) }; }
  if (!r.ok) throw new Error(`${method} ${path} HTTP ${r.status}: ${JSON.stringify(d).slice(0, 300)}`);
  return d;
}

const msgSeq = () => Math.floor(Math.random() * 1_000_000_000);

// Possession event log: bot outbound messages, for the OneBot backend.
export function logOutbound(type, target, content) {
  if (process.env.POSSESSION_SEND) return; // client-sent: no echo
  try {
    mkdirSync(join(HERE, "possession"), { recursive: true });
    appendFileSync(join(HERE, "possession", "outbound.jsonl"),
      JSON.stringify({ ts: new Date().toISOString(), type, target,
        content: String(content).slice(0, 2000) }) + "\n", { mode: 0o600 });
  } catch {}
}

// Send a text message. type: "group" | "c2c". Pass msgId for passive reply.
export async function sendText(cfg, type, target, content, msgId) {
  const path = type === "group" ? `/v2/groups/${target}/messages` : `/v2/users/${target}/messages`;
  const body = { content: String(content).slice(0, 4000), msg_type: 0, msg_seq: msgSeq() };
  if (msgId) body.msg_id = msgId;
  const r = await api(cfg, "POST", path, body);
  logOutbound(type, target, body.content);
  return r;
}

// Markdown message (msg_type 2). In group chat, @user tags
// (<qqbot-at-user id="member_openid" />) only render in markdown.
export async function sendMarkdown(cfg, type, target, content, msgId) {
  const path = type === "group" ? `/v2/groups/${target}/messages` : `/v2/users/${target}/messages`;
  const body = { markdown: { content: String(content).slice(0, 4000) },
    msg_type: 2, msg_seq: msgSeq() };
  if (msgId) body.msg_id = msgId;
  const r = await api(cfg, "POST", path, body);
  logOutbound(type, target, body.markdown.content);
  return r;
}

// Mute a group member. Bot must be a group admin; only ordinary
// members can be muted (not owner/admins/bots). Official API:
// POST /v2/groups/{group_openid}/restrict_chat_setting
export async function muteMember(cfg, groupOpenid, memberOpenid, secs) {
  const expire = new Date(Date.now() + secs * 1000).toISOString();
  const path = `/v2/groups/${groupOpenid}/restrict_chat_setting`;
  try {
    return await api(cfg, "POST", path, {
      members: [{ op: "add", member_openid: memberOpenid, mute_expire_at: expire }],
    });
  } catch (e) {
    // Already muted: update the expiry instead.
    return api(cfg, "POST", path, {
      members: [{ op: "update", member_openid: memberOpenid, mute_expire_at: expire }],
    });
  }
}

// Lift a group mute (op: del on the same endpoint).
export async function unmuteMember(cfg, groupOpenid, memberOpenid) {
  const path = `/v2/groups/${groupOpenid}/restrict_chat_setting`;
  return api(cfg, "POST", path, {
    members: [{ op: "del", member_openid: memberOpenid,
      mute_expire_at: new Date().toISOString() }],
  });
}

// Send a local image (png/jpg) with optional caption.
export async function sendImage(cfg, type, target, imagePath, caption, msgId) {
  if (!existsSync(imagePath)) throw new Error(`image not found: ${imagePath}`);
  const data = readFileSync(imagePath).toString("base64");
  const upPath = type === "group" ? `/v2/groups/${target}/files` : `/v2/users/${target}/files`;
  const up = await api(cfg, "POST", upPath, { file_type: 1, file_data: data, srv_send_msg: false });
  if (!up.file_info) throw new Error(`upload returned no file_info: ${JSON.stringify(up).slice(0, 200)}`);
  const path = type === "group" ? `/v2/groups/${target}/messages` : `/v2/users/${target}/messages`;
  const body = {
    content: String(caption || "").slice(0, 4000),
    msg_type: 7,
    media: { file_info: up.file_info },
    msg_seq: msgSeq(),
  };
  if (msgId) body.msg_id = msgId;
  return api(cfg, "POST", path, body);
}
