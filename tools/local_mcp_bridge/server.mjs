#!/usr/bin/env node
/**
 * local_mcp_bridge / server.mjs
 * Direct local Streamable HTTP + OAuth 2.1 MCP Server for Cloud Web AI (Gemini / ChatGPT / Claude).
 * Designed to sit behind Cloudflare Tunnel (cloudflared --protocol http2):
 *   - Zero third-party relays, zero third-party AI reviewers, zero open registration.
 *   - Listens strictly on 127.0.0.1 (default port 8899).
 *   - Outward security: strict OAuth 2.1 redirect_uri allowlist + owner passcode login + PKCE S256 + timing-safe Bearer verification.
 *   - Inward speed: direct synchronous tool execution, batched agy-fast tools, live MAR_PROMPT.md injection.
 */

import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import { TOOLS, executeTool, loadLivePrompt, normalizeRoots, getRecentAudits, resolveHandDir, SHELL_EXE } from "./tools.mjs";
import { loadMergedConfig, issueClientToken, verifyClientToken, revokeClientToken, listClientTokens } from "./secrets_loader.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CFG_FILE = process.env.LOCAL_MCP_CONFIG || path.join(HERE, "config.json");
const HAND_DIR = resolveHandDir();
const STATE_URL_FILE = path.join(HAND_DIR, "tunnel_url.txt");
const HTTP_LOG_FILE = path.join(HAND_DIR, "http_debug.jsonl");
const SESSION_ID_RE = /^[A-Za-z0-9._:-]{1,128}$/;
const MAX_PERSISTED_SESSIONS = 128;

const sessionStoreCache = new Map(); // file -> { mtimeMs, size, store }

function getSessionsFile(handDir = null) {
  return path.join(handDir || resolveHandDir(), "sessions.json");
}

function cloneSessions(store) {
  const out = {};
  for (const [k, v] of Object.entries(store || {})) {
    if (v && typeof v === "object") out[k] = { ...v };
  }
  return out;
}

function replaceFileSyncSafe(tmp, file) {
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      fs.renameSync(tmp, file);
      return;
    } catch (err) {
      const code = err && err.code;
      if (attempt < 4 && (code === "EPERM" || code === "EBUSY" || code === "EACCES")) {
        const until = Date.now() + 8 * (attempt + 1);
        while (Date.now() < until) { /* brief sync backoff for Windows file lock */ }
        continue;
      }
      try {
        fs.copyFileSync(tmp, file);
        try { fs.unlinkSync(tmp); } catch {}
        return;
      } catch {
        try { fs.unlinkSync(tmp); } catch {}
        throw err;
      }
    }
  }
}

