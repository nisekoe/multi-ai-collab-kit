const DEFAULT_BRIDGE_BASE = "http://127.0.0.1:8796";
const ALARM_NAME = "web_ai_bridge_poll_alarm";
const EXT_VERSION = chrome.runtime.getManifest().version;
const NEW_CHAT_URL = "https://gemini.google.com/app";
let isPolling = false;

async function getBridgeConfig() {
  const st = await chrome.storage.local.get(["bridgeBase", "bridgeToken"]);
  const raw = String(st.bridgeBase || "").trim();
  const base = /^http:\/\/127\.0\.0\.1:\d{2,5}$/.test(raw) ? raw : DEFAULT_BRIDGE_BASE;
  const token = String(st.bridgeToken || "").trim();
  return { base, token };
}

function buildAuthHeaders(token, extra = {}) {
  const headers = { ...extra };
  if (token) {
    headers["X-Bridge-Token"] = token;
  }
  return headers;
}

chrome.runtime.onInstalled.addListener(async () => {
  const prev = await chrome.storage.local.get([
    "paused",
    "bridgeBase",
    "bridgeToken",
    "mirrorEnabled",
    "lastStatus",
    "lastMirrorStatus",
  ]);
  await chrome.storage.local.set({
    paused: prev.paused === true,
    bridgeBase: prev.bridgeBase || DEFAULT_BRIDGE_BASE,
    bridgeToken: prev.bridgeToken || "",
    mirrorEnabled: prev.mirrorEnabled !== false,
    lastStatus: prev.lastStatus || "已安装，等待本地队列...",
    lastMirrorStatus: prev.lastMirrorStatus || "1:1 留档待命（打开 Gemini 对话即自动同步）",
  });
  setupAlarm();
  try {
    const tabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });
    for (const tab of tabs) {
      if (!tab.id) continue;
      try {
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
      } catch (_) {}
    }
  } catch (_) {}
});

chrome.runtime.onStartup.addListener(() => {
  setupAlarm();
});

function setupAlarm() {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: 0.5 });
}

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM_NAME) {
    pollOnce();
  }
});

setInterval(() => {
  pollOnce();
}, 4000);

function extractConvId(url) {
  if (!url) return "";
  const m = url.match(/gemini\.google\.com\/(?:u\/\d+\/)?app\/([a-zA-Z0-9_-]+)/);
  return m ? m[1] : "";
}

