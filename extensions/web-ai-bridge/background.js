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
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: 0.1 });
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

async function findOrOpenTargetTab(targetUrl, isNewChat = false) {
  const geminiTabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });

  if (isNewChat) {
    const dest = targetUrl || NEW_CHAT_URL;
    if (geminiTabs.length > 0) {
      const reuse = geminiTabs.find((t) => t.active) || geminiTabs[0];
      await chrome.tabs.update(reuse.id, { url: dest, active: true });
      return await waitForTabComplete(reuse.id, 20000, true);
    }
    const created = await chrome.tabs.create({ url: dest, active: true });
    return await waitForTabComplete(created.id, 20000, true);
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
    if (geminiTabs.length > 0) {
      const reuse = geminiTabs[0];
      await chrome.tabs.update(reuse.id, { url: targetUrl, active: true });
      return await waitForTabComplete(reuse.id, 20000, true);
    }
    const created = await chrome.tabs.create({ url: targetUrl, active: true });
    return await waitForTabComplete(created.id, 20000, true);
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

    const action = msg.action || "send";
    if (action === "reload") {
      await ackMessage(base, token, msg.msg_id, true, `reloading_from_${EXT_VERSION}`, false, "");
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
      await ackMessage(base, token, msg.msg_id, true, "tabs_ok", false, activeTab ? activeTab.url : "", {
        tabs: tabsOut,
        sidebar_chats: sidebarChats,
        active_conv_id: activeTab ? activeTab.conv_id : "",
      });
      return;
    }

    if (action === "archive") {
      const targetId = extractConvId(msg.conversation_url);
      if (!targetId) {
        await ackMessage(base, token, msg.msg_id, false, "no_target_conversation", false, "");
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
        await ackMessage(base, token, msg.msg_id, ok, detail, false, canonical, (res && res.data) || null);
      } catch (err) {
        await ackMessage(base, token, msg.msg_id, false, `archive_exception: ${String(err)}`, false, canonical);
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
      await ackMessage(base, token, msg.msg_id, false, "未找到已打开的 Gemini 标签页，且未提供 conversation_url", false);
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
      await ackMessage(base, token, msg.msg_id, ok, detail, false, tab.url || "", (res && res.data) || null);
      return;
    }

    if (action === "read") {
      if (!extractConvId(tab.url)) {
        await ackMessage(base, token, msg.msg_id, false, "no_target_conversation", false, tab.url || "", {
          url: tab.url || "",
          conv_id: "",
          count: 0,
        });
        return;
      }
      const res = await sendToTab(tab.id, { type: "READ_WEB_AI_TRANSCRIPT", turns: Number(msg.turns || 4) });
      const ok = Boolean(res && res.ok);
      const detail = (res && res.detail) || (ok ? "read_ok" : "read_failed");
      await ackMessage(base, token, msg.msg_id, ok, detail, false, tab.url || "", (res && res.data) || null);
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
    const extraOut = { ...((res && res.debug) || {}) };
    if (finalTitle) extraOut.title = finalTitle;
    await ackMessage(base, token, msg.msg_id, ok, detail, retry, finalUrl, extraOut);
    await chrome.storage.local.set({
      lastStatus: `${ok ? "已发送" : "失败"}(${new Date().toLocaleTimeString()}): ${detail}`,
    });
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
