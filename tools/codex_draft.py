"""Open a Codex draft or activate Codex URIs with Windows Medium-integrity token support."""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from functools import cache
from pathlib import Path
from urllib.parse import quote, urlencode

from codex_picker_adapter import default_workspace_allowed

MAX_PROMPT_URL_LENGTH = 6000
MAX_LINK_LENGTH = 7500
COLD_START_POLL_INTERVAL_SEC = 0.3
COLD_START_WAIT_TIMEOUT_SEC = 20.0
COLD_START_READY_SETTLE_SEC = 1.5


TOKEN_ASSIGN_PRIMARY = 0x0001
TOKEN_DUPLICATE = 0x0002
TOKEN_QUERY = 0x0008
TOKEN_ADJUST_DEFAULT = 0x0080
TOKEN_USER = 1
TOKEN_DEFAULT_DACL = 6
TOKEN_INTEGRITY_LEVEL = 25

DISABLE_MAX_PRIVILEGE = 0x1
SE_GROUP_INTEGRITY = 0x20
MEDIUM_RID = 0x2000
HIGH_RID = 0x3000

GENERIC_ALL = 0x10000000
GRANT_ACCESS = 1
TRUSTEE_IS_SID = 0
TRUSTEE_IS_USER = 1

CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000

PVOID = ctypes.c_void_p
PHANDLE = ctypes.POINTER(wintypes.HANDLE)
PDWORD = ctypes.POINTER(wintypes.DWORD)


def _win_error(call: str, code: int | None = None) -> OSError:
    err = ctypes.get_last_error() if code is None else int(code)
    return OSError(f"{call} failed (winerror={err})")


class SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", PVOID), ("Attributes", wintypes.DWORD)]


class StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", PVOID), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class Trustee(ctypes.Structure):
    _fields_ = [
        ("pMultipleTrustee", PVOID), ("MultipleTrusteeOperation", wintypes.DWORD),
        ("TrusteeForm", wintypes.DWORD), ("TrusteeType", wintypes.DWORD),
        ("ptstrName", PVOID),
    ]


class ExplicitAccess(ctypes.Structure):
    _fields_ = [
        ("grfAccessPermissions", wintypes.DWORD), ("grfAccessMode", wintypes.DWORD),
        ("grfInheritance", wintypes.DWORD), ("Trustee", Trustee),
    ]


def _bind(dll, name, result, *arguments):
    api = getattr(dll, name)
    api.restype = result
    api.argtypes = arguments
    return api