function isBlankNewChatUrl(url) {
  if (!url) return false;
  return /^https:\/\/gemini\.google\.com\/(?:u\/\d+\/)?app\/?(?:[?#].*)?$/i.test(String(url).trim());
}

async function waitForTabComplete(tabId, timeoutMs = 20000, expectNav = false) {
  if (expectNav) {
    await new Promise((r) => setTimeout(r, 350));
  }
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === "complete") {
      await new Promise((r) => setTimeout(r, 2200));
      return tab;
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  return await chrome.tabs.get(tabId);
}

const boundConvsCache = { ids: [], fetchedAt: 0 };

async function getBoundBridgeConvIds(force = false) {
  const now = Date.now();
  if (!force && now - boundConvsCache.fetchedAt < 10000) {
    return boundConvsCache.ids;
  }
  try {
    const { base, token } = await getBridgeConfig();
    const resp = await fetch(`${base}/sessions`, {
      cache: "no-store",
      headers: buildAuthHeaders(token),
    });
    if (!resp.ok) return boundConvsCache.ids;
    const data = await resp.json();
    const ids = new Set();
    const tasks = (data && data.tasks) || {};
    for (const key of Object.keys(tasks)) {
      const rec = tasks[key];
      const cid = extractConvId(rec && rec.conversation_url);
      if (cid) ids.add(cid);
    }
    for (const rec of (data && data.recent) || []) {
      const cid = extractConvId(rec && rec.conversation_url);
      if (cid) ids.add(cid);
    }
    boundConvsCache.ids = Array.from(ids);
    boundConvsCache.fetchedAt = now;
  } catch (_) {}
  return boundConvsCache.ids;
}

async function getWindowTypeMap() {
  const map = new Map();
  try {
    const wins = await chrome.windows.getAll();
    for (const w of wins) {
      map.set(w.id, w.type || "normal");
    }
  } catch (_) {}
  return map;
}

async function probeTabBusyState(tab) {
  if (!tab || !tab.id) return { isStreaming: false, hasDraft: false };
  try {
    const meta = await sendToTab(tab.id, { type: "GET_PAGE_META" });
    if (meta && meta.ok && meta.data) {
      return {
        isStreaming: Boolean(meta.data.is_streaming),
        hasDraft: Boolean(String(meta.data.input_draft || "").trim()),
      };
    }
  } catch (_) {}
  return { isStreaming: false, hasDraft: false };
}

async function openUrlInSafeWindow(url, normalWindowId = null, focused = false) {
  if (normalWindowId !== null && normalWindowId !== undefined) {
    const created = await chrome.tabs.create({ windowId: normalWindowId, url, active: true });
    return await waitForTabComplete(created.id, 20000, true);
  }
  // 只有独立应用窗（PWA/app window）打开时，不抢切用户的独立窗，改开后台普通窗承载其他会话
  const win = await chrome.windows.create({ url, type: "normal", focused: Boolean(focused) });
  const tab = win && Array.isArray(win.tabs) && win.tabs[0] ? win.tabs[0] : null;
  if (!tab || !tab.id) return null;
  return await waitForTabComplete(tab.id, 20000, true);
}

async function findOrOpenTargetTab(targetUrl, isNewChat = false) {
  const geminiTabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });
  const winTypes = await getWindowTypeMap();
  const normalTabs = geminiTabs.filter((t) => (winTypes.get(t.windowId) || "normal") === "normal");
  const appTabs = geminiTabs.filter((t) => (winTypes.get(t.windowId) || "normal") !== "normal");
  let normalWindowId = normalTabs.length ? normalTabs[0].windowId : null;
  if (normalWindowId === null) {
    for (const [wid, wtype] of winTypes.entries()) {
      if (wtype === "normal") {
        normalWindowId = wid;
        break;
      }
    }
  }

  if (isNewChat) {
    const dest = targetUrl || NEW_CHAT_URL;
    // 1) 优先复用普通浏览器窗里的空闲标签（不打断正在流式生成或有未发草稿的页）
    for (const t of normalTabs) {
      const st = await probeTabBusyState(t);
      if (!st.isStreaming && !st.hasDraft) {
        if (isBlankNewChatUrl(t.url)) {
          await chrome.tabs.update(t.id, { active: true });
          return t;
        }
        await chrome.tabs.update(t.id, { url: dest, active: true });
        return await waitForTabComplete(t.id, 20000, true);
      }
    }
    // 2) 若无普通窗、只有独立应用窗，且独立窗当前停在空白 /app 首页且无草稿，才温和复用
    if (normalWindowId === null) {
      for (const t of appTabs) {
        if (isBlankNewChatUrl(t.url)) {
          const st = await probeTabBusyState(t);
          if (!st.isStreaming && !st.hasDraft) {
            await chrome.tabs.update(t.id, { active: true });
            return t;
          }
        }
      }
    }
    // 3) 否则绝不抢切独立应用窗里正在聊的对话，改在普通窗新开标签或后台新窗
    return await openUrlInSafeWindow(dest, normalWindowId, false);
  }

  const targetId = extractConvId(targetUrl);
  if (targetId) {
    const exact = geminiTabs.find((t) => extractConvId(t.url) === targetId);
    if (exact) {
      await chrome.tabs.update(exact.id, { active: true });
      await new Promise((r) => setTimeout(r, 400));
      return exact;
    }
  }

  if (targetUrl) {
    for (const t of normalTabs) {
      const st = await probeTabBusyState(t);
      if (!st.isStreaming && !st.hasDraft) {
        await chrome.tabs.update(t.id, { url: targetUrl, active: true });
        return await waitForTabComplete(t.id, 20000, true);
      }
    }
    if (normalWindowId === null) {
      for (const t of appTabs) {
        if (isBlankNewChatUrl(t.url)) {
          const st = await probeTabBusyState(t);
          if (!st.isStreaming && !st.hasDraft) {
            await chrome.tabs.update(t.id, { url: targetUrl, active: true });
            return await waitForTabComplete(t.id, 20000, true);
          }
        }
      }
    }
    return await openUrlInSafeWindow(targetUrl, normalWindowId, false);
  }

  const activeTab = geminiTabs.find((t) => t.active) || geminiTabs[0];
  if (activeTab) {
    await chrome.tabs.update(activeTab.id, { active: true });
    return activeTab;
  }
  return null;
}

async function waitForConvUrl(tabId, fallbackUrl = "", timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (extractConvId(t.url)) return t.url;
    } catch (_) {
      break;
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  try {
    const t = await chrome.tabs.get(tabId);
    return t.url || fallbackUrl;
  } catch (_) {
    return fallbackUrl;
  }
}

