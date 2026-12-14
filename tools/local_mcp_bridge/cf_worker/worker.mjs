/**
 * local_mcp_bridge / cf_worker / worker.mjs
 * 单用户自托管 HTTP-over-WebSocket 反向代理（Cloudflare Workers Free Plan + SQLite Durable Object）。
 * - 零公开注册、零第三方中转、云端不落任何文件。
 * - 本机出站 WebSocket 通过 env.AGENT_SECRET + RFC 6455 Sec-WebSocket-Protocol 严格鉴权。
 */

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET,POST,HEAD,DELETE,OPTIONS",
  "access-control-allow-headers": "content-type,authorization,mcp-session-id,mcp-protocol-version,accept",
  "access-control-expose-headers": "mcp-session-id,mcp-protocol-version,www-authenticate",
};

function bufToBase64(buf) {
  const bytes = new Uint8Array(buf);
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

function base64ToBytes(b64) {
  if (!b64) return new Uint8Array(0);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function timingSafeEqualStr(a, b) {
  const sa = String(a || "");
  const sb = String(b || "");
  if (!sa || sa.length !== sb.length) return false;
  let diff = 0;
  for (let i = 0; i < sa.length; i++) {
    diff |= sa.charCodeAt(i) ^ sb.charCodeAt(i);
  }
  return diff === 0;
}

export class HubMcpBridge {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.seq = 0;
    this.pending = new Map();
  }

  async fetch(request) {
    const url = new URL(request.url);

    if (url.pathname === "/_agent") {
      if (request.headers.get("Upgrade") !== "websocket") {
        return new Response("expected websocket", { status: 426 });
      }
      if (request.headers.get("x-internal-agent-ok") !== "1") {
        return new Response("unauthorized", { status: 401 });
      }
      const rawProtos = (request.headers.get("sec-websocket-protocol") || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      for (const old of this.state.getWebSockets()) {
        try { old.close(1000, "replaced"); } catch {}
      }
      const pair = new WebSocketPair();
      this.state.acceptWebSocket(pair[1]);
      const resHeaders = rawProtos.includes("hub-mcp-v1") ? { "sec-websocket-protocol": "hub-mcp-v1" } : {};
      return new Response(null, { status: 101, webSocket: pair[0], headers: resHeaders });
    }

    if (url.pathname === "/_status") {
      const authed = request.headers.get("x-internal-agent-ok") === "1";
      const body = authed
        ? { ok: true, connected: this.state.getWebSockets().length > 0, pending: this.pending.size }
        : { ok: true, connected: this.state.getWebSockets().length > 0 };
      return new Response(JSON.stringify(body), {
        headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
      });
    }

    const sockets = this.state.getWebSockets();
    if (!sockets.length) {
      return new Response(
        JSON.stringify({ ok: false, error: "agent_offline", message: "本机 Local Hub MCP 服务未启动，请先运行 launcher.mjs。" }),
        { status: 503, headers: { ...CORS, "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } }
      );
    }

    const reqHeaders = {};
    for (const [k, v] of request.headers.entries()) {
      reqHeaders[k.toLowerCase()] = v;
    }
    reqHeaders["x-forwarded-host"] = url.host;
    reqHeaders["x-forwarded-proto"] = "https";
    if (!reqHeaders["cf-connecting-ip"]) reqHeaders["cf-connecting-ip"] = "edge";

    const hasBody = !["GET", "HEAD", "OPTIONS"].includes(request.method.toUpperCase());
    const bodyB64 = hasBody ? bufToBase64(await request.arrayBuffer()) : "";

    const id = ++this.seq;
    const frame = JSON.stringify({
      type: "http_req",
      id,
      method: request.method,
      path: url.pathname + url.search,
      headers: reqHeaders,
      bodyB64,
    });

    const wait = new Promise((resolve) => this.pending.set(id, resolve));
    try {
      sockets[0].send(frame);
    } catch {
      this.pending.delete(id);
      return new Response(JSON.stringify({ ok: false, error: "ws_send_failed" }), {
        status: 502,
        headers: { ...CORS, "content-type": "application/json" },
      });
    }

    const timeout = new Promise((resolve) =>
      setTimeout(() => resolve({ status: 504, headers: { "content-type": "application/json" }, bodyB64: btoa('{"ok":false,"error":"bridge_timeout"}') }), 110000)
    );
    const reply = await Promise.race([wait, timeout]);
    this.pending.delete(id);

    const outHeaders = new Headers(reply.headers || {});
    for (const [k, v] of Object.entries(CORS)) {
      if (!outHeaders.has(k)) outHeaders.set(k, v);
    }
    outHeaders.delete("transfer-encoding");
    outHeaders.delete("connection");

    const status = Number(reply.status) || 200;
    if (request.method === "HEAD" || status === 204 || status === 302) {
      return new Response(null, { status, headers: outHeaders });
    }
    return new Response(base64ToBytes(reply.bodyB64 || ""), { status, headers: outHeaders });
  }

  async webSocketMessage(ws, message) {
    let msg;
    try { msg = JSON.parse(typeof message === "string" ? message : new TextDecoder().decode(message)); } catch { return; }
    if (msg && msg.type === "ping") {
      try { ws.send(JSON.stringify({ type: "pong", ts: Date.now() })); } catch {}
      return;
    }
    if (msg && msg.type === "http_res" && msg.id != null && this.pending.has(msg.id)) {
      const resolve = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      resolve(msg);
    }
  }

  failPending(reason = "agent_disconnected") {
    if (!this.pending.size) return;
    const payload = btoa(JSON.stringify({ ok: false, error: reason }));
    for (const [id, resolve] of this.pending.entries()) {
      this.pending.delete(id);
      try {
        resolve({
          status: 503,
          headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
          bodyB64: payload,
        });
      } catch {}
    }
  }

  async webSocketClose() {
    if (this.state.getWebSockets().length === 0) {
      this.failPending("agent_disconnected");
    }
  }

  async webSocketError() {
    if (this.state.getWebSockets().length === 0) {
      this.failPending("agent_ws_error");
    }
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }
    if (url.pathname === "/_worker_health") {
      return new Response(JSON.stringify({ ok: true, worker: "local-hub-mcp-bridge", v: 1 }), {
        headers: { "content-type": "application/json; charset=utf-8" },
      });
    }

    const secret = env.AGENT_SECRET || "";
    const checkAgentAuth = () => {
      const hdrKey = request.headers.get("x-agent-secret") || "";
      const authBearer = (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
      const rawProtos = (request.headers.get("sec-websocket-protocol") || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const protoAuth = rawProtos.find((p) => p.startsWith("auth."));
      const protoKey = protoAuth ? protoAuth.slice(5) : "";
      const presented = hdrKey || authBearer || protoKey;
      return Boolean(secret && timingSafeEqualStr(presented, secret));
    };

    const instanceId = String(env.BRIDGE_INSTANCE_ID || "hub-mcp-v1").trim() || "hub-mcp-v1";
    const stub = env.BRIDGE.get(env.BRIDGE.idFromName(instanceId));

    if (url.pathname === "/_agent") {
      if (request.headers.get("Upgrade") !== "websocket") {
        return new Response("expected websocket", { status: 426 });
      }
      if (!checkAgentAuth()) {
        return new Response("unauthorized", { status: 401 });
      }
      const fwdHeaders = new Headers(request.headers);
      fwdHeaders.set("x-internal-agent-ok", "1");
      return stub.fetch(new Request(request, { headers: fwdHeaders }));
    }

    if (url.pathname === "/_status") {
      const fwdHeaders = new Headers(request.headers);
      fwdHeaders.delete("x-internal-agent-ok");
      if (checkAgentAuth()) fwdHeaders.set("x-internal-agent-ok", "1");
      return stub.fetch(new Request(request, { headers: fwdHeaders }));
    }

    if (url.pathname === "/mcp" && request.method === "GET") {
      const incomingSid = request.headers.get("mcp-session-id") || "";
      const authHeaders = {
        "content-type": "application/json",
        authorization: request.headers.get("authorization") || "",
        ...(incomingSid ? { "mcp-session-id": incomingSid } : {}),
      };
      const authReq = new Request(new URL("/mcp" + url.search, request.url), {
        method: "POST",
        headers: authHeaders,
        body: JSON.stringify({ jsonrpc: "2.0", id: 0, method: "ping" }),
      });
      const authRes = await stub.fetch(authReq);
      if (authRes.status !== 200) return authRes;
      const stream = new ReadableStream({
        start(controller) {
          const enc = new TextEncoder();
          controller.enqueue(enc.encode("event: endpoint\ndata: /mcp\n\n"));
          const timer = setInterval(() => {
            try { controller.enqueue(enc.encode(": keepalive\n\n")); } catch {}
          }, 20000);
          request.signal.addEventListener("abort", () => { clearInterval(timer); try { controller.close(); } catch {} });
        },
      });
      const sseHeaders = {
        ...CORS,
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-store",
        ...(incomingSid ? { "mcp-session-id": incomingSid } : {}),
      };
      return new Response(stream, { status: 200, headers: sseHeaders });
    }

    return stub.fetch(request);
  },
};
