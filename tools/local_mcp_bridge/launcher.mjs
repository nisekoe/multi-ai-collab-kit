#!/usr/bin/env node
/**
 * local_mcp_bridge / launcher.mjs
 * 一键拉起本机 MCP 服务 + 公网出口（按 config.json 中显式 tunnelMode 择一，缺必填项直接拒启，绝不静默回退）：
 *   1. "named"  — Named Cloudflare Tunnel（必填 tunnelToken，绑定自有永久域名）；
 *   2. "worker" — Private Cloudflare Worker WS 反向代理（必填 workerUrl + workerSecret，免费零域名）；
 *   3. "quick"  — Free Quick Tunnel（显式启用 trycloudflare.com 临时链接试跑）。
 */

import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { loadMergedConfig } from "./secrets_loader.mjs";
import { resolveHandDir } from "./tools.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HAND_DIR = resolveHandDir();
const BIN_DIR = path.join(HERE, ".bin");
const CFG_FILE = process.env.LOCAL_MCP_CONFIG || path.join(HERE, "config.json");
const PID_FILE = path.join(HAND_DIR, "launcher.pid.json");
const URL_FILE = path.join(HAND_DIR, "tunnel_url.txt");
const CLOUDFLARED_LOCAL = path.join(BIN_DIR, process.platform === "win32" ? "cloudflared.exe" : "cloudflared");

fs.mkdirSync(HAND_DIR, { recursive: true });

function killPidSafe(pid) {
  if (!pid || !Number.isFinite(pid) || pid === process.pid) return;
  try { process.kill(pid); } catch {}
}

function stopPreviousInstance() {
  if (!fs.existsSync(PID_FILE)) return;
  try {
    const prev = JSON.parse(fs.readFileSync(PID_FILE, "utf8"));
    killPidSafe(prev.tunnelPid);
    killPidSafe(prev.serverPid);
    killPidSafe(prev.launcherPid);
  } catch {}
  try { fs.unlinkSync(PID_FILE); } catch {}
}

function findCloudflared() {
  if (fs.existsSync(CLOUDFLARED_LOCAL)) return CLOUDFLARED_LOCAL;
  return "cloudflared";
}

function readConfigSafe() {
  try {
    return loadMergedConfig(CFG_FILE);
  } catch {}
  return {};
}

async function waitForHealth(port, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/health`);
      if (r.ok) return true;
    } catch {}
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

const preCfg = readConfigSafe();
const tunnelMode = String(process.env.LOCAL_MCP_TUNNEL_MODE || preCfg.tunnelMode || "").trim().toLowerCase();
const VALID_TUNNEL_MODES = new Set(["worker", "named", "quick"]);
if (!VALID_TUNNEL_MODES.has(tunnelMode)) {
  console.error(
    `[local_mcp_bridge] ERROR: 必须在 config.json 中显式指定 tunnelMode（或设置 LOCAL_MCP_TUNNEL_MODE），可选值："worker" | "named" | "quick"（当前：${JSON.stringify(tunnelMode)}）。为防误开公网隧道，拒绝静默回退 Quick Tunnel。`
  );
  process.exit(2);
}
if (tunnelMode === "named" && !String(preCfg.tunnelToken || "").trim()) {
  console.error(`[local_mcp_bridge] ERROR: tunnelMode="named" 需要在库外密钥文件中提供非空的 tunnelToken。`);
  process.exit(2);
}
if (tunnelMode === "worker" && (!String(preCfg.workerUrl || "").trim() || !String(preCfg.workerSecret || "").trim())) {
  console.error(`[local_mcp_bridge] ERROR: tunnelMode="worker" 需要同时配置 workerUrl（config.json）与 workerSecret（库外密钥文件）。`);
  process.exit(2);
}

stopPreviousInstance();
try { fs.unlinkSync(URL_FILE); } catch {}

const serverChild = spawn(process.execPath, [path.join(HERE, "server.mjs")], {
  cwd: HERE,
  stdio: ["ignore", "pipe", "pipe"],
  windowsHide: true,
});

serverChild.stdout.on("data", (d) => process.stdout.write(d));
serverChild.stderr.on("data", (d) => process.stderr.write(d));

await new Promise((r) => setTimeout(r, 600));
const cfg = readConfigSafe();
const port = Number(process.env.LOCAL_MCP_PORT || cfg.port || 8899);
const healthy = await waitForHealth(port, 10000);
if (!healthy) {
  console.error(`[local_mcp_bridge] ERROR: local MCP server failed to listen on 127.0.0.1:${port}`);
  killPidSafe(serverChild.pid);
  process.exit(1);
}

const cfExe = findCloudflared();
const isNamed = tunnelMode === "named";
const isWorker = tunnelMode === "worker";
const cfArgs = isNamed
  ? ["tunnel", "--no-autoupdate", "run", "--protocol", "http2", "--token", String(cfg.tunnelToken).trim()]
  : ["tunnel", "--no-autoupdate", "--protocol", "http2", "--url", `http://127.0.0.1:${port}`];

const useProxy = cfg.tunnelUseProxy !== false;
const cfEnv = { ...process.env };
if (useProxy) {
  cfEnv.NODE_USE_ENV_PROXY = "1";
} else {
  for (const k of ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]) {
    delete cfEnv[k];
  }
}