class _WindowsActivation:
    def __init__(self):
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._open_token = _bind(self.advapi32, "OpenProcessToken", wintypes.BOOL,
                            wintypes.HANDLE, wintypes.DWORD, PHANDLE)
        self._get_token_info = _bind(self.advapi32, "GetTokenInformation", wintypes.BOOL,
                                wintypes.HANDLE, ctypes.c_int, PVOID, wintypes.DWORD, PDWORD)
        self._set_token_info = _bind(self.advapi32, "SetTokenInformation", wintypes.BOOL,
                                wintypes.HANDLE, ctypes.c_int, PVOID, wintypes.DWORD)
        self._restrict_token = _bind(self.advapi32, "CreateRestrictedToken", wintypes.BOOL,
                                wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, PVOID,
                                wintypes.DWORD, PVOID, wintypes.DWORD, PVOID, PHANDLE)
        self._parse_sid = _bind(self.advapi32, "ConvertStringSidToSidW", wintypes.BOOL,
                           wintypes.LPCWSTR, ctypes.POINTER(PVOID))
        self._get_sid_count = _bind(self.advapi32, "GetSidSubAuthorityCount", ctypes.POINTER(ctypes.c_ubyte), PVOID)
        self._get_sid_rid = _bind(self.advapi32, "GetSidSubAuthority", PDWORD, PVOID, wintypes.DWORD)
        self._get_sid_length = _bind(self.advapi32, "GetLengthSid", wintypes.DWORD, PVOID)
        self._add_acl_entries = _bind(self.advapi32, "SetEntriesInAclW", wintypes.DWORD,
                                 wintypes.DWORD, ctypes.POINTER(ExplicitAccess), PVOID, ctypes.POINTER(PVOID))
        self._create_process = _bind(self.advapi32, "CreateProcessAsUserW", wintypes.BOOL,
                                wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, PVOID, PVOID,
                                wintypes.BOOL, wintypes.DWORD, PVOID, wintypes.LPCWSTR,
                                ctypes.POINTER(StartupInfo), ctypes.POINTER(ProcessInformation))
        self._current_process = _bind(self.kernel32, "GetCurrentProcess", wintypes.HANDLE)
        self._close = _bind(self.kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
        self._local_free = _bind(self.kernel32, "LocalFree", PVOID, PVOID)

    @contextmanager
    def _current_token(self, access):
        token = wintypes.HANDLE()
        if not self._open_token(self._current_process(), access, ctypes.byref(token)):
            raise _win_error("OpenProcessToken")
        try:
            yield token
        finally:
            self._close(token)

    @contextmanager
    def _allocated_sid(self, value):
        sid = PVOID()
        if not self._parse_sid(value, ctypes.byref(sid)):
            raise _win_error("ConvertStringSidToSidW")
        try:
            yield sid
        finally:
            self._local_free(sid)

    def _token_buffer(self, token, kind):
        size = wintypes.DWORD()
        self._get_token_info(token, kind, None, 0, ctypes.byref(size))
        if not size.value:
            raise _win_error(f"GetTokenInformation({kind})")
        data = ctypes.create_string_buffer(size.value)
        if not self._get_token_info(token, kind, data, size.value, ctypes.byref(size)):
            raise _win_error(f"GetTokenInformation({kind})")
        return data

    def _integrity(self, token):
        data = self._token_buffer(token, TOKEN_INTEGRITY_LEVEL)
        sid = SidAndAttributes.from_buffer(data).Sid
        return self._get_sid_rid(sid, self._get_sid_count(sid)[0] - 1)[0]

    def current_integrity(self):
        with self._current_token(TOKEN_QUERY) as token:
            return self._integrity(token)

    def _grant_self_in_token_default_dacl(self, token):
        # 保留原 ACL 的 SYSTEM、登录会话等授权，仅补当前用户在新对象上的访问权。
        user_data = self._token_buffer(token, TOKEN_USER)
        user_sid = SidAndAttributes.from_buffer(user_data).Sid
        acl_data = self._token_buffer(token, TOKEN_DEFAULT_DACL)
        old_acl = PVOID.from_buffer(acl_data)
        entry = ExplicitAccess(
            GENERIC_ALL, GRANT_ACCESS, 0,
            Trustee(None, 0, TRUSTEE_IS_SID, TRUSTEE_IS_USER, user_sid),
        )
        new_acl = PVOID()
        error = self._add_acl_entries(1, ctypes.byref(entry), old_acl, ctypes.byref(new_acl))
        if error != 0:
            raise _win_error("SetEntriesInAclW", error)
        try:
            if not self._set_token_info(token, TOKEN_DEFAULT_DACL, ctypes.byref(new_acl), ctypes.sizeof(new_acl)):
                raise _win_error("SetTokenInformation(TokenDefaultDacl)")
        finally:
            self._local_free(new_acl)

    def _set_medium(self, token):
        with self._allocated_sid("S-1-16-8192") as medium_sid:
            label_size = ctypes.sizeof(SidAndAttributes)
            sid_size = self._get_sid_length(medium_sid)
            label_buffer = ctypes.create_string_buffer(label_size + sid_size)
            label = SidAndAttributes.from_buffer(label_buffer)
            label.Sid = ctypes.addressof(label_buffer) + label_size
            label.Attributes = SE_GROUP_INTEGRITY
            ctypes.memmove(label.Sid, medium_sid, sid_size)
            if not self._set_token_info(token, TOKEN_INTEGRITY_LEVEL, label_buffer, ctypes.sizeof(label_buffer)):
                raise _win_error("SetTokenInformation(TokenIntegrityLevel)")

    @contextmanager
    def _restricted_token(self):
        rights = TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ADJUST_DEFAULT
        with self._current_token(rights) as current, self._allocated_sid("S-1-5-32-544") as admin_sid:
            if not MEDIUM_RID <= self._integrity(current) <= HIGH_RID:
                raise OSError("启动器需要当前交互用户的 Medium 或 High 令牌")
            restrict = SidAndAttributes(admin_sid, 0)
            token = wintypes.HANDLE()
            if not self._restrict_token(current, DISABLE_MAX_PRIVILEGE, 1, ctypes.byref(restrict),
                                   0, None, 0, None, ctypes.byref(token)):
                raise _win_error("CreateRestrictedToken")
        try:
            self._grant_self_in_token_default_dacl(token)
            self._set_medium(token)
            if self._integrity(token) != MEDIUM_RID:
                raise OSError("生成的令牌完整性级别不符合 Medium")
            yield token
        finally:
            self._close(token)

    def start_medium_process(self, application: str, arguments: list[str]) -> int:
        startup = StartupInfo()
        startup.cb = ctypes.sizeof(startup)
        startup.lpDesktop = r"WinSta0\Default"
        process = ProcessInformation()
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline([application, *arguments]))
        # Electron child environments can set ELECTRON_RUN_AS_NODE; strip it for Codex desktop.
        environment = None
        flags = 0
        if "ELECTRON_RUN_AS_NODE" in os.environ:
            entries = [
                f"{name}={value}" for name, value in sorted(os.environ.items())
                if name.upper() != "ELECTRON_RUN_AS_NODE"
            ]
            environment = ctypes.create_unicode_buffer("\0".join(entries) + "\0\0")
            flags = CREATE_UNICODE_ENVIRONMENT
        with self._restricted_token() as token:
            if not self._create_process(token, application, command, None, None, False, flags,
                                        environment, None, ctypes.byref(startup), ctypes.byref(process)):
                raise _win_error("CreateProcessAsUserW")
        self._close(process.hThread)
        self._close(process.hProcess)
        return process.dwProcessId


