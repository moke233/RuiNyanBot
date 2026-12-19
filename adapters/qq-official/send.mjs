#!/usr/bin/env node
// Send a QQ message as the bot (agent reply path).
//   node send.mjs --type group|c2c --target <openid> --content "文本" [--msg-id <id>]
//   node send.mjs --type group|c2c --target <openid> --image <path> [--content "配文"] [--msg-id <id>]
// With --msg-id it is a passive reply (group: 5 min window, c2c: 60 min);
// without, an active message (needs the platform permission enabled).
import { loadConfig, sendText, sendImage } from "./qq.mjs";

const args = {};
for (let i = 2; i < process.argv.length; i += 2) {
  args[process.argv[i].replace(/^--/, "")] = process.argv[i + 1];
}
if (!args.type || !args.target || (!args.content && !args.image)) {
  console.error("usage: send.mjs --type group|c2c --target <openid> --content <text> [--image <path>] [--msg-id <id>]");
  process.exit(2);
}
const cfg = loadConfig();
try {
  const r = args.image
    ? await sendImage(cfg, args.type, args.target, args.image, args.content || "", args["msg-id"])
    : await sendText(cfg, args.type, args.target, args.content, args["msg-id"]);
  console.log(JSON.stringify({ ok: true, id: r.id || null, timestamp: r.timestamp || null }));
} catch (e) {
  console.error(JSON.stringify({ ok: false, error: String(e.message || e).slice(0, 400) }));
  process.exit(1);
}
