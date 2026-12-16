/**
 * local_mcp_bridge / tools.mjs
 * Symlink-safe local MCP toolset for Cloud Web AI (Gemini / ChatGPT / Claude) inside a configured Hub.
 * Zero external npm dependencies. Runs on Node.js 20+.
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import crypto from "node:crypto";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const IS_WIN = process.platform === "win32";

export function resolveHandDir() {
  const override = (process.env.LOCAL_MCP_HAND_DIR || "").trim();
  if (override) return path.resolve(override);
  if (IS_WIN) {
    const base = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    return path.join(base, "multi-ai-collab-kit", "local_mcp_bridge", ".hand");
  }
  const base = process.env.XDG_STATE_HOME || path.join(os.homedir(), ".local", "state");
  return path.join(base, "multi-ai-collab-kit", "local_mcp_bridge", ".hand");
}

function getSnapDir() {
  return path.join(resolveHandDir(), "snapshots");
}

function getTrashDir() {
  return path.join(resolveHandDir(), "trash");
}

function getAuditDir() {
  return path.join(resolveHandDir(), "audit");
}
const PWSH_CANDIDATES = [
  "C:\\Program Files\\PowerShell\\7\\pwsh.exe",
];
export const SHELL_EXE = IS_WIN
  ? (PWSH_CANDIDATES.find((p) => fs.existsSync(p)) ||
      path.join(process.env.SystemRoot || "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))
  : "/bin/bash";

const KIT_TOOLS_DIR = path.resolve(HERE, "..");
const MAR_PY = path.join(KIT_TOOLS_DIR, "mar.py");
const COLLAB_SEND_PY = path.join(KIT_TOOLS_DIR, "collab_send.py");

function resolvePythonExe() {
  return process.env.LOCAL_MCP_PYTHON || (IS_WIN ? "python" : "python3");
}

function resolveHubRoot(cfg) {
  return cfg.hubRoot || cfg.defaultCwd || HERE;
}

function resolveWorkspaceDir(cfg) {
  if (cfg.workspaceDir) return cfg.workspaceDir;
  const hub = resolveHubRoot(cfg);
  return path.join(hub, "roles", cfg.agentName || "web_agent", "workspace");
}

function runMar(cfg, marArgs, timeoutMs = 45000, { skipDefaultRoot = false, extraEnv = null } = {}) {
  const pyExe = resolvePythonExe();
  const fullArgs = [MAR_PY];
  if (!skipDefaultRoot && cfg.marRoot) fullArgs.push("--root", cfg.marRoot);
  fullArgs.push(...marArgs);
  return runProcess(pyExe, fullArgs, {
    cwd: resolveHubRoot(cfg),
    timeoutMs,
    env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1", ...(extraEnv || {}) },
  });
}

const VALID_COLLAB_PLATFORMS = new Set([
  "dsh", "desktop", "harbor",
  "codex", "gpt",
  "antigravity", "ide",
  "browser", "web", "web-ai", "gemini",
  "remote", "async", "doorbell",
]);

const READONLY_MAR_SUBCMDS = new Set([
  "status", "render", "read", "find", "audit", "journal",
]);

const MAR_SUBCMD_SPECS = {
  status: { valueFlags: new Set(), boolFlags: new Set(), mutating: false },
  render: { valueFlags: new Set(), boolFlags: new Set(["--with-markers"]), mutating: false },
  read: { valueFlags: new Set(), boolFlags: new Set(), mutating: false },
  find: { valueFlags: new Set(["--limit"]), boolFlags: new Set(), mutating: false },
  audit: { valueFlags: new Set(), boolFlags: new Set(), mutating: false },
  journal: { valueFlags: new Set(["--last"]), boolFlags: new Set(), mutating: false },
  sync: { valueFlags: new Set(["--agent"]), boolFlags: new Set(["--write", "--check"]), mutating: "sync" },
  bump: { valueFlags: new Set(["--author", "--note"]), boolFlags: new Set(["--no-push"]), mutating: true },
  check: { valueFlags: new Set(["--agent", "--seen", "--call"]), boolFlags: new Set(["--no-fix"]), mutating: true },
  ack: { valueFlags: new Set(["--agent", "--version"]), boolFlags: new Set(), mutating: true },
  patch: { valueFlags: new Set(["--author", "--target", "--file", "--text", "--reason"]), boolFlags: new Set(["--dry-run"]), mutating: true },
  rollback: { valueFlags: new Set(["--id", "--author"]), boolFlags: new Set(["--force"]), mutating: true },
  scan: { valueFlags: new Set(), boolFlags: new Set(), mutating: true },
  run: { valueFlags: new Set(["--agent", "--seen"]), boolFlags: new Set(["--unsafe-skip-handshake"]), mutating: true, allowRestAfterPositional: true },
};

function checkShellExecAllowed(cfg, toolName) {
  if (cfg && cfg.allowShellExec === true) return null;
  return {
    ok: false,
    error: "shell_exec_disabled",
    message: `当前配置默认关闭宿主命令执行（allowShellExec: false），已拦截 ${toolName}；如需启用请在 config.json 显式设为 true。`,
  };
}

function splitOptToken(tok) {
  const eq = tok.indexOf("=");
  if (eq > 0) return { flag: tok.slice(0, eq), inlineVal: tok.slice(eq + 1), hasEq: true };
  return { flag: tok, inlineVal: null, hasEq: false };
}

function parseMarInvocation(marArgs, cfg) {
  const hubRoot = resolveHubRoot(cfg);
  let explicitRoot = "";
  let explicitHosts = "";
  let explicitFile = "";
  let explicitTarget = "";
  let globalJson = false;
  let subcmd = "";
  let subIdx = -1;

  // 1. 严格解析子命令前的全局选项（仅允许 --root / --hosts / --json，拒绝缩写与未知项）
  for (let i = 0; i < marArgs.length; i++) {
    const a = String(marArgs[i] || "");
    if (!a) return { ok: false, error: "invalid_mar_args", message: "MAR 参数含空项" };
    if (a.startsWith("-")) {
      const { flag, inlineVal, hasEq } = splitOptToken(a);
      if (flag === "--root") {
        const val = hasEq ? inlineVal : (i + 1 < marArgs.length ? String(marArgs[++i]) : "");
        if (!val) return { ok: false, error: "invalid_mar_args", message: "--root 缺少路径参数" };
        explicitRoot = val;
        continue;
      }
      if (flag === "--hosts") {
        const val = hasEq ? inlineVal : (i + 1 < marArgs.length ? String(marArgs[++i]) : "");
        if (!val) return { ok: false, error: "invalid_mar_args", message: "--hosts 缺少路径参数" };
        explicitHosts = val;
        continue;
      }
      if (flag === "--json" && !hasEq) {
        globalJson = true;
        continue;
      }
      return { ok: false, error: "invalid_mar_args", message: `不支持或存在歧义的 MAR 全局参数：${a}` };
    }
    subcmd = a.toLowerCase();
    subIdx = i;
    break;
  }

  if (!subcmd || !Object.prototype.hasOwnProperty.call(MAR_SUBCMD_SPECS, subcmd)) {
    return { ok: false, error: "invalid_mar_args", message: `不支持的 MAR 子命令：${subcmd || "(空)"}` };
  }

  const spec = MAR_SUBCMD_SPECS[subcmd];
  let hasWriteFlag = false;
  let hasCheckFlag = false;
  let hasNoPushFlag = false;
  let hasNoFixFlag = false;
  let hasDryRunFlag = false;
  let explicitAgent = "";
  let explicitId = "";
  let seenPositional = false;
  const subArgs = [];

  // 2. 严格校验子命令选项（拒绝任何未声明/缩写 flag，如 sync --w）
  for (let i = subIdx + 1; i < marArgs.length; i++) {
    const a = String(marArgs[i] || "");
    if (spec.allowRestAfterPositional && seenPositional) {
      subArgs.push(a);
      continue;
    }
    if (a === "--") {
      if (spec.allowRestAfterPositional) {
        seenPositional = true;
        subArgs.push(a);
        continue;
      }
      return { ok: false, error: "invalid_mar_args", message: `MAR 子命令 ${subcmd} 不允许使用 -- 透传` };
    }
    if (a.startsWith("-")) {
      const { flag, inlineVal, hasEq } = splitOptToken(a);
      if (spec.boolFlags.has(flag) && !hasEq) {
        if (flag === "--write") hasWriteFlag = true;
        if (flag === "--check") hasCheckFlag = true;
        if (flag === "--no-push") hasNoPushFlag = true;
        if (flag === "--no-fix") hasNoFixFlag = true;
        if (flag === "--dry-run") hasDryRunFlag = true;
        subArgs.push(flag);
        continue;
      }
      if (spec.valueFlags.has(flag)) {
        const val = hasEq ? inlineVal : (i + 1 < marArgs.length ? String(marArgs[++i]) : "");
        if (!val) return { ok: false, error: "invalid_mar_args", message: `${flag} 缺少参数值` };
        if (flag === "--file") explicitFile = val;
        if (flag === "--target") explicitTarget = val;
        if (flag === "--agent") explicitAgent = val;
        if (flag === "--id") explicitId = val;
        subArgs.push(flag, val);
        continue;
      }
      return { ok: false, error: "invalid_mar_args", message: `MAR 子命令 ${subcmd} 不支持或存在歧义的选项：${a}` };
    }
    seenPositional = true;
    subArgs.push(a);
  }

  if (subcmd === "sync" && hasWriteFlag && hasCheckFlag) {
    return { ok: false, error: "invalid_mar_args", message: "sync 不能同时指定 --write 与 --check" };
  }

  const effectiveRoot = explicitRoot
    ? (path.isAbsolute(explicitRoot) ? explicitRoot : path.resolve(hubRoot, explicitRoot))
    : (cfg.marRoot ? (path.isAbsolute(cfg.marRoot) ? cfg.marRoot : path.resolve(hubRoot, cfg.marRoot)) : path.join(hubRoot, "mar"));
  const effectiveHosts = explicitHosts
    ? (path.isAbsolute(explicitHosts) ? explicitHosts : path.resolve(hubRoot, explicitHosts))
    : "";
  const isReadonlySync = subcmd === "sync" && !hasWriteFlag;
  const isDryPatch = subcmd === "patch" && hasDryRunFlag;
  const isMutating = spec.mutating === "sync"
    ? !isReadonlySync
    : (isDryPatch ? false : Boolean(spec.mutating || !READONLY_MAR_SUBCMDS.has(subcmd)));

  return {
    ok: true,
    subcmd,
    globalJson,
    subArgs,
    effectiveRoot,
    effectiveHosts,
    explicitFile,
    explicitTarget,
    explicitAgent,
    explicitId,
    hasWriteFlag,
    hasNoPushFlag,
    hasNoFixFlag,
    hasDryRunFlag,
    isMutating,
  };
}

function resolveMarHostsPath(parsed) {
  if (parsed.effectiveHosts) return parsed.effectiveHosts;
  const envHosts = (process.env.MAR_HOSTS || "").trim();
  if (envHosts) return path.resolve(envHosts);
  const localHosts = path.join(parsed.effectiveRoot, "local", "hosts.json");
  if (fs.existsSync(localHosts)) return localHosts;
  return path.join(parsed.effectiveRoot, "config", "hosts.example.json");
}

function resolveMarConfiguredPath(rawRel, effectiveRoot, hostsObj) {
  const vars = { MAR_HOME: effectiveRoot, ...((hostsObj && hostsObj.vars) || {}) };
  const filled = String(rawRel || "").replace(/\{\{([A-Z0-9_]+)\}\}/g, (m, k) =>
    Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m
  );
  if (/\{\{[A-Z0-9_]+\}\}/.test(filled)) {
    throw new Error(`MAR 路径包含未解析变量，拒绝放行：${rawRel}`);
  }
  return path.isAbsolute(filled) ? path.resolve(filled) : path.resolve(effectiveRoot, filled);
}

function replaceFlagValue(subArgs, flagName, newVal) {
  const out = [];
  for (let i = 0; i < subArgs.length; i++) {
    if (subArgs[i] === flagName && i + 1 < subArgs.length) {
      out.push(flagName, newVal);
      i++;
    } else {
      out.push(subArgs[i]);
    }
  }
  return out;
}

function authorizeMarWriteTargets(parsed, hostsObj, cfg) {
  const agents = (hostsObj && hostsObj.agents && typeof hostsObj.agents === "object") ? hostsObj.agents : {};
  const approvedFiles = new Set();
  const approvedDirs = new Set();
  const approveFile = (absPath) => {
    const safe = resolveSafePath(absPath, true, cfg);
    approvedFiles.add(safe);
    return safe;
  };
  const checkPathRw = (rawP) => {
    if (!rawP) return;
    const absP = resolveMarConfiguredPath(rawP, parsed.effectiveRoot, hostsObj);
    approveFile(absP);
  };

  const stateDir = resolveMarConfiguredPath((hostsObj && hostsObj.state_dir) || "local/state", parsed.effectiveRoot, hostsObj);
  const needsSnapshotDir =
    (parsed.subcmd === "sync" && parsed.hasWriteFlag) ||
    (parsed.subcmd === "bump" && !parsed.hasNoPushFlag) ||
    (parsed.subcmd === "check" && !parsed.hasNoFixFlag) ||
    (parsed.subcmd === "patch" && !parsed.hasDryRunFlag) ||
    parsed.subcmd === "rollback";
  if (parsed.isMutating) {
    resolveSafePath(stateDir, true, cfg);
    for (const p of [
      path.join(stateDir, ".mar.lock"),
      path.join(stateDir, "journal.jsonl"),
      path.join(stateDir, "agents.json"),
    ]) {
      approveFile(p);
    }
    if (needsSnapshotDir) {
      const snapDir = path.join(stateDir, "snapshots");
      const safeSnapDir = resolveSafePath(snapDir, true, cfg);
      resolveSafePath(path.join(snapDir, ".write-check"), true, cfg);
      approvedDirs.add(safeSnapDir);
    }
  }

  const indexDir = path.join(parsed.effectiveRoot, "index");
  const indexFile = path.join(indexDir, "index.json");
  let indexObj = null;
  if (fs.existsSync(indexFile)) {
    try {
      indexObj = JSON.parse(fs.readFileSync(indexFile, "utf8").replace(/^\uFEFF/, ""));
    } catch {}
  }

  // mar bump 无论是否携带 --no-push 都会写入版本快照、变更历史与当前总索引，按底层选版语义逐项校 rw 权限
  if (parsed.subcmd === "bump") {
    if (!indexObj || !Number.isInteger(Number(indexObj.version))) {
      throw new Error(`无法解析 MAR 总索引版本，拒绝放行 bump：${indexFile}`);
    }
    const curVer = Number(indexObj.version);
    const releasesDir = path.join(indexDir, "releases");
    const curSlices = path.join(releasesDir, `v${curVer}`, "slices.json");
    let hasValidCurSnapshot = false;
    if (fs.existsSync(curSlices)) {
      let snapObj = null;
      try {
        snapObj = JSON.parse(fs.readFileSync(curSlices, "utf8").replace(/^\uFEFF/, ""));
      } catch (err) {
        throw new Error(`发布快照 JSON 损坏，拒绝放行 bump：${curSlices}（${err.message}）`);
      }
      if (!snapObj || typeof snapObj !== "object" || Array.isArray(snapObj)) {
        throw new Error(`发布快照格式损坏（应为 JSON 对象），拒绝放行 bump：${curSlices}`);
      }
      hasValidCurSnapshot = true;
    }
    const targetVer = hasValidCurSnapshot ? curVer + 1 : curVer;
    const targetRelDir = path.join(releasesDir, `v${targetVer}`);
    resolveSafePath(indexDir, true, cfg);
    resolveSafePath(releasesDir, true, cfg);
    resolveSafePath(targetRelDir, true, cfg);
    for (const p of [
      indexFile,
      path.join(indexDir, "changelog.json"),
      path.join(targetRelDir, "slices.json"),
    ]) {
      approveFile(p);
    }
  }

  if (parsed.subcmd === "scan") {
    const catalogDir = resolveMarConfiguredPath((hostsObj && hostsObj.catalog_dir) || "local/catalog", parsed.effectiveRoot, hostsObj);
    resolveSafePath(catalogDir, true, cfg);
    const prevReportPath = path.join(catalogDir, "_report.json");
    approveFile(prevReportPath);
    const cats = Array.isArray(indexObj && indexObj.catalogs) ? indexObj.catalogs : [];
    for (const cat of cats) {
      if (cat && cat.id) approveFile(path.join(catalogDir, `${cat.id}.json`));
    }
    let prevGenerated = [];
    if (fs.existsSync(prevReportPath)) {
      let prevRep = null;
      try {
        prevRep = JSON.parse(fs.readFileSync(prevReportPath, "utf8").replace(/^\uFEFF/, ""));
      } catch (err) {
        throw new Error(`无法解析 MAR 旧扫描报告，拒绝放行 scan：${prevReportPath}（${err.message}）`);
      }
      if (!prevRep || typeof prevRep !== "object" || Array.isArray(prevRep)) {
        throw new Error(`MAR 旧扫描报告格式损坏（应为 JSON 对象），拒绝放行 scan：${prevReportPath}`);
      }
      if (prevRep.generated_files !== undefined) {
        if (!Array.isArray(prevRep.generated_files)) {
          throw new Error(`MAR 旧扫描报告 generated_files 格式损坏（应为 JSON 数组），拒绝放行 scan：${prevReportPath}`);
        }
        for (const item of prevRep.generated_files) {
          if (
            typeof item !== "string" ||
            !item.trim() ||
            item !== item.trim() ||
            item.includes("/") ||
            item.includes("\\") ||
            item.includes("..") ||
            path.basename(item) !== item
          ) {
            throw new Error(`MAR 旧扫描报告 generated_files 含非法文件名条目，拒绝放行 scan：${String(item)}`);
          }
          prevGenerated.push(item);
        }
      }
    }
    for (const fname of prevGenerated) {
      approveFile(path.join(catalogDir, fname));
    }
  }

  const collectAgentNames = () => {
    if (parsed.explicitAgent) {
      if (!Object.prototype.hasOwnProperty.call(agents, parsed.explicitAgent)) {
        throw new Error(`MAR hosts.json 中未登记角色：${parsed.explicitAgent}`);
      }
      return [parsed.explicitAgent];
    }
    return Object.keys(agents);
  };

  if (
    (parsed.subcmd === "sync" && parsed.hasWriteFlag) ||
    (parsed.subcmd === "bump" && !parsed.hasNoPushFlag) ||
    (parsed.subcmd === "check" && !parsed.hasNoFixFlag)
  ) {
    for (const name of collectAgentNames()) {
      const a = agents[name] || {};
      const targets = Array.isArray(a.targets) ? a.targets : [];
      for (const t of targets) checkPathRw(t);
      if (a.card_target) checkPathRw(a.card_target);
      if (parsed.subcmd === "bump" && a.inbox) checkPathRw(a.inbox);
    }
  }

  // mar check 发现旧版差异时无论是否携带 --no-fix 均会向角色 inbox 写入差异通知，必须独立校验写权限
  if (parsed.subcmd === "check") {
    for (const name of collectAgentNames()) {
      const a = agents[name] || {};
      if (a.inbox) checkPathRw(a.inbox);
    }
  }

  if (parsed.subcmd === "patch" && !parsed.hasDryRunFlag) {
    for (const name of Object.keys(agents)) {
      const a = agents[name] || {};
      if (a.inbox) checkPathRw(a.inbox);
    }
  }

  if (parsed.subcmd === "rollback") {
    const jFile = path.join(stateDir, "journal.jsonl");
    if (fs.existsSync(jFile) && parsed.explicitId) {
      const lines = fs.readFileSync(jFile, "utf8").split(/\r?\n/).filter(Boolean);
      let matched = null;
      for (const line of lines) {
        try {
          const row = JSON.parse(line);
          if (row && row.id === parsed.explicitId) matched = row;
        } catch {}
      }
      if (matched && matched.target) {
        checkPathRw(matched.target);
      }
    }
  }

  return { approvedFiles, approvedDirs };
}

const COLLAB_PLATFORM_ALIASES = {
  dsh: "dsh",
  desktop: "dsh",
  harbor: "dsh",
  codex: "codex",
  gpt: "codex",
  antigravity: "antigravity",
  ide: "antigravity",
  browser: "browser",
  web: "browser",
  "web-ai": "browser",
  gemini: "browser",
  remote: "remote",
  async: "remote",
  doorbell: "remote",
};

function validateCollabTarget(rawTarget) {
  const t = String(rawTarget || "").trim();
  if (!t || /[\r\n\0]/.test(t) || t.includes("..") || t.includes("/") || t.includes("\\")) {
    return { ok: false, slug: "", platform: "" };
  }
  if (t.includes("|")) {
    const parts = t.split("|");
    if (parts.length !== 3 || parts.some((p) => !p.trim() || /\s/.test(p))) {
      return { ok: false, slug: "", platform: "" };
    }
    const plat = parts[0].trim().toLowerCase();
    if (!VALID_COLLAB_PLATFORMS.has(plat)) return { ok: false, slug: "", platform: "" };
    return { ok: true, slug: plat, platform: COLLAB_PLATFORM_ALIASES[plat] || plat };
  }
  const plat = t.toLowerCase();
  if (!VALID_COLLAB_PLATFORMS.has(plat)) return { ok: false, slug: "", platform: "" };
  return { ok: true, slug: plat, platform: COLLAB_PLATFORM_ALIASES[plat] || plat };
}

const nowIso = () => new Date().toISOString();
const sha256 = (buf) => crypto.createHash("sha256").update(buf).digest("hex");

const recentAudits = [];
let jobSeq = 0;
const bgJobs = new Map();

export function getRecentAudits(limit = 80) {
  return recentAudits.slice(0, limit);
}

export function audit(ev) {
  const entry = { ts: nowIso(), ...ev };
  recentAudits.unshift(entry);
  if (recentAudits.length > 200) recentAudits.length = 200;
  try {
    const dir = getAuditDir();
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, `${entry.ts.slice(0, 10)}.jsonl`), JSON.stringify(entry) + "\n", "utf8");
  } catch {}
}

// ---------------- Realpath Symlink-Safe Sandbox ----------------

function realpathSafe(p) {
  const resolved = path.resolve(p);
  if (fs.existsSync(resolved)) {
    return fs.realpathSync(resolved);
  }
  const missingParts = [];
  let cur = resolved;
  while (true) {
    const parent = path.dirname(cur);
    missingParts.unshift(path.basename(cur));
    if (parent === cur) return resolved;
    if (fs.existsSync(parent)) {
      return path.join(fs.realpathSync(parent), ...missingParts);
    }
    cur = parent;
  }
}

function isInsideRoot(realRoot, realTarget) {
  const a = IS_WIN ? realRoot.toLowerCase() : realRoot;
  const b = IS_WIN ? realTarget.toLowerCase() : realTarget;
  const rel = path.relative(a, b);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

export function normalizeRoots(cfg) {
  return (cfg.roots || [])
    .filter((r) => r && r.path)
    .map((r) => {
      const abs = path.resolve(String(r.path));
      let real = abs;
      try {
        if (fs.existsSync(abs)) real = fs.realpathSync(abs);
      } catch {}
      return { path: abs, real, mode: r.mode === "ro" ? "ro" : "rw" };
    });
}

const OS_CORE_WRITE_BLOCK_DIRS = IS_WIN
  ? [
      "c:\\windows",
      "c:\\program files",
      "c:\\program files (x86)",
      "c:\\programdata\\microsoft",
      "c:\\boot",
      "c:\\recovery",
      "c:\\$recycle.bin",
      "c:\\system volume information",
      path.join(os.homedir(), "AppData", "Local", "agent-archive", "secrets").toLowerCase(),
    ]
  : ["/bin", "/sbin", "/usr", "/etc", "/boot", "/sys", "/proc"];

function isDriveRoot(realTarget) {
  return IS_WIN ? /^[a-zA-Z]:\\?$/.test(realTarget) : realTarget === "/";
}

function isInsideOsCoreDir(realTarget, cfg = null) {
  if (isDriveRoot(realTarget)) return true;
  const norm = IS_WIN ? realTarget.toLowerCase() : realTarget;
  const blocked = [...OS_CORE_WRITE_BLOCK_DIRS];
  for (const key of ["secretsFile", "tokensFile"]) {
    if (cfg && cfg[key]) {
      const dir = path.dirname(path.resolve(String(cfg[key])));
      blocked.push(IS_WIN ? dir.toLowerCase() : dir);
    }
  }
  return blocked.some((d) => norm === d || norm.startsWith(d + path.sep));
}

export function resolveSafePath(rawPath, needWrite, cfg) {
  const roots = normalizeRoots(cfg);
  const base = cfg.defaultCwd || (roots.length ? roots[0].path : HERE);
  const candidate = rawPath ? path.resolve(base, String(rawPath)) : path.resolve(base);
  const realTarget = realpathSafe(candidate);

  // Match most specific explicit root first so an explicit ro root always overrides broader access
  const sortedRoots = [...roots].sort((a, b) => b.real.length - a.real.length);
  const matched = sortedRoots.find((r) => isInsideRoot(r.real, realTarget));

  if (matched) {
    if (needWrite && matched.mode !== "rw") {
      throw new Error(`目录为只读模式 (ro)，严格禁止写入或执行命令：${realTarget}`);
    }
    if (needWrite && isInsideOsCoreDir(realTarget, cfg)) {
      throw new Error(`系统核心目录或密钥目录保护，禁止写入或删除：${realTarget}`);
    }
    return realTarget;
  }

  if (cfg.allowAllLocalDrives) {
    const validDrive = IS_WIN ? /^[a-zA-Z]:\\/.test(realTarget) : path.isAbsolute(realTarget);
    if (!validDrive) {
      throw new Error(`非法路径：${realTarget}`);
    }
    if (needWrite && isInsideOsCoreDir(realTarget, cfg)) {
      throw new Error(`系统核心目录或密钥目录保护，禁止写入或删除：${realTarget}`);
    }
    return realTarget;
  }

  if (!roots.length) {
    throw new Error("未配置任何允许的工作区目录 (roots)。");
  }
  throw new Error(
    `路径越界（含符号链接真实路径校验）：${realTarget}。允许目录：${roots.map((r) => `${r.path} (${r.mode})`).join(", ")}`
  );
}

// ---------------- Snapshot & Cross-Drive-Safe Trash ----------------

function snapshotFile(filePath) {
  if (!fs.existsSync(filePath)) return null;
  const st = fs.statSync(filePath);
  if (!st.isFile()) return null;
  const snapDir = getSnapDir();
  const safeName = `${Date.now()}-${crypto.randomBytes(3).toString("hex")}-${path.basename(filePath)}`;
  const dest = path.join(snapDir, safeName);
  try {
    fs.mkdirSync(snapDir, { recursive: true });
    fs.copyFileSync(filePath, dest);
    return dest;
  } catch (err) {
    throw new Error(`覆盖前快照失败，已中止写入以防数据丢失（${filePath}）：${err && err.message ? err.message : err}`);
  }
}

function moveToTrash(targetPath) {
  const trashDir = getTrashDir();
  fs.mkdirSync(trashDir, { recursive: true });
  const safeName = `${Date.now()}-${crypto.randomBytes(3).toString("hex")}-${path.basename(targetPath)}`;
  const dest = path.join(trashDir, safeName);
  try {
    fs.renameSync(targetPath, dest);
  } catch (err) {
    if (err && err.code === "EXDEV") {
      fs.cpSync(targetPath, dest, { recursive: true, force: true });
      fs.rmSync(targetPath, { recursive: true, force: true });
    } else {
      throw err;
    }
  }
  return dest;
}

// ---------------- Destructive Command Hard-Blocklist ----------------

const HARD_BLOCK_PATTERNS = [
  { re: /\b(?:format-volume|diskpart|bcdedit)\b/i, reason: "禁止磁盘分区/引导级破坏命令" },
  { re: /\bformat\s+[a-z]:/i, reason: "禁止格式化磁盘" },
  { re: /\b(?:shutdown|restart-computer|stop-computer)\b/i, reason: "禁止关机/重启系统" },
  { re: /\breg\s+(?:delete|add)\b/i, reason: "禁止直接修改或删除注册表" },
  { re: /\b(?:takeown|icacls)\b.*\s+\/(?:deny|remove|reset)/i, reason: "禁止破坏系统文件权限" },
  { re: /\b(?:rm|remove-item|del|rd|rmdir)\b[^;\n]*(?:[a-z]:\\windows|[a-z]:\\program\s*files|\/etc\/|\/usr\/|\s+\/\s*$)/i, reason: "禁止删除系统目录" },
  { re: /\b(?:rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r)\s+(?:\/|\*|[a-z]:\\?$)/i, reason: "禁止根目录递归强删" },
];

export function checkShellSafety(command) {
  const s = String(command || "").trim();
  if (!s) return { ok: false, reason: "命令不能为空" };
  for (const rule of HARD_BLOCK_PATTERNS) {
    if (rule.re.test(s)) {
      return { ok: false, reason: `安全硬拦截：${rule.reason}` };
    }
  }
  return { ok: true };
}

// ---------------- Subprocess Helpers ----------------

function killProcessTree(child) {
  if (!child) return;
  const pid = child.pid;
  if (IS_WIN && pid) {
    try {
      const killer = spawn("taskkill", ["/PID", String(pid), "/T", "/F"], {
        stdio: "ignore",
        windowsHide: true,
      });
      killer.unref();
    } catch {}
  }
  try { child.kill(); } catch {}
}

function runProcess(exe, args, { cwd, stdinText, timeoutMs = 45000, env } = {}) {
  return new Promise((resolve) => {
    const t0 = Date.now();
    const child = spawn(exe, args, {
      cwd: cwd || undefined,
      windowsHide: true,
      env: env || process.env,
    });
    let stdout = "";
    let stderr = "";
    let killed = false;
    const cap = 200_000;
    const timer = setTimeout(() => {
      killed = true;
      killProcessTree(child);
    }, Math.min(Math.max(Number(timeoutMs) || 45000, 1000), 120_000));

    child.stdout.on("data", (d) => { if (stdout.length < cap) stdout += d.toString("utf8"); });
    child.stderr.on("data", (d) => { if (stderr.length < cap) stderr += d.toString("utf8"); });
    child.on("error", (err) => {
      clearTimeout(timer);
      resolve({ code: -1, stdout, stderr: String(err.message || err), duration_ms: Date.now() - t0 });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({
        code: killed ? -1 : (code ?? 0),
        stdout,
        stderr: killed ? `${stderr}\n[timeout after ${timeoutMs}ms]` : stderr,
        duration_ms: Date.now() - t0,
      });
    });

    if (stdinText !== undefined) {
      try {
        child.stdin.write(stdinText, "utf8");
        child.stdin.end();
      } catch {}
    } else {
      try { child.stdin.end(); } catch {}
    }
  });
}

async function runAgyFast(command, payloadObj, cwd, timeoutMs = 45000, fastCliPath = "") {
  const cli = String(fastCliPath || process.env.LOCAL_MCP_FAST_CLI || "").trim();
  if (!cli || !fs.existsSync(cli)) {
    throw new Error("未配置可用的 fastCliPath（请在 config.json 配置 fastCliPath，或改用 batch_read / fs_list / run_shell）");
  }
  const args = [cli, "--cli", command, "--stdin"];
  if (cwd) args.push("--cwd", cwd);
  const res = await runProcess(process.execPath, args, {
    cwd,
    stdinText: JSON.stringify(payloadObj),
    timeoutMs,
  });
  return res;
}

// ---------------- Live Hub Prompt Loader ----------------

export function extractMarVersion(cfg) {
  const promptPath = cfg.promptFile || "";
  try {
    if (fs.existsSync(promptPath)) {
      const txt = fs.readFileSync(promptPath, "utf8");
      const m = txt.match(/MAR-CORE:BEGIN\s+v=(\d+)/);
      if (m) return m[1];
    }
  } catch {}
  return "1";
}

export function loadLivePrompt(cfg) {
  const promptPath = cfg.promptFile || "";
  let marText = "";
  try {
    if (fs.existsSync(promptPath)) {
      marText = fs.readFileSync(promptPath, "utf8").trim();
    }
  } catch {}

  const mcpGuide = [
    "【Local Hub MCP 使用指南（自动实时同步）】",
    "- 本服务直连本机 Hub，无审批轮询延迟；写前自动快照、删前自动进回收站，放心高效干活。",
    "- 为了最低延迟（减少云端往返次数），优先使用打包工具：",
    "  1) 新对话开工：直接调 `hub_boot`（一次拿全规矩+工作区），或读小纸条+相关代码直接用 `batch_read` 一次读多个文件。",
    "  2) 查代码/搜档案：用 `fast_search`（并发批搜）和 `quick_outline`（批量大纲）。",
    "  3) 审改动：用 `git_inspect` 一次拿齐 status + log + diff。",
    "  4) 改代码：多处改动用 `batch_edit` 一次原子落盘；日常笔记/Blender 经验/审校报告归档用 `hub_archive`。",
    "  5) 查 Hub 规矩/找文件用 `mar_exec`；达成阶段性结论后通知本机其他 AI 窗口用 `collab_send`（严禁中途刷屏）。",
  ].join("\n");

  return marText ? `${marText}\n\n---\n${mcpGuide}` : mcpGuide;
}

// ---------------- Tool Definitions ----------------

export const TOOLS = [
  {
    name: "hub_boot",
    description: "开工一键只读初始化：实时读取配置的 MAR_PROMPT.md 最新全队规矩、返回允许的工作区目录与当前角色平行工作区路径，可选只读查看 mar status（不修改任何 MAR 状态；如需登记或同步请显式调用 mar_exec）。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        run_mar_check: { type: "boolean", description: "是否顺便只读查看一次 mar status（默认 true；绝不写盘）" }
      }
    }
  },
  {
    name: "batch_read",
    description: "一次调用批量读取 1~10 个文本文件（默认带行号与 sha256，支持按行段读取），大幅减少云端往返延迟。读审校小纸条+相关源码时优先用此工具。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        files: {
          type: "array",
          description: "文件读取清单（最多 10 个）",
          items: {
            type: "object",
            properties: {
              path: { type: "string", description: "绝对路径或相对首工作区路径" },
              start_line: { type: "number", description: "起始行号（1-based，默认 1）" },
              end_line: { type: "number", description: "结束行号（inclusive，默认 start+399）" },
              raw: { type: "boolean", description: "true 则不加行号前缀" }
            },
            required: ["path"]
          }
        }
      },
      required: ["files"]
    }
  },
  {
    name: "fs_list",
    description: "快速列出目录内容（跳过 .git / node_modules / __pycache__，最多 400 条）。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        path: { type: "string" },
        depth: { type: "number", description: "遍历深度 1~3（默认 1）" }
      }
    }
  },
  {
    name: "fs_image",
    description: "读取本机图片（png/jpg/webp/gif，<=4MB）并以原生图像内容返回，用于多模态看截图/设计图/Blender 渲染图。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        path: { type: "string" }
      },
      required: ["path"]
    }
  },
  {
    name: "fast_search",
    description: "底层调用本地 agy-fast (ripgrep) 并发批量搜索：一次调用可打包多个 text/regex/glob/fuzzy/git 只读查询，极低延迟。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        cwd: { type: "string", description: "工作目录（默认首工作区 <HUB_ROOT>）" },
        queries: {
          type: "array",
          items: {
            type: "object",
            properties: {
              type: { type: "string", enum: ["text", "regex", "glob", "fuzzy", "git"] },
              pattern: { type: "string" },
              path: { type: "string" },
              glob: { type: "string" },
              fileType: { type: "string" },
              outputMode: { type: "string", enum: ["content", "files_with_matches", "count"] },
              caseSensitive: { type: "boolean" },
              contextLines: { type: "number" },
              maxResults: { type: "number" }
            },
            required: ["type", "pattern"]
          }
        },
        maxChars: { type: "number" }
      },
      required: ["queries"]
    }
  },
  {
    name: "quick_outline",
    description: "调用本地 agy-fast 一次提取最多 20 个代码/Markdown/JSON 文件的符号与章节行号大纲，读大文件前先看大纲再按行段 batch_read。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        cwd: { type: "string" },
        paths: { type: "array", items: { type: "string" } },
        maxChars: { type: "number" }
      },
      required: ["paths"]
    }
  },
  {
    name: "fs_write",
    description: "创建或覆盖写入单个文本文件（写前自动备份到 .hand/snapshots，可选 expected_sha256 防并发覆盖）。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        path: { type: "string" },
        content: { type: "string" },
        expected_sha256: { type: "string" },
        crlf: { type: "boolean", description: "true 则转为 CRLF 换行（.bat/.cmd 必选）" },
        bom: { type: "boolean", description: "true 则带 UTF-8 BOM（.ps1 必选）" }
      },
      required: ["path", "content"]
    }
  },
  {
    name: "batch_edit",
    description: "调用本地 agy-fast 原子批量编辑多个文件或多处代码块（每改一个文件前自动生成快照，支持 dryRun 与写后 verify 命令）。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
    inputSchema: {
      type: "object",
      properties: {
        cwd: { type: "string" },
        edits: {
          type: "array",
          items: {
            type: "object",
            properties: {
              path: { type: "string" },
              create: { type: "string" },
              overwrite: { type: "boolean" },
              hunks: {
                type: "array",
                items: {
                  type: "object",
                  properties: {
                    target: { type: "string" },
                    replacement: { type: "string" },
                    startLine: { type: "number" },
                    endLine: { type: "number" },
                    replaceAll: { type: "boolean" }
                  },
                  required: ["target", "replacement"]
                }
              }
            },
            required: ["path"]
          }
        },
        bestEffort: { type: "boolean" },
        dryRun: { type: "boolean" },
        diff: { type: "boolean" },
        verify: { type: "string", description: "编辑完成后在本机执行的快速校验命令" }
      },
      required: ["edits"]
    }
  },
  {
    name: "fs_delete",
    description: "软删除文件或目录：自动移入 .hand/trash（支持跨盘安全移动，可随时还原）。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        path: { type: "string" },
        reason: { type: "string" }
      },
      required: ["path"]
    }
  },
  {
    name: "git_inspect",
    description: "一次调用拿齐 Git 分支状态、最近提交记录和 diff（将原本 3 次往返合并为 1 次）。",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        cwd: { type: "string" },
        staged: { type: "boolean" },
        path: { type: "string", description: "仅看指定子路径的 diff" },
        log_count: { type: "number", description: "最近提交条数（默认 8，上限 30）" },
        include_diff: { type: "boolean", description: "是否包含 diff 正文（默认 true）" },
        max_diff_chars: { type: "number", description: "diff 字符上限（默认 35000）" }
      }
    }
  },
  {
    name: "run_shell",
    description: "在 rw 工作区内直接用本机 PowerShell 7 (pwsh) 执行命令（直通无轮询延迟，受破坏性命令黑名单保护；ro 只读目录严禁调用；支持 background=true 后台运行）。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
    inputSchema: {
      type: "object",
      properties: {
        command: { type: "string" },
        cwd: { type: "string" },
        timeout_ms: { type: "number", description: "超时毫秒数（默认 45000，上限 120000）" },
        background: { type: "boolean" }
      },
      required: ["command"]
    }
  },
  {
    name: "run_checks",
    description: "并发执行 2~8 条独立非交互命令（基于 agy-fast run_checks，默认紧凑通过摘要+完整报错），适合一次跑完测试/检查。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
    inputSchema: {
      type: "object",
      properties: {
        cwd: { type: "string" },
        commands: {
          type: "array",
          items: {
            type: "object",
            properties: {
              name: { type: "string" },
              command: { type: "string" },
              cwd: { type: "string" }
            },
            required: ["command"]
          }
        },
        outputMode: { type: "string", enum: ["compact", "full"] }
      },
      required: ["commands"]
    }
  },
  {
    name: "bg_job",
    description: "管理由 run_shell(background=true) 启动的后台任务：list / output / kill。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
    inputSchema: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["list", "output", "kill"] },
        job_id: { type: "string" },
        tail: { type: "number" }
      },
      required: ["action"]
    }
  },
  {
    name: "mar_exec",
    description: "直接调用 <HUB_ROOT> 统一入口 mar.cmd（如 find、read、check、status、sync、journal），免去命令行转义问题。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
    inputSchema: {
      type: "object",
      properties: {
        args: {
          type: "array",
          items: { type: "string" },
          description: "传给 mar.cmd 的参数数组，例如 ['find', '审校'] 或 ['read', 'closeout']"
        }
      },
      required: ["args"]
    }
  },
  {
    name: "collab_send",
    description: "达成阶段性结论后，按 Hub 正式跨窗规范通过统一门面 collab_send.py 通知本机其他 AI 平台（dsh/codex/antigravity/browser/remote），自动落盘正文与 ORIGIN 头。",
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
    inputSchema: {
      type: "object",
      properties: {
        target: { type: "string", enum: ["dsh", "codex", "antigravity", "browser", "remote"], description: "收件队友" },
        title: { type: "string", description: "简短中文标题" },
        body: { type: "string", description: "完整消息正文（建议给出已落盘的审校单/笔记路径）" },
        tier: { type: "string", enum: ["速答", "判断", "详解"], description: "R09 档位标签（默认 判断）" },
        mode: { type: "string", enum: ["auto", "steer", "queue"], description: "投递模式（dsh 默认 steer；codex 默认 auto，也支持 steer / queue）" },
        cwd: { type: "string", description: "target=codex 或 create_new=true 时指定工作目录（默认 <HUB_ROOT>）" },
        project: { type: "string", description: "可选：按目标项目/工作区名或 ID 精准定位（支持 codex / antigravity / dsh；配 create_new=true 直接归属该项目新建，解决共享目录串项目问题）" },
        target_window: { type: "string", description: "可选：人类当轮点名的目标会话 ID / 窗口标识；传入即跳过弹卡片直投" },
        create_new: { type: "boolean", description: "可选：true 表示人类当轮已授权新建对话并直投（支持 dsh / codex / antigravity / browser）" },
        no_reply: { type: "boolean", description: "可选：true 表示无需跨窗回信（回信卡标「无需回信」且不附回传命令）；false/省略（默认）表示要求完成后跨窗回传原窗" },
        confirmed_basis: { type: "string", description: "可选：人类当轮点名或授权建窗的简短依据（写入官方回执审计字段）" },
        dry_run: { type: "boolean", description: "true 仅生成文件并演练目标解析，不真正发信" }
      },
      required: ["target", "title", "body"]
    }
  },
  {
    name: "hub_archive",
    description: "一键归档笔记/排错经验/审校报告到当前角色的平行工作区（workspace/）或指定允许路径，避免有价值内容随聊天归档丢失。",
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: false },
    inputSchema: {
      type: "object",
      properties: {
        category: { type: "string", enum: ["notes", "review", "draft"], description: "归档子目录（默认 notes）" },
        title: { type: "string", description: "中文标题（用于生成日期文件名与文档头）" },
        content: { type: "string", description: "Markdown 正文" },
        tags: { type: "array", items: { type: "string" }, description: "标签，例如 ['Blender', '3D']" },
        custom_path: { type: "string", description: "可选：明确指定目标文件路径（须在允许的 rw 工作区内）" }
      },
      required: ["title", "content"]
    }
  }
];

// ---------------- Tool Execution Dispatcher ----------------

export async function executeTool(tool, args = {}, cfg) {
  const t0 = Date.now();
  try {
    if (tool === "hub_boot") {
      const prompt = loadLivePrompt(cfg);
      const roots = normalizeRoots(cfg).map((r) => ({ path: r.path, mode: r.mode }));
      let marStatus = null;
      if (args.run_mar_check !== false && cfg.marRoot && fs.existsSync(MAR_PY)) {
        const ver = extractMarVersion(cfg);
        const safeMarRoot = resolveSafePath(cfg.marRoot, false, cfg);
        const roGuard = JSON.stringify({
          roots: normalizeRoots(cfg).map((r) => ({ real: r.real, mode: r.mode })),
          allow_all_local_drives: Boolean(cfg.allowAllLocalDrives),
          approved_files: [],
          approved_dirs: [],
        });
        const st = await runMar(cfg, ["--root", safeMarRoot, "status"], 15000, {
          skipDefaultRoot: true,
          extraEnv: { MAR_WRITE_GUARD_JSON: roGuard },
        });
        marStatus = {
          version: ver,
          mode: "readonly_status",
          code: st.code,
          output: (st.stdout || st.stderr).trim().slice(0, 1500),
          note: "hub_boot 严格只读不写盘；如需版本握手登记或同步注入文件，请显式调用 mar_exec。",
        };
      }
      audit({ tool, ok: true, ms: Date.now() - t0 });
      return {
        ok: true,
        result: {
          agent: cfg.agentName || "web_agent",
          host: os.hostname(),
          shell: SHELL_EXE,
          permission_scope: cfg.allowAllLocalDrives ? "full_pc_rw (OS core write-protected)" : "roots_only",
          default_cwd: resolveHubRoot(cfg),
          roots,
          workspace: resolveWorkspaceDir(cfg),
          prompt_file: cfg.promptFile || "",
          mar_check: marStatus,
          rules_and_card: prompt,
        },
      };
    }

    if (tool === "batch_read") {
      const reqFiles = Array.isArray(args.files) ? args.files.slice(0, 10) : [];
      if (!reqFiles.length) return { ok: false, error: "empty_files", message: "files 列表不能为空" };
      const results = [];
      for (const item of reqFiles) {
        try {
          const fp = resolveSafePath(item.path, false, cfg);
          const rawBuf = fs.readFileSync(fp);
          const text = rawBuf.toString("utf8");
          const lines = text.split(/\r?\n/);
          const start = Math.max(1, Number(item.start_line) || 1);
          const defaultEnd = start + 399;
          const end = Math.min(lines.length, Math.max(start, Number(item.end_line) || defaultEnd));
          const sliced = lines.slice(start - 1, end);
          const formatted = item.raw
            ? sliced.join("\n")
            : sliced.map((ln, idx) => `${start + idx}: ${ln}`).join("\n");
          results.push({
            ok: true,
            path: fp,
            bytes: rawBuf.length,
            sha256: sha256(rawBuf),
            total_lines: lines.length,
            start_line: start,
            end_line: start + sliced.length - 1,
            truncated: end < lines.length,
            content: formatted,
          });
        } catch (err) {
          results.push({ ok: false, path: String(item.path || ""), error: String(err.message || err) });
        }
      }
      audit({ tool, count: results.length, ok: true, ms: Date.now() - t0 });
      return { ok: true, result: { count: results.length, files: results } };
    }

    if (tool === "fs_list") {
      const dir = resolveSafePath(args.path || "", false, cfg);
      const maxDepth = Math.min(Math.max(Number(args.depth) || 1, 1), 3);
      const entries = [];
      const skip = new Set(["node_modules", ".git", "__pycache__", ".pytest_cache", ".venv"]);
      const walk = (cur, d, prefix) => {
        let list = [];
        try { list = fs.readdirSync(cur, { withFileTypes: true }); } catch { return; }
        for (const e of list) {
          if (skip.has(e.name)) continue;
          const full = path.join(cur, e.name);
          const rel = prefix ? path.join(prefix, e.name) : e.name;
          try {
            const st = fs.statSync(full);
            entries.push({ name: rel, type: e.isDirectory() ? "dir" : "file", size: st.size, mtime: st.mtime.toISOString() });
            if (e.isDirectory() && d < maxDepth && entries.length < 400) walk(full, d + 1, rel);
          } catch {}
          if (entries.length >= 400) break;
        }
      };
      walk(dir, 1, "");
      audit({ tool, path: dir, count: entries.length, ok: true, ms: Date.now() - t0 });
      return { ok: true, result: { path: dir, count: entries.length, entries } };
    }

    if (tool === "fs_image") {
      const fp = resolveSafePath(args.path, false, cfg);
      const buf = fs.readFileSync(fp);
      if (buf.length > 4 * 1024 * 1024) {
        return { ok: false, error: "too_large", message: `图片超过 4MB 上限（当前 ${(buf.length / 1024 / 1024).toFixed(2)}MB）` };
      }
      const ext = path.extname(fp).toLowerCase();
      const mime = ext === ".png" ? "image/png" : ext === ".webp" ? "image/webp" : ext === ".gif" ? "image/gif" : "image/jpeg";
      audit({ tool, path: fp, bytes: buf.length, ok: true, ms: Date.now() - t0 });
      return { ok: true, result: { data_url: `data:${mime};base64,${buf.toString("base64")}`, bytes: buf.length, path: fp } };
    }

    if (tool === "fast_search") {
      const cwd = resolveSafePath(args.cwd || "", false, cfg);
      const queries = Array.isArray(args.queries) ? args.queries : [];
      if (!queries.length) return { ok: false, error: "empty_queries", message: "queries 不能为空" };
      // Validate any explicit per-query paths stay within allowed roots
      const sanitizedQueries = queries.map((q) => {
        const next = { ...q };
        if (next.path) {
          const absQ = path.isAbsolute(next.path) ? next.path : path.resolve(cwd, next.path);
          next.path = resolveSafePath(absQ, false, cfg);
        }
        return next;
      });
      const res = await runAgyFast("search", { cwd, queries: sanitizedQueries, maxChars: args.maxChars || 8500 }, cwd, 45000, cfg.fastCliPath);
      audit({ tool, cwd, queries: queries.length, code: res.code, ms: Date.now() - t0 });
      if (res.code !== 0) return { ok: false, error: "search_failed", message: (res.stderr || res.stdout).trim() };
      return { ok: true, result: res.stdout };
    }

    if (tool === "quick_outline") {
      const cwd = resolveSafePath(args.cwd || "", false, cfg);
      const rawPaths = Array.isArray(args.paths) ? args.paths.slice(0, 20) : [];
      if (!rawPaths.length) return { ok: false, error: "empty_paths", message: "paths 不能为空" };
      const safePaths = rawPaths.map((p) => resolveSafePath(path.isAbsolute(p) ? p : path.resolve(cwd, p), false, cfg));
      const res = await runAgyFast("outline", { cwd, paths: safePaths, maxChars: args.maxChars || 8500 }, cwd, 45000, cfg.fastCliPath);
      audit({ tool, cwd, count: safePaths.length, code: res.code, ms: Date.now() - t0 });
      if (res.code !== 0) return { ok: false, error: "outline_failed", message: (res.stderr || res.stdout).trim() };
      return { ok: true, result: res.stdout };
    }

    if (tool === "fs_write") {
      const fp = resolveSafePath(args.path, true, cfg);
      const exists = fs.existsSync(fp);
      let existingBuf = null;
      if (exists) {
        existingBuf = fs.readFileSync(fp);
        if (args.expected_sha256) {
          const curHash = sha256(existingBuf);
          if (curHash !== args.expected_sha256) {
            return { ok: false, error: "sha_mismatch", message: "文件已变化，expected_sha256 不匹配", current_sha256: curHash };
          }
        }
      }
      let content = String(args.content ?? "");
      if (args.crlf) content = content.replace(/\r?\n/g, "\r\n");
      const bodyBuf = Buffer.from(content, "utf8");
      const finalBuf = args.bom ? Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), bodyBuf]) : bodyBuf;
      if (existingBuf !== null && existingBuf.equals(finalBuf)) {
        const hash = sha256(finalBuf);
        audit({ tool, path: fp, bytes: finalBuf.length, unchanged: true, ok: true, ms: Date.now() - t0 });
        return { ok: true, result: { path: fp, bytes: finalBuf.length, sha256: hash, snapshot: null, unchanged: true } };
      }
      fs.mkdirSync(path.dirname(fp), { recursive: true });
      const snap = snapshotFile(fp);
      fs.writeFileSync(fp, finalBuf);
      audit({ tool, path: fp, bytes: finalBuf.length, snap, ok: true, ms: Date.now() - t0 });
      return { ok: true, result: { path: fp, bytes: finalBuf.length, sha256: sha256(finalBuf), snapshot: snap, unchanged: false } };
    }

    if (tool === "batch_edit") {
      const cwd = resolveSafePath(args.cwd || "", true, cfg);
      const edits = Array.isArray(args.edits) ? args.edits : [];
      if (!edits.length) return { ok: false, error: "empty_edits", message: "edits 不能为空" };
      if (args.verify) {
        const denied = checkShellExecAllowed(cfg, "batch_edit.verify");
        if (denied) {
          audit({ tool, cwd, blocked: true, reason: denied.error });
          return denied;
        }
        const check = checkShellSafety(args.verify);
        if (!check.ok) return { ok: false, error: "blocked_command", message: check.reason };
      }
      const snapshots = [];
      const safeEdits = edits.map((e) => {
        const absP = path.isAbsolute(e.path) ? e.path : path.resolve(cwd, e.path);
        const safeP = resolveSafePath(absP, true, cfg);
        if (!args.dryRun && fs.existsSync(safeP)) {
          const s = snapshotFile(safeP);
          if (s) snapshots.push({ path: safeP, snapshot: s });
        }
        return { ...e, path: safeP };
      });
      const payload = {
        cwd,
        edits: safeEdits,
        bestEffort: Boolean(args.bestEffort),
        dryRun: Boolean(args.dryRun),
        diff: args.diff !== false,
        ...(args.verify ? { verify: String(args.verify) } : {}),
      };
      const res = await runAgyFast("edit", payload, cwd, 60000, cfg.fastCliPath);
      audit({ tool, cwd, files: safeEdits.length, code: res.code, snapshots: snapshots.length, ms: Date.now() - t0 });
      if (res.code !== 0) return { ok: false, error: "edit_failed", message: (res.stderr || res.stdout).trim(), snapshots };
      return { ok: true, result: { output: res.stdout, snapshots } };
    }

    if (tool === "fs_delete") {
      const fp = resolveSafePath(args.path, true, cfg);
      if (!fs.existsSync(fp)) return { ok: false, error: "not_found", message: `目标不存在：${fp}` };
      // Prevent deleting a configured workspace root, drive root, or local_mcp_bridge service dir itself
      const roots = normalizeRoots(cfg);
      const hereReal = realpathSafe(HERE);
      if (isDriveRoot(fp) || roots.some((r) => (IS_WIN ? r.real.toLowerCase() === fp.toLowerCase() : r.real === fp)) || isInsideRoot(fp, hereReal)) {
        return { ok: false, error: "forbidden", message: "禁止删除盘符根目录、工作区根目录或 MCP 服务自身目录" };
      }
      const trash = moveToTrash(fp);
      audit({ tool, path: fp, trash, reason: String(args.reason || ""), ok: true, ms: Date.now() - t0 });
      return { ok: true, result: { deleted: fp, trash, recoverable: true } };
    }

    if (tool === "git_inspect") {
      const cwd = resolveSafePath(args.cwd || "", false, cfg);
      const logN = Math.min(Math.max(Number(args.log_count) || 8, 1), 30);
      const includeDiff = args.include_diff !== false;
      const maxDiff = Math.min(Math.max(Number(args.max_diff_chars) || 35000, 1000), 80000);
      const safeSubPath = args.path ? String(args.path).replace(/["`$;|&]/g, "") : "";
      const tasks = [
        runProcess("git", ["status", "--short", "-b"], { cwd, timeoutMs: 15000 }),
        runProcess("git", ["log", "-n", String(logN), "--oneline"], { cwd, timeoutMs: 15000 }),
      ];
      if (includeDiff) {
        const diffArgs = ["diff"];
        if (args.staged) diffArgs.push("--staged");
        if (safeSubPath) diffArgs.push("--", safeSubPath);
        tasks.push(runProcess("git", diffArgs, { cwd, timeoutMs: 20000 }));
      }
      const [st, lg, df] = await Promise.all(tasks);
      let diffOut = df ? df.stdout : "";
      let diffTruncated = false;
      if (diffOut.length > maxDiff) {
        diffOut = diffOut.slice(0, maxDiff) + `\n... [truncated at ${maxDiff} chars]`;
        diffTruncated = true;
      }
      audit({ tool, cwd, ok: st.code === 0, ms: Date.now() - t0 });
      return {
        ok: st.code === 0,
        result: {
          cwd,
          status: st.stdout.trim() || st.stderr.trim(),
          log: lg.stdout.trim() || lg.stderr.trim(),
          ...(includeDiff ? { diff: diffOut, diff_truncated: diffTruncated } : {}),
        },
      };
    }

    if (tool === "run_shell") {
      const denied = checkShellExecAllowed(cfg, "run_shell");
      if (denied) {
        audit({ tool, blocked: true, reason: denied.error });
        return denied;
      }
      const cwd = resolveSafePath(args.cwd || "", true, cfg); // STRICT: ro roots CANNOT run shell!
      const cmd = String(args.command || "").trim();
      const safety = checkShellSafety(cmd);
      if (!safety.ok) {
        audit({ tool, cwd, command: cmd, blocked: true, reason: safety.reason });
        return { ok: false, error: "blocked_command", message: safety.reason };
      }
      if (args.background) {
        const id = `job_${++jobSeq}`;
        const shArgs = IS_WIN ? ["-NoProfile", "-Command", cmd] : ["-lc", cmd];
        const child = spawn(SHELL_EXE, shArgs, { cwd, windowsHide: true });
        const job = { id, pid: child.pid || null, command: cmd, cwd, status: "running", code: null, stdout: "", stderr: "", startedAt: nowIso(), endedAt: null, child };
        bgJobs.set(id, job);
        child.stdout.on("data", (d) => { job.stdout = (job.stdout + d.toString("utf8")).slice(-150_000); });
        child.stderr.on("data", (d) => { job.stderr = (job.stderr + d.toString("utf8")).slice(-150_000); });
        child.on("close", (code) => { job.status = "exited"; job.code = code ?? 0; job.endedAt = nowIso(); });
        child.on("error", (err) => { job.status = "error"; job.stderr += `\n${err.message}`; job.endedAt = nowIso(); });
        audit({ tool, cwd, command: cmd, background: true, job_id: id });
        return { ok: true, result: { job_id: id, pid: job.pid, cwd, status: "running", startedAt: job.startedAt } };
      }
      const shArgs = IS_WIN ? ["-NoProfile", "-Command", cmd] : ["-lc", cmd];
      const res = await runProcess(SHELL_EXE, shArgs, { cwd, timeoutMs: args.timeout_ms || 45000 });
      audit({ tool, cwd, command: cmd.slice(0, 200), code: res.code, ms: res.duration_ms });
      return { ok: res.code === 0, result: res };
    }

    if (tool === "run_checks") {
      const denied = checkShellExecAllowed(cfg, "run_checks");
      if (denied) {
        audit({ tool, blocked: true, reason: denied.error });
        return denied;
      }
      const cwd = resolveSafePath(args.cwd || "", true, cfg); // STRICT: ro roots CANNOT run commands!
      const cmds = Array.isArray(args.commands) ? args.commands.slice(0, 8) : [];
      if (!cmds.length) return { ok: false, error: "empty_commands", message: "commands 不能为空" };
      const safeCmds = cmds.map((c) => {
        const check = checkShellSafety(c.command);
        if (!check.ok) throw new Error(check.reason);
        const cCwd = c.cwd ? resolveSafePath(c.cwd, true, cfg) : cwd;
        return { name: c.name || c.command.slice(0, 32), command: c.command, cwd: cCwd };
      });
      const res = await runAgyFast("check", { cwd, commands: safeCmds, outputMode: args.outputMode || "compact" }, cwd, 90000, cfg.fastCliPath);
      audit({ tool, cwd, count: safeCmds.length, code: res.code, ms: Date.now() - t0 });
      return { ok: res.code === 0, result: res.stdout || res.stderr };
    }

    if (tool === "bg_job") {
      const denied = checkShellExecAllowed(cfg, "bg_job");
      if (denied) {
        audit({ tool, blocked: true, reason: denied.error });
        return denied;
      }
      const action = String(args.action || "list");
      if (action === "list") {
        const jobs = [...bgJobs.values()].map(({ id, pid, command, cwd, status, code, startedAt, endedAt }) => ({
          job_id: id, pid, command, cwd, status, code, startedAt, endedAt,
        }));
        return { ok: true, result: { count: jobs.length, jobs } };
      }
      const j = bgJobs.get(String(args.job_id || ""));
      if (!j) return { ok: false, error: "not_found", message: "未找到对应后台任务" };
      if (action === "kill") {
        killProcessTree(j.child);
        j.status = "killed";
        j.endedAt = nowIso();
        return { ok: true, result: { job_id: j.id, status: "killed" } };
      }
      const tail = Math.min(Math.max(Number(args.tail) || 120, 10), 1000);
      return {
        ok: true,
        result: {
          job_id: j.id,
          pid: j.pid,
          status: j.status,
          code: j.code,
          stdout: j.stdout.split(/\r?\n/).slice(-tail).join("\n"),
          stderr: j.stderr.split(/\r?\n/).slice(-tail).join("\n"),
        },
      };
    }

    if (tool === "mar_exec") {
      const marArgs = Array.isArray(args.args) ? args.args.map(String) : [];
      if (!marArgs.length) return { ok: false, error: "empty_args", message: "args 不能为空" };
      const hubRoot = resolveHubRoot(cfg);
      const parsed = parseMarInvocation(marArgs, cfg);
      if (!parsed.ok) {
        audit({ tool, args: marArgs.slice(0, 6), blocked: true, reason: parsed.error });
        return { ok: false, error: parsed.error, message: parsed.message };
      }
      if (parsed.subcmd === "run") {
        const denied = checkShellExecAllowed(cfg, "mar_exec:run");
        if (denied) {
          audit({ tool, args: marArgs.slice(0, 6), blocked: true, reason: denied.error });
          return denied;
        }
      }
      resolveSafePath(hubRoot, false, cfg);
      resolveSafePath(parsed.effectiveRoot, parsed.isMutating, cfg);

      const resolvedHostsPath = resolveMarHostsPath(parsed);
      let hostsObj = null;
      if (fs.existsSync(resolvedHostsPath)) {
        resolveSafePath(resolvedHostsPath, false, cfg);
        try {
          hostsObj = JSON.parse(fs.readFileSync(resolvedHostsPath, "utf8").replace(/^\uFEFF/, ""));
        } catch (err) {
          return { ok: false, error: "invalid_hosts_json", message: `无法解析 MAR hosts 配置（${resolvedHostsPath}）：${err.message}` };
        }
      } else if (parsed.effectiveHosts || parsed.isMutating) {
        return { ok: false, error: "missing_hosts_json", message: `MAR 写操作或显式 --hosts 要求配置存在：${resolvedHostsPath}` };
      }

      let finalSubArgs = parsed.subArgs.slice();
      if (parsed.explicitFile) {
        const absF = path.isAbsolute(parsed.explicitFile) ? path.resolve(parsed.explicitFile) : path.resolve(hubRoot, parsed.explicitFile);
        resolveSafePath(absF, false, cfg);
        finalSubArgs = replaceFlagValue(finalSubArgs, "--file", absF);
      }
      let approvedTargetFile = "";
      if (parsed.explicitTarget) {
        // MAR 底层 self.p(target) 相对 effectiveRoot 解析（非 hubRoot），且先展开 hosts.vars
        const absT = resolveMarConfiguredPath(parsed.explicitTarget, parsed.effectiveRoot, hostsObj);
        const safeT = resolveSafePath(absT, !parsed.hasDryRunFlag, cfg);
        if (!parsed.hasDryRunFlag) approvedTargetFile = safeT;
        finalSubArgs = replaceFlagValue(finalSubArgs, "--target", absT);
      }

      let approvedFiles = new Set();
      let approvedDirs = new Set();
      if (parsed.isMutating) {
        const plan = authorizeMarWriteTargets(parsed, hostsObj, cfg);
        approvedFiles = plan.approvedFiles;
        approvedDirs = plan.approvedDirs;
        if (approvedTargetFile) approvedFiles.add(approvedTargetFile);
      }

      const writeGuardPayload = JSON.stringify({
        roots: normalizeRoots(cfg).map((r) => ({ real: r.real, mode: r.mode })),
        allow_all_local_drives: Boolean(cfg.allowAllLocalDrives),
        approved_files: Array.from(approvedFiles),
        approved_dirs: Array.from(approvedDirs),
      });

      const canonicalArgs = ["--root", parsed.effectiveRoot];
      if (fs.existsSync(resolvedHostsPath)) canonicalArgs.push("--hosts", resolvedHostsPath);
      if (parsed.globalJson) canonicalArgs.push("--json");
      canonicalArgs.push(parsed.subcmd, ...finalSubArgs);

      const res = await runMar(cfg, canonicalArgs, 45000, {
        skipDefaultRoot: true,
        extraEnv: { MAR_WRITE_GUARD_JSON: writeGuardPayload },
      });
      audit({ tool, args: canonicalArgs.slice(0, 8), effectiveRoot: parsed.effectiveRoot, mutating: parsed.isMutating, code: res.code, ms: res.duration_ms });
      return { ok: res.code === 0, result: res };
    }

    if (tool === "collab_send") {
      const hubRoot = resolveHubRoot(cfg);
      const wsDir = resolveWorkspaceDir(cfg);
      resolveSafePath(wsDir, true, cfg);
      const target = String(args.target || "").trim();
      const targetCheck = validateCollabTarget(target);
      if (!targetCheck.ok) {
        audit({ tool, target, blocked: true, reason: "invalid_target" });
        return {
          ok: false,
          error: "invalid_target",
          message: `不支持或不合法的目标平台：${target || "(空)"}（允许：dsh / codex / antigravity / browser / remote 或三段地址）`,
        };
      }
      const title = String(args.title || "阶段汇报").trim().slice(0, 80);
      const tier = ["速答", "判断", "详解"].includes(args.tier) ? args.tier : "判断";
      const mode = ["auto", "steer", "queue"].includes(args.mode)
        ? args.mode
        : (targetCheck.platform === "codex" ? "auto" : "steer");
      const dryRun = Boolean(args.dry_run);
      const rawBody = String(args.body || "").trim();
      if (!rawBody) return { ok: false, error: "empty_body", message: "body 不能为空" };

      const outDir = resolveSafePath(path.join(wsDir, "outbox_msgs"), true, cfg);
      fs.mkdirSync(outDir, { recursive: true });
      const hasTier = /^\[(速答|判断|详解)\]/.test(rawBody);
      const contentOut = hasTier ? rawBody : `[${tier}] ${title}\n\n${rawBody}`;
      let msgFile = "";
      for (let attempt = 0; attempt < 8; attempt++) {
        const stampMs = nowIso().replace(/[:.]/g, "-").replace(/Z$/, "");
        const nonce = crypto.randomBytes(4).toString("hex");
        const candidate = resolveSafePath(path.join(outDir, `${stampMs}-${nonce}-to-${targetCheck.slug}.md`), true, cfg);
        try {
          fs.writeFileSync(candidate, contentOut + "\n", { encoding: "utf8", flag: "wx" });
          msgFile = candidate;
          break;
        } catch (err) {
          if (err && err.code === "EEXIST") continue;
          throw err;
        }
      }
      if (!msgFile) {
        return { ok: false, error: "outbox_alloc_failed", message: "无法分配唯一发件正文文件" };
      }

      const agentName = cfg.agentName || "web_agent";
      const sendArgs = [COLLAB_SEND_PY, "--to", target, "--from-agent", agentName, "--file", msgFile, "--mode", mode];
      if (args.target_window) sendArgs.push("--target-id", String(args.target_window));
      if (args.create_new) {
        sendArgs.push("--new");
        if (targetCheck.platform === "browser") sendArgs.push("--allow-new");
      }
      if (args.no_reply) sendArgs.push("--no-reply");
      if (args.project) sendArgs.push("--project", String(args.project).trim());
      if (args.cwd) sendArgs.push("--cwd", resolveSafePath(args.cwd, false, cfg));
      if (dryRun) sendArgs.push("--dry-run");
      const res = await runProcess(resolvePythonExe(), sendArgs, {
        cwd: hubRoot,
        timeoutMs: 105000,
        env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
      });
      audit({ tool, target, title, dryRun, msgFile, code: res.code, ms: res.duration_ms });
      return { ok: res.code === 0, result: { target, msg_file: msgFile, dry_run: dryRun, ...res } };
    }

    if (tool === "hub_archive") {
      const cat = ["notes", "review", "draft"].includes(args.category) ? args.category : "notes";
      const title = String(args.title || "未命名记录").trim();
      const content = String(args.content || "").trim();
      const tags = Array.isArray(args.tags) ? args.tags.map(String).filter(Boolean) : [];
      if (!content) return { ok: false, error: "empty_content", message: "content 不能为空" };

      const wsDir = resolveWorkspaceDir(cfg);
      const dateStr = nowIso().slice(0, 10);
      const safeSlug = title.replace(/[\\/:*?"<>|\s]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "note";
      const defaultPath = path.join(wsDir, cat, `${dateStr}-${safeSlug}.md`);
      const targetPath = resolveSafePath(args.custom_path || defaultPath, true, cfg);
      const normTarget = IS_WIN ? targetPath.toLowerCase() : targetPath;
      const baseName = path.basename(normTarget);
      if (
        baseName === "工作台结果.md" ||
        (normTarget.includes(`${path.sep}roles${path.sep}`) && baseName === "profile.md")
      ) {
        return {
          ok: false,
          error: "forbidden_archive_target",
          message: `hub_archive 禁止直写共享账本或受管角色卡（请走 mar patch）：${targetPath}`,
        };
      }
      fs.mkdirSync(path.dirname(targetPath), { recursive: true });
      const snap = snapshotFile(targetPath);

      const agentName = cfg.agentName || "web_agent";
      const header = [
        `# ${title}`,
        "",
        `- 归档时间：${nowIso()}`,
        `- 归档来源：${agentName} via Local Hub MCP`,
        ...(tags.length ? [`- 标签：${tags.join(" / ")}`] : []),
        "",
        "---",
        "",
      ].join("\n");
      const fullText = content.startsWith("# ") ? content + "\n" : header + content + "\n";
      fs.writeFileSync(targetPath, fullText, "utf8");
      audit({ tool, path: targetPath, category: cat, title, ok: true, ms: Date.now() - t0 });
      return { ok: true, result: { path: targetPath, bytes: Buffer.byteLength(fullText, "utf8"), snapshot: snap } };
    }

    return { ok: false, error: "unknown_tool", message: `未知工具：${tool}` };
  } catch (err) {
    audit({ tool, ok: false, error: String(err && err.message ? err.message : err), ms: Date.now() - t0 });
    return { ok: false, error: "exec_error", message: String(err && err.message ? err.message : err) };
  }
}
