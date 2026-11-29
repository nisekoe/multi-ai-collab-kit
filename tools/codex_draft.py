"""Open a Codex draft from the Windows desktop card, without submitting a turn."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from codex_picker_adapter import default_workspace_allowed

MAX_PROMPT_URL_LENGTH = 6000
MAX_LINK_LENGTH = 7500
COLD_START_POLL_INTERVAL_SEC = 0.3
COLD_START_WAIT_TIMEOUT_SEC = 20.0
COLD_START_READY_SETTLE_SEC = 1.5


def prompt_fits(prompt: str) -> bool:
    try:
        return bool(len(prompt) <= MAX_PROMPT_URL_LENGTH and prompt.strip()
                    and len(quote(prompt, safe="")) <= MAX_PROMPT_URL_LENGTH)
    except UnicodeError:
        return False


def draft_link(cwd: str, prompt: str) -> str:
    work = Path(cwd)
    if not work.is_absolute() or cwd.startswith(("\\\\", "//")):
        raise ValueError("新窗口必须使用本机绝对目录")
    if not default_workspace_allowed(("local", ""), str(work)):
        raise ValueError("禁止在受保护目录新开协作窗口")
    work = work.resolve(strict=True)
    if str(work).startswith(("\\\\", "//")) or not work.is_dir():
        raise ValueError("新窗口必须使用本机现有目录")
    if not default_workspace_allowed(("local", ""), str(work)):
        raise ValueError("禁止在受保护目录新开协作窗口")
    if not prompt_fits(prompt):
        raise ValueError("前台草稿为空或太长")
    url = "codex://threads/new?" + urlencode({"path": str(work), "prompt": prompt}, quote_via=quote)
    if len(url) > MAX_LINK_LENGTH:
        raise ValueError("前台草稿链接太长")
    return url


def _is_codex_desktop_exe(exe_path: str) -> bool:
    low = str(exe_path or "").replace("/", "\\").lower()
    return "openai.codex" in low and (low.endswith("\\chatgpt.exe") or low.endswith("\\codex.exe"))


def _has_visible_codex_window() -> bool:
    """Return True when an OpenAI Codex desktop window is visible in the current session."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    found = False
    proc_query = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    wnd_enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        nonlocal found
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        handle = kernel32.OpenProcess(proc_query, False, pid.value)
        if not handle:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                if _is_codex_desktop_exe(buf.value):
                    found = True
                    return False
        finally:
            kernel32.CloseHandle(handle)
        return True

    user32.EnumWindows(wnd_enum_proc(_callback), 0)
    return found


def _retry_draft_after_cold_start(
    url: str,
    timeout: float = COLD_START_WAIT_TIMEOUT_SEC,
    poll_interval: float = COLD_START_POLL_INTERVAL_SEC,
    settle: float = COLD_START_READY_SETTLE_SEC,
) -> bool:
    """Wait for Codex desktop window to appear after cold start, then re-open the draft URI."""
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if _has_visible_codex_window():
            if settle > 0:
                time.sleep(settle)
            try:
                os.startfile(url)
            except OSError:
                return False
            return True
        time.sleep(max(0.05, poll_interval))
    return False


def _spawn_cold_start_retry(url: str) -> None:
    threading.Thread(
        target=_retry_draft_after_cold_start,
        args=(url,),
        daemon=True,
        name="codex-cold-start-draft-retry",
    ).start()


def request_draft(cwd: str, prompt: str) -> None:
    if os.name != "nt":
        raise OSError("前台草稿需要 Windows 桌面宿主")
    url = draft_link(cwd, prompt)
    already_open = _has_visible_codex_window()
    os.startfile(url)
    if not already_open:
        _spawn_cold_start_retry(url)