@cache
def _windows_activation() -> _WindowsActivation:
    return _WindowsActivation()


def _installed_codex_executable() -> Path:
    windows = Path(os.environ["SystemRoot"])
    powershell = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "Get-AppxPackage -Name OpenAI.Codex | Sort-Object Version -Descending | "
        "Select-Object -First 1 -ExpandProperty InstallLocation"
    )
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
            check=True, capture_output=True, text=True, encoding="utf-8", timeout=6,
            creationflags=CREATE_NO_WINDOW,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise OSError("查不到当前用户注册的 Codex 桌面包") from exc
    location = result.stdout.strip().lstrip("\ufeff")
    root = Path(location)
    executable = root / "app" / "ChatGPT.exe"
    if not root.is_absolute() or not executable.is_file():
        raise OSError("当前用户的 Codex 桌面包没有可用的 ChatGPT.exe")
    return executable


def launch_codex_desktop(arguments: list[str]) -> int:
    """Launch the installed desktop app with a Medium process token."""
    if os.name != "nt":
        raise OSError("Codex 桌面启动需要 Windows")
    api = _windows_activation()
    integrity = api.current_integrity()
    executable = str(_installed_codex_executable())
    if integrity == HIGH_RID:
        return api.start_medium_process(executable, arguments)
    if integrity == MEDIUM_RID:
        environment = os.environ.copy()
        environment.pop("ELECTRON_RUN_AS_NODE", None)
        return subprocess.Popen([executable, *arguments], env=environment).pid
    raise OSError("Codex 桌面启动需要当前交互用户的 Medium 或 High 令牌")


def activate_codex_uri(url: str) -> None:
    """Open a Codex URI while preserving the desktop process's privilege boundary."""
    if os.name != "nt":
        raise OSError("Codex 协议激活需要 Windows 桌面宿主")
    api = _windows_activation()
    integrity = api.current_integrity()
    if integrity < HIGH_RID:
        os.startfile(url)
        return
    if integrity != HIGH_RID:
        raise OSError("降权激活需要当前交互用户的 High 令牌")
    # On UAC-disabled / elevated hosts, direct MSIX execution with a restricted Medium
    # token avoids launching a mismatched High-integrity desktop instance.
    api.start_medium_process(str(_installed_codex_executable()), ["--single-argument", url])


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
                activate_codex_uri(url)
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
    activate_codex_uri(url)
    if not already_open:
        _spawn_cold_start_retry(url)


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="以 Medium 完整性启动已安装的 Codex 桌面")
    parser.add_argument("--proxy-server", metavar="URL", required=True, help="桌面使用的 Chromium 代理")
    args = parser.parse_args(argv)
    try:
        print(launch_codex_desktop([f"--proxy-server={args.proxy_server}"]))
        return 0
    except OSError as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
