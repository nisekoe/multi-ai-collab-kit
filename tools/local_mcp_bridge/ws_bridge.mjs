#!/usr/bin/env node
/**
 * local_mcp_bridge / ws_bridge.mjs
 * 本机出站 WebSocket 反向隧道客户端：将 127.0.0.1:<port> 接到自托管 Cloudflare Worker。
 * 密钥走标准 RFC 6455 Sec-WebSocket-Protocol 请求头（绝不放 URL 查询串防日志泄露）。
 */

import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import { fileURLToPath } from "node:url";
import { loadMergedConfig } from "./secrets_loader.mjs";
import { resolveHandDir } from "./tools.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CFG_FILE = process.env.LOCAL_MCP_CONFIG || path.join(HERE, "config.json");
const URL_FILE = path.join(resolveHandDir(), "tunnel_url.txt");

function loadCfg() {
  return loadMergedConfig(CFG_FILE);
}

function forwardLocalHttp(port, { method, path: reqPath, headers, bodyB64 }) {
  return new Promise((resolve) => {
    const bodyBuf = bodyB64 ? Buffer.from(bodyB64, "base64") : null;
    const outHeaders = { ...(headers || {}) };
    delete outHeaders["host"];
    delete outHeaders["content-length"];
    // 强制标记所有经代理转发的请求，确保 server.mjs 绝不把本机控制台暴露到公网
    outHeaders["x-hub-mcp-via-bridge"] = "1";
    if (bodyBuf && bodyBuf.length > 0) {
      outHeaders["content-length"] = String(bodyBuf.length);
    }

    const req = http.request(
      {
        hostname: "127.0.0.1",
        port,
        path: reqPath || "/",
        method: method || "GET",
        headers: outHeaders,
        timeout: 100000,
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          const buf = Buffer.concat(chunks);
          const cleanHeaders = {};
          for (const [k, v] of Object.entries(res.headers || {})) {
            if (v !== undefined) cleanHeaders[k] = Array.isArray(v) ? v.join(", ") : String(v);
          }
          resolve({
            status: res.statusCode || 200,
            headers: cleanHeaders,
            bodyB64: buf.toString("base64"),
          });
        });
      }
    );

    req.on("error", (err) => {
      resolve({
        status: 502,
        headers: { "content-type": "application/json; charset=utf-8" },
        bodyB64: Buffer.from(JSON.stringify({ ok: false, error: "local_unreachable", message: err.message }), "utf8").toString("base64"),
      });
    });

    req.on("timeout", () => {
      req.destroy();
      resolve({
        status: 504,
        headers: { "content-type": "application/json; charset=utf-8" },
        bodyB64: Buffer.from(JSON.stringify({ ok: false, error: "local_timeout" }), "utf8").toString("base64"),
      });
    });

    if (bodyBuf && bodyBuf.length > 0) req.write(bodyBuf);
    req.end();
  });
}

let activeWs = null;
let pingTimer = null;
let reconnectTimer = null;

function connect() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  const cfg = loadCfg();
  const workerUrl = String(cfg.workerUrl || "").trim().replace(/\/+$/, "");
  const secret = String(cfg.workerSecret || "").trim();
  const port = Number(process.env.LOCAL_MCP_PORT || cfg.port || 8899);

  if (!workerUrl || !secret) {
    console.error("[ws_bridge] Missing workerUrl or workerSecret (check config.json / external secretsFile)");
    process.exit(1);
  }
  if (!/^https:\/\//i.test(workerUrl)) {
    console.error("[ws_bridge] Refusing non-HTTPS workerUrl to protect bridge secret in transit");
    process.exit(1);
  }

  const wsUrl = workerUrl.replace(/^https:/i, "wss:") + "/_agent";
  console.log(`[ws_bridge] Connecting to private Worker: ${workerUrl}`);

  const ws = new WebSocket(wsUrl, ["hub-mcp-v1", `auth.${secret}`]);
  activeWs = ws;

  let lastPongAt = 0;

  ws.addEventListener("open", () => {
    lastPongAt = Date.now();
    fs.mkdirSync(path.dirname(URL_FILE), { recursive: true });
    fs.writeFileSync(URL_FILE, workerUrl + "\n", "utf8");
    console.log("\n======================================================================");
    console.log("  [READY] Local Hub MCP connected to Private Cloudflare Worker!");
    console.log("----------------------------------------------------------------------");
    console.log(`  MCP URL (paste into Gemini/ChatGPT) : ${workerUrl}/mcp`);
    console.log(`  Local Console (view passcode)       : http://127.0.0.1:${port}`);
    console.log("======================================================================\n");

    if (pingTimer) clearInterval(pingTimer);
    pingTimer = setInterval(() => {
      if (ws.readyState !== 1) return;
      if (lastPongAt && Date.now() - lastPongAt > 75000) {
        console.warn("[ws_bridge] Heartbeat pong timeout (>75s), closing stale connection to reconnect...");
        try { ws.close(4000, "pong_timeout"); } catch {}
        return;
      }
      try { ws.send(JSON.stringify({ type: "ping" })); } catch {}
    }, 30000);
  });

  ws.addEventListener("message", async (ev) => {
    let msg;
    try { msg = JSON.parse(String(ev.data || "")); } catch { return; }
    if (!msg) return;
    if (msg.type === "pong") {
      lastPongAt = Date.now();
      return;
    }
    if (msg.type === "http_req" && msg.id != null) {
      const reply = await forwardLocalHttp(port, msg);
      if (ws.readyState === 1) {
        try { ws.send(JSON.stringify({ type: "http_res", id: msg.id, ...reply })); } catch {}
      }
    }
  });

  ws.addEventListener("close", (ev) => {
    if (activeWs !== ws) return;
    activeWs = null;
    if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
    console.log(`[ws_bridge] Disconnected (${ev.code} ${ev.reason || ""}), reconnecting in 3s...`);
    reconnectTimer = setTimeout(connect, 3000);
  });

  ws.addEventListener("error", (ev) => {
    if (activeWs !== ws) return;
    const detail = ev?.error?.cause?.code || ev?.error?.message || ev?.message || "unknown";
    console.error(`[ws_bridge] WebSocket error: ${detail}`);
  });
}

connect();