async function sendToTab(tabId, payload) {
  const msg = typeof payload === "string"
    ? { type: "SEND_WEB_AI_TEXT", text: payload }
    : { type: payload.type || "SEND_WEB_AI_TEXT", ...payload };
  try {
    return await chrome.tabs.sendMessage(tabId, msg);
  } catch (_err) {
    await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] });
    await new Promise((r) => setTimeout(r, 300));
    return await chrome.tabs.sendMessage(tabId, msg);
  }
}

async function ackMessage(base, token, msgId, ok, detail, retry = false, currentUrl = "", extraData = null) {
  const body = { msg_id: msgId, ok, retry, detail, current_url: currentUrl };
  if (extraData !== null && extraData !== undefined) {
    body.data = extraData;
  }
  const backoffs = [0, 600, 1800];
  let lastErr = "";
  for (let i = 0; i < backoffs.length; i++) {
    if (backoffs[i] > 0) {
      await new Promise((r) => setTimeout(r, backoffs[i]));
    }
    try {
      const resp = await fetch(`${base}/ack`, {
        method: "POST",
        headers: buildAuthHeaders(token, { "Content-Type": "application/json" }),
        body: JSON.stringify(body),
      });
      if (resp.ok) return true;
      lastErr = `HTTP ${resp.status}`;
      // 404 表示服务端该消息已结束，无需继续重试；401 为凭据错误也不必盲目循环
      if (resp.status === 404 || resp.status === 401) break;
    } catch (err) {
      lastErr = err && err.message ? err.message : String(err);
    }
  }
  try {
    await chrome.storage.local.set({
      lastAckError: `ack失败(${new Date().toLocaleTimeString()}): msg=${msgId} ${lastErr}`,
    });
  } catch (_) {}
  return false;
}

