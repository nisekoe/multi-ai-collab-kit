#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web AI 浏览器桥接 —— 本机队列服务端（纯 Python 标准库，零第三方依赖）。

仅监听 127.0.0.1（Windows 下 127.0.0.1 可在主桌面与第二 RDP 账户桌面间安全共享，不暴露局域网）。
配合 extensions/web-ai-bridge/ MV3 扩展，实现：
1. 强制跳新对话（new_chat=true）并可选自检页面模式/模型/MCP 芯片，不达标直接拒发不降级；
2. task_id <-> 永久对话网址自动绑定（sessions.json）；
3. 严格防盲投硬门：无 conversation_url、未命中 task_id 绑定且未声明 new_chat=true 时返回 HTTP 400 target_required；
4. 支持扩展在线状态/版本号上报、只读 DOM 探针（inspect）与远程热重载（reload）。

用法：
    python tools/browser_bridge_server.py
    python tools/browser_bridge_server.py --port 8796 --state-dir ./my-hub/_state/browser_bridge
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import browser_transcript_store as BTS  # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8796
DEFAULT_NEW_CHAT_URL = "https://gemini.google.com/app"
DEFAULT_LEASE_TIMEOUT_SEC = 90
CONV_URL_RE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([a-zA-Z0-9_-]+)")
PLACEHOLDER_TOKENS = frozenset({
    "replace-with-random-secret",
    "replace-with-your-token",
    "changeme",
    "change-me",
    "your-token",
    "your-secret-token",
    "example-token",
    "secret",
    "token",
})


def is_placeholder_token(token: str) -> bool:
    low = (token or "").strip().lower()
    if not low:
        return True
    if low in PLACEHOLDER_TOKENS:
        return True
    return low.startswith("replace-with-") or low.startswith("your-")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def extract_conv_id(url: str) -> str:
    m = CONV_URL_RE.search(url or "")
    return m.group(1) if m else ""


def canonical_conv_url(url: str) -> str:
    cid = extract_conv_id(url)
    return f"https://gemini.google.com/app/{cid}" if cid else ""


def load_bridge_config(config_path: Path | None = None) -> dict:
    cfg = {
        "host": DEFAULT_HOST,
        "port": DEFAULT_PORT,
        "new_chat_url": DEFAULT_NEW_CHAT_URL,
        "default_new_chat_mode": "",
        "default_new_chat_model": "",
        "default_mention_prefix": "",
        "default_mention_query": "",
        "default_mention_match": "",
        "lease_timeout_sec": DEFAULT_LEASE_TIMEOUT_SEC,
    }
    candidates: list[Path] = []
    if config_path is not None:
        candidates.append(config_path)
    env_cfg = os.environ.get("BROWSER_BRIDGE_CONFIG", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser())
    try:
        import paths  # noqa: E402
        root, _, _ = paths.resolve_root()
        candidates.append(root / "_state" / "browser-bridge.json")
    except Exception:
        pass

    for p in candidates:
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
                break
            except Exception:
                pass

    env_port = os.environ.get("BROWSER_BRIDGE_PORT", "").strip()
    if env_port.isdigit():
        cfg["port"] = int(env_port)
    return cfg


