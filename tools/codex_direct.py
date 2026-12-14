#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""codex_direct.py — Codex 一键直投：新建持久对话＋直投首条正文＋桌面打开同一条 ID，发前原子占位防重投。

协议
    官方 app-server stdio JSON-RPC：initialize → initialized → thread/start → thread/name/set
    → turn/start → turn/completed → thread/read(includeTurns) → rollout 核验。

占位（防重投）
    _state/codex_direct/dispatch.sqlite3，dispatch(message_id PK, digest, details)。
    发前 INSERT … ON CONFLICT DO NOTHING 原子占位；同号异文拒；重放只返回已有记录、零启动；
    unknown 只回查不重发。旧格式记录（稳定 digest 之前以包装正文做摘要）按编号回查走
    replay/status（不校验摘要）；以新稳定身份重发同号按同号异文拒（exit 6）属设计内，回查请用 replay/status。

令牌（Windows）
    worker 必须跑在 LUA Medium 非提权令牌（RID 8192、TokenIsElevated=0）下。
    顶层从 High/Medium 上下文被调时，用 CreateRestrictedToken(DISABLE_MAX_PRIVILEGE|LUA_TOKEN 0x4)
    ＋Admin deny-only＋DACL 授权＋Medium 重拉自己（_inner），以匹配常规桌面端完整性级别。
    桌面激活放在调用方上下文，走 codex_draft.activate_codex_uri 的降权路径。

边界
    首个回合由本工具临时 app-server 承载（--disable daemon_auto_start/plugins/remote_plugin/apps/memories）；
    桌面恢复该线后续回合使用桌面自带 app-server。
    模型/沙箱/审批/effort 取 ~/.codex/config.toml 默认（与桌面新窗一致），不硬编码。
    不自动重试已落盘回合。

退出码
    0 consumed｜5 已落盘未完成/超时/unknown｜2 环境｜6 拒（同号异文/受保护目录/空正文/回合前被拒）。
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import codex_draft  # noqa: E402
import codex_picker_adapter as codex  # noqa: E402
import paths  # noqa: E402
import reach_gpt  # noqa: E402
import receipt_tri  # noqa: E402

DWORD = wintypes.DWORD
PROFILE = Path(reach_gpt.CODEX_HOME).resolve()
LOGS_DB = PROFILE / "logs_2.sqlite"
JOURNAL: Path | None = None

LUA_TOKEN = 0x4
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_UNICODE_ENVIRONMENT = 0x00000400
MEDIUM_RID = 0x2000
HIGH_RID = 0x3000
TOKEN_ASSIGN_PRIMARY = 0x0001
TOKEN_DUPLICATE = 0x0002
TOKEN_ADJUST_DEFAULT = 0x0080
DEFAULT_IDLE_TIMEOUT = 600.0
DEFAULT_MAX_TURN_WALL = 7200.0
DEFAULT_ACCEPT_WAIT = 45.0
DEFAULT_TURN_TIMEOUT = DEFAULT_IDLE_TIMEOUT


def default_journal_path() -> Path:
    if JOURNAL is not None:
        return Path(JOURNAL)
    return paths.resolve("_state/codex_direct/dispatch.sqlite3", for_write=True)


def config_defaults() -> dict:
    data = {}
    try:
        with open(PROFILE / "config.toml", "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return {"model": data.get("model"), "effort": data.get("model_reasoning_effort"),
            "sandbox": data.get("sandbox_mode"), "approval": data.get("approval_policy")}


def open_journal(path=None):
    target = default_journal_path() if path is None else path
    if str(target) != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.execute("CREATE TABLE IF NOT EXISTS dispatch "
                 "(message_id TEXT PRIMARY KEY, digest TEXT NOT NULL, details TEXT NOT NULL)")
    return conn


def read_receipt(conn, message_id, digest):
    row = conn.execute("SELECT digest, details FROM dispatch WHERE message_id=?", (message_id,)).fetchone()
    if row is None:
        return None
    if row[0] != digest:
        raise ValueError("same message_id with different content")
    return json.loads(row[1])


def claim(conn, message_id, digest):
    entry = {"state": "unknown", "phase": "reserved", "messageId": message_id,
             "sha256": digest, "turnSubmissions": 0, "reservedAt": time.time()}
    with conn:
        inserted = conn.execute(
            "INSERT INTO dispatch VALUES (?, ?, ?) ON CONFLICT(message_id) DO NOTHING",
            (message_id, digest, json.dumps(entry, ensure_ascii=False))).rowcount
    if inserted:
        return entry, True
    return read_receipt(conn, message_id, digest), False


def update(conn, entry, **values):
    entry.update(values)
    with conn:
        conn.execute("UPDATE dispatch SET details=? WHERE message_id=?",
                     (json.dumps(entry, ensure_ascii=False), entry["messageId"]))


def _state_code(entry) -> int:
    st = entry.get("state")
    if st == "consumed":
        return 0
    if st == "refused":
        return 6
    return 5