async function pollOnce() {
  if (isPolling) return;
  isPolling = true;
  try {
    const st = await chrome.storage.local.get(["paused"]);
    if (st.paused) return;

    const { base, token } = await getBridgeConfig();
    const resp = await fetch(`${base}/poll?ver=${encodeURIComponent(EXT_VERSION)}`, {
      cache: "no-store",
      headers: buildAuthHeaders(token),
    });
    if (!resp.ok) return;
    const data = await resp.json();
    const msg = data.message;
    if (!msg) return;

    let msgAcked = false;
    const ackOnce = async (...args) => {
      msgAcked = true;
      return await ackMessage(...args);
    };

    try {
    const action = msg.action || "send";
    if (action === "reload") {
      await ackOnce(base, token, msg.msg_id, true, `reloading_from_${EXT_VERSION}`, false, "");
      await new Promise((r) => setTimeout(r, 250));
      chrome.runtime.reload();
      return;
    }

    if (action === "tabs") {
      const geminiTabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });
      const tabsOut = [];
      for (const t of geminiTabs) {
        const cid = extractConvId(t.url);
        let domTitle = "";
        let isStreaming = false;
        let approvalActive = false;
        if (t.id) {
          try {
            const metaRes = await sendToTab(t.id, { type: "GET_PAGE_META" });
            if (metaRes && metaRes.ok && metaRes.data) {
              domTitle = String(metaRes.data.title || "").trim();
              isStreaming = Boolean(metaRes.data.is_streaming);
              approvalActive = Boolean(metaRes.data.approval_active);
            }
          } catch (_) {}
        }
        const rawTabTitle = String(t.title || "").trim();
        const bestTitle = domTitle || (/^(?:Google\s+)?Gemini$/i.test(rawTabTitle) ? "" : rawTabTitle);
        tabsOut.push({
          tab_id: t.id,
          window_id: t.windowId,
          title: bestTitle,
          tab_title: rawTabTitle,
          url: t.url || "",
          conversation_url: cid ? `https://gemini.google.com/app/${cid}` : (t.url || ""),
          conv_id: cid,
          active: Boolean(t.active),
          is_streaming: isStreaming,
          approval_active: approvalActive,
        });
      }
      let sidebarChats = [];
      const probeTab = geminiTabs.find((t) => t.active) || geminiTabs[0];
      if (probeTab && probeTab.id) {
        try {
          const listRes = await sendToTab(probeTab.id, {
            type: "LIST_WEB_AI_CHATS",
            expandSidebar: Boolean(msg.expand_sidebar),
            scrollRounds: Number(msg.scroll_rounds || 0),
          });
          if (listRes && listRes.ok && listRes.data && Array.isArray(listRes.data.sidebar_chats)) {
            sidebarChats = listRes.data.sidebar_chats;
          }
        } catch (_) {}
      }
      const activeTab = tabsOut.find((t) => t.active) || tabsOut[0] || null;
      await ackOnce(base, token, msg.msg_id, true, "tabs_ok", false, activeTab ? activeTab.url : "", {
        tabs: tabsOut,
        sidebar_chats: sidebarChats,
        active_conv_id: activeTab ? activeTab.conv_id : "",
      });
      return;
    }

    if (action === "archive") {
      const targetId = extractConvId(msg.conversation_url);
      if (!targetId) {
        await ackOnce(base, token, msg.msg_id, false, "no_target_conversation", false, "");
        return;
      }
      const canonical = `https://gemini.google.com/app/${targetId}`;
      const geminiTabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });
      const existing = geminiTabs.find((t) => extractConvId(t.url) === targetId);
      let tempTabId = null;
      let targetTab = existing || null;
      try {
        if (!targetTab) {
          const created = await chrome.tabs.create({ url: canonical, active: false });
          tempTabId = created.id;
          targetTab = await waitForTabComplete(created.id, 25000, true);
        }
        const res = await sendToTab(targetTab.id, {
          type: "ARCHIVE_WEB_AI_CHAT",
          scrollRounds: msg.scroll_rounds !== undefined && msg.scroll_rounds !== null ? Number(msg.scroll_rounds) : 6,
        });
        const ok = Boolean(res && res.ok);
        const detail = (res && res.detail) || (ok ? "archive_ok" : "archive_failed");
        await ackOnce(base, token, msg.msg_id, ok, detail, false, canonical, (res && res.data) || null);
      } catch (err) {
        await ackOnce(base, token, msg.msg_id, false, `archive_exception: ${String(err)}`, false, canonical);
      } finally {
        if (tempTabId !== null) {
          try {
            await chrome.tabs.remove(tempTabId);
          } catch (_) {}
        }
      }
      return;
    }

    const isNewChat = Boolean(msg.new_chat);
    const tab = await findOrOpenTargetTab(msg.conversation_url, isNewChat);
    if (!tab) {
      await ackOnce(base, token, msg.msg_id, false, "未找到已打开的 Gemini 标签页，且未提供 conversation_url", false);
      await chrome.storage.local.set({ lastStatus: `失败(${new Date().toLocaleTimeString()}): 无目标标签页` });
      return;
    }

    if (action === "inspect") {
      const res = await sendToTab(tab.id, {
        type: "INSPECT_WEB_AI_DOM",
        probeAt: Boolean(msg.probe_at),
        probeModelMenu: Boolean(msg.probe_model_menu),
        setMode: msg.require_mode || "",
        setModel: msg.require_model || "",
        mentionQuery: msg.mention_query || "",
        mentionMatch: msg.mention_match || "",
      });
      const ok = Boolean(res && res.ok);
      const detail = (res && res.detail) || (ok ? "inspect_ok" : "inspect_failed");
      await ackOnce(base, token, msg.msg_id, ok, detail, false, tab.url || "", (res && res.data) || null);
      return;
    }

    if (action === "read") {
      if (!extractConvId(tab.url)) {
        await ackOnce(base, token, msg.msg_id, false, "no_target_conversation", false, tab.url || "", {
          url: tab.url || "",
          conv_id: "",
          count: 0,
        });
        return;
      }
      const res = await sendToTab(tab.id, { type: "READ_WEB_AI_TRANSCRIPT", turns: Number(msg.turns || 4) });
      const ok = Boolean(res && res.ok);
      const detail = (res && res.detail) || (ok ? "read_ok" : "read_failed");
      await ackOnce(base, token, msg.msg_id, ok, detail, false, tab.url || "", (res && res.data) || null);
      return;
    }

    const res = await sendToTab(tab.id, {
      type: "SEND_WEB_AI_TEXT",
      text: msg.text,
      isNewChat,
      requireMode: msg.require_mode || "",
      requireModel: msg.require_model || "",
      requireMcp: Boolean(msg.require_mcp),
      mentionQuery: msg.mention_query || "",
      mentionMatch: msg.mention_match || "",
    });
    const ok = Boolean(res && res.ok);
    const retry = Boolean(res && res.retry);
    const detail = (res && res.detail) || "unknown";
    const finalUrl = ok && (isNewChat || !extractConvId(tab.url))
      ? await waitForConvUrl(tab.id, tab.url || "")
      : (tab.url || "");
    let finalTitle = "";
    if (ok && tab.id) {
      try {
        const meta = await sendToTab(tab.id, { type: "GET_PAGE_META" });
        if (meta && meta.ok && meta.data && meta.data.title) {
          finalTitle = String(meta.data.title);
        }
      } catch (_) {}
    }
    const extraOut = { ...((res && res.debug) || {}), mcp_selected: Boolean(res && res.mcpSelected) };
    if (finalTitle) extraOut.title = finalTitle;
    await ackOnce(base, token, msg.msg_id, ok, detail, retry, finalUrl, extraOut);
    await chrome.storage.local.set({
      lastStatus: `${ok ? "已发送" : "失败"}(${new Date().toLocaleTimeString()}): ${detail}`,
    });
    } catch (taskErr) {
      const errDetail = `ext_task_exception: ${taskErr && taskErr.message ? taskErr.message : String(taskErr)}`;
      if (!msgAcked && msg && msg.msg_id) {
        await ackOnce(base, token, msg.msg_id, false, errDetail, false, msg.conversation_url || "");
      }
      try {
        await chrome.storage.local.set({
          lastStatus: `异常(${new Date().toLocaleTimeString()}): ${errDetail}`,
        });
      } catch (_) {}
    }
  } catch (_err) {
    // Bridge offline; stay quiet
  } finally {
    isPolling = false;
  }
}