function saveSessionsStore(store, handDir = null) {
  const dir = handDir || resolveHandDir();
  const file = getSessionsFile(dir);
  const entries = Object.entries(store || {});
  if (entries.length > MAX_PERSISTED_SESSIONS) {
    entries.sort((a, b) => String((b[1] && b[1].lastSeenAt) || "").localeCompare(String((a[1] && a[1].lastSeenAt) || "")));
    entries.length = MAX_PERSISTED_SESSIONS;
  }
  const normalized = Object.fromEntries(entries);
  fs.mkdirSync(dir, { recursive: true });
  const tmp = `${file}.${process.pid}.${crypto.randomBytes(4).toString("hex")}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(normalized, null, 2) + "\n", "utf8");
  replaceFileSyncSafe(tmp, file);
  try {
    const st = fs.statSync(file);
    sessionStoreCache.set(file, { mtimeMs: st.mtimeMs, size: st.size, store: cloneSessions(normalized) });
  } catch {
    sessionStoreCache.set(file, { mtimeMs: -1, size: -1, store: cloneSessions(normalized) });
  }
}

function loadSessionsStore(handDir = null) {
  const file = getSessionsFile(handDir);
  const cached = sessionStoreCache.get(file);
  if (!fs.existsSync(file)) {
    sessionStoreCache.delete(file);
    return {};
  }
  try {
    const st = fs.statSync(file);
    if (cached && cached.mtimeMs === st.mtimeMs && cached.size === st.size) {
      return cloneSessions(cached.store);
    }
    const raw = fs.readFileSync(file, "utf8").trim();
    if (!raw) {
      // 空文件时不直接清空缓存里的已知会话，仅在无缓存时返回空对象
      return cached ? cloneSessions(cached.store) : {};
    }
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return cached ? cloneSessions(cached.store) : {};
    }
    sessionStoreCache.set(file, { mtimeMs: st.mtimeMs, size: st.size, store: cloneSessions(parsed) });
    return parsed;
  } catch {
    // 并发读撞车或瞬时读取失败时绝不覆写清空 sessions.json，回退内存缓存
    return cached ? cloneSessions(cached.store) : {};
  }
}

export function createMcpSession(principalHash, handDir = null) {
  const store = loadSessionsStore(handDir);
  const sid = "mcp-" + crypto.randomBytes(16).toString("hex");
  const now = new Date().toISOString();
  store[sid] = { principalHash: String(principalHash || ""), createdAt: now, lastSeenAt: now };
  saveSessionsStore(store, handDir);
  return sid;
}

export function validateMcpSession(sid, principalHash, handDir = null) {
  const clean = String(sid || "").trim();
  if (!clean || !SESSION_ID_RE.test(clean)) return false;
  const store = loadSessionsStore(handDir);
  const rec = store[clean];
  if (!rec || typeof rec !== "object") return false;
  if (String(rec.principalHash || "") !== String(principalHash || "")) return false;
  rec.lastSeenAt = new Date().toISOString();
  saveSessionsStore(store, handDir);
  return true;
}

export function deleteMcpSession(sid, principalHash, handDir = null) {
  const clean = String(sid || "").trim();
  if (!clean || !SESSION_ID_RE.test(clean)) return false;
  const store = loadSessionsStore(handDir);
  const rec = store[clean];
  if (!rec || typeof rec !== "object") return false;
  if (String(rec.principalHash || "") !== String(principalHash || "")) return false;
  delete store[clean];
  saveSessionsStore(store, handDir);
  return true;
}

function logHttp(ev) {
  if (!CFG || !CFG.debugHttp) return;
  try {
    fs.mkdirSync(HAND_DIR, { recursive: true });
    if (fs.existsSync(HTTP_LOG_FILE) && fs.statSync(HTTP_LOG_FILE).size > 2 * 1024 * 1024) {
      fs.writeFileSync(HTTP_LOG_FILE, "", "utf8");
    }
    fs.appendFileSync(HTTP_LOG_FILE, JSON.stringify({ ts: new Date().toISOString(), ...ev }) + "\n", "utf8");
  } catch {}
}
const VERSION = "1.0.1";
const PROTOCOL = "2025-11-25";
const SERVER_NAME = "local-hub-mcp";
const SESSION_GAP_MS = 20 * 60 * 1000;

const DEFAULT_ALLOWED_REDIRECT_HOSTS = [
  "gemini.google.com",
  "vertexaisearch.cloud.google.com",
  "oauth.googleusercontent.com",
  "oauth-redirect.googleusercontent.com",
  "oauth-redirect-sandbox.googleusercontent.com",
  "oauth-redirect-test.googleusercontent.com",
  "chatgpt.com",
  "platform.openai.com",
  "claude.ai",
  "127.0.0.1",
  "localhost",
];

const DEFAULT_ALLOWED_REDIRECT_SUFFIXES = [
  ".google.com",
  ".googleapis.com",
  ".openai.com",
  ".anthropic.com",
];

// ---------------- Config Management (external secrets outside Hub repo) ----------------

let CFG = loadMergedConfig(CFG_FILE);

// ---------------- Crypto & Auth Helpers ----------------

function timingSafeEqualStr(a, b) {
  const ba = Buffer.from(String(a || ""), "utf8");
  const bb = Buffer.from(String(b || ""), "utf8");
  if (ba.length !== bb.length || ba.length === 0) return false;
  return crypto.timingSafeEqual(ba, bb);
}

function isAllowedRedirectUri(uriStr) {
  let u;
  try { u = new URL(String(uriStr || "")); } catch { return false; }
  const host = u.hostname.toLowerCase();
  if (host === "127.0.0.1" || host === "localhost") {
    return u.protocol === "http:" || u.protocol === "https:";
  }
  if (u.protocol !== "https:") return false;
  const extras = Array.isArray(CFG.extraAllowedRedirectHosts)
    ? CFG.extraAllowedRedirectHosts.map((h) => String(h).toLowerCase())
    : [];
  if (DEFAULT_ALLOWED_REDIRECT_HOSTS.includes(host) || extras.includes(host)) return true;
  return DEFAULT_ALLOWED_REDIRECT_SUFFIXES.some((suf) => host.endsWith(suf));
}

// Single-use auth codes stored in memory (5-min expiry) + HMAC signature
const activeAuthCodes = new Map();
const authFailures = new Map(); // key -> { count, lockedUntil }
const AUTH_MAX_FAILURES = 5;
const AUTH_LOCK_MS = 5 * 60 * 1000;

function getClientKey(req) {
  return String(req.headers["cf-connecting-ip"] || req.headers["x-forwarded-for"] || req.socket.remoteAddress || "unknown").split(",")[0].trim();
}

function checkAuthRateLimit(req) {
  const key = getClientKey(req);
  const rec = authFailures.get(key);
  if (rec && rec.lockedUntil > Date.now()) {
    return { ok: false, retrySec: Math.ceil((rec.lockedUntil - Date.now()) / 1000) };
  }
  return { ok: true, key };
}

function recordAuthFailure(key) {
  const rec = authFailures.get(key) || { count: 0, lockedUntil: 0 };
  rec.count += 1;
  if (rec.count >= AUTH_MAX_FAILURES) {
    rec.lockedUntil = Date.now() + AUTH_LOCK_MS;
    rec.count = 0;
  }
  authFailures.set(key, rec);
}

function clearAuthFailure(key) {
  authFailures.delete(key);
}

function isValidPkceChallenge(codeChallenge, codeChallengeMethod) {
  const method = String(codeChallengeMethod || "").toUpperCase();
  const ch = String(codeChallenge || "");
  return method === "S256" && /^[A-Za-z0-9\-_]{43,128}$/.test(ch);
}

function issueCsrfToken({ redirectUri, state, codeChallenge, codeChallengeMethod = "S256", clientId = "" }) {
  const exp = Date.now() + 10 * 60 * 1000;
  const payload = `${exp}|${redirectUri}|${state}|${codeChallenge}|${codeChallengeMethod}|${clientId}`;
  const sig = crypto.createHmac("sha256", CFG.oauthSigningKey).update(payload).digest("base64url").slice(0, 24);
  return `${exp}.${sig}`;
}

function verifyCsrfToken(token, { redirectUri, state, codeChallenge, codeChallengeMethod = "S256", clientId = "" }) {
  const parts = String(token || "").split(".");
  if (parts.length !== 2) return false;
  const exp = Number(parts[0]);
  if (!Number.isFinite(exp) || exp < Date.now()) return false;
  const payload = `${exp}|${redirectUri}|${state}|${codeChallenge}|${codeChallengeMethod}|${clientId}`;
  const expected = crypto.createHmac("sha256", CFG.oauthSigningKey).update(payload).digest("base64url").slice(0, 24);
  return timingSafeEqualStr(parts[1], expected);
}

function issueAuthCode({ redirectUri, codeChallenge, codeChallengeMethod, clientId }) {
  if (!isValidPkceChallenge(codeChallenge, codeChallengeMethod)) {
    throw new Error("PKCE S256 code_challenge is required");
  }
  const nonce = crypto.randomBytes(18).toString("base64url");
  const exp = Date.now() + 5 * 60 * 1000;
  const sig = crypto.createHmac("sha256", CFG.oauthSigningKey).update(`${nonce}:${exp}`).digest("base64url").slice(0, 20);
  const code = `${nonce}.${sig}`;
  activeAuthCodes.set(code, {
    redirectUri: String(redirectUri || ""),
    codeChallenge: String(codeChallenge),
    codeChallengeMethod: "S256",
    clientId: String(clientId || ""),
    exp,
  });
  // Prune expired codes
  const now = Date.now();
  for (const [k, v] of activeAuthCodes.entries()) {
    if (v.exp < now) activeAuthCodes.delete(k);
  }
  return code;
}

function consumeAuthCode(rawCode, redirectUri, codeVerifier, clientId = "") {
  let code = String(rawCode || "").trim();
  try { code = new URLSearchParams(code).get("code") || code; } catch {}
  const rec = activeAuthCodes.get(code);
  if (!rec) {
    logHttp({ ev: "token_fail", reason: "code_not_found", codeLen: code.length, activeCount: activeAuthCodes.size });
    return { ok: false, error: "invalid_grant", desc: "授权码无效或已被使用" };
  }
  activeAuthCodes.delete(code);
  if (rec.exp < Date.now()) {
    logHttp({ ev: "token_fail", reason: "code_expired" });
    return { ok: false, error: "invalid_grant", desc: "授权码已过期" };
  }
  const gotRedir = String(redirectUri || "");
  if (!gotRedir || !rec.redirectUri || gotRedir !== rec.redirectUri) {
    logHttp({ ev: "token_fail", reason: "redirect_mismatch", got: gotRedir, expected: rec.redirectUri });
    return { ok: false, error: "invalid_grant", desc: "缺少或不匹配的 redirect_uri" };
  }
  const gotClient = String(clientId || "");
  if ((rec.clientId || gotClient) && gotClient !== rec.clientId) {
    logHttp({ ev: "token_fail", reason: "client_id_mismatch" });
    return { ok: false, error: "invalid_grant", desc: "client_id 与授权请求不匹配" };
  }
  const verifier = String(codeVerifier || "");
  if (!rec.codeChallenge || !verifier) {
    logHttp({ ev: "token_fail", reason: "missing_pkce_verifier", method: rec.codeChallengeMethod });
    return { ok: false, error: "invalid_grant", desc: "缺少 PKCE code_verifier" };
  }
  if (String(rec.codeChallengeMethod || "").toUpperCase() !== "S256") {
    logHttp({ ev: "token_fail", reason: "unsupported_pkce_method", method: rec.codeChallengeMethod });
    return { ok: false, error: "invalid_grant", desc: "仅支持 PKCE S256 校验" };
  }
  const expected = crypto.createHash("sha256").update(verifier).digest("base64url");
  if (!timingSafeEqualStr(expected, rec.codeChallenge)) {
    logHttp({ ev: "token_fail", reason: "pkce_mismatch", method: rec.codeChallengeMethod });
    return { ok: false, error: "invalid_grant", desc: "PKCE 校验失败" };
  }
  logHttp({ ev: "token_ok", hasPkce: true });
  return { ok: true };
}

function getLiveTunnelUrl() {
  if (CFG.publicUrl && /^https?:\/\//i.test(CFG.publicUrl)) return CFG.publicUrl.replace(/\/+$/, "");
  try {
    if (fs.existsSync(STATE_URL_FILE)) {
      const s = fs.readFileSync(STATE_URL_FILE, "utf8").trim().replace(/\/+$/, "");
      if (/^https?:\/\//i.test(s)) return s;
    }
  } catch {}
  return "";
}

function isDirectLocalRequest(req) {
  if (req.headers["x-hub-mcp-via-bridge"] || req.headers["cf-connecting-ip"] || req.headers["x-forwarded-for"] || req.headers["x-forwarded-host"]) {
    return false;
  }
  const remote = req.socket.remoteAddress;
  if (remote !== "127.0.0.1" && remote !== "::1" && remote !== "::ffff:127.0.0.1") {
    return false;
  }
  const host = String(req.headers.host || "");
  return /^(127\.0\.0\.1|localhost)(:\d+)?$/i.test(host);
}

function publicOrigin(req) {
  if (isDirectLocalRequest(req)) {
    const host = String(req.headers.host || `127.0.0.1:${CFG.port}`);
    return `http://${host}`;
  }
  const live = getLiveTunnelUrl();
  if (live) return live;
  const host = String(req.headers["x-forwarded-host"] || req.headers.host || `127.0.0.1:${CFG.port}`);
  const isLocal = /^(127\.0\.0\.1|localhost)(:\d+)?$/i.test(host);
  const proto = isLocal ? "http" : "https";
  return `${proto}://${host}`;
}