def _win():
    return codex_draft._windows_activation()


def _current_token_state():
    win = _win()
    with win._current_token(codex_draft.TOKEN_QUERY) as token:
        rid = win._integrity(token)
        elevated = DWORD.from_buffer(win._token_buffer(token, 20)).value
    return rid, elevated


@contextmanager
def _lua_medium_token():
    win = _win()
    rights = TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | codex_draft.TOKEN_QUERY | TOKEN_ADJUST_DEFAULT
    with win._current_token(rights) as current, win._allocated_sid("S-1-5-32-544") as admin_sid:
        rid = win._integrity(current)
        if not (MEDIUM_RID <= rid <= HIGH_RID):
            raise OSError("需要当前交互用户的 Medium 或 High 令牌")
        restrict = codex_draft.SidAndAttributes(admin_sid, 0)
        token = wintypes.HANDLE()
        if not win._restrict_token(current, codex_draft.DISABLE_MAX_PRIVILEGE | LUA_TOKEN, 1,
                                   ctypes.byref(restrict), 0, None, 0, None, ctypes.byref(token)):
            raise codex_draft._win_error("CreateRestrictedToken(LUA)")
    try:
        win._grant_self_in_token_default_dacl(token)
        win._set_medium(token)
        if win._integrity(token) != MEDIUM_RID:
            raise OSError("生成的令牌完整性级别不是 Medium")
        yield token
    finally:
        win._close(token)


def _relaunch_inner(argv, wait_s):
    win = _win()
    exe = sys.executable
    cmdline = subprocess.list2cmdline([exe, str(Path(__file__).resolve()), *argv])
    startup = codex_draft.StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    startup.lpDesktop = r"WinSta0\Default"
    proc = codex_draft.ProcessInformation()
    cmdbuf = ctypes.create_unicode_buffer(cmdline)
    flags = CREATE_NO_WINDOW
    env = None
    if "ELECTRON_RUN_AS_NODE" in os.environ:
        entries = [f"{k}={v}" for k, v in sorted(os.environ.items()) if k.upper() != "ELECTRON_RUN_AS_NODE"]
        env = ctypes.create_unicode_buffer("\0".join(entries) + "\0\0")
        flags |= CREATE_UNICODE_ENVIRONMENT
    with _lua_medium_token() as token:
        if not win._create_process(token, exe, cmdbuf, None, None, False, flags, env, None,
                                   ctypes.byref(startup), ctypes.byref(proc)):
            raise codex_draft._win_error("CreateProcessAsUserW")
    win._close(proc.hThread)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.GetExitCodeProcess.restype = wintypes.BOOL
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(DWORD)]
    k.TerminateProcess.restype = wintypes.BOOL
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    try:
        state = k.WaitForSingleObject(proc.hProcess, int(wait_s * 1000))
        if state == 0:
            code = DWORD()
            if k.GetExitCodeProcess(proc.hProcess, ctypes.byref(code)):
                return int(code.value)
            return -1
        if state == 0x102:
            k.TerminateProcess(proc.hProcess, 1)
            return -2
        return -1
    finally:
        win._close(proc.hProcess)


def _launch_inner_detached(argv):
    """以 LUA Medium 非提权令牌启动脱钩后台 worker，不阻塞等待、不弹黑窗。"""
    exe = sys.executable
    script = str(Path(__file__).resolve())
    rid, elev = _current_token_state()
    if rid == MEDIUM_RID and elev == 0:
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        proc = subprocess.Popen(
            [exe, script, *argv],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
            creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
        )
        return int(proc.pid)
    win = _win()
    cmdline = subprocess.list2cmdline([exe, script, *argv])
    startup = codex_draft.StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    startup.lpDesktop = r"WinSta0\Default"
    proc = codex_draft.ProcessInformation()
    cmdbuf = ctypes.create_unicode_buffer(cmdline)
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    env = None
    if "ELECTRON_RUN_AS_NODE" in os.environ:
        entries = [f"{k}={v}" for k, v in sorted(os.environ.items()) if k.upper() != "ELECTRON_RUN_AS_NODE"]
        env = ctypes.create_unicode_buffer("\0".join(entries) + "\0\0")
        flags |= CREATE_UNICODE_ENVIRONMENT
    with _lua_medium_token() as token:
        if not win._create_process(token, exe, cmdbuf, None, None, False, flags, env, None,
                                   ctypes.byref(startup), ctypes.byref(proc)):
            raise codex_draft._win_error("CreateProcessAsUserW(detached)")
    pid = int(proc.dwProcessId)
    win._close(proc.hThread)
    win._close(proc.hProcess)
    return pid


class RpcRejection(Exception):
    def __init__(self, method, error):
        self.method = method
        self.code = error.get("code")
        super().__init__(f"{method} rejected: {self.code} {error.get('message', '')}")


class IdleTimeoutError(TimeoutError):
    """app-server 连续超过 idle_timeout 零事件时抛出；上游应先查 rollout 日志确认状态，勿盲目重投。"""


