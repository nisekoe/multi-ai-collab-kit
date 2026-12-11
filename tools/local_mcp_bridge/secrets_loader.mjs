/**
 * local_mcp_bridge / secrets_loader.mjs
 * 库外密钥隔离存储 + 可吊销、带有效期的独立客户端 OAuth Access Token 管理。
 * 零外部 npm 依赖，运行于 Node.js 20+。
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import crypto from "node:crypto";

export const DEFAULT_SECRETS_DIR =
  process.env.ARCHIVE_SECRETS_DIR ||
  (process.platform === "win32"
    ? path.join(process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local"), "agent-archive", "secrets")
    : path.join(os.homedir(), ".config", "agent-archive", "secrets"));

export const DEFAULT_SECRETS_FILE = path.join(DEFAULT_SECRETS_DIR, "local_mcp_bridge.secrets.json");
export const DEFAULT_TOKENS_FILE = path.join(DEFAULT_SECRETS_DIR, "local_mcp_bridge.tokens.json");

export const SECRET_KEYS = ["mcpToken", "ownerPasscode", "oauthSigningKey", "workerSecret", "tunnelToken"];

function atomicWriteJson(filePath, obj) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  const tmp = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2) + "\n", "utf8");
  fs.renameSync(tmp, filePath);
}

export function hashToken(rawToken) {
  return crypto.createHash("sha256").update(String(rawToken || ""), "utf8").digest("hex");
}

function timingSafeEqualHex(a, b) {
  const ba = Buffer.from(String(a || ""), "utf8");
  const bb = Buffer.from(String(b || ""), "utf8");
  if (ba.length !== bb.length || ba.length === 0) return false;
  return crypto.timingSafeEqual(ba, bb);
}

export function loadMergedConfig(cfgFile) {
  const cfgDir = path.dirname(path.resolve(cfgFile));
  const base = {
    port: 8899,
    agentName: "web_agent",
    hubRoot: "",
    defaultCwd: cfgDir,
    workspaceDir: "",
    promptFile: "",
    marRoot: "",
    fastCliPath: "",
    publicUrl: "",
    tunnelMode: "",
    workerUrl: "",
    tunnelUseProxy: true,
    allowAllLocalDrives: false,
    roots: [],
    extraAllowedRedirectHosts: [],
    secretsFile: DEFAULT_SECRETS_FILE,
    tokensFile: DEFAULT_TOKENS_FILE,
    allowLegacyMasterToken: false,
    clientTokenTtlSec: 30 * 86400,
    debugHttp: false,
  };

  let parsed = {};
  if (fs.existsSync(cfgFile)) {
    parsed = JSON.parse(fs.readFileSync(cfgFile, "utf8"));
  }

  const secretsFile = parsed.secretsFile || DEFAULT_SECRETS_FILE;
  let extSecrets = {};
  if (secretsFile && fs.existsSync(secretsFile)) {
    try {
      extSecrets = JSON.parse(fs.readFileSync(secretsFile, "utf8"));
    } catch {}
  }

  const merged = {
    ...base,
    ...parsed,
    secretsFile,
    tokensFile: parsed.tokensFile || DEFAULT_TOKENS_FILE,
  };

  // Resolve relative config paths against the config file directory
  const resolveRel = (val) => {
    const s = String(val || "").trim();
    if (!s) return "";
    return path.isAbsolute(s) ? s : path.resolve(cfgDir, s);
  };
  merged.hubRoot = resolveRel(merged.hubRoot);
  merged.defaultCwd = resolveRel(merged.defaultCwd || merged.hubRoot || cfgDir);
  merged.workspaceDir = resolveRel(merged.workspaceDir || (merged.hubRoot ? path.join(merged.hubRoot, "roles", merged.agentName, "workspace") : ""));
  merged.promptFile = resolveRel(merged.promptFile || (merged.hubRoot ? path.join(merged.hubRoot, "roles", merged.agentName, "MAR_PROMPT.md") : ""));
  merged.marRoot = resolveRel(merged.marRoot || (merged.hubRoot ? path.join(merged.hubRoot, "mar") : ""));
  merged.fastCliPath = resolveRel(merged.fastCliPath);
  merged.roots = (Array.isArray(merged.roots) ? merged.roots : []).map((r) =>
    typeof r === "string"
      ? { path: resolveRel(r), mode: "ro" }
      : { ...r, path: resolveRel(r.path) }
  );

  for (const k of SECRET_KEYS) {
    if (extSecrets[k]) {
      merged[k] = extSecrets[k];
    } else if (parsed[k]) {
      merged[k] = parsed[k];
    }
  }

  let needSaveSecrets = false;
  if (!merged.mcpToken) { merged.mcpToken = crypto.randomBytes(24).toString("hex"); needSaveSecrets = true; }
  if (!merged.ownerPasscode) { merged.ownerPasscode = crypto.randomBytes(6).toString("hex"); needSaveSecrets = true; }
  if (!merged.oauthSigningKey) { merged.oauthSigningKey = crypto.randomBytes(32).toString("hex"); needSaveSecrets = true; }

  if (needSaveSecrets && secretsFile) {
    const nextSec = { ...extSecrets };
    for (const k of SECRET_KEYS) {
      if (merged[k]) nextSec[k] = merged[k];
    }
    atomicWriteJson(secretsFile, nextSec);
  }

  return merged;
}

function readTokensStore(tokensFile) {
  try {
    if (tokensFile && fs.existsSync(tokensFile)) {
      const data = JSON.parse(fs.readFileSync(tokensFile, "utf8"));
      if (data && Array.isArray(data.tokens)) return data;
    }
  } catch {}
  return { version: 1, tokens: [] };
}

function writeTokensStore(tokensFile, store) {
  atomicWriteJson(tokensFile, store);
}

export function issueClientToken(cfg, { clientId = "", scope = "mcp", ttlSec } = {}) {
  const tokensFile = cfg.tokensFile || DEFAULT_TOKENS_FILE;
  const ttl = Math.max(60, Number(ttlSec ?? cfg.clientTokenTtlSec) || 30 * 86400);
  const accessToken = "hmcp_" + crypto.randomBytes(32).toString("base64url");
  const id = "tok_" + crypto.randomBytes(6).toString("hex");
  const now = Date.now();
  const expiresAt = now + ttl * 1000;

  const store = readTokensStore(tokensFile);
  store.tokens = store.tokens.filter((t) => t && t.expiresAt > now - 7 * 86400 * 1000).slice(-99);
  store.tokens.push({
    id,
    tokenHash: hashToken(accessToken),
    clientId: String(clientId || "oauth-client"),
    scope: String(scope || "mcp"),
    issuedAt: new Date(now).toISOString(),
    expiresAt,
    revoked: false,
  });
  writeTokensStore(tokensFile, store);
  return { accessToken, id, expiresIn: ttl, expiresAt };
}

export function verifyClientToken(cfg, presentedToken) {
  const raw = String(presentedToken || "").trim();
  if (!raw) return { ok: false, reason: "empty" };
  const h = hashToken(raw);
  const now = Date.now();
  const store = readTokensStore(cfg.tokensFile || DEFAULT_TOKENS_FILE);
  for (const rec of store.tokens) {
    if (!rec || !rec.tokenHash) continue;
    if (timingSafeEqualHex(h, rec.tokenHash)) {
      if (rec.revoked) return { ok: false, reason: "revoked", id: rec.id };
      if (!Number.isFinite(rec.expiresAt) || rec.expiresAt <= now) return { ok: false, reason: "expired", id: rec.id };
      return { ok: true, kind: "client_token", id: rec.id, clientId: rec.clientId, scope: rec.scope };
    }
  }
  if (cfg.allowLegacyMasterToken !== false && cfg.mcpToken && timingSafeEqualHex(raw, cfg.mcpToken)) {
    return { ok: true, kind: "legacy_master" };
  }
  return { ok: false, reason: "unknown_token" };
}

export function revokeClientToken(cfg, idOrAll) {
  const tokensFile = cfg.tokensFile || DEFAULT_TOKENS_FILE;
  const store = readTokensStore(tokensFile);
  let count = 0;
  for (const rec of store.tokens) {
    if (!rec) continue;
    if (idOrAll === "all" || rec.id === idOrAll) {
      if (!rec.revoked) {
        rec.revoked = true;
        rec.revokedAt = new Date().toISOString();
        count += 1;
      }
    }
  }
  writeTokensStore(tokensFile, store);
  return count;
}

export function listClientTokens(cfg) {
  const store = readTokensStore(cfg.tokensFile || DEFAULT_TOKENS_FILE);
  const now = Date.now();
  return store.tokens.map((t) => ({
    id: t.id,
    clientId: t.clientId,
    scope: t.scope,
    issuedAt: t.issuedAt,
    expiresAt: new Date(t.expiresAt).toISOString(),
    active: !t.revoked && t.expiresAt > now,
    revoked: Boolean(t.revoked),
    expired: t.expiresAt <= now,
  }));
}
