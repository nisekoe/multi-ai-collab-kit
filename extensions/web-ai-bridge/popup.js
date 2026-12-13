const DEFAULT_BRIDGE_BASE = "http://127.0.0.1:8796";

async function refresh() {
  const st = await chrome.storage.local.get([
    "paused",
    "bridgeBase",
    "bridgeToken",
    "mirrorEnabled",
    "manualMcpGuardEnabled",
    "manualMcpQuery",
    "manualMcpMatch",
    "lastStatus",
    "lastMirrorStatus",
  ]);
  const base = st.bridgeBase || DEFAULT_BRIDGE_BASE;
  const tok = st.bridgeToken || "";
  const mirrorOn = st.mirrorEnabled !== false;
  const guardOn = st.manualMcpGuardEnabled !== false;

  document.getElementById("bridgeBase").value = base;
  document.getElementById("bridgeToken").value = tok;
  document.getElementById("manualMcpQuery").value = st.manualMcpQuery || "";
  document.getElementById("manualMcpMatch").value = st.manualMcpMatch || "";
  document.getElementById("toggleBtn").textContent = st.paused ? "恢复投递轮询" : "暂停投递轮询";
  document.getElementById("toggleMirrorBtn").textContent = mirrorOn ? "暂停 1:1 留档" : "开启 1:1 留档";
  document.getElementById("toggleGuardBtn").textContent = guardOn ? "人工续聊防漏:开" : "人工续聊防漏:关";
  document.getElementById("statusBox").textContent =
    `${st.paused ? "[投递暂停] " : "[投递运行] "}${st.lastStatus || "等待消息..."}`;
  document.getElementById("mirrorBox").textContent =
    `留档：${st.lastMirrorStatus || "1:1 留档待命"}`;

  const badge = document.getElementById("healthBadge");
  const stats = document.getElementById("statsLabel");
  try {
    const headers = tok ? { "X-Bridge-Token": tok } : {};
    const resp = await fetch(`${base}/health`, { cache: "no-store", headers });
    const d = await resp.json().catch(() => ({}));
    if (resp.ok && d.ok) {
      badge.textContent = "在线";
      badge.className = "badge ok";
      stats.textContent = `${d.transcript_count ?? 0} 会话`;
      return;
    }
    badge.textContent = resp.status === 401 ? "需令牌" : "异常";
    badge.className = "badge err";
    stats.textContent = "-";
  } catch (_) {
    badge.textContent = "离线";
    badge.className = "badge err";
    stats.textContent = "-";
  }
}

document.getElementById("saveBtn").addEventListener("click", async () => {
  const val = document.getElementById("bridgeBase").value.trim();
  const tok = document.getElementById("bridgeToken").value.trim();
  const mcpQuery = document.getElementById("manualMcpQuery").value.trim();
  const mcpMatch = document.getElementById("manualMcpMatch").value.trim();
  if (!/^http:\/\/127\.0\.0\.1:\d{2,5}$/.test(val)) {
    document.getElementById("statusBox").textContent = "地址必须形如 http://127.0.0.1:8796";
    return;
  }
  await chrome.storage.local.set({
    bridgeBase: val,
    bridgeToken: tok,
    manualMcpQuery: mcpQuery,
    manualMcpMatch: mcpMatch,
    lastStatus: `已更新配置：${val}`,
  });
  refresh();
});

document.getElementById("toggleGuardBtn").addEventListener("click", async () => {
  const st = await chrome.storage.local.get(["manualMcpGuardEnabled"]);
  await chrome.storage.local.set({ manualMcpGuardEnabled: st.manualMcpGuardEnabled === false });
  refresh();
});

document.getElementById("toggleBtn").addEventListener("click", async () => {
  const st = await chrome.storage.local.get(["paused"]);
  await chrome.storage.local.set({ paused: !st.paused });
  refresh();
});

document.getElementById("toggleMirrorBtn").addEventListener("click", async () => {
  const st = await chrome.storage.local.get(["mirrorEnabled"]);
  await chrome.storage.local.set({ mirrorEnabled: st.mirrorEnabled === false });
  refresh();
});

document.getElementById("syncNowBtn").addEventListener("click", async () => {
  const btn = document.getElementById("syncNowBtn");
  btn.disabled = true;
  btn.textContent = "正在同步...";
  chrome.runtime.sendMessage({ type: "SYNC_ACTIVE_TAB_TRANSCRIPT" }, (res) => {
    btn.disabled = false;
    btn.textContent = "立即同步当前页";
    if (res && res.ok) {
      document.getElementById("mirrorBox").textContent = `留档：手动同步完成（${res.turn_count ?? 0} 轮）`;
      refresh();
    } else {
      document.getElementById("mirrorBox").textContent =
        `留档：失败 - ${(res && (res.detail || res.error)) || "无响应"}`;
    }
  });
});

refresh();