class AppServer:
    def __init__(self, work):
        command = [reach_gpt.find_codex(), "app-server", "--listen", "stdio://",
                   "--disable", "daemon_auto_start", "--disable", "plugins",
                   "--disable", "remote_plugin", "--disable", "apps",
                   "--disable", "memories", "-c", "analytics.enabled=false"]
        self.child = subprocess.Popen(
            command, cwd=str(work), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
            creationflags=CREATE_NO_WINDOW)
        self.events = queue.Queue()
        self.request_id = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.child.stdout:
                self.events.put(json.loads(line))
        except (ValueError, OSError) as exc:
            self.events.put(RuntimeError(f"app-server output error: {exc}"))
        finally:
            self.events.put(EOFError("app-server stdout closed"))

    def _write(self, value):
        self.child.stdin.write(json.dumps(value, ensure_ascii=False) + "\n")
        self.child.stdin.flush()

    def _wait(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                item = self.events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if isinstance(item, Exception):
                raise item
            if predicate(item):
                return item
        raise TimeoutError("timed out waiting for app-server")

    def request(self, method, params, timeout=12):
        self.request_id += 1
        rid = self.request_id
        self._write({"id": rid, "method": method, "params": params})
        resp = self._wait(lambda it: it.get("id") == rid and ("result" in it or "error" in it), timeout)
        if "error" in resp:
            raise RpcRejection(method, resp["error"])
        return resp["result"]

    def initialize(self):
        self.request("initialize", {"clientInfo": {
            "name": "kit_codex_direct", "title": "Codex Direct Send", "version": "1.0.0"}}, timeout=25)
        self._write({"method": "initialized"})

    def completed(self, thread_id, turn_id, idle_timeout=DEFAULT_IDLE_TIMEOUT,
                  max_wall=DEFAULT_MAX_TURN_WALL, on_event=None):
        """等待 turn/completed：采用无事件空闲心跳超时（有事件即刷新，长线任务不腰斩）＋超长防僵尸硬顶。"""
        started = time.monotonic()
        last_event = started
        last_beat = started
        event_count = 0
        while True:
            now = time.monotonic()
            rem_idle = idle_timeout - (now - last_event)
            rem_wall = max_wall - (now - started)
            if rem_idle <= 0:
                raise IdleTimeoutError(
                    f"idle_timeout: 连续 {int(idle_timeout)}s 零事件（此前已收 {event_count} 条事件）；"
                    "请先查看对方会话 rollout 日志确认状态，勿盲目重投"
                )
            if rem_wall <= 0:
                raise TimeoutError(
                    f"max_wall: 超过防僵尸硬上限 {int(max_wall)}s（已收 {event_count} 条事件）；"
                    "请查看对方 rollout 日志确认状态"
                )
            wait_slice = max(0.01, min(rem_idle, rem_wall, 1.0))
            try:
                item = self.events.get(timeout=wait_slice)
            except queue.Empty:
                continue
            if isinstance(item, Exception):
                raise item
            now = time.monotonic()
            last_event = now
            event_count += 1
            if (item.get("method") == "turn/completed"
                    and item.get("params", {}).get("threadId") == thread_id
                    and item["params"].get("turn", {}).get("id") == turn_id):
                if on_event is not None:
                    try:
                        on_event(event_count, "turn/completed")
                    except Exception:
                        pass
                return item["params"]["turn"]
            if on_event is not None and (now - last_beat) >= 15.0:
                last_beat = now
                try:
                    on_event(event_count, str(item.get("method") or ""))
                except Exception:
                    pass

    def close(self):
        try:
            self.child.stdin.close()
        except OSError:
            pass
        try:
            return self.child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.child.terminate()
            return self.child.wait(timeout=5)


def verify_rollout(thread, thread_id, body):
    path = Path(thread["path"]).resolve(strict=True)
    if thread["id"] != thread_id or not path.is_relative_to(PROFILE / "sessions"):
        raise ValueError("rollout 与新建本地 thread 不符")
    user_text, assistant_text = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        payload = row.get("payload", {})
        if row.get("type") != "response_item" or payload.get("type") != "message":
            continue
        target = {"user": user_text, "assistant": assistant_text}.get(payload.get("role"))
        if target is not None:
            target.extend(b["text"] for b in payload.get("content", []) if "text" in b)
    nonempty_reply = [t for t in assistant_text if t.strip()]
    if user_text.count(body) != 1 or not nonempty_reply:
        raise ValueError("rollout 未同时验证到原文一次与非空新回复")
    head = nonempty_reply[0][:200]
    return str(path), len(nonempty_reply), head


def _worker_send(message_id, body, work, title, idle_timeout, digest, attempt="",
                 max_wall=DEFAULT_MAX_TURN_WALL, open_desktop_after=False):
    # 占位已由调用方 send_once 在写中转文件前原子完成；worker 只读取已占位条目并执行，不再 claim。
    conn = open_journal()
    try:
        try:
            entry = read_receipt(conn, message_id, digest)
        except ValueError:
            return 6, {"state": "refused", "phase": "digest_mismatch", "messageId": message_id,
                       "error": "same message_id with different content（旧格式记录请按编号走 replay/status 回查）"}
        if entry is None:
            return 2, {"state": "unknown", "phase": "not_reserved", "messageId": message_id,
                       "error": "调用方未占位"}
        if entry.get("phase") != "reserved" or entry.get("turnSubmissions", 0) > 0:
            entry["replayed"] = True
            return _state_code(entry), entry
        entry["replayed"] = False
        if attempt:
            update(conn, entry, attemptId=attempt)
        server = None
        try:
            if not (PROFILE / "sessions").is_dir():
                raise RuntimeError("未找到本机 Codex profile 的 sessions 目录")
            rid, elev = _current_token_state()
            if rid != MEDIUM_RID or elev != 0:
                raise RuntimeError(f"worker 需 LUA Medium 非提权令牌（现 rid={rid} elev={elev}）")
            update(conn, entry, integrityRid=rid, tokenIsElevated=elev)
            defaults = config_defaults()
            server = AppServer(work)
            update(conn, entry, phase="initializing", backendPid=server.child.pid)
            server.initialize()
            params = {"cwd": str(work), "ephemeral": False}
            if defaults["approval"]:
                params["approvalPolicy"] = defaults["approval"]
            if defaults["sandbox"]:
                params["sandbox"] = defaults["sandbox"]
            if defaults["model"]:
                params["model"] = defaults["model"]
            update(conn, entry, creationStarted=True)
            thread = server.request("thread/start", params)["thread"]
            tid = thread["id"]
            update(conn, entry, phase="thread_created", threadId=tid)
            if title:
                server.request("thread/name/set", {"threadId": tid, "name": title})
            update(conn, entry, phase="submitting", turnSubmissions=1)
            turn_params = {"threadId": tid, "input": [{"type": "text", "text": body}]}
            if defaults["effort"]:
                turn_params["effort"] = defaults["effort"]
            turn = server.request("turn/start", turn_params, timeout=25)["turn"]
            turn_id = turn["id"]
            now_ts = time.time()
            update(conn, entry, phase="accepted", state="queued", turnId=turn_id,
                   acceptedAt=now_ts, lastEventAt=now_ts, eventCount=0,
                   idleTimeout=idle_timeout, maxWall=max_wall)

            def _on_event(cnt, method):
                update(conn, entry, lastEventAt=time.time(), eventCount=cnt, lastEventMethod=method[:80])

            completion = server.completed(tid, turn_id, idle_timeout=idle_timeout,
                                          max_wall=max_wall, on_event=_on_event)
            update(conn, entry, turnStatus=completion.get("status"))
            if completion.get("status") != "completed":
                update(conn, entry, phase="turn_failed", state="queued",
                       error=str(completion.get("error", "no model reply"))[:250])
                return 5, entry
            stored = server.request("thread/read", {"threadId": tid, "includeTurns": True})["thread"]
            path, reply_count, head = verify_rollout(stored, tid, body)
            update(conn, entry, state="consumed", phase="verified", rollout=path,
                   replyCount=reply_count, replyHead=head)
            return 0, entry
        except RpcRejection as exc:
            update(conn, entry, phase="app_server_rejected",
                   state="refused" if not entry.get("turnId") else "queued", error=str(exc)[:250])
            return (6 if not entry.get("creationStarted") else 5), entry
        except IdleTimeoutError as exc:
            update(conn, entry, phase="idle_timeout",
                   state="queued" if entry.get("turnId") else "unknown",
                   error=str(exc)[:250],
                   hint="连续零事件判定疑似卡死：请先查看对方 rollout 日志确认状态，勿盲目重投")
            return 5, entry
        except Exception as exc:
            update(conn, entry, phase="error", error=f"{type(exc).__name__}: {exc}"[:250])
            return (5 if (entry.get("threadId") or entry.get("creationStarted")) else 2), entry
        finally:
            if server is not None:
                try:
                    update(conn, entry, backendExit=server.close())
                except Exception as exc:
                    update(conn, entry, closeError=f"{type(exc).__name__}: {exc}"[:250])
            update(conn, entry, finishedAt=time.time())
            tid_done = entry.get("threadId")
            if open_desktop_after and tid_done and entry.get("backendExit") is not None:
                try:
                    _open_desktop(tid_done, entry, message_id, digest)
                except Exception:
                    pass
    finally:
        conn.close()


def _worker_smoke(work):
    server = None
    try:
        rid, elev = _current_token_state()
        if rid != MEDIUM_RID or elev != 0:
            raise RuntimeError(f"smoke 需 LUA Medium 非提权令牌（现 rid={rid} elev={elev}）")
        server = AppServer(work)
        server.initialize()
        defaults = config_defaults()
        params = {"cwd": str(work), "ephemeral": True}
        if defaults["approval"]:
            params["approvalPolicy"] = defaults["approval"]
        if defaults["sandbox"]:
            params["sandbox"] = defaults["sandbox"]
        if defaults["model"]:
            params["model"] = defaults["model"]
        thread = server.request("thread/start", params)["thread"]
        tid = thread["id"]
        stored = server.request("thread/read", {"threadId": tid, "includeTurns": False})["thread"]
        return 0, {"ok": True, "ephemeralThreadId": tid, "readBackId": stored["id"],
                   "config": defaults, "integrityRid": rid, "tokenIsElevated": elev,
                   "note": "ephemeral thread/start+read 通，未起 turn、零订阅额度"}
    except Exception as exc:
        return 2, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        if server is not None:
            try:
                server.close()
            except Exception:
                pass


def _desktop_log_baseline():
    try:
        conn = sqlite3.connect(f"file:{LOGS_DB}?mode=ro", uri=True)
        n = conn.execute("SELECT MAX(id) FROM logs").fetchone()[0] or 0
        conn.close()
        return int(n)
    except sqlite3.Error:
        return 0


def _desktop_app_server_pids():
    """实时解析当前桌面 app-server 的 pid 集合：codex.exe 且 cmdline 含 app-server、
    父链含 ChatGPT.exe（桌面 UI）。临时后端（父 python）/exec-server/非桌面进程不算。
    跨冷启动每次重新解析，不硬编码 pid。psutil 缺失时返回空集（桌面证据从严判未确证）。"""
    try:
        import psutil
    except ImportError:
        return set()
    procs = {}
    try:
        for p in psutil.process_iter(['pid', 'name', 'ppid', 'cmdline']):
            procs[p.pid] = p.info
    except Exception:
        return set()
    chatgpt = {pid for pid, i in procs.items() if (i.get('name') or '').lower() == 'chatgpt.exe'}
    def desktop_owned(pid):
        seen = set()
        cur = pid
        depth = 0
        while cur and cur not in seen and depth < 16:
            seen.add(cur)
            if cur in chatgpt:
                return True
            i = procs.get(cur)
            if not i:
                return False
            cur = i.get('ppid')
            depth += 1
        return False
    out = set()
    for pid, i in procs.items():
        if (i.get('name') or '').lower() != 'codex.exe':
            continue
        cl = ' '.join(i.get('cmdline') or [])
        if 'app-server' in cl and desktop_owned(pid):
            out.add(pid)
    return out


def _uuid_pid(process_uuid):
    # logs.process_uuid 形如 "pid:<pid>:<uuid>" → 取 int pid；解析不出返回 None。
    try:
        parts = str(process_uuid).split(':')
        if parts[0] == 'pid':
            return int(parts[1])
    except (ValueError, IndexError):
        pass
    return None


def _desktop_log_resume(tid, baseline, timeout=12.0):
    # 只认当前桌面 app-server（ChatGPT.exe 后裔的 codex.exe app-server）在 UI connection 0
    # 上对同 ID 的 thread/resume 响应，排除临时后端/非桌面进程伪造的行。
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        desktop_pids = _desktop_app_server_pids()
        try:
            conn = sqlite3.connect(f"file:{LOGS_DB}?mode=ro", uri=True)
            rows = conn.execute(
                "SELECT id, process_uuid FROM logs WHERE id>? AND thread_id=? "
                "AND target LIKE '%thread_lifecycle%' "
                "AND feedback_log_body LIKE '%thread resume response%' "
                "AND feedback_log_body LIKE '%ConnectionId(0)%' ORDER BY id",
                (baseline, tid)).fetchall()
            conn.close()
            good = [r for r in rows if desktop_pids and _uuid_pid(r[1]) in desktop_pids]
            if good:
                return [r[0] for r in good], good[0][1], True
        except sqlite3.Error:
            pass
        time.sleep(0.5)
    return [], None, False


def _open_desktop(tid, entry, message_id, digest):
    url = f"codex://threads/{tid}"
    activated = foreground = False
    logids, server_uuid, resume_verified = [], None, False
    baseline = _desktop_log_baseline()
    try:
        codex_draft.activate_codex_uri(url)
        activated = True
    except OSError as exc:
        entry["desktopError"] = f"{type(exc).__name__}: {exc}"[:200]
    if activated:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if codex_draft._has_visible_codex_window():
                foreground = True
                break
            time.sleep(0.4)
        logids, server_uuid, resume_verified = _desktop_log_resume(tid, baseline)
    # 桌面打开＝激活成功且桌面 app-server 确证同 ID resume；前台可见只是必要非充分。
    entry.update(desktopRequestedAt=time.time(), desktopUri=url, desktopActivated=activated,
                 desktopResumeVerified=resume_verified, desktopForeground=foreground,
                 desktopLogIds=logids, desktopServerUuid=server_uuid,
                 desktopOpened=activated and resume_verified)
    try:
        conn = open_journal()
        try:
            cur = read_receipt(conn, message_id, digest)
            if cur is not None:
                for key in ("desktopRequestedAt", "desktopUri", "desktopActivated", "desktopResumeVerified",
                            "desktopOpened", "desktopForeground", "desktopLogIds", "desktopServerUuid", "desktopError"):
                    if key in entry:
                        cur[key] = entry[key]
                with conn:
                    conn.execute("UPDATE dispatch SET details=? WHERE message_id=?",
                                 (json.dumps(cur, ensure_ascii=False), message_id))
        finally:
            conn.close()
    except (OSError, ValueError, sqlite3.Error):
        pass


def _report_receipt(entry, tid):
    st = entry.get("state")
    # consumed 仅在 verified＋原文一次＋新回复双证时成立；取得 threadId 不等于正文已进会话。
    if st == "consumed" and entry.get("phase") == "verified" and entry.get("replyCount", 0) >= 1:
        facts = dict(accepted=True, landed=True, reply=True, reason="rollout 原文＋新回复双证")
    elif st == "refused":
        facts = dict(error=entry.get("phase", "refused"), reason=entry.get("error", ""))
    elif st == "queued":
        # 已受理但无进入会话双证（含 turn_failed）：landed=False，judge 判 queued，绝不升 consumed。
        facts = dict(accepted=True, landed=False, reason=entry.get("phase", ""))
    else:
        facts = dict(timeout=True, reason=entry.get("phase", "unknown"))
    try:
        receipt_tri.report("codex", tid or "", **facts)
    except Exception:
        pass


def send_once(message_id, body, cwd, *, title="", open_desktop=True, dry_run=False,
              turn_timeout=None, idle_timeout=DEFAULT_IDLE_TIMEOUT,
              max_wall=DEFAULT_MAX_TURN_WALL, wait_for_completion=True,
              accept_timeout=DEFAULT_ACCEPT_WAIT, digest=None):
    if turn_timeout is not None:
        idle_timeout = float(turn_timeout)
    if os.name != "nt":
        return 2, {"state": "unknown", "phase": "not_windows", "error": "Codex 直投需要 Windows 桌面宿主"}
    work = Path(cwd).expanduser().resolve()
    if not work.is_dir():
        return 2, {"state": "refused", "phase": "bad_cwd", "error": f"目录不存在：{work}"}
    if not codex.default_workspace_allowed((reach_gpt.LOCAL_HOST_ID, ""), str(work)):
        return 6, {"state": "refused", "phase": "protected_cwd", "error": "禁止在受保护目录新建协作窗口"}
    title = " ".join(str(title or "").split())[:60]
    if digest is None:
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if dry_run:
        return 0, {"dryRun": True, "messageId": message_id, "sha256": digest, "cwd": str(work),
                   "title": title, "config": config_defaults(),
                   "idleTimeout": idle_timeout, "maxWall": max_wall,
                   "waitForCompletion": bool(wait_for_completion),
                   "plan": "caller claim→isolated transit→LUA worker(idle-heartbeat)→initialize→thread/start→name/set→turn/start→(detached queue returns on accepted | sync waits idle-heartbeat)→verify rollout→desktop open same ID"}
    if not body.strip():
        return 6, {"state": "refused", "phase": "empty_body", "error": "正文为空"}
    attempt = uuid4().hex[:8]
    conn = open_journal()
    try:
        try:
            entry, fresh = claim(conn, message_id, digest)
        except ValueError:
            return 6, {"state": "refused", "phase": "digest_mismatch", "messageId": message_id,
                       "error": "same message_id with different content（旧格式记录请按编号走 replay/status 回查）"}
        if not fresh:
            entry["replayed"] = True
            return _state_code(entry), entry
        update(conn, entry, attemptId=attempt, detached=not wait_for_completion,
               idleTimeout=idle_timeout, maxWall=max_wall)
    finally:
        conn.close()
    safe = hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:16]
    rf = paths.resolve(f"_local/tmp/codex_direct_result_{safe}_{attempt}.json", for_write=True)
    bf = paths.resolve(f"_local/tmp/codex_direct_body_{safe}_{attempt}.txt", for_write=True)
    rf.parent.mkdir(parents=True, exist_ok=True)
    bf.write_text(body, encoding="utf-8", newline="\n")
    argv = ["_inner", "--message-id", message_id, "--body-file", str(bf), "--cwd", str(work),
            "--title", title, "--result-file", str(rf),
            "--idle-timeout", str(idle_timeout), "--max-wall", str(max_wall),
            "--digest", digest, "--attempt", attempt]
    if not wait_for_completion and open_desktop:
        argv.append("--open-desktop")
    try:
        if not wait_for_completion:
            worker_pid = _launch_inner_detached(argv)
            deadline = time.monotonic() + accept_timeout
            ready_phases = {"accepted", "verified", "turn_failed", "app_server_rejected", "idle_timeout", "error"}
            entry = None
            while time.monotonic() < deadline:
                conn = open_journal()
                try:
                    entry = read_receipt(conn, message_id, digest)
                except ValueError:
                    entry = None
                finally:
                    conn.close()
                if entry is not None and entry.get("phase") in ready_phases:
                    break
                time.sleep(0.25)
            if entry is None:
                entry = {"state": "unknown", "phase": "detached_no_result", "messageId": message_id, "workerPid": worker_pid}
                code = 5
            else:
                entry["workerPid"] = worker_pid
                entry["detached"] = True
                ph = entry.get("phase")
                if ph == "verified" and entry.get("state") == "consumed":
                    code = 0
                elif ph == "accepted" and entry.get("state") == "queued" and entry.get("threadId"):
                    code = 0
                elif entry.get("state") == "refused":
                    code = 6
                else:
                    code = 5
            tid = entry.get("threadId")
            _report_receipt(entry, tid)
            return code, entry

        rid, elev = _current_token_state()
        if rid == MEDIUM_RID and elev == 0:
            code, entry = _worker_send(message_id, body, work, title, idle_timeout, digest, attempt, max_wall=max_wall)
            rf.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        else:
            code = _relaunch_inner(argv, max_wall + 60)
            # 以占位库为权威：先查当前占位（校验编号＋摘要），再采用匹配本次尝试的结果；
            # 不采信可能过期/错号的中转结果文件。
            conn = open_journal()
            try:
                entry = read_receipt(conn, message_id, digest)
            except ValueError:
                entry = None
            finally:
                conn.close()
            if entry is None:
                entry = {"state": "unknown", "phase": "relaunch_no_result", "messageId": message_id}
                code = 5
            # 尝试身份不符＝采信了别次尝试的回执；直接未知、剥离其 threadId、无桌面/成功副作用，
            # 同时把占位库该行失效（state=unknown、剥 threadId），防止旧行在重放/回查时误报成功。
            elif entry.get("attemptId") not in (None, attempt):
                bad_attempt = entry.get("attemptId")
                entry = {"state": "unknown", "phase": "attempt_mismatch", "messageId": message_id,
                         "mismatchAttemptId": bad_attempt}
                code = 5
                conn = open_journal()
                try:
                    row = conn.execute("SELECT digest, details FROM dispatch WHERE message_id=?",
                                       (message_id,)).fetchone()
                    if row is not None and row[0] == digest:
                        cur = json.loads(row[1])
                        cur.update(state="unknown", phase="attempt_mismatch", mismatchAttemptId=bad_attempt)
                        cur.pop("threadId", None)
                        update(conn, cur)
                finally:
                    conn.close()
            # 等待失败(-1)/超时(-2)未确认子进程退出＝未知，按编号回查；绝不回退草稿。
            if code in (-1, -2):
                entry = {**entry, "state": "unknown", "phase": "relaunch_timeout" if code == -2 else "relaunch_wait_failed"}
                code = 5
    except OSError as exc:
        return 2, {"state": "unknown", "phase": "lua_launch_failed", "messageId": message_id,
                   "error": f"{type(exc).__name__}: {exc}"[:250]}
    tid = entry.get("threadId")
    # 只有新投递（非重放）、拿到 threadId、且临时后端已确认退出（backendExit 在案）才自动开桌面；
    # 重放/重拉超时未退场不激活，避免临时后端与桌面争用同 ID。送达与桌面打开分别报告。
    if open_desktop and tid and not entry.get("replayed") and entry.get("backendExit") is not None:
        _open_desktop(tid, entry, message_id, digest)
    _report_receipt(entry, tid)
    return code, entry