let tunnelChild = null;
let shuttingDown = false;
let announced = false;
let retryCount = 0;

function announceUrl(baseUrl) {
  if (announced) return;
  announced = true;
  const clean = baseUrl.replace(/\/+$/, "");
  fs.writeFileSync(URL_FILE, clean + "\n", "utf8");
  console.log("\n======================================================================");
  console.log("  [READY] Local Hub MCP Bridge is ONLINE!");
  console.log("----------------------------------------------------------------------");
  console.log(`  MCP URL (paste into Gemini/ChatGPT) : ${clean}/mcp`);
  console.log(`  Local Console (view passcode)       : http://127.0.0.1:${port}`);
  console.log("======================================================================\n");
}

function writePidFile() {
  fs.writeFileSync(
    PID_FILE,
    JSON.stringify({
      launcherPid: process.pid,
      serverPid: serverChild.pid,
      tunnelPid: tunnelChild ? tunnelChild.pid : null,
      port,
      startedAt: new Date().toISOString(),
    }, null, 2) + "\n",
    "utf8"
  );
}

const urlRe = /(https:\/\/[a-z0-9-]+\.trycloudflare\.com)/i;

function startTunnel() {
  if (shuttingDown) return;
  if (isWorker) {
    console.log(`[local_mcp_bridge] Starting Private Cloudflare Worker bridge (${cfg.workerUrl}, proxy=${useProxy})...`);
    tunnelChild = spawn(process.execPath, [path.join(HERE, "ws_bridge.mjs")], {
      cwd: HERE,
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
      env: cfEnv,
    });
    writePidFile();
    tunnelChild.stdout.on("data", (d) => process.stdout.write(d));
    tunnelChild.stderr.on("data", (d) => process.stderr.write(d));
    tunnelChild.on("exit", (code) => {
      if (shuttingDown) return;
      console.log(`[local_mcp_bridge] ws_bridge exited with code ${code}`);
      killPidSafe(serverChild.pid);
      process.exit(code ?? 0);
    });
    return;
  }
  announced = false;
  console.log(`[local_mcp_bridge] Starting Cloudflare Tunnel (${isNamed ? "Named Permanent Tunnel" : "Free Quick Tunnel"}, protocol=http2, proxy=${useProxy})...`);
  let saw429 = false;
  tunnelChild = spawn(cfExe, cfArgs, {
    cwd: HERE,
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
    env: cfEnv,
  });
  writePidFile();

  if (isNamed && cfg.publicUrl) {
    announceUrl(cfg.publicUrl);
  }

  const onTunnelLog = (chunk) => {
    const s = chunk.toString("utf8");
    if (s.includes("429") || s.includes("Tunnelstore")) saw429 = true;
    const m = urlRe.exec(s);
    if (m) {
      retryCount = 0;
      announceUrl(m[1]);
    }
    if (/ERR |failed|error|Registered tunnel connection/i.test(s)) {
      process.stdout.write(`[tunnel] ${s}`);
    }
  };
  tunnelChild.stdout.on("data", onTunnelLog);
  tunnelChild.stderr.on("data", onTunnelLog);
  tunnelChild.on("error", (err) => {
    console.error(`[local_mcp_bridge] Failed to start cloudflared (${cfExe}): ${err.message}`);
  });
  tunnelChild.on("exit", (code) => {
    if (shuttingDown) return;
    if (saw429 && !isNamed && retryCount < 4) {
      retryCount++;
      const waitSec = retryCount * 15;
      console.log(`[local_mcp_bridge] Quick tunnel rate-limited (429), retrying in ${waitSec}s (attempt ${retryCount}/4)...`);
      setTimeout(startTunnel, waitSec * 1000);
      return;
    }
    console.log(`[local_mcp_bridge] cloudflared exited with code ${code}`);
    killPidSafe(serverChild.pid);
    process.exit(code ?? 0);
  });
}

startTunnel();

serverChild.on("exit", (code) => {
  if (shuttingDown) return;
  console.log(`[local_mcp_bridge] server.mjs exited with code ${code}`);
  if (tunnelChild) killPidSafe(tunnelChild.pid);
  process.exit(code ?? 0);
});

const shutdown = () => {
  shuttingDown = true;
  if (tunnelChild) killPidSafe(tunnelChild.pid);
  killPidSafe(serverChild.pid);
  try { fs.unlinkSync(PID_FILE); } catch {}
  process.exit(0);
};
process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