def resolve_default_state_dir() -> Path:
    env = os.environ.get("BROWSER_BRIDGE_STATE_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    try:
        import paths  # noqa: E402
        root, _, _ = paths.resolve_root()
        return root / "_state" / "browser_bridge"
    except Exception:
        pass
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / ".multi-ai-collab-kit" / "browser_bridge"
    return base.resolve()


class BridgeStore:
    """线程安全的本地文件队列、task_id 会话台账与 1:1 实时留档存储。"""

    def __init__(self, state_dir: Path, config: dict):
        self.state_dir = Path(state_dir).resolve()
        self.config = dict(config)
        self.queue_dir = self.state_dir / "queue"
        self.pending_dir = self.queue_dir / "pending"
        self.processing_dir = self.queue_dir / "processing"
        self.done_dir = self.queue_dir / "done"
        self.failed_dir = self.queue_dir / "failed"
        self.sessions_file = self.state_dir / "sessions.json"
        raw_tdir = str(
            self.config.get("transcripts_dir")
            or os.environ.get("BROWSER_BRIDGE_TRANSCRIPTS_DIR")
            or ""
        ).strip()
        self.transcripts_dir = Path(raw_tdir).expanduser().resolve() if raw_tdir else (self.state_dir / "transcripts")
        self.lock = threading.Lock()
        self.extension_state = {
            "version": "",
            "last_poll_at": "",
            "last_poll_ts": 0.0,
            "last_transcript_at": "",
            "last_transcript_conv_id": "",
        }
        for d in (self.pending_dir, self.processing_dir, self.done_dir, self.failed_dir):
            d.mkdir(parents=True, exist_ok=True)

    def load_sessions(self) -> dict:
        if not self.sessions_file.exists():
            return {"tasks": {}, "recent": []}
        try:
            data = json.loads(self.sessions_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("tasks", {})
                data.setdefault("recent", [])
                return data
        except Exception:
            pass
        return {"tasks": {}, "recent": []}

    def save_sessions(self, data: dict) -> None:
        tmp = self.sessions_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        tmp.replace(self.sessions_file)

    def record_session(self, task_id: str, current_url: str, sender: str = "") -> str:
        canon = canonical_conv_url(current_url)
        if not canon:
            return ""
        cid = extract_conv_id(canon)
        sessions = self.load_sessions()
        entry = {
            "conv_id": cid,
            "conversation_url": canon,
            "task_id": task_id,
            "sender": sender,
            "updated_at": now_iso(),
        }
        if task_id:
            sessions["tasks"][task_id] = entry
        recent = [r for r in sessions.get("recent", []) if r.get("conv_id") != cid]
        recent.insert(0, entry)
        sessions["recent"] = recent[:50]
        self.save_sessions(sessions)
        return canon

    def find_message(self, msg_id: str) -> dict | None:
        if not msg_id or "/" in msg_id or "\\" in msg_id or ".." in msg_id:
            return None
        for d in (self.done_dir, self.processing_dir, self.pending_dir, self.failed_dir):
            p = d / f"{msg_id}.json"
            if p.exists():
                try:
                    return json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    return None
        return None

    def reap_stale_processing(self) -> None:
        now = time.time()
        timeout_sec = float(self.config.get("lease_timeout_sec") or DEFAULT_LEASE_TIMEOUT_SEC)
        for p in self.processing_dir.glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                leased_at = float(data.get("leased_at", 0))
                if now - leased_at > timeout_sec:
                    action = str(data.get("action") or "send").strip().lower()
                    attempts = int(data.get("attempts", 1))
                    # 写操作 send 绝不在租约超时后自动重新入队，防止扩展已点击发送仅丢 /ack 导致重复投递
                    if action == "send":
                        data["status"] = "unknown"
                        data["error"] = "lease_timeout_ack_unknown_do_not_retry"
                        data["finished_at"] = now_iso()
                        (self.failed_dir / p.name).write_text(
                            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                        )
                    elif attempts >= 3:
                        data["status"] = "failed"
                        data["error"] = "lease_timeout_max_retries"
                        data["finished_at"] = now_iso()
                        (self.failed_dir / p.name).write_text(
                            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                        )
                    else:
                        data["status"] = "pending"
                        (self.pending_dir / p.name).write_text(
                            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                        )
                    p.unlink(missing_ok=True)
            except Exception:
                pass

    def health(self, port: int) -> dict:
        sessions = self.load_sessions()
        last_ts = float(self.extension_state.get("last_poll_ts") or 0.0)
        t_info = BTS.list_transcripts(self.transcripts_dir, limit=1)
        return {
            "ok": True,
            "service": "web_ai_browser_bridge",
            "port": port,
            "pending": len(list(self.pending_dir.glob("*.json"))),
            "processing": len(list(self.processing_dir.glob("*.json"))),
            "done": len(list(self.done_dir.glob("*.json"))),
            "failed": len(list(self.failed_dir.glob("*.json"))),
            "bound_tasks": len(sessions.get("tasks", {})),
            "extension_version": self.extension_state.get("version") or "",
            "extension_last_poll_at": self.extension_state.get("last_poll_at") or "",
            "extension_online": bool(last_ts and (time.time() - last_ts < 15.0)),
            "transcript_root": str(self.transcripts_dir),
            "transcript_count": int(t_info.get("count") or 0),
            "last_transcript_at": self.extension_state.get("last_transcript_at") or "",
            "last_transcript_conv_id": self.extension_state.get("last_transcript_conv_id") or "",
        }

    def upsert_transcript(self, payload: dict) -> tuple[int, dict]:
        if not isinstance(payload, dict):
            return 400, {"ok": False, "error": "invalid_payload"}
        res = BTS.upsert_transcript(payload, root_dir=self.transcripts_dir)
        if not res.get("ok"):
            return 400, res
        if res.get("changed"):
            self.extension_state["last_transcript_at"] = now_iso()
            self.extension_state["last_transcript_conv_id"] = str(res.get("conv_id") or "")
        return 200, res

    def list_transcripts(self, limit: int = 30) -> dict:
        return BTS.list_transcripts(self.transcripts_dir, limit=limit)

    def get_live_state(self) -> dict:
        return BTS.get_live_state(self.transcripts_dir)

    def enqueue(self, payload: dict) -> tuple[int, dict]:
        action = str(payload.get("action") or "send").strip().lower()
        if action not in ("send", "inspect", "reload"):
            return 400, {"ok": False, "error": f"unsupported_action: {action}"}

        text = str(payload.get("text") or "").strip()
        if action == "send" and not text:
            return 400, {"ok": False, "error": "text is required"}

        new_chat = bool(payload.get("new_chat", False))
        # 普通 send 严禁借助 allow_active_tab 绕过目标核验；仅 inspect/reload 允许针对当前活跃标签页
        allow_active = bool(payload.get("allow_active_tab", True)) if action in ("inspect", "reload") else False
        task_id = str(payload.get("task_id") or "").strip()
        conv_url = str(payload.get("conversation_url") or "").strip()
        resolved_by = "explicit_url" if conv_url else ""

        new_chat_url = str(payload.get("new_chat_url") or self.config.get("new_chat_url") or DEFAULT_NEW_CHAT_URL).strip()
        if new_chat:
            conv_url = new_chat_url
            resolved_by = "new_chat"
        elif not conv_url and task_id:
            bound = self.load_sessions().get("tasks", {}).get(task_id)
            if bound and bound.get("conversation_url"):
                conv_url = str(bound["conversation_url"])
                resolved_by = "task_id_binding"

        if not new_chat and not conv_url and not allow_active:
            return 400, {
                "ok": False,
                "error": "target_required",
                "detail": "未指定 conversation_url、未命中 task_id 绑定且未声明 new_chat=true，拒绝盲投当前页",
            }

        def_mode = str(self.config.get("default_new_chat_mode") or "").strip()
        def_model = str(self.config.get("default_new_chat_model") or "").strip()
        def_mquery = str(self.config.get("default_mention_query") or "").strip()
        def_mmatch = str(self.config.get("default_mention_match") or "").strip()

        if action in ("inspect", "reload"):
            require_mode = str(payload.get("require_mode") or "").strip() if action == "inspect" else ""
            require_model = str(payload.get("require_model") or "").strip() if action == "inspect" else ""
            require_mcp = False
        else:
            require_mode = str(
                payload.get("require_mode") if "require_mode" in payload else (def_mode if new_chat else "")
            ).strip()
            require_model = str(
                payload.get("require_model") if "require_model" in payload else (def_model if new_chat else "")
            ).strip()
            require_mcp = bool(payload.get("require_mcp", False))

        mention_query = str(payload.get("mention_query") if "mention_query" in payload else def_mquery).strip()
        mention_match = str(payload.get("mention_match") if "mention_match" in payload else def_mmatch).strip()

        ts = int(time.time() * 1000)
        msg_id = f"{ts}_{uuid.uuid4().hex[:8]}"
        record = {
            "msg_id": msg_id,
            "action": action,
            "conversation_url": conv_url,
            "new_chat": new_chat,
            "require_mode": require_mode,
            "require_model": require_model,
            "require_mcp": require_mcp,
            "mention_query": mention_query,
            "mention_match": mention_match,
            "probe_at": bool(payload.get("probe_at", False)),
            "probe_model_menu": bool(payload.get("probe_model_menu", False)),
            "resolved_by": resolved_by or ("active_tab" if allow_active else ""),
            "text": text,
            "sender": str(payload.get("sender") or "local").strip(),
            "task_id": task_id,
            "created_at": now_iso(),
            "status": "pending",
            "attempts": 0,
        }
        (self.pending_dir / f"{msg_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return 200, {
            "ok": True,
            "msg_id": msg_id,
            "action": action,
            "new_chat": new_chat,
            "conversation_url": conv_url,
            "resolved_by": record["resolved_by"],
            "require_mode": require_mode,
            "require_model": require_model,
            "require_mcp": require_mcp,
            "mention_query": mention_query,
            "mention_match": mention_match,
        }

    def poll(self, ver: str = "") -> dict:
        if ver:
            self.extension_state["version"] = ver
        self.extension_state["last_poll_at"] = now_iso()
        self.extension_state["last_poll_ts"] = time.time()
        files = sorted(self.pending_dir.glob("*.json"), key=lambda x: x.name)
        if not files:
            return {"ok": True, "message": None}
        target = files[0]
        data = json.loads(target.read_text(encoding="utf-8"))
        data["status"] = "processing"
        data["leased_at"] = time.time()
        data["attempts"] = int(data.get("attempts", 0)) + 1
        (self.processing_dir / target.name).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        target.unlink(missing_ok=True)
        return {"ok": True, "message": data}

    def ack(self, payload: dict) -> tuple[int, dict]:
        msg_id = str(payload.get("msg_id") or "").strip()
        if not msg_id or "/" in msg_id or "\\" in msg_id or ".." in msg_id:
            return 400, {"ok": False, "error": "invalid_msg_id"}
        proc_path = self.processing_dir / f"{msg_id}.json"
        if not proc_path.exists():
            return 404, {"ok": False, "error": "msg_id_not_in_processing"}
        ok = bool(payload.get("ok"))
        retry = bool(payload.get("retry", False))
        detail = str(payload.get("detail") or "")
        data = json.loads(proc_path.read_text(encoding="utf-8"))
        data["detail"] = detail
        if "data" in payload and payload["data"] is not None:
            data["result_data"] = payload["data"]
        cur_url = str(payload.get("current_url") or "")
        data["current_url"] = cur_url
        data["finished_at"] = now_iso()

        canon_url = ""
        if ok:
            if data.get("action", "send") == "send":
                canon_url = self.record_session(data.get("task_id") or "", cur_url, data.get("sender") or "")
                if canon_url:
                    data["canonical_url"] = canon_url
            data["status"] = "done"
            dest = self.done_dir / proc_path.name
        elif retry and int(data.get("attempts", 1)) < 3:
            data["status"] = "pending"
            dest = self.pending_dir / proc_path.name
        else:
            data["status"] = "failed"
            dest = self.failed_dir / proc_path.name

        dest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        proc_path.unlink(missing_ok=True)
        return 200, {"ok": True, "status": data["status"], "canonical_url": canon_url}


STRICT_TOKEN_PATHS = frozenset({"/transcript", "/transcripts", "/live-state"})


def make_handler(store: BridgeStore, port: int):
    class BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"[{now_iso()}] {self.address_string()} - {fmt % args}", flush=True)

        def _cors_origin(self) -> str:
            origin = str(self.headers.get("Origin") or "").strip()
            if origin.startswith("chrome-extension://") or origin.startswith("moz-extension://"):
                return origin
            return ""

        def _check_bridge_token(self, *, allow_insecure_bypass: bool = True) -> tuple[bool, str]:
            expected = str(store.config.get("bridge_token") or os.environ.get("BROWSER_BRIDGE_TOKEN") or "").strip()
            if not expected or is_placeholder_token(expected):
                if allow_insecure_bypass and bool(store.config.get("allow_insecure_no_token")):
                    return True, ""
                return False, "bridge_token_not_configured"
            got = str(self.headers.get("X-Bridge-Token") or "").strip()
            if hmac.compare_digest(got.encode("utf-8"), expected.encode("utf-8")):
                return True, ""
            return False, "unauthorized_bridge_token"

        def _send_json(self, code: int, payload: dict):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            cors_origin = self._cors_origin()
            if cors_origin:
                self.send_header("Access-Control-Allow-Origin", cors_origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Extension-Version, X-Bridge-Token")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            cors_origin = self._cors_origin()
            if cors_origin:
                self.send_header("Access-Control-Allow-Origin", cors_origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Extension-Version, X-Bridge-Token")
            self.end_headers()

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            if length > 6 * 1024 * 1024:
                raise ValueError("payload_too_large")
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            authed, auth_err = self._check_bridge_token(allow_insecure_bypass=(path not in STRICT_TOKEN_PATHS))
            if not authed:
                self._send_json(401, {"ok": False, "error": auth_err})
                return
            qs = parse_qs(parsed.query)
            with store.lock:
                store.reap_stale_processing()
                if path == "/health":
                    self._send_json(200, store.health(port))
                    return
                if path == "/sessions":
                    self._send_json(200, {"ok": True, **store.load_sessions()})
                    return
                if path == "/transcripts":
                    limit_raw = (qs.get("limit") or ["30"])[0]
                    try:
                        limit = int(limit_raw)
                    except Exception:
                        limit = 30
                    self._send_json(200, store.list_transcripts(limit=limit))
                    return
                if path == "/live-state":
                    self._send_json(200, store.get_live_state())
                    return
                if path == "/status":
                    mid = (qs.get("msg_id") or [""])[0].strip()
                    if not mid:
                        self._send_json(400, {"ok": False, "error": "msg_id is required"})
                        return
                    rec = store.find_message(mid)
                    if not rec:
                        self._send_json(404, {"ok": False, "error": "not_found"})
                        return
                    self._send_json(200, {"ok": True, "message": rec})
                    return
                if path == "/poll":
                    ver = (qs.get("ver") or [self.headers.get("X-Extension-Version") or ""])[0].strip()
                    self._send_json(200, store.poll(ver=ver))
                    return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self):
            path = urlparse(self.path).path
            authed, auth_err = self._check_bridge_token(allow_insecure_bypass=(path not in STRICT_TOKEN_PATHS))
            if not authed:
                self._send_json(401, {"ok": False, "error": auth_err})
                return
            try:
                payload = self._read_json()
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"invalid_json: {exc}"})
                return
            with store.lock:
                store.reap_stale_processing()
                if path == "/transcript":
                    code, body = store.upsert_transcript(payload)
                    self._send_json(code, body)
                    return
                if path == "/enqueue":
                    code, body = store.enqueue(payload)
                    self._send_json(code, body)
                    return
                if path == "/ack":
                    code, body = store.ack(payload)
                    self._send_json(code, body)
                    return
            self._send_json(404, {"ok": False, "error": "not_found"})

    return BridgeHandler


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def validate_loopback_host(host: str) -> str:
    h = str(host or DEFAULT_HOST).strip()
    if h.lower() not in LOOPBACK_HOSTS:
        raise ValueError(
            f"出于安全限制，浏览器桥接仅允许监听本机回环地址（127.0.0.1 / localhost / ::1），拒绝监听：{h!r}"
        )
    return h