// ---------------- HTTP / MCP Response Helpers ----------------

const CORS_HEADERS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET,POST,HEAD,DELETE,OPTIONS",
  "access-control-allow-headers": "content-type,authorization,mcp-session-id,mcp-protocol-version,accept",
  "access-control-expose-headers": "mcp-session-id,mcp-protocol-version,www-authenticate",
};

function sendJson(res, status, body, extra = {}) {
  res.writeHead(status, {
    ...CORS_HEADERS,
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    ...extra,
  });
  res.end(JSON.stringify(body));
}

function sendHtml(res, status, html) {
  res.writeHead(status, {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "x-frame-options": "DENY",
  });
  res.end(html);
}

function readBody(req, maxBytes = 2_000_000) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (c) => {
      total += c.length;
      if (total > maxBytes) {
        reject(new Error("Body too large"));
        req.destroy();
        return;
      }
      chunks.push(c);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function toMcpContent(reply) {
  if (reply && reply.ok) {
    const res = reply.result;
    if (res && typeof res === "object" && typeof res.data_url === "string") {
      const m = /^data:([^;]+);base64,([\s\S]*)$/.exec(res.data_url);
      if (m) return { content: [{ type: "image", data: m[2], mimeType: m[1] }] };
    }
    return { content: [{ type: "text", text: typeof res === "string" ? res : JSON.stringify(res, null, 2) }] };
  }
  return { content: [{ type: "text", text: JSON.stringify(reply || { ok: false, error: "unknown" }, null, 2) }], isError: true };
}

function getMcpAuthPrincipal(req) {
  const bearer = String(req.headers.authorization || "").match(/^Bearer\s+(.+)$/i)?.[1] || "";
  const verified = verifyClientToken(CFG, bearer);
  if (!verified || !verified.ok) return { ok: false, principalHash: "" };
  const principalHash = crypto.createHash("sha256").update(bearer).digest("hex");
  return { ok: true, principalHash };
}

// ---------------- Local Owner Authorize Page ----------------

function renderAuthorizePage({ clientId, redirectUri, state, codeChallenge, codeChallengeMethod, scope, csrfToken = "", errorMsg = "" }) {
  let redirectHost = "";
  try { redirectHost = new URL(redirectUri).host; } catch {}
  const csrf = csrfToken || issueCsrfToken({ redirectUri, state, codeChallenge, codeChallengeMethod, clientId });
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Local Hub MCP · 负责人授权确认</title>
<style>
  body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background: #0f172a; color: #e2e8f0; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 28px; max-width: 440px; width: 92%; box-shadow: 0 20px 50px rgba(0,0,0,.45); }
  h1 { margin: 0 0 8px; font-size: 20px; color: #f8fafc; }
  p { margin: 8px 0; font-size: 14px; color: #cbd5e1; line-height: 1.6; }
  .badge { display: inline-block; background: #064e3b; color: #6ee7b7; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; margin-bottom: 12px; }
  .box { background: #0f172a; border: 1px solid #334155; border-radius: 8px; padding: 10px 12px; font-family: ui-monospace, monospace; font-size: 12px; word-break: break-all; margin: 12px 0; color: #93c5fd; }
  label { display: block; font-size: 13px; margin: 14px 0 6px; color: #f1f5f9; font-weight: 600; }
  input[type=password] { width: 100%; box-sizing: border-box; padding: 10px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #f8fafc; font-size: 15px; }
  button { width: 100%; margin-top: 16px; padding: 11px; border: 0; border-radius: 8px; background: #2563eb; color: #fff; font-size: 15px; font-weight: 600; cursor: pointer; }
  button:hover { background: #1d4ed8; }
  .err { background: #7f1d1d; color: #fecaca; padding: 8px 12px; border-radius: 8px; font-size: 13px; margin-bottom: 12px; }
</style>
</head>
<body>
  <div class="card">
    <div class="badge">私有直连 · OAuth 2.1 + PKCE</div>
    <h1>确认授权云端 AI 接入本机 Hub</h1>
    <p>回调域名已通过官方白名单校验：</p>
    <div class="box">${escapeHtml(redirectHost || redirectUri)}</div>
    ${errorMsg ? `<div class="err">${escapeHtml(errorMsg)}</div>` : ""}
    <form method="POST" action="/authorize">
      <input type="hidden" name="client_id" value="${escapeHtml(clientId)}">
      <input type="hidden" name="redirect_uri" value="${escapeHtml(redirectUri)}">
      <input type="hidden" name="state" value="${escapeHtml(state)}">
      <input type="hidden" name="code_challenge" value="${escapeHtml(codeChallenge)}">
      <input type="hidden" name="code_challenge_method" value="${escapeHtml(codeChallengeMethod)}">
      <input type="hidden" name="scope" value="${escapeHtml(scope)}">
      <input type="hidden" name="csrf_token" value="${escapeHtml(csrf)}">
      <label for="passcode">请输入本机终端 / 控制台显示的负责人授权口令：</label>
      <input id="passcode" name="passcode" type="password" autocomplete="off" required autofocus placeholder="在 127.0.0.1:${CFG.port} 或启动黑框里查看">
      <button type="submit">允许授权并跳回客户端</button>
    </form>
  </div>
</body>
</html>`;
}

// ---------------- Local Dashboard (127.0.0.1 ONLY) ----------------

function renderLocalDashboard() {
  const tunnel = getLiveTunnelUrl();
  const mcpUrl = tunnel ? `${tunnel}/mcp` : `http://127.0.0.1:${CFG.port}/mcp`;
  const roots = normalizeRoots(CFG);
  const audits = getRecentAudits(30);
  const tokens = listClientTokens(CFG);
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Local Hub MCP 本地控制台</title>
<style>
  body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background: #0f172a; color: #e2e8f0; max-width: 920px; margin: 28px auto; padding: 0 20px; line-height: 1.6; }
  h1 { font-size: 22px; margin-bottom: 4px; }
  .sub { color: #94a3b8; font-size: 13px; margin-bottom: 20px; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 18px 20px; margin-bottom: 16px; }
  .card h2 { margin: 0 0 10px; font-size: 16px; color: #f8fafc; }
  .mono { font-family: ui-monospace, Consolas, monospace; background: #0f172a; padding: 8px 12px; border-radius: 8px; border: 1px solid #334155; word-break: break-all; font-size: 13px; color: #93c5fd; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-top: 8px; }
  button { background: #2563eb; color: #fff; border: 0; border-radius: 8px; padding: 7px 14px; cursor: pointer; font-size: 13px; font-weight: 600; }
  button:hover { background: #1d4ed8; }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
  .rw { background: #064e3b; color: #6ee7b7; }
  .ro { background: #78350f; color: #fde68a; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #334155; }
  th { color: #94a3b8; }
</style>
</head>
<body>
  <h1>Local Hub MCP 本地控制台</h1>
  <div class="sub">版本 v${VERSION} · 仅监听 127.0.0.1:${CFG.port} · 终端：${escapeHtml(SHELL_EXE)} · 工具数：${TOOLS.length}</div>

  <div class="card">
    <h2>1. 给云端网页 AI 填的 MCP 链接</h2>
    <div class="mono" id="mcpUrl">${escapeHtml(mcpUrl)}</div>
    <div class="row">
      <button onclick="navigator.clipboard.writeText(document.getElementById('mcpUrl').textContent)">复制 MCP 链接</button>
      <span style="font-size:13px;color:#94a3b8">${tunnel ? "公网隧道已就绪" : "等待隧道地址写入（若未开隧道则仅本地可用）"}</span>
    </div>
    <p style="margin:12px 0 4px;font-size:13px">OAuth 弹窗授权口令（存于库外密钥文件，不进任何日志；点下方按钮查看）：</p>
    <div class="row">
      <button onclick="document.getElementById('pass').style.display=document.getElementById('pass').style.display==='none'?'block':'none'">显示/隐藏授权口令</button>
      <span style="font-size:12px;color:#94a3b8">库外密钥：<code>${escapeHtml(CFG.secretsFile || "")}</code></span>
    </div>
    <div class="mono" id="pass" style="display:none;margin-top:8px">${escapeHtml(CFG.ownerPasscode)}</div>
  </div>

  <div class="card">
    <h2>2. 已签发客户端票据（可过期 / 可一键撤销，共 ${tokens.length} 条）</h2>
    <table>
      <thead><tr><th>ID</th><th>客户端</th><th>到期时间</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>
        ${tokens.length ? tokens.map((t) => `<tr><td><code>${escapeHtml(t.id)}</code></td><td>${escapeHtml(t.clientId)}</td><td>${escapeHtml(t.expiresAt.slice(0, 19).replace("T", " "))}</td><td>${t.active ? "有效" : (t.revoked ? "已撤销" : "已过期")}</td><td>${t.active ? `<form method="POST" action="/admin/revoke" style="margin:0"><input type="hidden" name="id" value="${escapeHtml(t.id)}"><button type="submit" style="background:#b91c1c;padding:3px 8px;font-size:12px">撤销</button></form>` : "-"}</td></tr>`).join("") : `<tr><td colspan="5" style="color:#64748b">尚无独立 OAuth 客户端票据</td></tr>`}
      </tbody>
    </table>
    <div style="margin-top:8px;font-size:12px;color:#94a3b8">兼容旧主票据模式：${CFG.allowLegacyMasterToken !== false ? "开启（平滑过渡中，重绑域名后可关闭）" : "已关闭"}</div>
  </div>

  <div class="card">
    <h2>3. 常用工作区登记（${CFG.allowAllLocalDrives ? "全电脑同级读写模式 · OS 核心目录与库外密钥写删保护" : "严格工作区模式"}）</h2>
    ${roots.map((r) => `<div style="margin:6px 0"><span class="pill ${r.mode}">${r.mode.toUpperCase()}</span> <code>${escapeHtml(r.path)}</code></div>`).join("")}
    <div style="margin-top:8px;font-size:12px;color:#94a3b8">配置文件：<code>${escapeHtml(CFG_FILE)}</code>（不含明文密钥）</div>
  </div>

  <div class="card">
    <h2>4. 最近调用审计（共 ${audits.length} 条）</h2>
    <table>
      <thead><tr><th>时间</th><th>工具</th><th>摘要</th><th>耗时</th></tr></thead>
      <tbody>
        ${audits.length ? audits.map((a) => `<tr><td>${escapeHtml(String(a.ts || "").slice(11, 19))}</td><td><code>${escapeHtml(a.tool)}</code></td><td>${escapeHtml(a.path || a.cwd || a.target || a.reason || (a.ok === false ? a.error : "OK"))}</td><td>${a.ms != null ? a.ms + "ms" : "-"}</td></tr>`).join("") : `<tr><td colspan="4" style="color:#64748b">尚无调用记录</td></tr>`}
      </tbody>
    </table>
  </div>
</body>
</html>`;
}

// ---------------- Main HTTP Server ----------------

let lastToolCallAt = 0;

async function handleMcpPost(req, res, auth) {
  const raw = await readBody(req);
  let msg;
  try { msg = JSON.parse(raw); }
  catch { return sendJson(res, 400, { jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }); }

  const items = Array.isArray(msg) ? msg : [msg];
  const hasInit = items.some((it) => it && it.method === "initialize");
  if (hasInit && items.length > 1) {
    return sendJson(res, 400, { jsonrpc: "2.0", id: null, error: { code: -32600, message: "initialize must not be batched with other requests" } });
  }

  let sid = "";
  if (hasInit) {
    sid = createMcpSession(auth.principalHash);
  } else {
    const incoming = String(req.headers["mcp-session-id"] || "").trim();
    if (!incoming) {
      return sendJson(res, 400, { jsonrpc: "2.0", id: null, error: { code: -32600, message: "Missing Mcp-Session-Id header" } });
    }
    if (!validateMcpSession(incoming, auth.principalHash)) {
      return sendJson(res, 404, { jsonrpc: "2.0", id: null, error: { code: -32004, message: "Unknown or terminated MCP session" } });
    }
    sid = incoming;
  }

  const rpcOne = async (item) => {
    const id = item && item.id;
    const method = item && item.method;
    const isNotif = id === undefined || id === null;

    if (method === "initialize") {
      if (isNotif) return null;
      return {
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: (item.params && item.params.protocolVersion) || PROTOCOL,
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: SERVER_NAME, version: VERSION },
          instructions: loadLivePrompt(CFG),
        },
      };
    }
    if (method === "ping") return isNotif ? null : { jsonrpc: "2.0", id, result: {} };
    if (method === "tools/list") return isNotif ? null : { jsonrpc: "2.0", id, result: { tools: TOOLS } };
    if (method === "tools/call") {
      if (isNotif) return null;
      const name = item.params && item.params.name;
      const args = (item.params && item.params.arguments) || {};
      const now = Date.now();
      const needGuide = name !== "hub_boot" && (!lastToolCallAt || now - lastToolCallAt > SESSION_GAP_MS);
      lastToolCallAt = now;
      const reply = await executeTool(name, args, CFG);
      const mcpOut = toMcpContent(reply);
      if (needGuide) {
        mcpOut.content = [{ type: "text", text: loadLivePrompt(CFG) }, ...(mcpOut.content || [])];
      }
      return { jsonrpc: "2.0", id, result: mcpOut };
    }
    if (method && method.startsWith("notifications/")) return null;
    if (isNotif) return null;
    return { jsonrpc: "2.0", id, error: { code: -32601, message: `Method not found: ${method}` } };
  };

  let out;
  if (Array.isArray(msg)) {
    const arr = [];
    for (const item of msg) {
      const r = await rpcOne(item);
      if (r) arr.push(r);
    }
    out = arr.length ? arr : null;
  } else {
    out = await rpcOne(msg);
  }

  if (!out) {
    res.writeHead(202, { ...CORS_HEADERS, "mcp-session-id": sid });
    return res.end();
  }

  const accept = String(req.headers.accept || "");
  if (accept.includes("text/event-stream")) {
    res.writeHead(200, {
      ...CORS_HEADERS,
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-store, no-transform",
      "mcp-protocol-version": PROTOCOL,
      "mcp-session-id": sid,
    });
    return res.end(`event: message\ndata: ${JSON.stringify(out)}\n\n`);
  }

  return sendJson(res, 200, out, {
    "mcp-protocol-version": PROTOCOL,
    "mcp-session-id": sid,
  });
}

export function createServer() {
  return http.createServer(async (req, res) => {
    try {
      const origin = publicOrigin(req);
      const url = new URL(req.url || "/", origin);
      const p = url.pathname;
      const tReq = Date.now();
      res.on("finish", () => {
        if (p !== "/health" && p !== "/") {
          logHttp({
            method: req.method,
            path: p,
            status: res.statusCode,
            accept: String(req.headers.accept || ""),
            ct: String(req.headers["content-type"] || ""),
            hasAuth: Boolean(req.headers.authorization),
            qKeys: [...url.searchParams.keys()],
            ms: Date.now() - tReq,
          });
        }
      });

      if (req.method === "OPTIONS") {
        res.writeHead(204, CORS_HEADERS);
        return res.end();
      }

      if (p === "/health") {
        return sendJson(res, 200, { ok: true, name: SERVER_NAME, version: VERSION, protocol: PROTOCOL, tools: TOOLS.length });
      }

      // Local-only dashboard (never exposed over public tunnel or bridge!)
      const isDirectLocal = isDirectLocalRequest(req);

      if (p === "/" && req.method === "GET") {
        if (isDirectLocal) return sendHtml(res, 200, renderLocalDashboard());
        return sendJson(res, 200, { ok: true, service: SERVER_NAME, status: "ready" });
      }

      if (p === "/admin/revoke" && req.method === "POST") {
        if (!isDirectLocal) return sendJson(res, 403, { ok: false, error: "local_only" });
        const form = new URLSearchParams(await readBody(req));
        const targetId = form.get("id") || "";
        const revoked = targetId ? revokeClientToken(CFG, targetId) : 0;
        if (String(req.headers.accept || "").includes("text/html")) {
          res.writeHead(303, { location: "/" });
          return res.end();
        }
        return sendJson(res, 200, { ok: true, revoked });
      }

      // ---- OAuth 2.1 Discovery (RFC 9728 + RFC 8414) ----
      if (p === "/.well-known/oauth-protected-resource" || p.startsWith("/.well-known/oauth-protected-resource/")) {
        return sendJson(res, 200, {
          resource: `${origin}/mcp`,
          authorization_servers: [origin],
          scopes_supported: ["mcp"],
          bearer_methods_supported: ["header"],
        });
      }

      if (p === "/.well-known/oauth-authorization-server" || p === "/.well-known/oauth-authorization-server/mcp" || p === "/.well-known/openid-configuration") {
        return sendJson(res, 200, {
          issuer: origin,
          authorization_endpoint: `${origin}/authorize`,
          token_endpoint: `${origin}/token`,
          registration_endpoint: `${origin}/register`,
          response_types_supported: ["code"],
          grant_types_supported: ["authorization_code"],
          code_challenge_methods_supported: ["S256"],
          token_endpoint_auth_methods_supported: ["none"],
          scopes_supported: ["mcp"],
        });
      }

      // Dynamic Client Registration (RFC 7591) — validates redirect_uris against allowlist
      if (p === "/register" && req.method === "POST") {
        let body = {};
        try { body = JSON.parse(await readBody(req)); } catch {}
        const redirectUris = Array.isArray(body.redirect_uris) ? body.redirect_uris : [];
        if (redirectUris.some((u) => !isAllowedRedirectUri(u))) {
          return sendJson(res, 400, { error: "invalid_redirect_uri", error_description: "回调域名不在官方白名单内" });
        }
        return sendJson(res, 201, {
          client_id: body.client_id || "mcp-client-" + crypto.randomBytes(4).toString("hex"),
          client_secret: "",
          redirect_uris: redirectUris,
          grant_types: ["authorization_code"],
          response_types: ["code"],
          token_endpoint_auth_method: "none",
        });
      }

      // OAuth /authorize — strictly requires allowed redirect_uri, PKCE S256, AND owner passcode!
      if (p === "/authorize" && req.method === "GET") {
        const redirectUri = url.searchParams.get("redirect_uri") || "";
        const codeChallenge = url.searchParams.get("code_challenge") || "";
        const codeChallengeMethod = (url.searchParams.get("code_challenge_method") || "").toUpperCase();
        if (!isAllowedRedirectUri(redirectUri)) {
          return sendJson(res, 400, { error: "invalid_redirect_uri", error_description: `拒绝未授权的回调域名：${redirectUri}` });
        }
        if (!isValidPkceChallenge(codeChallenge, codeChallengeMethod)) {
          return sendJson(res, 400, { error: "invalid_request", error_description: "OAuth 2.1 强制要求有效的 PKCE S256 code_challenge" });
        }
        return sendHtml(res, 200, renderAuthorizePage({
          clientId: url.searchParams.get("client_id") || "",
          redirectUri,
          state: url.searchParams.get("state") || "",
          codeChallenge,
          codeChallengeMethod,
          scope: url.searchParams.get("scope") || "mcp",
        }));
      }

      if (p === "/authorize" && req.method === "POST") {
        const rl = checkAuthRateLimit(req);
        if (!rl.ok) {
          return sendJson(res, 429, { error: "too_many_requests", error_description: `口令错误次数过多，请 ${rl.retrySec} 秒后再试` });
        }
        const form = new URLSearchParams(await readBody(req));
        const redirectUri = form.get("redirect_uri") || "";
        const passcode = form.get("passcode") || "";
        const state = form.get("state") || "";
        const clientId = form.get("client_id") || "";
        const codeChallenge = form.get("code_challenge") || "";
        const codeChallengeMethod = (form.get("code_challenge_method") || "").toUpperCase();
        const scope = form.get("scope") || "mcp";
        const csrfToken = form.get("csrf_token") || "";

        if (!isAllowedRedirectUri(redirectUri)) {
          return sendJson(res, 400, { error: "invalid_redirect_uri", error_description: "回调域名不在白名单内" });
        }
        if (!isValidPkceChallenge(codeChallenge, codeChallengeMethod)) {
          return sendJson(res, 400, { error: "invalid_request", error_description: "OAuth 2.1 强制要求有效的 PKCE S256 code_challenge" });
        }
        if (!verifyCsrfToken(csrfToken, { redirectUri, state, codeChallenge, codeChallengeMethod, clientId })) {
          return sendHtml(res, 403, renderAuthorizePage({
            clientId, redirectUri, state, codeChallenge, codeChallengeMethod, scope,
            errorMsg: "授权页面已过期或校验失败，请重新输入口令提交。",
          }));
        }
        if (!timingSafeEqualStr(passcode.trim(), CFG.ownerPasscode)) {
          recordAuthFailure(rl.key);
          return sendHtml(res, 401, renderAuthorizePage({
            clientId, redirectUri, state, codeChallenge, codeChallengeMethod, scope,
            errorMsg: "授权口令不正确，请核对本机控制台或启动窗口里显示的口令。",
          }));
        }
        clearAuthFailure(rl.key);
        const code = issueAuthCode({ redirectUri, codeChallenge, codeChallengeMethod, clientId });
        const target = new URL(redirectUri);
        target.searchParams.set("code", code);
        if (state) target.searchParams.set("state", state);
        const destUrl = target.toString();
        logHttp({ ev: "authorize_ok", redirHost: target.host, hasState: Boolean(state), hasPkce: true });
        // Use a 200 HTML top-level GET trampoline instead of POST->302 so Chromium preserves SameSite=Lax OAuth cookies on Google's callback!
        if (String(req.headers.accept || "").includes("text/html")) {
          const safeJsUrl = JSON.stringify(destUrl).replace(/</g, "\\u003c");
          return sendHtml(
            res,
            200,
            `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>授权成功，正在跳回...</title></head><body style="font-family:system-ui;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0"><div style="text-align:center"><h2>授权成功，正在跳回 Gemini...</h2><p><a id="go" href="${escapeHtml(destUrl)}" style="color:#60a5fa">若未自动跳转，请点这里继续</a></p></div><script>window.location.replace(${safeJsUrl});</script></body></html>`
          );
        }
        res.writeHead(302, { location: destUrl, "cache-control": "no-store" });
        return res.end();
      }

      if (p === "/token" && req.method === "POST") {
        const raw = await readBody(req);
        let params;
        if (String(req.headers["content-type"] || "").includes("application/json")) {
          const obj = JSON.parse(raw || "{}");
          params = new URLSearchParams(obj);
        } else {
          params = new URLSearchParams(raw);
        }
        const grantType = params.get("grant_type") || "";
        if (grantType !== "authorization_code") {
          return sendJson(res, 400, { error: "unsupported_grant_type", error_description: "仅支持 authorization_code" });
        }
        let clientId = params.get("client_id") || "";
        if (!clientId && /^Basic\s+/i.test(String(req.headers.authorization || ""))) {
          try {
            const dec = Buffer.from(String(req.headers.authorization).replace(/^Basic\s+/i, ""), "base64").toString("utf8");
            clientId = dec.split(":")[0] || "";
          } catch {}
        }
        logHttp({
          ev: "token_req",
          keys: [...params.keys()],
          grant_type: grantType,
          hasCode: Boolean(params.get("code")),
          hasVerifier: Boolean(params.get("code_verifier")),
          redir: params.get("redirect_uri") || "",
        });
        const check = consumeAuthCode(params.get("code"), params.get("redirect_uri"), params.get("code_verifier"), clientId);
        if (!check.ok) {
          return sendJson(res, 400, { error: check.error, error_description: check.desc });
        }
        const issued = issueClientToken(CFG, { clientId: clientId || "oauth-client", scope: "mcp" });
        return sendJson(res, 200, {
          access_token: issued.accessToken,
          token_type: "Bearer",
          expires_in: issued.expiresIn,
          scope: "mcp",
          token_id: issued.id,
        });
      }

      // ---- Streamable HTTP MCP Endpoint (/mcp) ----
      if (p === "/mcp") {
        if (req.method === "HEAD") {
          res.writeHead(200, { ...CORS_HEADERS, "content-type": "application/json", "content-length": "0", "cache-control": "no-store" });
          return res.end();
        }
        const auth = getMcpAuthPrincipal(req);
        if (!auth.ok) {
          return sendJson(
            res,
            401,
            { jsonrpc: "2.0", id: null, error: { code: -32001, message: "Unauthorized MCP token" } },
            { "www-authenticate": `Bearer resource_metadata="${origin}/.well-known/oauth-protected-resource/mcp"` }
          );
        }
        if (req.method === "DELETE") {
          const incoming = String(req.headers["mcp-session-id"] || "").trim();
          if (!incoming) {
            return sendJson(res, 400, { jsonrpc: "2.0", id: null, error: { code: -32600, message: "Missing Mcp-Session-Id header" } });
          }
          if (!deleteMcpSession(incoming, auth.principalHash)) {
            return sendJson(res, 404, { jsonrpc: "2.0", id: null, error: { code: -32004, message: "Unknown or terminated MCP session" } });
          }
          res.writeHead(204, CORS_HEADERS);
          return res.end();
        }
        if (req.method === "GET") {
          const incoming = String(req.headers["mcp-session-id"] || "").trim();
          if (!incoming) {
            return sendJson(res, 400, { jsonrpc: "2.0", id: null, error: { code: -32600, message: "Missing Mcp-Session-Id header" } });
          }
          if (!validateMcpSession(incoming, auth.principalHash)) {
            return sendJson(res, 404, { jsonrpc: "2.0", id: null, error: { code: -32004, message: "Unknown or terminated MCP session" } });
          }
          res.writeHead(200, {
            ...CORS_HEADERS,
            "content-type": "text/event-stream; charset=utf-8",
            "cache-control": "no-store, no-transform",
            "mcp-session-id": incoming,
          });
          res.write(`event: endpoint\ndata: /mcp\n\n`);
          const timer = setInterval(() => {
            try { res.write(": keepalive\n\n"); } catch {}
          }, 20000);
          req.on("close", () => clearInterval(timer));
          return;
        }
        if (req.method === "POST") {
          return await handleMcpPost(req, res, auth);
        }
        res.writeHead(405, { ...CORS_HEADERS, allow: "GET, POST, HEAD, DELETE, OPTIONS" });
        return res.end();
      }

      return sendJson(res, 404, { ok: false, error: "not_found" });
    } catch (err) {
      return sendJson(res, 500, { ok: false, error: String(err && err.message ? err.message : err) });
    }
  });
}

// Start directly when executed as main entry
const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const port = Number(process.env.LOCAL_MCP_PORT || CFG.port || 8899);
  const server = createServer();
  server.listen(port, "127.0.0.1", () => {
    console.log("=======================================================");
    console.log(`  Local Hub MCP v${VERSION} started!`);
    console.log(`  Local Console : http://127.0.0.1:${port}`);
    console.log(`  Secrets Mode  : external (passcode never logged)`);
    console.log(`  Tools Loaded  : ${TOOLS.length}`);
    console.log("=======================================================");
  });
}