async function pushTranscriptToLocal(payload) {
  const { base, token } = await getBridgeConfig();
  const body = {
    ...(payload || {}),
    source: `${(payload && payload.source) || "ext_mirror"}@v${EXT_VERSION}`,
  };
  const resp = await fetch(`${base}/transcript`, {
    method: "POST",
    headers: buildAuthHeaders(token, { "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  const data = await resp.json().catch(() => ({ ok: false, error: `http_${resp.status}` }));
  if (resp.ok && data && data.ok) {
    const t = new Date().toLocaleTimeString();
    const label = data.changed ? "已同步" : "已是最新";
    const statusText = `${label}(${t}): ${data.title || data.conv_id} · ${data.turn_count ?? 0}轮`;
    await chrome.storage.local.set({ lastMirrorStatus: statusText });
  }
  return data;
}

async function pushCatalogToLocal(payload) {
  const { base, token } = await getBridgeConfig();
  const body = {
    ...(payload || {}),
    source: `${(payload && payload.source) || "ext_catalog"}@v${EXT_VERSION}`,
  };
  const resp = await fetch(`${base}/catalog`, {
    method: "POST",
    headers: buildAuthHeaders(token, { "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  return await resp.json().catch(() => ({ ok: false, error: `http_${resp.status}` }));
}

chrome.runtime.onMessage.addListener((req, _sender, sendResponse) => {
  if (req && req.type === "GET_BOUND_BRIDGE_CONVS") {
    getBoundBridgeConvIds(Boolean(req.force))
      .then((ids) => sendResponse({ ok: true, ids }))
      .catch(() => sendResponse({ ok: false, ids: [] }));
    return true;
  }
  if (req && req.type === "PUSH_WEB_AI_CATALOG") {
    pushCatalogToLocal(req.payload)
      .then((res) => sendResponse(res))
      .catch((e) => sendResponse({ ok: false, detail: String(e) }));
    return true;
  }
  if (req && req.type === "PUSH_WEB_AI_TRANSCRIPT") {
    (async () => {
      try {
        const st = await chrome.storage.local.get(["mirrorEnabled"]);
        if (st.mirrorEnabled === false) {
          sendResponse({ ok: true, skipped: "mirror_disabled" });
          return;
        }
        const res = await pushTranscriptToLocal(req.payload);
        sendResponse(res);
      } catch (e) {
        sendResponse({ ok: false, detail: String(e) });
      }
    })();
    return true;
  }
  if (req && req.type === "SYNC_ACTIVE_TAB_TRANSCRIPT") {
    (async () => {
      try {
        const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
        const tab = tabs[0];
        if (!tab || !tab.url || !tab.url.startsWith("https://gemini.google.com/")) {
          sendResponse({ ok: false, detail: "请先切到一个打开的 Gemini 对话标签页" });
          return;
        }
        const res = await sendToTab(tab.id, { type: "SYNC_TRANSCRIPT_NOW" });
        sendResponse(res || { ok: false, detail: "no_response" });
      } catch (e) {
        sendResponse({ ok: false, detail: String(e) });
      }
    })();
    return true;
  }
  if (req && req.type === "TEST_ACTIVE_TAB") {
    (async () => {
      try {
        const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
        const tab = tabs[0];
        if (!tab || !tab.url || !tab.url.startsWith("https://gemini.google.com/")) {
          sendResponse({ ok: false, detail: "请先切到一个打开的 Gemini 对话标签页" });
          return;
        }
        const res = await sendToTab(tab.id, req.text || "[Web Bridge 测试] 扩展投递成功，收到请回复 OK");
        sendResponse(res || { ok: false, detail: "no_response" });
      } catch (e) {
        sendResponse({ ok: false, detail: String(e) });
      }
    })();
    return true;
  }
});