class _IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    state_dir: Path | None = None,
    config: dict | None = None,
) -> tuple[ThreadingHTTPServer, BridgeStore]:
    safe_host = validate_loopback_host(host)
    cfg = dict(load_bridge_config())
    if config:
        cfg.update(config)
    sdir = state_dir or resolve_default_state_dir()
    store = BridgeStore(sdir, cfg)
    server_cls = _IPv6ThreadingHTTPServer if ":" in safe_host else ThreadingHTTPServer
    server = server_cls((safe_host, port), make_handler(store, port))
    return server, store


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Web AI 浏览器桥接本地队列服务（仅监听本机回环地址）")
    ap.add_argument("--config", default=None, help="browser-bridge.json 配置文件路径")
    ap.add_argument("--host", default=None, help="监听地址（仅允许 127.0.0.1 / localhost / ::1）")
    ap.add_argument("--port", type=int, default=None, help="监听端口（默认 8796）")
    ap.add_argument("--token", default="", help="本地鉴权口令 X-Bridge-Token（覆盖配置与 BROWSER_BRIDGE_TOKEN，禁止样例占位符）")
    ap.add_argument("--state-dir", default=None, help="队列与 sessions.json 存放目录")
    ap.add_argument("--transcripts-dir", default=None, help="1:1 实时对话留档目录（默认 <state-dir>/transcripts）")
    ap.add_argument(
        "--allow-insecure-no-token",
        action="store_true",
        help="显式允许未配置 bridge_token 时无凭据访问（默认拒绝，仅限受控本地调试）",
    )
    args = ap.parse_args(argv)

    cfg = load_bridge_config(Path(args.config).expanduser() if args.config else None)
    if args.token:
        cfg["bridge_token"] = args.token.strip()
    if args.transcripts_dir:
        cfg["transcripts_dir"] = str(Path(args.transcripts_dir).expanduser().resolve())
    if args.allow_insecure_no_token:
        cfg["allow_insecure_no_token"] = True
    host = args.host or str(cfg.get("host") or DEFAULT_HOST)
    port = args.port if args.port is not None else int(cfg.get("port") or DEFAULT_PORT)
    state_dir = Path(args.state_dir).expanduser().resolve() if args.state_dir else resolve_default_state_dir()

    try:
        server, _ = create_server(host=host, port=port, state_dir=state_dir, config=cfg)
    except ValueError as exc:
        print(f"启动拒绝：{exc}", file=sys.stderr)
        return 2
    print(f"Web AI Browser Bridge listening on http://{host}:{port} (state: {state_dir})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