def smoke(cwd):
    if os.name != "nt":
        return 2, {"ok": False, "error": "需要 Windows"}
    work = Path(cwd).expanduser().resolve()
    rid, elev = _current_token_state()
    if rid == MEDIUM_RID and elev == 0:
        return _worker_smoke(work)
    safe = hashlib.sha256(f"smoke-{time.time()}".encode()).hexdigest()[:16]
    rf = paths.resolve(f"_local/tmp/codex_direct_smoke_{safe}.json", for_write=True)
    rf.parent.mkdir(parents=True, exist_ok=True)
    argv = ["_inner_smoke", "--cwd", str(work), "--result-file", str(rf)]
    try:
        code = _relaunch_inner(argv, 90)
    except OSError as exc:
        return 2, {"ok": False, "error": f"LUA 重拉失败：{exc}"[:250]}
    if rf.exists():
        info = json.loads(rf.read_text(encoding="utf-8"))
        return (0 if info.get("ok") else 2), info
    return 2, {"ok": False, "error": f"smoke worker 无结果（exit={code}）"}


def self_check():
    conn = open_journal(":memory:")
    try:
        mid = "self-check-msg"
        e1, f1 = claim(conn, mid, "digestA")
        e2, f2 = claim(conn, mid, "digestA")
        assert f1 and not f2 and e1 == e2
        assert e2["state"] == "unknown" and e2["turnSubmissions"] == 0
        try:
            claim(conn, mid, "digestB")
            raise AssertionError("同号异文被接受")
        except ValueError:
            pass
        update(conn, e1, state="consumed", threadId="mock", turnSubmissions=1)
        e3, f3 = claim(conn, mid, "digestA")
        assert not f3 and e3["turnSubmissions"] == 1 and e3["state"] == "consumed"
    finally:
        conn.close()
    print("占位/重放/同号异文/完成重放：通过")
    defaults = config_defaults()
    assert defaults["model"] and defaults["sandbox"] and defaults["approval"], f"config 默认缺失：{defaults}"
    print(f"config 默认：{defaults}")
    if os.name == "nt":
        rid0, elev0 = _current_token_state()
        win = _win()
        with _lua_medium_token() as token:
            rid = win._integrity(token)
            elev = DWORD.from_buffer(win._token_buffer(token, 20)).value
        assert rid == MEDIUM_RID and elev == 0, f"LUA 令牌不符 rid={rid} elev={elev}"
        print(f"LUA 令牌创建：RID={rid} TokenIsElevated={elev}（当前上下文 rid={rid0} elev={elev0}）")
    print("self-check 全部通过")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Codex 一键直投（新建持久对话＋首条＋桌面同ID＋原子占位）")
    sub = p.add_subparsers(dest="action", required=True)
    s = sub.add_parser("send")
    s.add_argument("--message-id", required=True)
    s.add_argument("--file")
    s.add_argument("--text")
    s.add_argument("--cwd", required=True)
    s.add_argument("--title", default="")
    s.add_argument("--no-desktop", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    s.add_argument("--max-wall", type=float, default=DEFAULT_MAX_TURN_WALL)
    s.add_argument("--turn-timeout", type=float, default=None, help="旧参数别名，等同于 --idle-timeout")
    s.add_argument("--detach", action="store_true", help="受理即返、脱钩后台护送（对应 queue 模式）")
    s.add_argument("--result-file")
    i = sub.add_parser("_inner")
    i.add_argument("--message-id", required=True)
    i.add_argument("--body-file", required=True)
    i.add_argument("--cwd", required=True)
    i.add_argument("--title", default="")
    i.add_argument("--result-file", required=True)
    i.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    i.add_argument("--max-wall", type=float, default=DEFAULT_MAX_TURN_WALL)
    i.add_argument("--turn-timeout", type=float, default=None)
    i.add_argument("--open-desktop", action="store_true")
    i.add_argument("--digest", required=True)
    i.add_argument("--attempt", default="")
    sm = sub.add_parser("smoke")
    sm.add_argument("--cwd", default=".")
    isk = sub.add_parser("_inner_smoke")
    isk.add_argument("--cwd", required=True)
    isk.add_argument("--result-file", required=True)
    r = sub.add_parser("replay")
    r.add_argument("--message-id", required=True)
    r.add_argument("--result-file")
    st = sub.add_parser("status")
    st.add_argument("--message-id", required=True)
    sub.add_parser("self-check")
    args = p.parse_args(argv)

    if args.action == "self-check":
        return self_check()
    if args.action == "_inner":
        body = Path(args.body_file).read_text(encoding="utf-8")
        eff_idle = args.turn_timeout if args.turn_timeout is not None else args.idle_timeout
        code, entry = _worker_send(
            args.message_id, body, Path(args.cwd).resolve(), args.title,
            eff_idle, args.digest, args.attempt,
            max_wall=args.max_wall, open_desktop_after=bool(args.open_desktop),
        )
        Path(args.result_file).write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(entry, ensure_ascii=False))
        return code
    if args.action == "_inner_smoke":
        code, info = _worker_smoke(Path(args.cwd).resolve())
        Path(args.result_file).write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(info, ensure_ascii=False))
        return code
    if args.action == "smoke":
        code, info = smoke(args.cwd)
        print(json.dumps(info, ensure_ascii=False))
        return code
    if args.action == "send":
        body = Path(args.file).read_text(encoding="utf-8-sig") if args.file else (args.text or "")
        code, entry = send_once(args.message_id, body, args.cwd, title=args.title,
                                open_desktop=not args.no_desktop, dry_run=args.dry_run,
                                turn_timeout=args.turn_timeout, idle_timeout=args.idle_timeout,
                                max_wall=args.max_wall, wait_for_completion=not args.detach)
        if args.result_file:
            Path(args.result_file).write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(entry, ensure_ascii=False))
        return code
    if args.action in ("replay", "status"):
        conn = open_journal()
        try:
            row = conn.execute("SELECT details FROM dispatch WHERE message_id=?", (args.message_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            print(json.dumps({"state": "unknown", "phase": "not_reserved", "messageId": args.message_id}, ensure_ascii=False))
            return 5 if args.action == "replay" else 0
        entry = json.loads(row[0])
        entry["replayed"] = True
        if args.action == "replay" and args.result_file:
            Path(args.result_file).write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(entry, ensure_ascii=False))
        return _state_code(entry) if args.action == "replay" else 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
