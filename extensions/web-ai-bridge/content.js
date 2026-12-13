(function () {
  if (typeof window.__multiAiWebBridgeCleanup === "function") {
    try {
      window.__multiAiWebBridgeCleanup();
    } catch (_) {}
  }
  const BRIDGE_GEN = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const __cleanupCallbacks = [];
  window.__multiAiWebBridgeGen = BRIDGE_GEN;
  window.__multiAiWebBridgeLoaded = true;
  try {
    document.documentElement.dataset.multiAiBridgeGen = BRIDGE_GEN;
  } catch (_) {}
  window.__multiAiWebBridgeCleanup = () => {
    for (const fn of __cleanupCallbacks.splice(0)) {
      try {
        fn();
      } catch (_) {}
    }
  };
  let isBridgeAutoSending = false;

  function isCurrentBridgeGen() {
    if (window.__multiAiWebBridgeGen !== BRIDGE_GEN) return false;
    if (document.documentElement && document.documentElement.dataset.multiAiBridgeGen !== BRIDGE_GEN) return false;
    try {
      return Boolean(chrome.runtime && chrome.runtime.id);
    } catch (_) {
      return false;
    }
  }

  function escapeRegExp(s) {
    return String(s || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  }

  function findStopButton() {
    const selectors = [
      'button[aria-label*="Stop"]',
      'button[aria-label*="停止"]',
      "button.stop-button",
      'button[data-test-id="stop-button"]',
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (isVisible(el)) return el;
    }
    return null;
  }

  function findInputBox() {
    const selectors = [
      'rich-textarea .ql-editor[contenteditable="true"]',
      'div.ql-editor[contenteditable="true"]',
      'div[contenteditable="true"][role="textbox"]',
      'textarea[aria-label*="Gemini"]',
      "textarea",
    ];
    for (const sel of selectors) {
      const els = document.querySelectorAll(sel);
      for (const el of els) {
        if (isVisible(el)) return el;
      }
    }
    return null;
  }

  function findSendButton() {
    const selectors = [
      'button[aria-label*="Send"]',
      'button[aria-label*="发送"]',
      'button[aria-label*="提交"]',
      "button.send-button",
      'button[data-test-id="send-button"]',
    ];
    for (const sel of selectors) {
      const els = document.querySelectorAll(sel);
      for (const el of els) {
        if (isVisible(el) && !el.disabled && el.getAttribute("aria-disabled") !== "true") {
          return el;
        }
      }
    }
    return null;
  }

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  async function waitUntilNotBusy(timeoutMs = 25000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      if (!findStopButton()) return true;
      await sleep(800);
    }
    return false;
  }

  function clearEditor(input) {
    input.focus();
    if (input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(input);
    sel.removeAllRanges();
    sel.addRange(range);
    document.execCommand("delete", false);
  }

  function moveCaretToEnd(input) {
    input.focus();
    if (input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      input.selectionStart = input.selectionEnd = input.value.length;
      return;
    }
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(input);
    range.collapse(false);
    sel.removeAllRanges();
    sel.addRange(range);
  }

  const ENVELOPE_ORIGIN_RE = /^\[ORIGIN\s+peer_agent=([^\s\]|]+)[^\]]*\]\s*$/;
  const ENVELOPE_HEADER_RE = /^〔([^〕]*)〕\s*$/;
  const ENVELOPE_FIELD_RE = /(task|msg|reply)\s*([^\s·〕]+)/g;

  function parseOriginEnvelope(text) {
    const out = {};
    const lines = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n").slice(0, 4);
    for (const line of lines) {
      const s = line.trim();
      const mo = s.match(ENVELOPE_ORIGIN_RE);
      if (mo && !out.peerAgent) {
        out.peerAgent = mo[1];
      }
      const mh = s.match(ENVELOPE_HEADER_RE);
      if (!mh) continue;
      ENVELOPE_FIELD_RE.lastIndex = 0;
      let fm;
      while ((fm = ENVELOPE_FIELD_RE.exec(mh[1])) !== null) {
        const key = fm[1] === "task" ? "taskId" : fm[1] === "msg" ? "msgId" : "replyTo";
        if (!out[key]) out[key] = fm[2];
      }
    }
    return out;
  }

  function readEditorText(input) {
    if (!input) return "";
    if (input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      return String(input.value || "");
    }
    return String(input.innerText !== undefined ? input.innerText : (input.textContent || ""));
  }

  function verifyInsertedEnvelope(expectedText, actualText) {
    const expected = parseOriginEnvelope(expectedText);
    const keys = Object.keys(expected);
    if (!keys.length) {
      return { ok: true, hasEnvelope: false, expected, actual: {} };
    }
    const actual = parseOriginEnvelope(actualText);
    for (const k of keys) {
      if (actual[k] !== expected[k]) {
        return {
          ok: false,
          hasEnvelope: true,
          reason: `envelope_field_mismatch:${k}`,
          expected,
          actual,
        };
      }
    }
    return { ok: true, hasEnvelope: true, expected, actual };
  }

  function insertTextAtCaret(input, text) {
    input.focus();
    const raw = String(text || "");
    if (input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? input.value.length;
      input.value = input.value.slice(0, start) + raw + input.value.slice(end);
      input.selectionStart = input.selectionEnd = start + raw.length;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      return { ok: true, lineBreakFailed: false };
    }
    if (raw.includes("\n")) {
      // 逐行写入并在行间尝试真正换行；绝不静默回退成空格破坏信封行边界
      const lines = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
      let lineBreakFailed = false;
      for (let i = 0; i < lines.length; i++) {
        if (i > 0) {
          const brOk =
            Boolean(document.execCommand("insertLineBreak", false)) ||
            Boolean(document.execCommand("insertParagraph", false));
          if (!brOk) {
            lineBreakFailed = true;
            return { ok: false, lineBreakFailed: true };
          }
        }
        const line = lines[i];
        if (!line) continue;
        const ok = document.execCommand("insertText", false, line);
        if (!ok) {
          input.textContent = (input.textContent || "") + line;
          input.dispatchEvent(new InputEvent("input", { bubbles: true, data: line, inputType: "insertText" }));
        }
      }
      return { ok: !lineBreakFailed, lineBreakFailed };
    }
    const inserted = document.execCommand("insertText", false, raw);
    if (!inserted) {
      input.textContent = (input.textContent || "") + raw;
      input.dispatchEvent(new InputEvent("input", { bubbles: true, data: raw, inputType: "insertText" }));
    }
    return { ok: true, lineBreakFailed: false };
  }

  /**
   * 向上语义作用域解析：从输入框组件向上逐层扩展至对话主容器 / main，
   * 避免依赖脆性像素坐标过滤侧边栏。
   */
  function getComposerScopes(input) {
    const scopes = [];
    const seen = new Set();
    const push = (el) => {
      if (el && !seen.has(el)) {
        seen.add(el);
        scopes.push(el);
      }
    };
    const box = input || findInputBox();
    if (box) {
      push(box.closest("input-area-v2, .input-area-container, fieldset, form"));
      let cur = box.parentElement;
      for (let i = 0; i < 8 && cur && cur !== document.body && cur !== document.documentElement; i++) {
        push(cur);
        const tag = cur.tagName.toLowerCase();
        if (tag === "main" || tag === "chat-window" || tag === "chat-window-content" || tag === "bard-sidenav-content") {
          break;
        }
        cur = cur.parentElement;
      }
    }
    push(document.querySelector("main, chat-window, chat-window-content, bard-sidenav-content"));
    return scopes;
  }

  async function waitForInputBox(timeoutMs = 6000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const box = findInputBox();
      if (box) return box;
      await sleep(200);
    }
    return null;
  }

  function pressEscape(target) {
    const t = target || document.activeElement || document.body;
    t.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "Escape", code: "Escape", keyCode: 27 }));
    t.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, cancelable: true, key: "Escape", code: "Escape", keyCode: 27 }));
  }

  function typeChar(input, ch) {
    input.focus();
    const isAt = ch === "@";
    const keyInit = {
      bubbles: true,
      cancelable: true,
      key: ch,
      code: isAt ? "Digit2" : `Key${ch.toUpperCase()}`,
      shiftKey: isAt,
    };
    input.dispatchEvent(new KeyboardEvent("keydown", keyInit));
    input.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, data: ch, inputType: "insertText" }));
    if (input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? input.value.length;
      input.value = input.value.slice(0, start) + ch + input.value.slice(end);
      input.selectionStart = input.selectionEnd = start + ch.length;
      input.dispatchEvent(new InputEvent("input", { bubbles: true, data: ch, inputType: "insertText" }));
    } else {
      const inserted = document.execCommand("insertText", false, ch);
      if (!inserted) {
        input.textContent = (input.textContent || "") + ch;
        input.dispatchEvent(new InputEvent("input", { bubbles: true, data: ch, inputType: "insertText" }));
      }
    }
    input.dispatchEvent(new KeyboardEvent("keyup", keyInit));
  }

  function collectOverlayTexts(limit = 20) {
    const out = [];
    const seen = new Set();
    const containers = document.querySelectorAll(
      '.cdk-overlay-container, [role="listbox"], [role="menu"], .ql-mention-list-container, .mat-mdc-autocomplete-panel'
    );
    for (const root of containers) {
      if (!isVisible(root)) continue;
      const items = root.querySelectorAll(
        'mat-option, .mat-mdc-option, [role="option"], [role="menuitem"], [role="menuitemradio"], button, li, [tabindex], div'
      );
      for (const el of items) {
        if (!isVisible(el)) continue;
        const txt = (el.innerText || el.textContent || "").trim().replace(/\s+/g, " ");
        if (!txt || txt.length > 140) continue;
        const key = `${el.tagName}|${el.getAttribute("role") || ""}|${txt}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({
          tag: el.tagName.toLowerCase(),
          role: el.getAttribute("role") || "",
          cls: String(el.className || "").slice(0, 80),
          text: txt,
        });
        if (out.length >= limit) return out;
      }
    }
    return out;
  }

  function buildMentionRegex(mentionMatch, mentionQuery) {
    const raw = String(mentionMatch || mentionQuery || "").trim();
    if (!raw) return null;
    const parts = raw.split(/\s+/).filter(Boolean).map(escapeRegExp);
    return new RegExp(parts.join("\\s*"), "i");
  }

  function findMcpMentionOption(input, matchRe) {
    if (!matchRe) return null;
    const selectors = [
      ".cdk-overlay-container button.at-mentions-v2-item",
      ".cdk-overlay-container mat-option",
      ".cdk-overlay-container .mat-mdc-option",
      '.cdk-overlay-container [role="option"]',
      '.cdk-overlay-container [role="menuitem"]',
      '.cdk-overlay-container [role="menuitemradio"]',
      ".cdk-overlay-container button",
      ".cdk-overlay-container li",
      '[role="listbox"] [role="option"]',
      '[role="listbox"] button',
      "mat-option",
      '[role="option"]',
      '[role="menuitem"]',
    ];
    for (const sel of selectors) {
      const els = document.querySelectorAll(sel);
      for (const el of els) {
        if (!isVisible(el) || input.contains(el)) continue;
        const txt = (el.innerText || el.textContent || "").trim();
        if (matchRe.test(txt)) return el;
      }
    }
    return null;
  }

  function hasMcpChipInEditor(input, matchRe, mentionQuery) {
    if (!input || !matchRe) return false;
    // 严格核验 Gemini 真实 @ 芯片 DOM（带 data-at-mention-chip / data-doc-chip-title），拒绝纯文本误判
    const strictChips = input.querySelectorAll(
      '[data-at-mention-chip="true"], [data-doc-chip-title], span.at-mention-chip, [contenteditable="false"]'
    );
    for (const c of strictChips) {
      const chipTitle = (c.getAttribute("data-doc-chip-title") || c.innerText || c.textContent || "").trim();
      if (matchRe.test(chipTitle) && chipTitle.length <= 120) return true;
    }
    const scope = input.closest("input-area-v2, .input-area-container, .text-input-field, form") || input.parentElement || input;
    const chipSel = '[data-at-mention-chip="true"], [data-doc-chip-title], [data-extension-id], [data-mention], mat-chip';
    for (const c of scope.querySelectorAll(chipSel)) {
      if (!isVisible(c)) continue;
      const txt = (c.getAttribute("data-doc-chip-title") || c.innerText || c.textContent || "").trim();
      if (matchRe.test(txt) && txt.length <= 120) return true;
    }
    return false;
  }

  function clickElement(el) {
    const target = el.closest('button, mat-option, [role="option"], [role="menuitem"], li') || el;
    target.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true }));
    target.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    target.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
    target.click();
  }

  async function trySelectMcpMention(input, mentionQuery, mentionMatch) {
    const query = String(mentionQuery || "").trim();
    const matchRe = buildMentionRegex(mentionMatch, query);
    if (!matchRe) {
      return { selected: false, reason: "mention_match_not_configured" };
    }
    for (let attempt = 0; attempt < 2; attempt++) {
      const curInput = findInputBox() || input;
      if (!curInput) return { selected: false, reason: "input_missing" };
      clearEditor(curInput);
      await sleep(attempt === 0 ? 120 : 220);
      curInput.focus();
      typeChar(curInput, "@");
      await sleep(360);
      for (const ch of query) {
        typeChar(curInput, ch);
        await sleep(95);
      }
      for (let i = 0; i < 16; i++) {
        await sleep(150);
        const opt = findMcpMentionOption(curInput, matchRe);
        if (opt) {
          const matchedText = (opt.innerText || opt.textContent || "").trim().replace(/\s+/g, " ");
          clickElement(opt);
          await sleep(400);
          if (hasMcpChipInEditor(curInput, matchRe, query)) {
            return { selected: true, matchedText };
          }
          opt.click();
          await sleep(350);
          if (hasMcpChipInEditor(curInput, matchRe, query)) {
            return { selected: true, matchedText };
          }
          return {
            selected: false,
            matchedText,
            reason: "clicked_option_but_chip_not_verified",
            overlayItems: collectOverlayTexts(15),
          };
        }
      }
    }
    return { selected: false, reason: `option_not_found_after_@${query}`, overlayItems: collectOverlayTexts(15) };
  }

  function isNewChatUrl() {
    return !/gemini\.google\.com\/(?:u\/\d+\/)?app\/[a-zA-Z0-9_-]+/.test(window.location.href);
  }

  function findModeButton(modeText) {
    const want = String(modeText || "").trim();
    if (!want) return null;
    const scopes = getComposerScopes();
    const selectorGroups = [
      "button.gem-segmented-button-action",
      'button, [role="tab"], [role="radio"], [role="button"]',
    ];
    for (const scope of scopes) {
      for (const sel of selectorGroups) {
        for (const el of scope.querySelectorAll(sel)) {
          if (!isVisible(el)) continue;
          const txt = (el.innerText || el.textContent || "").trim();
          if (!txt || txt.length > 24) continue;
          if (txt === want) return el;
          const lines = txt.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
          if (lines.length && lines[lines.length - 1] === want) return el;
        }
      }
    }
    return null;
  }

  function isModeButtonSelected(btn) {
    if (!btn) return false;
    const nodes = [
      btn,
      btn.parentElement,
      btn.closest('.gem-segmented-button, mat-button-toggle, [role="radio"], [role="tab"], button'),
    ].filter(Boolean);
    for (const n of nodes) {
      if (
        n.getAttribute("aria-pressed") === "true" ||
        n.getAttribute("aria-selected") === "true" ||
        n.getAttribute("aria-checked") === "true" ||
        n.getAttribute("data-selected") === "true" ||
        n.getAttribute("data-active") === "true"
      ) {
        return true;
      }
      const cls = String(n.className || "");
      if (/\b(gem-segmented-button-selected|selected|active|checked|is-selected|is-active|mat-mdc-button-toggle-checked|mdc-button-toggle--checked)\b/i.test(cls)) {
        return true;
      }
    }
    return false;
  }

  async function ensureMode(requireMode) {
    if (!requireMode) return { ok: true, note: "" };
    for (let i = 0; i < 8; i++) {
      const btn = findModeButton(requireMode);
      if (btn) {
        if (isModeButtonSelected(btn)) {
          return { ok: true, note: `模式=${requireMode}(已就位)` };
        }
        btn.click();
        await sleep(350);
        const afterBtn = findModeButton(requireMode) || btn;
        if (!isModeButtonSelected(afterBtn)) {
          return { ok: false, detail: `模式自检未通过：点击「${requireMode}」后未确认为选中态，已中止发送` };
        }
        return { ok: true, note: `模式=${requireMode}(已自动切换)` };
      }
      await sleep(200);
    }
    return { ok: false, detail: `模式自检未通过：未找到「${requireMode}」切换按钮，已中止发送` };
  }

  function findModelDropdownButton() {
    const scopes = getComposerScopes();
    for (const scope of scopes) {
      const direct = scope.querySelectorAll(
        'button.input-area-switch, bard-mode-switcher button, button[data-test-id*="model"], button[data-test-id*="mode-switcher"]'
      );
      for (const el of direct) {
        if (!isVisible(el)) continue;
        const txt = (el.innerText || el.textContent || "").trim();
        if (txt && txt.length <= 36) return el;
      }
    }
    return null;
  }

  function findModelMenuOption(targetModel) {
    const re = new RegExp(`\\b${escapeRegExp(targetModel)}\\b`, "i");
    const selectors = [
      '.cdk-overlay-container gem-menu-item[role="menuitemradio"]',
      '.cdk-overlay-container [role="menuitemradio"]',
      '.cdk-overlay-container [role="menuitem"]',
      ".cdk-overlay-container button",
      '.cdk-overlay-container [role="option"]',
      ".cdk-overlay-container mat-option",
      'gem-menu-item[role="menuitemradio"]',
      '[role="menuitem"]',
      '[role="option"]',
    ];
    for (const sel of selectors) {
      for (const el of document.querySelectorAll(sel)) {
        if (!isVisible(el)) continue;
        const txt = (el.innerText || el.textContent || "").trim();
        if (re.test(txt)) {
          if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
          return el;
        }
      }
    }
    return null;
  }

  async function ensureModel(requireModel) {
    if (!requireModel) return { ok: true, note: "" };
    const re = new RegExp(`\\b${escapeRegExp(requireModel)}\\b`, "i");
    let trigger = null;
    for (let i = 0; i < 10; i++) {
      trigger = findModelDropdownButton();
      if (trigger) break;
      await sleep(200);
    }
    if (!trigger) {
      return { ok: false, detail: `模型自检未通过：未找到模型下拉按钮（要求 ${requireModel}），已中止发送` };
    }
    const curTxt = (trigger.innerText || trigger.textContent || "").trim();
    if (re.test(curTxt)) {
      return { ok: true, note: `模型=${requireModel}(已就位)` };
    }
    trigger.click();
    let opt = null;
    for (let i = 0; i < 12; i++) {
      await sleep(180);
      opt = findModelMenuOption(requireModel);
      if (opt) break;
    }
    if (!opt) {
      pressEscape(trigger);
      await sleep(150);
      return { ok: false, detail: `模型自检未通过：下拉菜单中未找到可用的 ${requireModel} 选项，已中止发送` };
    }
    opt.click();
    await sleep(400);
    const verifyBtn = findModelDropdownButton();
    const afterTxt = verifyBtn ? (verifyBtn.innerText || verifyBtn.textContent || "").trim() : "";
    if (!re.test(afterTxt)) {
      return { ok: false, detail: `模型自检未通过：点击后当前仍显示「${afterTxt || "未知"}」，未确认为 ${requireModel}，已中止发送` };
    }
    return { ok: true, note: `模型=${requireModel}(已自动切换)` };
  }

  async function inspectDom(req) {
    let input = await waitForInputBox(4000);
    let switchResult = null;
    if (req && (req.setMode || req.setModel)) {
      const mRes = req.setMode ? await ensureMode(req.setMode) : { ok: true, note: "" };
      const modRes = req.setModel ? await ensureModel(req.setModel) : { ok: true, note: "" };
      switchResult = { mode: mRes, model: modRes };
      input = (await waitForInputBox(3000)) || input;
    }
    const modelBtn = findModelDropdownButton();
    const modelInfo = modelBtn
      ? {
          text: (modelBtn.innerText || modelBtn.textContent || "").trim(),
          tag: modelBtn.tagName.toLowerCase(),
          cls: String(modelBtn.className || "").slice(0, 120),
        }
      : null;

    let modelMenuItems = null;
    if (req && req.probeModelMenu && modelBtn) {
      modelBtn.click();
      await sleep(450);
      modelMenuItems = collectOverlayTexts(20);
      pressEscape(modelBtn);
      await sleep(200);
    }

    let atProbe = null;
    if (req && req.probeAt && input) {
      const q = String(req.mentionQuery || "").trim();
      const matchRe = buildMentionRegex(req.mentionMatch, q);
      clearEditor(input);
      typeChar(input, "@");
      await sleep(350);
      for (const ch of q) {
        typeChar(input, ch);
        await sleep(90);
      }
      await sleep(500);
      const matched = matchRe ? findMcpMentionOption(input, matchRe) : null;
      atProbe = {
        query: q,
        editorText: (input.innerText || input.textContent || "").trim(),
        matched: matched
          ? {
              tag: matched.tagName.toLowerCase(),
              role: matched.getAttribute("role") || "",
              text: (matched.innerText || matched.textContent || "").trim().replace(/\s+/g, " "),
            }
          : null,
        overlayItems: collectOverlayTexts(20),
      };
      pressEscape(input);
      await sleep(150);
      clearEditor(input);
    }

    const inspectConvId = extractConvIdFromHref(window.location.href);
    const inspectTitle = inspectConvId ? extractConversationTitle(inspectConvId) : "";
    return {
      ok: true,
      detail: "inspect_ok",
      data: {
        url: window.location.href,
        conv_id: inspectConvId,
        title: inspectTitle,
        has_conversation: Boolean(inspectConvId),
        is_new_chat_page: !inspectConvId,
        isNewChatUrl: isNewChatUrl(),
        hasInput: Boolean(input),
        switchResult,
        modelInfo,
        modelMenuItems,
        atProbe,
      },
    };
  }

  async function insertAndSend(req) {
    const text = typeof req === "string" ? req : (req && req.text) || "";
    const isNewChat = Boolean(req && req.isNewChat);
    const requireMode = (req && req.requireMode) || "";
    const requireModel = (req && req.requireModel) || "";
    const requireMcp = Boolean(req && req.requireMcp);
    const mentionQuery = String((req && req.mentionQuery) || "").trim();
    const mentionMatch = String((req && req.mentionMatch) || "").trim();

    const idle = await waitUntilNotBusy(25000);
    if (!idle) {
      return { ok: false, retry: true, detail: "目标网页正在生成回答中，稍后重试" };
    }

    let input = await waitForInputBox(6000);
    if (!input) {
      return { ok: false, retry: true, detail: "未找到输入框（可能未登录或页面未加载完）" };
    }

    const notes = [];
    if (isNewChat || (isNewChatUrl() && (requireMode || requireModel))) {
      const mRes = await ensureMode(requireMode);
      if (!mRes.ok) return { ok: false, retry: false, detail: mRes.detail };
      if (mRes.note) notes.push(mRes.note);

      const modRes = await ensureModel(requireModel);
      if (!modRes.ok) return { ok: false, retry: false, detail: modRes.detail };
      if (modRes.note) notes.push(modRes.note);

      input = (await waitForInputBox(3000)) || input;
    }

    const raw = String(text || "");
    const shouldMention = Boolean(requireMcp || (mentionQuery && mentionMatch && /^\s*@/.test(raw)));
    let mcpSelected = false;
    let insertRes = { ok: true, lineBreakFailed: false };
    let expectedEnvelopeSource = raw;

    if (shouldMention) {
      const stripRe = mentionMatch
        ? new RegExp(`^\\s*@\\s*${escapeRegExp(mentionMatch).replace(/\\ /g, "\\\\s+")}[\\s:：,-]*(.*)$`, "is")
        : /^\s*@\S+[\s:：,-]*(.*)$/is;
      const m = raw.match(stripRe);
      const restText = (m ? m[1] : raw).trim();
      const mcpRes = await trySelectMcpMention(input, mentionQuery, mentionMatch);
      mcpSelected = Boolean(mcpRes && mcpRes.selected);
      if (mcpSelected) {
        moveCaretToEnd(input);
        expectedEnvelopeSource = restText;
        if (restText) {
          const curTxt = readEditorText(input);
          const hasEnv = Object.keys(parseOriginEnvelope(restText)).length > 0;
          const sep = hasEnv && curTxt.trim() ? "\n" : (/\s$/.test(curTxt) ? "" : " ");
          insertRes = insertTextAtCaret(input, sep + restText);
        }
      } else if (requireMcp) {
        pressEscape(input);
        await sleep(120);
        clearEditor(input);
        return {
          ok: false,
          retry: false,
          detail: `MCP 芯片自检未通过（${(mcpRes && mcpRes.reason) || "unknown"}），已中止发送`,
          debug: mcpRes || null,
        };
      } else {
        pressEscape(input);
        clearEditor(input);
        insertRes = insertTextAtCaret(input, raw);
      }
    } else {
      clearEditor(input);
      insertRes = insertTextAtCaret(input, raw);
    }

    const envCheck = verifyInsertedEnvelope(expectedEnvelopeSource, readEditorText(input));
    if (insertRes.lineBreakFailed || !envCheck.ok) {
      clearEditor(input);
      const reason = insertRes.lineBreakFailed
        ? "editor_line_break_unsupported"
        : (envCheck.reason || "envelope_line_boundary_lost");
      return {
        ok: false,
        retry: false,
        detail: `输入框无法保留信封行边界（${reason}），已清空并中止发送`,
        debug: {
          reason,
          lineBreakFailed: Boolean(insertRes.lineBreakFailed),
          expected: envCheck.expected,
          actual: envCheck.actual,
        },
      };
    }

    let sendBtn = null;
    for (let i = 0; i < 12; i++) {
      await sleep(200);
      sendBtn = findSendButton();
      if (sendBtn) break;
    }
    if (!sendBtn) {
      return { ok: false, retry: false, detail: "文字已填入但未找到可用的发送按钮" };
    }

    sendBtn.click();
    await sleep(700);
    if (shouldMention) {
      notes.push(mcpSelected ? `已选中@${mentionMatch || mentionQuery}芯片` : "未检测到@下拉已按纯文本发送");
    }
    const suffix = notes.length ? `（${notes.join("｜")}）` : "";
    return { ok: true, mcpSelected, detail: `已发送${suffix}` };
  }

  async function insertAndSendGuarded(req) {
    isBridgeAutoSending = true;
    try {
      return await insertAndSend(req);
    } finally {
      isBridgeAutoSending = false;
    }
  }

  // ── 1:1 实时留档与只读排障遥测（工具授权保持人工确认，不自动点击授权按钮） ──────
  const MIRROR_CONV_URL_RE = /gemini\.google\.com\/(?:u\/\d+\/)?app\/([A-Za-z0-9_-]{4,128})/;
  const MIRROR_SKIP_TAGS = new Set([
    "SCRIPT", "STYLE", "NOSCRIPT", "SVG", "MAT-ICON", "BUTTON",
    "MESSAGE-ACTIONS", "TTS-CONTROL", "FEEDBACK-BUTTONS", "MODEL-THOUGHTS",
    "BARD-AVATAR", "RESPONSE-ELEMENT-ACTIONS", "COPY-BUTTON",
  ]);
  const MIRROR_UI_NOISE_RE = /^(?:复制代码|Copy code|已复制|Copied|显示思路|Show thinking|隐藏思路|Hide thinking|你说|You said|Gemini 说|Gemini said)$/i;

  function extractConvIdFromHref(href) {
    const raw = String(href || window.location.href);
    const m = raw.match(MIRROR_CONV_URL_RE) || raw.match(/(?:^|\/)(?:u\/\d+\/)?app\/([a-zA-Z0-9_-]{6,64})(?:[/?#]|$)/);
    return m ? m[1] : "";
  }

  function extractConversationTitle(convId) {
    if (convId) {
      const links = document.querySelectorAll(`a[href*="/app/${convId}"]`);
      for (const a of links) {
        const t = (a.innerText || a.textContent || "").replace(/\s+/g, " ").trim();
        if (t && t.length <= 140 && !/^(?:Google\s+)?Gemini$/i.test(t)) return t;
      }
    }
    const titleSelectors = [
      '[data-test-id="conversation-title"]',
      ".conversation-title",
      'button[data-test-id*="conversation-title"]',
      "top-bar-actions .conversation-title",
    ];
    for (const sel of titleSelectors) {
      const el = document.querySelector(sel);
      if (!el || !isVisible(el)) continue;
      const t = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      if (t && t.length <= 140 && !/^(?:Google\s+)?Gemini$/i.test(t)) return t;
    }
    return String(document.title || "").trim();
  }

  function shouldSkipMirrorNode(node) {
    if (!node || node.nodeType !== 1) return false;
    const tag = node.tagName.toUpperCase();
    if (MIRROR_SKIP_TAGS.has(tag)) return true;
    if (node.getAttribute("aria-hidden") === "true") return true;
    const cls = String(node.className || "");
    if (/\b(?:cdk-visually-hidden|sr-only|visually-hidden|response-footer|action-buttons|message-actions|thoughts-header|code-block-decoration)\b/i.test(cls)) {
      return true;
    }
    const role = (node.getAttribute("role") || "").toLowerCase();
    if (role === "button" || role === "toolbar") return true;
    return false;
  }

  function formatFencedCode(codeText, lang) {
    const cleanCode = String(codeText || "").replace(/\r\n/g, "\n").replace(/\n+$/, "");
    let fence = "```";
    while (cleanCode.includes(fence)) fence += "`";
    const safeLang = String(lang || "").replace(/[^A-Za-z0-9_+#.-]/g, "").slice(0, 32);
    return `\n\n${fence}${safeLang}\n${cleanCode}\n${fence}\n\n`;
  }

  function extractCodeBlockLang(container, preEl) {
    const scope = container || preEl;
    if (scope) {
      const dec = scope.querySelector(".code-block-decoration, .header-title, .language-label");
      if (dec) {
        const parts = (dec.innerText || dec.textContent || "")
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter((s) => s && !MIRROR_UI_NOISE_RE.test(s));
        if (parts.length && parts[0].length <= 28) return parts[0];
      }
      const codeEl = scope.querySelector("code");
      if (codeEl) {
        const cls = String(codeEl.className || "");
        const m = cls.match(/(?:language-|lang-)([A-Za-z0-9_+#.-]+)/i);
        if (m) return m[1];
      }
    }
    return "";
  }

  function tableToMarkdown(tableEl) {
    const rows = [];
    for (const tr of tableEl.querySelectorAll("tr")) {
      const cells = [];
      for (const cell of tr.querySelectorAll("th, td")) {
        const txt = (cell.innerText || cell.textContent || "")
          .replace(/\r?\n+/g, " ")
          .replace(/\|/g, "\\|")
          .replace(/\s+/g, " ")
          .trim();
        cells.push(txt);
      }
      if (cells.length) rows.push(cells);
    }
    if (!rows.length) return "";
    const cols = Math.max(...rows.map((r) => r.length));
    const pad = (r) => {
      const out = r.slice();
      while (out.length < cols) out.push("");
      return "| " + out.join(" | ") + " |";
    };
    const sep = "| " + new Array(cols).fill("---").join(" | ") + " |";
    const lines = [pad(rows[0]), sep, ...rows.slice(1).map(pad)];
    return "\n\n" + lines.join("\n") + "\n\n";
  }

  function nodeToMarkdown(node, ctx = { listDepth: 0 }) {
    if (!node) return "";
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    if (shouldSkipMirrorNode(node)) return "";

    const tag = node.tagName.toUpperCase();
    if (tag === "CODE-BLOCK") {
      const pre = node.querySelector("pre") || node.querySelector("code");
      const codeTxt = pre ? (pre.innerText || pre.textContent || "") : "";
      if (!codeTxt.trim()) return "";
      return formatFencedCode(codeTxt, extractCodeBlockLang(node, pre));
    }
    if (tag === "PRE") {
      const codeEl = node.querySelector("code") || node;
      const codeTxt = codeEl.innerText || codeEl.textContent || "";
      if (!codeTxt.trim()) return "";
      return formatFencedCode(codeTxt, extractCodeBlockLang(node.parentElement, node));
    }
    if (tag === "CODE") {
      const txt = (node.innerText || node.textContent || "").replace(/\r?\n/g, " ").trim();
      if (!txt) return "";
      return txt.includes("`") ? "`` " + txt + " ``" : "`" + txt + "`";
    }
    if (tag === "BR") return "\n";
    if (tag === "HR") return "\n\n---\n\n";
    if (tag === "TABLE") return tableToMarkdown(node);
    if (/^H[1-6]$/.test(tag)) {
      const level = Number(tag.slice(1));
      const inner = childrenToMarkdown(node, ctx).replace(/\s+/g, " ").trim();
      return inner ? `\n\n${"#".repeat(level)} ${inner}\n\n` : "";
    }
    if (tag === "A") {
      const href = (node.getAttribute("href") || "").trim();
      const label = childrenToMarkdown(node, ctx).replace(/\s+/g, " ").trim();
      if (!href || href.startsWith("javascript:")) return label;
      if (!label || label === href) return href;
      return `[${label}](${href})`;
    }
    if (tag === "STRONG" || tag === "B") {
      const inner = childrenToMarkdown(node, ctx).trim();
      return inner ? `**${inner}**` : "";
    }
    if (tag === "EM" || tag === "I") {
      const inner = childrenToMarkdown(node, ctx).trim();
      return inner ? `*${inner}*` : "";
    }
    if (tag === "BLOCKQUOTE") {
      const inner = childrenToMarkdown(node, ctx).trim();
      if (!inner) return "";
      const quoted = inner.split("\n").map((ln) => (ln.trim() ? `> ${ln}` : ">")).join("\n");
      return `\n\n${quoted}\n\n`;
    }
    if (tag === "UL" || tag === "OL") {
      const items = [];
      let num = Number(node.getAttribute("start") || 1);
      const indent = "  ".repeat(ctx.listDepth || 0);
      for (const child of node.children) {
        if (child.tagName.toUpperCase() !== "LI") continue;
        const inner = childrenToMarkdown(child, { listDepth: (ctx.listDepth || 0) + 1 }).trim();
        if (!inner) continue;
        const prefix = tag === "OL" ? `${num++}. ` : "- ";
        const indented = inner
          .split("\n")
          .map((ln, idx) => (idx === 0 ? `${indent}${prefix}${ln}` : `${indent}  ${ln}`))
          .join("\n");
        items.push(indented);
      }
      return items.length ? `\n\n${items.join("\n")}\n\n` : "";
    }

    const inner = childrenToMarkdown(node, ctx);
    if (tag === "P" || tag === "SECTION" || tag === "ARTICLE") {
      const trimmed = inner.trim();
      return trimmed ? `\n\n${trimmed}\n\n` : "";
    }
    if (tag === "DIV") {
      return inner ? `${inner}\n` : "";
    }
    return inner;
  }

  function childrenToMarkdown(el, ctx) {
    let out = "";
    for (const child of el.childNodes) {
      out += nodeToMarkdown(child, ctx);
    }
    return out;
  }

  function cleanRenderedMarkdown(md) {
    const lines = String(md || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
    const out = [];
    let inFence = false;
    for (const rawLine of lines) {
      const trimmed = rawLine.trim();
      if (/^`{3,}/.test(trimmed)) {
        inFence = !inFence;
        out.push(rawLine.replace(/[ \t]+$/, ""));
        continue;
      }
      if (inFence) {
        out.push(rawLine);
        continue;
      }
      if (MIRROR_UI_NOISE_RE.test(trimmed)) continue;
      out.push(rawLine.replace(/[ \t]+$/, ""));
    }
    return out.join("\n").replace(/\n{3,}/g, "\n\n").trim();
  }

  function extractThinking(modelEl) {
    const containers = modelEl.querySelectorAll(
      'model-thoughts, .thoughts-container, [data-test-id*="thought"], .thinking-content'
    );
    const parts = [];
    const seen = new Set();
    for (const c of containers) {
      if (c.parentElement && c.parentElement.closest("model-thoughts, .thoughts-container")) continue;
      const bodyEl = c.querySelector(".thoughts-content, .markdown, message-content") || c;
      const raw = (bodyEl.innerText || bodyEl.textContent || "")
        .replace(/\r\n/g, "\n")
        .split("\n")
        .map((ln) => ln.trimEnd())
        .filter((ln) => !MIRROR_UI_NOISE_RE.test(ln.trim()))
        .join("\n")
        .trim();
      if (!raw || raw.length < 4 || seen.has(raw)) continue;
      seen.add(raw);
      parts.push(raw);
    }
    return parts.join("\n\n").trim();
  }

  function extractToolCalls(modelEl) {
    const calls = [];
    const seen = new Set();
    const sel = [
      "tool-use-card",
      "mcp-tool-call",
      '[data-test-id*="tool"]',
      '[class*="tool-call"]',
      '[class*="mcp-tool"]',
      '[class*="extension-call"]',
      "mat-expansion-panel",
      "expansion-panel",
    ].join(", ");
    for (const el of modelEl.querySelectorAll(sel)) {
      if (!isVisible(el)) continue;
      if (el.closest("model-thoughts, .thoughts-container")) continue;
      const headerEl = el.querySelector(
        "mat-expansion-panel-header, expansion-panel-header, .tool-call-header, .header, summary"
      );
      const headerTxt = (headerEl ? (headerEl.innerText || headerEl.textContent || "") : "")
        .replace(/\s+/g, " ")
        .trim();
      const fullTxt = (el.innerText || el.textContent || "").replace(/\r\n/g, "\n").trim();
      const probeTxt = headerTxt || fullTxt.slice(0, 240);
      if (!probeTxt || MIRROR_UI_NOISE_RE.test(probeTxt)) continue;
      if (!/(?:mcp|tool|工具|collab_send|fs_|mar_|run_|hub_|batch_|fast_|quick_|git_|bg_job|search|fetch|code_execution)/i.test(probeTxt)) {
        continue;
      }
      const summary = (headerTxt || fullTxt.split("\n")[0] || "").replace(/\s+/g, " ").trim().slice(0, 220);
      const detail = fullTxt.length > summary.length + 4 ? fullTxt.slice(0, 2400).trim() : "";
      const key = `${summary}|${detail.slice(0, 80)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      calls.push({ summary, detail });
      if (calls.length >= 16) break;
    }
    return calls;
  }

  function extractAttachments(el) {
    const out = [];
    const seen = new Set();
    for (const img of el.querySelectorAll("img")) {
      if (!isVisible(img)) continue;
      const rect = img.getBoundingClientRect();
      if (rect.width < 48 && rect.height < 48) continue;
      const alt = (img.getAttribute("alt") || "").trim();
      const src = (img.getAttribute("src") || "").trim();
      const label = alt || `image(${Math.round(rect.width)}x${Math.round(rect.height)})`;
      const srcHint = src.startsWith("data:") ? `data-uri(${src.length}B)` : src.slice(0, 180);
      const key = `img|${label}|${srcHint.slice(0, 60)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: "image", label: label.slice(0, 180), src_hint: srcHint });
    }
    const chipSel = '[data-test-id*="file"], [data-test-id*="attachment"], .file-preview, .attachment-chip, file-chip';
    for (const chip of el.querySelectorAll(chipSel)) {
      if (!isVisible(chip)) continue;
      const txt = (chip.innerText || chip.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 180) continue;
      const key = `file|${txt}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: "file", label: txt, src_hint: "" });
    }
    return out.slice(0, 16);
  }

  function detectPendingApprovalCard() {
    const approveRe = /^(?:允许一次|始终允许|不允许|Allow once|Always allow|Deny|Cancel)$/i;
    const allTurns = Array.from(document.querySelectorAll("user-query, model-response"));
    const lastTurn = allTurns.length ? allTurns[allTurns.length - 1] : null;
    const buttons = [];
    let anchorContainer = null;
    for (const btn of document.querySelectorAll('button, [role="button"]')) {
      if (!isVisible(btn)) continue;
      if (btn.disabled || btn.getAttribute("aria-disabled") === "true") continue;
      const txt = (btn.innerText || btn.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 32) continue;
      if (!approveRe.test(txt)) continue;
      const ownerTurn = btn.closest("user-query, model-response");
      if (ownerTurn && lastTurn && ownerTurn !== lastTurn) continue;
      if (!anchorContainer) {
        anchorContainer =
          btn.closest('[role="dialog"], mat-dialog-container, .cdk-overlay-pane, [class*="permission"], [class*="approval"], [class*="confirm"], [class*="card"]') ||
          btn.parentElement?.parentElement ||
          btn.parentElement;
      }
      if (anchorContainer && !anchorContainer.contains(btn)) continue;
      buttons.push(txt);
    }
    if (!buttons.length) return { active: false, text: "", buttons: [] };
    const cardText = anchorContainer
      ? (anchorContainer.innerText || anchorContainer.textContent || "").replace(/\s+/g, " ").trim().slice(0, 500)
      : "";
    const hasAllowBtn = buttons.some((b) => /允许|Allow/i.test(b));
    if (!hasAllowBtn && !/(?:要允许|Allow .* to use|Mcp|tool|工具)/i.test(cardText)) {
      return { active: false, text: "", buttons: [] };
    }
    return {
      active: true,
      text: cardText,
      buttons: Array.from(new Set(buttons)).slice(0, 8),
    };
  }

  function detectErrorBanners() {
    const errors = [];
    const seen = new Set();
    const sel = '[role="alert"], mat-snack-bar-container, .error-banner, .error-message, [data-test-id*="error"]';
    for (const el of document.querySelectorAll(sel)) {
      if (!isVisible(el)) continue;
      const txt = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length < 3 || txt.length > 280) continue;
      if (seen.has(txt)) continue;
      seen.add(txt);
      errors.push(txt);
      if (errors.length >= 5) break;
    }
    return errors;
  }

  function capturePageState() {
    const modelBtn = findModelDropdownButton();
    const model = modelBtn ? (modelBtn.innerText || modelBtn.textContent || "").replace(/\s+/g, " ").trim().slice(0, 50) : "";
    let mode = "";
    for (const scope of getComposerScopes()) {
      for (const el of scope.querySelectorAll('button[aria-pressed="true"], button[aria-selected="true"], [role="tab"][aria-selected="true"]')) {
        if (!isVisible(el)) continue;
        const txt = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        if (txt && txt.length <= 24) {
          mode = txt;
          break;
        }
      }
      if (mode) break;
    }
    const input = findInputBox();
    const input_draft = input ? (input.innerText || input.value || "").trim().slice(0, 360) : "";
    const card = detectPendingApprovalCard();
    return {
      model,
      mode,
      is_streaming: Boolean(findStopButton()),
      approval_card: card.active ? { active: true, text: card.text, buttons: card.buttons } : { active: false },
      error_banners: detectErrorBanners(),
      input_draft,
      tab_visible: document.visibilityState === "visible",
    };
  }

  function extractDomId(el) {
    const candidates = [
      el.getAttribute("id"),
      el.getAttribute("data-turn-id"),
      el.getAttribute("data-message-id"),
      el.closest(".conversation-container, [data-turn-id]")?.getAttribute("id"),
      el.closest(".conversation-container, [data-turn-id]")?.getAttribute("data-turn-id"),
    ];
    for (const raw of candidates) {
      const s = String(raw || "").trim();
      if (!s || s.length < 4 || s.length > 100) continue;
      if (/^(?:user-query|model-response|message-content)$/i.test(s)) continue;
      return `${el.tagName.toLowerCase()}:${s}`;
    }
    return "";
  }

  function dedupUserAriaPrefix(text) {
    const s = String(text || "").trim();
    const m = s.match(/^(?:你说|You said)\s+([^\n]+)\n+([\s\S]+)$/);
    if (m) {
      const first = m[1].trim();
      const rest = m[2].trim();
      if (rest.startsWith(first) || first.startsWith(rest.slice(0, Math.min(40, rest.length)))) {
        return rest;
      }
    }
    return s.replace(/^(?:你说|You said)\s*\n+/, "").trim();
  }

  function extractTurnMarkdown(el, isUser) {
    let target = el;
    if (isUser) {
      const lines = el.querySelectorAll(".query-text-line");
      if (lines.length) {
        const joined = Array.from(lines)
          .map((ln) => (ln.innerText || ln.textContent || "").replace(/\r\n/g, "\n").trimEnd())
          .join("\n")
          .trim();
        if (joined) return joined;
      }
      target =
        el.querySelector(".query-text, [data-test-id='user-query-content']") ||
        el.querySelector(".user-query-bubble-with-background") ||
        el;
    } else {
      const msgContents = el.querySelectorAll("message-content, .model-response-text, .markdown");
      if (msgContents.length === 1) {
        target = msgContents[0];
      } else if (msgContents.length > 1) {
        const parts = [];
        for (const mc of msgContents) {
          if (mc.parentElement && mc.parentElement.closest("message-content, .model-response-text")) continue;
          if (mc.closest("model-thoughts, .thoughts-container")) continue;
          const part = cleanRenderedMarkdown(nodeToMarkdown(mc));
          if (part) parts.push(part);
        }
        const joined = parts.join("\n\n").trim();
        if (joined) return joined;
      }
    }

    const md = cleanRenderedMarkdown(nodeToMarkdown(target));
    if (md) return isUser ? dedupUserAriaPrefix(md) : md;
    const fb = cleanRenderedMarkdown(el.innerText || el.textContent || "");
    return isUser ? dedupUserAriaPrefix(fb) : fb;
  }

  function fastHashString(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(16);
  }

  function captureFullTranscript() {
    const convId = extractConvIdFromHref(window.location.href);
    if (!convId) return null;
    const nodes = document.querySelectorAll("user-query, model-response");
    const turns = [];
    for (const el of nodes) {
      const isUser = el.tagName.toLowerCase() === "user-query";
      const text = extractTurnMarkdown(el, isUser);
      const thinking = isUser ? "" : extractThinking(el);
      const tool_calls = isUser ? [] : extractToolCalls(el);
      const attachments = extractAttachments(el);
      if (!text && !thinking && !tool_calls.length && !attachments.length) continue;
      turns.push({
        role: isUser ? "user" : "model",
        text,
        thinking,
        dom_id: extractDomId(el),
        tool_calls,
        tool_notes: tool_calls.map((c) => c.summary),
        attachments,
      });
    }
    const page_state = capturePageState();
    if (!turns.length && !page_state.approval_card.active && !page_state.error_banners.length) {
      return null;
    }
    const is_streaming = page_state.is_streaming;
    const title = extractConversationTitle(convId);
    const psSig = `${page_state.model}|${page_state.mode}|${is_streaming ? 1 : 0}|${page_state.approval_card.active ? 1 : 0}|${page_state.error_banners.join(";")}|${page_state.input_draft.length}`;
    const sigSource = `${convId}|${title}|${psSig}|${turns.length}|` +
      turns.map((t) => `${t.role}:${t.text.length}:${fastHashString(t.text)}:${t.thinking.length}:${t.tool_calls.length}:${t.attachments.length}`).join(",");
    return {
      conv_id: convId,
      url: window.location.href,
      title,
      is_streaming,
      page_state,
      turns,
      signature: `${turns.length}:${fastHashString(sigSource)}`,
    };
  }

  const mirrorState = {
    enabled: true,
    lastSig: "",
    lastHref: window.location.href,
    wasStreaming: false,
    lastPushAt: 0,
    debounceTimer: null,
    inFlight: false,
  };

  function pushTranscriptNow(force = false, reason = "auto") {
    return new Promise((resolve) => {
      if (!force && !mirrorState.enabled) {
        resolve({ ok: true, skipped: "mirror_disabled" });
        return;
      }
      if (mirrorState.inFlight && !force) {
        resolve({ ok: true, skipped: "in_flight" });
        return;
      }
      const snap = captureFullTranscript();
      if (!snap) {
        resolve({ ok: false, detail: "no_conversation_turns" });
        return;
      }
      if (!force && snap.signature === mirrorState.lastSig) {
        resolve({ ok: true, skipped: "unchanged", conv_id: snap.conv_id, turn_count: snap.turns.length });
        return;
      }
      mirrorState.inFlight = true;
      mirrorState.lastPushAt = Date.now();
      const payload = {
        conv_id: snap.conv_id,
        url: snap.url,
        title: snap.title,
        is_streaming: snap.is_streaming,
        page_state: snap.page_state,
        turns: snap.turns,
        source: `ext_mirror:${reason}`,
      };
      try {
        chrome.runtime.sendMessage({ type: "PUSH_WEB_AI_TRANSCRIPT", payload }, (res) => {
          mirrorState.inFlight = false;
          if (chrome.runtime.lastError) {
            resolve({ ok: false, detail: chrome.runtime.lastError.message });
            return;
          }
          if (res && res.ok) {
            mirrorState.lastSig = snap.signature;
          }
          resolve(res || { ok: false, detail: "no_response" });
        });
      } catch (err) {
        mirrorState.inFlight = false;
        resolve({ ok: false, detail: String(err) });
      }
    });
  }

  function scheduleMirrorSync(reason = "mutation") {
    if (!mirrorState.enabled) return;
    if (!extractConvIdFromHref(window.location.href)) return;
    const streaming = Boolean(findStopButton());
    if (streaming) {
      const elapsed = Date.now() - mirrorState.lastPushAt;
      const delay = elapsed >= 4000 ? 600 : Math.max(800, 4000 - elapsed);
      if (!mirrorState.debounceTimer) {
        mirrorState.debounceTimer = setTimeout(() => {
          mirrorState.debounceTimer = null;
          pushTranscriptNow(false, "streaming");
        }, delay);
      }
      return;
    }
    if (mirrorState.debounceTimer) clearTimeout(mirrorState.debounceTimer);
    mirrorState.debounceTimer = setTimeout(() => {
      mirrorState.debounceTimer = null;
      pushTranscriptNow(false, reason);
    }, 1500);
  }

  const catalogState = {
    lastSig: "",
    lastPushAt: 0,
  };

  function isGenericChatTitle(t) {
    const raw = String(t || "").replace(/\s+/g, " ").trim();
    const low = raw.toLowerCase();
    return (
      !low ||
      low === "gemini" ||
      low === "google gemini" ||
      low === "new chat" ||
      low === "新对话" ||
      low === "对话" ||
      /^google\s*(?:账号|账户|帐号|account)/i.test(raw) ||
      /^搜索对话内容/.test(raw)
    );
  }

  function extractConvIdFromJslog(el) {
    if (!el) return "";
    const jslog = el.getAttribute("jslog") || "";
    const m = jslog.match(/["']c_([a-f0-9]{12,24})["']/i) || jslog.match(/\bc_([a-f0-9]{12,24})\b/i);
    return m ? m[1] : "";
  }

  function scanSidebarChatLinks() {
    const byId = new Map();
    const putItem = (cid, rawTitle, source) => {
      if (!cid) return;
      const clean = isGenericChatTitle(rawTitle) ? "" : String(rawTitle || "").replace(/\s+/g, " ").trim().slice(0, 160);
      const existing = byId.get(cid);
      if (!existing) {
        byId.set(cid, {
          conv_id: cid,
          conversation_url: `https://gemini.google.com/app/${cid}`,
          title: clean,
          source,
        });
      } else if (!existing.title && clean) {
        existing.title = clean;
      }
    };

    for (const a of document.querySelectorAll('a[data-test-id="conversation"], a[href*="/app/"]')) {
      const href = a.href || a.getAttribute("href") || "";
      const cid = extractConvIdFromHref(href);
      if (!cid) continue;
      let rawTitle = "";
      const titleEl = a.querySelector('.conversation-title, [data-test-id="conversation-title"], .gds-label-l, span');
      if (titleEl) {
        rawTitle = (titleEl.innerText || titleEl.textContent || "").replace(/\s+/g, " ").trim();
      }
      if (isGenericChatTitle(rawTitle)) {
        rawTitle = (a.innerText || a.textContent || a.getAttribute("aria-label") || a.getAttribute("title") || "")
          .replace(/\s+/g, " ")
          .trim();
      }
      putItem(cid, rawTitle, "sidebar");
    }

    for (const node of document.querySelectorAll('[data-test-id="conversation"]')) {
      if (node.tagName && node.tagName.toLowerCase() === "a") continue;
      const cid = extractConvIdFromHref(node.getAttribute("href") || "") || extractConvIdFromJslog(node);
      if (!cid) continue;
      let rawTitle = "";
      const titleEl = node.querySelector('.conversation-title, [data-test-id="conversation-title"], .gds-label-l');
      if (titleEl) {
        rawTitle = (titleEl.innerText || titleEl.textContent || "").replace(/\s+/g, " ").trim();
      }
      if (isGenericChatTitle(rawTitle)) {
        rawTitle = (node.innerText || node.textContent || node.getAttribute("aria-label") || "")
          .replace(/\s+/g, " ")
          .trim();
      }
      putItem(cid, rawTitle, "sidebar");
    }

    const curCid = extractConvIdFromHref(window.location.href);
    if (curCid) {
      putItem(curCid, extractConversationTitle(curCid), "open_tab");
    }
    return Array.from(byId.values());
  }

  function findSidebarScrollContainer() {
    const candidates = [
      document.querySelector('bard-sidenav-content .conversations-container'),
      document.querySelector('conversations-list'),
      document.querySelector('bard-sidenav-content [role="list"]'),
      document.querySelector('bard-sidenav-content'),
      document.querySelector('nav'),
    ];
    for (const el of candidates) {
      if (el && el.scrollHeight > el.clientHeight + 20) return el;
    }
    const firstLink = document.querySelector('a[href*="/app/"]');
    let cur = firstLink ? firstLink.parentElement : null;
    for (let i = 0; i < 8 && cur; i++) {
      const st = window.getComputedStyle(cur);
      if ((st.overflowY === "auto" || st.overflowY === "scroll") && cur.scrollHeight > cur.clientHeight + 20) {
        return cur;
      }
      cur = cur.parentElement;
    }
    return null;
  }

  function findSidebarToggleButton() {
    const selectors = [
      'button[data-test-id="side-nav-menu-button"]',
      'button[aria-label*="主菜单"]',
      'button[aria-label*="菜单"]',
      'button[aria-label*="Main menu" i]',
      'button[aria-label*="menu" i]',
    ];
    for (const sel of selectors) {
      const btn = document.querySelector(sel);
      if (btn && isVisible(btn)) return btn;
    }
    return null;
  }

  async function collectSidebarChats(opts = {}) {
    const expandSidebar = Boolean(opts && opts.expandSidebar);
    const scrollRounds = Math.max(0, Math.min(20, Number((opts && opts.scrollRounds) || 0)));
    let items = scanSidebarChatLinks();
    let toggledOpen = false;
    let toggleBtn = null;

    if ((items.length <= 1 || expandSidebar) && (expandSidebar || items.length === 0)) {
      toggleBtn = findSidebarToggleButton();
      if (toggleBtn) {
        const beforeCount = items.length;
        toggleBtn.click();
        await sleep(650);
        const afterItems = scanSidebarChatLinks();
        if (afterItems.length > beforeCount) {
          items = afterItems;
          toggledOpen = true;
        }
      }
    }

    if (scrollRounds > 0) {
      const scroller = findSidebarScrollContainer();
      if (scroller) {
        let stagnant = 0;
        let prevCount = items.length;
        for (let r = 0; r < scrollRounds; r++) {
          scroller.scrollTop = scroller.scrollHeight;
          await sleep(550);
          items = scanSidebarChatLinks();
          if (items.length <= prevCount) {
            stagnant++;
            if (stagnant >= 2) break;
          } else {
            stagnant = 0;
            prevCount = items.length;
          }
        }
      }
    }

    if (toggledOpen && toggleBtn) {
      try {
        toggleBtn.click();
      } catch (_) {}
    }

    return items;
  }

  function pushCatalogIfChanged(reason = "auto") {
    const items = scanSidebarChatLinks();
    if (!items.length) return;
    const sig = items.map((x) => `${x.conv_id}:${x.title}`).join("|");
    if (sig === catalogState.lastSig) return;
    catalogState.lastSig = sig;
    catalogState.lastPushAt = Date.now();
    try {
      chrome.runtime.sendMessage({
        type: "PUSH_WEB_AI_CATALOG",
        payload: { items, source: `sidebar:${reason}` },
      });
    } catch (_) {}
  }

  function findChatScrollContainer() {
    const firstTurn = document.querySelector("user-query, model-response");
    let cur = firstTurn ? firstTurn.parentElement : null;
    for (let i = 0; i < 12 && cur && cur !== document.body; i++) {
      const st = window.getComputedStyle(cur);
      if ((st.overflowY === "auto" || st.overflowY === "scroll") && cur.scrollHeight > cur.clientHeight + 40) {
        return cur;
      }
      cur = cur.parentElement;
    }
    return document.querySelector("infinite-scroller, chat-window-content, main") || document.scrollingElement;
  }

  function readTranscript(req) {
    const convId = extractConvIdFromHref(window.location.href);
    if (!convId) {
      return {
        ok: false,
        detail: "no_target_conversation",
        data: { url: window.location.href, conv_id: "", count: 0, turns: [] },
      };
    }
    const want = Math.max(1, Math.min(8, Number((req && req.turns) || 4)));
    const turns = [];
    for (const el of document.querySelectorAll("user-query, model-response")) {
      const isUser = el.tagName.toLowerCase() === "user-query";
      const txt = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      if (txt) turns.push({ role: isUser ? "user" : "model", text: txt.slice(0, 1500) });
    }
    const body = document.body ? document.body.innerText || "" : "";
    return {
      ok: true,
      detail: "read_ok",
      data: {
        url: window.location.href,
        conv_id: convId,
        title: extractConversationTitle(convId),
        count: turns.length,
        turns: turns.slice(-want),
        bodyTail: body.replace(/\s+/g, " ").trim().slice(-2500),
      },
    };
  }

  async function archiveConversation(req) {
    const convId = extractConvIdFromHref(window.location.href);
    if (!convId) {
      return { ok: false, detail: "no_target_conversation", data: { url: window.location.href, conv_id: "" } };
    }
    const waitStart = Date.now();
    while (Date.now() - waitStart < 12000) {
      if (document.querySelectorAll("user-query, model-response").length > 0) break;
      await sleep(400);
    }
    const scrollRounds = Math.max(0, Math.min(15, Number((req && req.scrollRounds) ?? 6)));
    if (scrollRounds > 0) {
      const scroller = findChatScrollContainer();
      if (scroller) {
        let prevCount = document.querySelectorAll("user-query, model-response").length;
        let stagnant = 0;
        for (let i = 0; i < scrollRounds; i++) {
          scroller.scrollTop = 0;
          await sleep(650);
          const curCount = document.querySelectorAll("user-query, model-response").length;
          if (curCount <= prevCount) {
            stagnant++;
            if (stagnant >= 2) break;
          } else {
            stagnant = 0;
            prevCount = curCount;
          }
        }
      }
    }
    pushCatalogIfChanged("archive");
    const res = await pushTranscriptNow(true, "archive_pull");
    const title = extractConversationTitle(convId);
    const streaming = Boolean(findStopButton());
    if (res && res.ok) {
      return {
        ok: true,
        detail: "archive_ok",
        data: {
          conv_id: convId,
          url: `https://gemini.google.com/app/${convId}`,
          title: res.title || title,
          turn_count: res.turn_count ?? document.querySelectorAll("user-query, model-response").length,
          md_file: res.md_file || "",
          changed: Boolean(res.changed),
          is_streaming: streaming,
        },
      };
    }
    return {
      ok: false,
      detail: (res && (res.detail || res.error)) || "archive_failed",
      data: { conv_id: convId, url: window.location.href, title },
    };
  }

  function initTranscriptMirror() {
    try {
      chrome.storage.local.get(["mirrorEnabled"], (st) => {
        if (chrome.runtime.lastError) return;
        mirrorState.enabled = st.mirrorEnabled !== false;
        if (mirrorState.enabled) {
          setTimeout(() => pushTranscriptNow(false, "initial"), 2200);
        }
        setTimeout(() => pushCatalogIfChanged("initial"), 3000);
      });
      chrome.storage.onChanged.addListener((changes, area) => {
        if (area !== "local") return;
        if (changes.mirrorEnabled) {
          mirrorState.enabled = changes.mirrorEnabled.newValue !== false;
          if (mirrorState.enabled) {
            mirrorState.lastSig = "";
            scheduleMirrorSync("re_enabled");
          }
        }
      });
    } catch (_) {}

    const observer = new MutationObserver(() => {
      scheduleMirrorSync("mutation");
    });
    if (document.body) {
      observer.observe(document.body, { childList: true, subtree: true, characterData: true });
    }

    const intervalId = setInterval(() => {
      if (!chrome.runtime || !chrome.runtime.id) {
        clearInterval(intervalId);
        observer.disconnect();
        return;
      }
      if (!mirrorState.enabled) return;
      const curHref = window.location.href;
      if (curHref !== mirrorState.lastHref) {
        mirrorState.lastHref = curHref;
        mirrorState.lastSig = "";
        scheduleMirrorSync("url_change");
        return;
      }
      const nowStreaming = Boolean(findStopButton());
      if (mirrorState.wasStreaming && !nowStreaming) {
        mirrorState.wasStreaming = false;
        scheduleMirrorSync("stream_finished");
        return;
      }
      mirrorState.wasStreaming = nowStreaming;
      if (extractConvIdFromHref(curHref) && Date.now() - mirrorState.lastPushAt > 8000) {
        pushTranscriptNow(false, "heartbeat");
      }
      if (Date.now() - catalogState.lastPushAt > 25000) {
        pushCatalogIfChanged("heartbeat");
      }
    }, 2500);

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") {
        pushTranscriptNow(false, "hidden");
      }
    });
    window.addEventListener("pagehide", () => {
      pushTranscriptNow(false, "pagehide");
    });
  }

  initTranscriptMirror();

  // ── 人工续聊 MCP 芯片防漏守卫（可配置、默认仅在填了 MCP 匹配名/触发词后生效） ──
  const manualGuardState = {
    enabled: true,
    mcpQuery: "",
    mcpMatch: "",
    overrides: {},
    newChatEnabled: true,
    boundConvIds: new Set(),
    busy: false,
    bypassOnce: false,
    forcePlainUntil: 0,
    pillEl: null,
    toggleBtn: null,
    attachBtn: null,
    toastEl: null,
    toastTimer: null,
  };

  function getManualMcpConfig() {
    const query = String(manualGuardState.mcpQuery || "").trim();
    const match = String(manualGuardState.mcpMatch || "").trim();
    const matchRe = buildMentionRegex(match, query);
    return { query: query || match.split(/\s+/)[0] || "", match: match || query, matchRe, configured: Boolean(matchRe) };
  }

  function refreshBoundBridgeConvs(force = false) {
    try {
      if (!isCurrentBridgeGen()) return;
      chrome.runtime.sendMessage({ type: "GET_BOUND_BRIDGE_CONVS", force: Boolean(force) }, (res) => {
        if (chrome.runtime.lastError || !res || !res.ok || !Array.isArray(res.ids)) return;
        manualGuardState.boundConvIds = new Set(res.ids);
        updateGuardPillUI();
      });
    } catch (_) {}
  }

  function getCurrentConvMcpPolicy() {
    const convId = extractConvIdFromHref(window.location.href);
    const isBound = Boolean(convId && manualGuardState.boundConvIds.has(convId));
    const hasOverride = Boolean(convId && Object.prototype.hasOwnProperty.call(manualGuardState.overrides, convId));
    const active = convId
      ? (hasOverride ? Boolean(manualGuardState.overrides[convId]) : true)
      : Boolean(manualGuardState.newChatEnabled);
    return { convId, isBound, hasOverride, active };
  }

  function isMentionPopupVisible() {
    const els = document.querySelectorAll('.cdk-overlay-container [role="option"], .cdk-overlay-container button.at-mentions-v2-item, [role="listbox"] [role="option"]');
    for (const el of els) {
      if (isVisible(el)) return true;
    }
    return false;
  }

  function showGuardToast(msg, isWarn = false, durationMs = 2600) {
    if (!document.body) return;
    if (!manualGuardState.toastEl || !document.body.contains(manualGuardState.toastEl)) {
      const el = document.createElement("div");
      el.setAttribute("data-multi-ai-guard-ui", "1");
      el.setAttribute("data-multi-ai-guard-role", "toast");
      el.style.cssText = [
        "position:fixed",
        "z-index:2147483001",
        "right:18px",
        "bottom:112px",
        "max-width:360px",
        "padding:8px 12px",
        "border-radius:10px",
        "font-family:system-ui,sans-serif",
        "font-size:12px",
        "line-height:1.45",
        "box-shadow:0 6px 20px rgba(0,0,0,0.18)",
        "pointer-events:none",
        "transition:opacity 0.2s ease",
      ].join(";");
      document.body.appendChild(el);
      manualGuardState.toastEl = el;
    }
    const el = manualGuardState.toastEl;
    el.textContent = msg;
    el.style.background = isWarn ? "#fef3c7" : "#e8f0fe";
    el.style.color = isWarn ? "#92400e" : "#174ea6";
    el.style.border = isWarn ? "1px solid #f59e0b" : "1px solid #8ab4f8";
    el.style.opacity = "1";
    el.style.display = "block";
    if (manualGuardState.toastTimer) clearTimeout(manualGuardState.toastTimer);
    manualGuardState.toastTimer = setTimeout(() => {
      if (manualGuardState.toastEl) manualGuardState.toastEl.style.opacity = "0";
    }, durationMs);
  }

  function insertTextPreserveLines(input, text) {
    const raw = String(text || "");
    if (!raw) return;
    if (!raw.includes("\n") || input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      insertTextAtCaret(input, raw);
      return;
    }
    const lines = raw.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      if (i > 0) {
        const okBr = document.execCommand("insertLineBreak", false);
        if (!okBr) insertTextAtCaret(input, "\n");
      }
      if (lines[i]) insertTextAtCaret(input, lines[i]);
    }
  }

  async function attachMcpChipForManualUser(input, autoSend) {
    const cfg = getManualMcpConfig();
    if (!cfg.configured || !input || manualGuardState.busy) return { ok: false, reason: "not_ready" };
    manualGuardState.busy = true;
    const rawDraft = (input.innerText || input.value || "").replace(/\u200B/g, "").trim();
    const leadingRe = new RegExp(`^(?:@\\s*${escapeRegExp(cfg.match).replace(/\\ /g, "\\\\s+")}[\\s:：,-]*)+`, "i");
    const cleanDraft = rawDraft.replace(leadingRe, "").trim();
    try {
      if (hasMcpChipInEditor(input, cfg.matchRe, cfg.query)) {
        if (autoSend) {
          const btn = findSendButton();
          if (btn) {
            manualGuardState.bypassOnce = true;
            try {
              btn.click();
            } finally {
              setTimeout(() => { manualGuardState.bypassOnce = false; }, 160);
            }
          }
        } else {
          showGuardToast(`输入框已挂上 @${cfg.match} 芯片`, false, 1800);
        }
        return { ok: true, already: true };
      }

      const mcpRes = await trySelectMcpMention(input, cfg.query, cfg.match);
      if (mcpRes && mcpRes.selected) {
        moveCaretToEnd(input);
        if (cleanDraft) {
          const curTxt = input.innerText || input.textContent || "";
          const sep = /\s$/.test(curTxt) ? "" : " ";
          insertTextPreserveLines(input, sep + cleanDraft);
        }
        if (hasMcpChipInEditor(input, cfg.matchRe, cfg.query)) {
          if (autoSend) {
            let sendBtn = null;
            for (let i = 0; i < 12; i++) {
              await sleep(160);
              sendBtn = findSendButton();
              if (sendBtn) break;
            }
            if (sendBtn) {
              manualGuardState.bypassOnce = true;
              try {
                sendBtn.click();
              } finally {
                setTimeout(() => { manualGuardState.bypassOnce = false; }, 160);
              }
              showGuardToast(`已自动补挂 @${cfg.match} 并发送`, false, 2200);
              return { ok: true, sent: true };
            }
            showGuardToast("已挂上 MCP 芯片，但发送按钮未就绪，请直接点发送", true, 3500);
            return { ok: true, sent: false };
          }
          showGuardToast(`已挂上 @${cfg.match} 芯片`, false, 2000);
          return { ok: true, sent: false };
        }
      }

      const liveInput = findInputBox() || input;
      if (liveInput) {
        pressEscape(liveInput);
        await sleep(100);
        clearEditor(liveInput);
        if (rawDraft) {
          insertTextPreserveLines(liveInput, rawDraft);
          moveCaretToEnd(liveInput);
        }
      }
      manualGuardState.forcePlainUntil = Date.now() + 8000;
      showGuardToast(`未能自动挂上 MCP 芯片，原文已保留；可手动 @${cfg.match}，或 8 秒内再按一次纯文本发送`, true, 5000);
      return { ok: false, reason: (mcpRes && mcpRes.reason) || "chip_select_failed" };
    } finally {
      manualGuardState.busy = false;
      updateGuardPillUI();
    }
  }

  function ensureGuardPill() {
    if (!isCurrentBridgeGen()) {
      window.__multiAiWebBridgeCleanup();
      return null;
    }
    if (manualGuardState.pillEl && document.body && document.body.contains(manualGuardState.pillEl)) {
      for (const extra of document.querySelectorAll('[data-multi-ai-guard-ui="1"]')) {
        if (extra === manualGuardState.pillEl || extra === manualGuardState.toastEl) continue;
        if (manualGuardState.pillEl.contains(extra)) continue;
        extra.remove();
      }
      return manualGuardState.pillEl;
    }
    if (!document.body) return null;
    for (const stale of document.querySelectorAll('[data-multi-ai-guard-ui="1"]')) {
      stale.remove();
    }
    const wrap = document.createElement("div");
    wrap.id = "multi-ai-mcp-guard-pill";
    wrap.setAttribute("data-multi-ai-guard-ui", "1");
    wrap.setAttribute("data-multi-ai-guard-role", "pill");
    wrap.style.cssText = [
      "position:fixed",
      "z-index:2147483000",
      "display:none",
      "align-items:center",
      "gap:4px",
      "padding:2px 4px",
      "border-radius:999px",
      "background:rgba(255,255,255,0.92)",
      "border:1px solid rgba(60,64,67,0.18)",
      "box-shadow:0 2px 8px rgba(0,0,0,0.10)",
      "backdrop-filter:blur(6px)",
      "font-family:system-ui,sans-serif",
      "font-size:11px",
      "user-select:none",
    ].join(";");

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.setAttribute("data-multi-ai-guard-ui", "1");
    toggleBtn.style.cssText = "border:none;border-radius:999px;padding:2px 8px;cursor:pointer;font-size:11px;font-weight:600;line-height:1.4;";
    toggleBtn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const policy = getCurrentConvMcpPolicy();
      const nextVal = !policy.active;
      if (policy.convId) {
        manualGuardState.overrides[policy.convId] = nextVal;
        const keys = Object.keys(manualGuardState.overrides);
        if (keys.length > 120) delete manualGuardState.overrides[keys[0]];
        try {
          chrome.storage.local.set({ manualMcpConvOverrides: manualGuardState.overrides });
        } catch (_) {}
      } else {
        manualGuardState.newChatEnabled = nextVal;
      }
      updateGuardPillUI();
      showGuardToast(nextVal ? "本会话已开启 MCP 自动续挂" : "本会话已关闭 MCP 自动续挂", false, 2000);
    });

    const attachBtn = document.createElement("button");
    attachBtn.type = "button";
    attachBtn.textContent = "+MCP";
    attachBtn.setAttribute("data-multi-ai-guard-ui", "1");
    attachBtn.style.cssText = "border:1px solid rgba(26,115,232,0.35);background:#e8f0fe;color:#1967d2;border-radius:999px;padding:2px 7px;cursor:pointer;font-size:11px;font-weight:600;line-height:1.4;";
    attachBtn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const box = findInputBox();
      if (box) attachMcpChipForManualUser(box, false);
    });

    wrap.appendChild(toggleBtn);
    wrap.appendChild(attachBtn);
    document.body.appendChild(wrap);
    manualGuardState.pillEl = wrap;
    manualGuardState.toggleBtn = toggleBtn;
    manualGuardState.attachBtn = attachBtn;
    return wrap;
  }

  function updateGuardPillUI() {
    const wrap = ensureGuardPill();
    if (!wrap) return;
    const cfg = getManualMcpConfig();
    const input = findInputBox();
    if (!manualGuardState.enabled || !cfg.configured || !input || !isVisible(input)) {
      wrap.style.display = "none";
      return;
    }
    const anchor = input.closest("input-area-v2, .input-area-container, fieldset") || input;
    const r = anchor.getBoundingClientRect();
    if (!r || r.width < 80 || r.height < 20) {
      wrap.style.display = "none";
      return;
    }
    const policy = getCurrentConvMcpPolicy();
    const tBtn = manualGuardState.toggleBtn;
    if (policy.active) {
      tBtn.textContent = "● MCP续挂:开";
      tBtn.style.background = "#e6f4ea";
      tBtn.style.color = "#137333";
      tBtn.title = `发送时漏芯片将自动补挂 @${cfg.match}（Alt+Enter 单次跳过，点击可关闭）`;
    } else {
      tBtn.textContent = "○ MCP续挂:关";
      tBtn.style.background = "#f1f3f4";
      tBtn.style.color = "#5f6368";
      tBtn.title = "当前会话不自动挂 MCP（点击可开启）";
    }
    manualGuardState.attachBtn.title = `立即为当前输入框挂载 @${cfg.match} 芯片（保留草稿）`;
    wrap.style.top = `${Math.max(8, r.top - 28)}px`;
    wrap.style.right = `${Math.max(12, window.innerWidth - r.right + 4)}px`;
    wrap.style.display = "flex";
  }

  function initManualMcpGuard() {
    try {
      chrome.storage.local.get(
        ["manualMcpGuardEnabled", "manualMcpQuery", "manualMcpMatch", "manualMcpConvOverrides"],
        (st) => {
          if (chrome.runtime.lastError) return;
          manualGuardState.enabled = st.manualMcpGuardEnabled !== false;
          manualGuardState.mcpQuery = String(st.manualMcpQuery || "").trim();
          manualGuardState.mcpMatch = String(st.manualMcpMatch || "").trim();
          if (st.manualMcpConvOverrides && typeof st.manualMcpConvOverrides === "object") {
            manualGuardState.overrides = { ...st.manualMcpConvOverrides };
          }
          refreshBoundBridgeConvs(true);
          updateGuardPillUI();
        }
      );
      const onStorageChanged = (changes, area) => {
        if (area !== "local") return;
        if (changes.manualMcpGuardEnabled) manualGuardState.enabled = changes.manualMcpGuardEnabled.newValue !== false;
        if (changes.manualMcpQuery) manualGuardState.mcpQuery = String(changes.manualMcpQuery.newValue || "").trim();
        if (changes.manualMcpMatch) manualGuardState.mcpMatch = String(changes.manualMcpMatch.newValue || "").trim();
        if (changes.manualMcpConvOverrides && changes.manualMcpConvOverrides.newValue) {
          manualGuardState.overrides = { ...changes.manualMcpConvOverrides.newValue };
        }
        updateGuardPillUI();
      };
      chrome.storage.onChanged.addListener(onStorageChanged);
      __cleanupCallbacks.push(() => {
        try { chrome.storage.onChanged.removeListener(onStorageChanged); } catch (_) {}
      });
    } catch (_) {}

    let interceptedEnterUntil = 0;

    const swallowFollowupEnter = (e) => {
      if (!isCurrentBridgeGen()) { window.__multiAiWebBridgeCleanup(); return; }
      if (!e.isTrusted) return;
      if (!(manualGuardState.busy || Date.now() < interceptedEnterUntil)) return;
      if (e.type === "beforeinput") {
        if (e.inputType === "insertParagraph" || e.inputType === "insertLineBreak") {
          e.preventDefault();
          e.stopPropagation();
          e.stopImmediatePropagation();
        }
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
      }
    };

    const onKeyDown = (e) => {
      if (!isCurrentBridgeGen()) { window.__multiAiWebBridgeCleanup(); return; }
      if (!e.isTrusted) return;
      if (e.key !== "Enter" || e.shiftKey || e.metaKey || e.isComposing) return;
      if (isBridgeAutoSending || manualGuardState.bypassOnce) return;
      const cfg = getManualMcpConfig();
      if (!manualGuardState.enabled || !cfg.configured) return;
      const input = findInputBox();
      if (!input || !input.contains(e.target)) return;
      if (manualGuardState.busy) {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        return;
      }
      if (isMentionPopupVisible()) return;
      if (e.altKey) {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        const btn = findSendButton();
        if (btn) {
          manualGuardState.bypassOnce = true;
          try { btn.click(); } finally { setTimeout(() => { manualGuardState.bypassOnce = false; }, 160); }
        }
        return;
      }
      const policy = getCurrentConvMcpPolicy();
      if (!policy.active) return;
      const rawDraft = (input.innerText || input.value || "").replace(/\u200B/g, "").trim();
      if (!rawDraft) return;
      if (hasMcpChipInEditor(input, cfg.matchRe, cfg.query)) return;
      if (Date.now() < manualGuardState.forcePlainUntil) {
        manualGuardState.forcePlainUntil = 0;
        return;
      }
      interceptedEnterUntil = Date.now() + 700;
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation();
      attachMcpChipForManualUser(input, true);
    };

    const onClick = (e) => {
      if (!isCurrentBridgeGen()) { window.__multiAiWebBridgeCleanup(); return; }
      if (!e.isTrusted || e.altKey) return;
      if (isBridgeAutoSending || manualGuardState.bypassOnce) return;
      const cfg = getManualMcpConfig();
      if (!manualGuardState.enabled || !cfg.configured) return;
      const sendBtn = findSendButton();
      if (!sendBtn) return;
      const clickedBtn = e.target && e.target.closest ? e.target.closest('button, [role="button"]') : null;
      if (!clickedBtn || (clickedBtn !== sendBtn && !sendBtn.contains(clickedBtn))) return;
      if (manualGuardState.busy) {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        return;
      }
      const policy = getCurrentConvMcpPolicy();
      if (!policy.active) return;
      const input = findInputBox();
      if (!input) return;
      const rawDraft = (input.innerText || input.value || "").replace(/\u200B/g, "").trim();
      if (!rawDraft) return;
      if (hasMcpChipInEditor(input, cfg.matchRe, cfg.query)) return;
      if (Date.now() < manualGuardState.forcePlainUntil) {
        manualGuardState.forcePlainUntil = 0;
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation();
      attachMcpChipForManualUser(input, true);
    };

    const onResize = () => {
      if (!isCurrentBridgeGen()) { window.__multiAiWebBridgeCleanup(); return; }
      updateGuardPillUI();
    };

    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("keypress", swallowFollowupEnter, true);
    window.addEventListener("keyup", swallowFollowupEnter, true);
    window.addEventListener("beforeinput", swallowFollowupEnter, true);
    window.addEventListener("click", onClick, true);
    window.addEventListener("resize", onResize);

    let lastGuardHref = window.location.href;
    const guardTimer = setInterval(() => {
      if (!isCurrentBridgeGen()) {
        clearInterval(guardTimer);
        window.__multiAiWebBridgeCleanup();
        return;
      }
      if (window.location.href !== lastGuardHref) {
        lastGuardHref = window.location.href;
        manualGuardState.forcePlainUntil = 0;
        refreshBoundBridgeConvs(false);
      }
      updateGuardPillUI();
    }, 350);

    __cleanupCallbacks.push(() => {
      clearInterval(guardTimer);
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("keypress", swallowFollowupEnter, true);
      window.removeEventListener("keyup", swallowFollowupEnter, true);
      window.removeEventListener("beforeinput", swallowFollowupEnter, true);
      window.removeEventListener("click", onClick, true);
      window.removeEventListener("resize", onResize);
      if (manualGuardState.pillEl) manualGuardState.pillEl.remove();
      if (manualGuardState.toastEl) manualGuardState.toastEl.remove();
    });
  }

  initManualMcpGuard();

  chrome.runtime.onMessage.addListener((req, _sender, sendResponse) => {
    if (req && req.type === "SYNC_TRANSCRIPT_NOW") {
      pushTranscriptNow(true, "manual")
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, detail: String(err) }));
      return true;
    }
    if (req && req.type === "SEND_WEB_AI_TEXT") {
      insertAndSendGuarded(req)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, detail: String(err) }));
      return true;
    }
    if (req && req.type === "GET_PAGE_META") {
      try {
        const cid = extractConvIdFromHref(window.location.href);
        const title = cid ? extractConversationTitle(cid) : "";
        const ps = capturePageState();
        const box = findInputBox();
        const inputDraft = box ? String(box.innerText || box.value || "").replace(/\u200B/g, "").trim() : "";
        sendResponse({
          ok: true,
          data: {
            conv_id: cid,
            url: window.location.href,
            title: isGenericChatTitle(title) ? "" : title,
            is_streaming: Boolean(ps && ps.is_streaming),
            approval_active: Boolean(ps && ps.approval_card && ps.approval_card.active),
            input_draft: inputDraft.slice(0, 200),
          },
        });
      } catch (err) {
        sendResponse({ ok: false, detail: String(err) });
      }
      return true;
    }
    if (req && req.type === "LIST_WEB_AI_CHATS") {
      collectSidebarChats(req)
        .then((sidebarChats) => {
          const cid = extractConvIdFromHref(window.location.href);
          const title = cid ? extractConversationTitle(cid) : "";
          sendResponse({
            ok: true,
            detail: "list_chats_ok",
            data: {
              conv_id: cid,
              url: window.location.href,
              title: isGenericChatTitle(title) ? "" : title,
              sidebar_chats: sidebarChats,
            },
          });
        })
        .catch((err) => sendResponse({ ok: false, detail: String(err) }));
      return true;
    }
    if (req && req.type === "READ_WEB_AI_TRANSCRIPT") {
      try {
        sendResponse(readTranscript(req));
      } catch (err) {
        sendResponse({ ok: false, detail: String(err) });
      }
      return true;
    }
    if (req && req.type === "ARCHIVE_WEB_AI_CHAT") {
      archiveConversation(req)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, detail: String(err) }));
      return true;
    }
    if (req && req.type === "INSPECT_WEB_AI_DOM") {
      inspectDom(req)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, detail: String(err) }));
      return true;
    }
  });
})();
