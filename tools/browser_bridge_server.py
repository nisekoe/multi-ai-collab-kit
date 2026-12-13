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
GENERIC_TITLES = frozenset({"gemini", "google gemini", "new chat", "新对话", "对话"})
NOISE_TITLE_RE = re.compile(r"^(?:google\s*(?:账号|账户|帐号|account)|搜索对话内容)", re.I)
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


def clean_catalog_title(title: str) -> str:
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    if not t:
        return ""
    if t.lower() in GENERIC_TITLES or NOISE_TITLE_RE.search(t):
        return ""
    return t[:160]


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
        self.catalog_file = self.state_dir / "catalog.json"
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

    def load_catalog(self) -> dict:
        if not self.catalog_file.exists():
            return {"updated_at": "", "items": {}}
        try:
            data = json.loads(self.catalog_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), dict):
                return {"updated_at": str(data.get("updated_at") or ""), "items": data["items"]}
        except Exception:
            pass
        return {"updated_at": "", "items": {}}

    def save_catalog(self, data: dict) -> None:
        data["updated_at"] = now_iso()
        tmp = self.catalog_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        tmp.replace(self.catalog_file)

    def upsert_catalog_entries(self, entries: list[dict], default_source: str = "") -> dict:
        cat = self.load_catalog()
        items = cat["items"]
        now = now_iso()
        added = 0
        updated = 0
        changed = False

        for raw in entries or []:
            if not isinstance(raw, dict):
                continue
            url = str(raw.get("conversation_url") or raw.get("url") or "").strip()
            cid = str(raw.get("conv_id") or "").strip() or extract_conv_id(url)
            if not cid or not re.fullmatch(r"[a-zA-Z0-9_-]{6,64}", cid):
                continue
            canon = f"https://gemini.google.com/app/{cid}"
            title = clean_catalog_title(raw.get("title") or "")
            src = str(raw.get("source") or default_source or "").strip()

            existing = items.get(cid)
            if not isinstance(existing, dict):
                rec = {
                    "conv_id": cid,
                    "conversation_url": canon,
                    "title": title,
                    "title_history": [],
                    "sources": [src] if src else [],
                    "task_ids": [],
                    "first_seen_at": now,
                    "last_seen_at": str(raw.get("updated_at") or raw.get("last_seen_at") or now),
                    "archived": bool(raw.get("archived", False)),
                    "turn_count": int(raw.get("turn_count") or 0),
                    "md_file": str(raw.get("md_file") or ""),
                    "last_archived_at": str(raw.get("last_archived_at") or ""),
                }
                tid = str(raw.get("task_id") or "").strip()
                if tid:
                    rec["task_ids"].append(tid)
                items[cid] = rec
                added += 1
                changed = True
                continue

            rec_changed = False
            existing["conversation_url"] = canon
            if title:
                old_title = str(existing.get("title") or "").strip()
                if not old_title:
                    existing["title"] = title
                    rec_changed = True
                elif old_title != title:
                    hist = [x for x in (existing.get("title_history") or []) if x and x != title and not NOISE_TITLE_RE.search(x)]
                    if old_title not in hist and not NOISE_TITLE_RE.search(old_title):
                        hist.append(old_title)
                    existing["title_history"] = hist[-10:]
                    existing["title"] = title
                    rec_changed = True
            if src:
                srcs = list(existing.get("sources") or [])
                if src not in srcs:
                    srcs.append(src)
                    existing["sources"] = srcs
                    rec_changed = True
            tid = str(raw.get("task_id") or "").strip()
            if tid:
                tids = list(existing.get("task_ids") or [])
                if tid not in tids:
                    tids.append(tid)
                    existing["task_ids"] = tids[-20:]
                    rec_changed = True
            if raw.get("archived"):
                if not existing.get("archived"):
                    existing["archived"] = True
                    rec_changed = True
                if raw.get("turn_count") is not None:
                    tc = int(raw.get("turn_count") or 0)
                    if tc != int(existing.get("turn_count") or 0):
                        existing["turn_count"] = tc
                        rec_changed = True
                md_file = str(raw.get("md_file") or "").strip()
                if md_file and md_file != existing.get("md_file"):
                    existing["md_file"] = md_file
                    rec_changed = True
                la = str(raw.get("last_archived_at") or raw.get("updated_at") or "").strip()
                if la and la != existing.get("last_archived_at"):
                    existing["last_archived_at"] = la
                    rec_changed = True
            seen_at = str(raw.get("updated_at") or raw.get("last_seen_at") or now)
            if seen_at > str(existing.get("last_seen_at") or ""):
                existing["last_seen_at"] = seen_at
                rec_changed = True
            if rec_changed:
                updated += 1
                changed = True

        if changed:
            self.save_catalog(cat)
        return {"added": added, "updated": updated, "total": len(items)}

    def sync_catalog_from_local_stores(self) -> dict:
        seed: list[dict] = []
        try:
            t_info = BTS.list_transcripts(self.transcripts_dir, limit=500)
            for item in t_info.get("items") or []:
                if not isinstance(item, dict):
                    continue
                seed.append({
                    "conv_id": item.get("conv_id") or "",
                    "conversation_url": item.get("url") or "",
                    "title": item.get("title") or "",
                    "source": "transcript",
                    "archived": True,
                    "turn_count": int(item.get("turn_count") or 0),
                    "md_file": item.get("md_file") or "",
                    "last_archived_at": item.get("updated_at") or "",
                    "updated_at": item.get("updated_at") or "",
                })
        except Exception:
            pass
        try:
            sessions = self.load_sessions()
            for tid, entry in (sessions.get("tasks") or {}).items():
                if not isinstance(entry, dict):
                    continue
                seed.append({
                    "conv_id": entry.get("conv_id") or "",
                    "conversation_url": entry.get("conversation_url") or "",
                    "title": entry.get("title") or "",
                    "task_id": tid,
                    "source": "session",
                    "updated_at": entry.get("updated_at") or "",
                })
            for entry in sessions.get("recent") or []:
                if not isinstance(entry, dict):
                    continue
                seed.append({
                    "conv_id": entry.get("conv_id") or "",
                    "conversation_url": entry.get("conversation_url") or "",
                    "title": entry.get("title") or "",
                    "task_id": entry.get("task_id") or "",
                    "source": "session",
                    "updated_at": entry.get("updated_at") or "",
                })
        except Exception:
            pass
        if seed:
            self.upsert_catalog_entries(seed)
        return self.load_catalog()

    def query_catalog(self, query: str = "", archived_filter: str = "all", limit: int = 100) -> dict:
        cat = self.sync_catalog_from_local_stores()
        q_norm = re.sub(r"\s+", " ", str(query or "")).strip().lower()
        af = str(archived_filter or "all").strip().lower()
        rows = list((cat.get("items") or {}).values())
        rows.sort(key=lambda r: (str(r.get("last_seen_at") or ""), str(r.get("first_seen_at") or "")), reverse=True)

        filtered = []
        for r in rows:
            is_arch = bool(r.get("archived"))
            if af in ("yes", "true", "1", "archived") and not is_arch:
                continue
            if af in ("no", "false", "0", "missing", "unarchived") and is_arch:
                continue
            if q_norm:
                hay_parts = [
                    str(r.get("title") or ""),
                    " ".join(str(x) for x in (r.get("title_history") or [])),
                    str(r.get("conv_id") or ""),
                    " ".join(str(x) for x in (r.get("task_ids") or [])),
                ]
                hay = re.sub(r"\s+", " ", " ".join(hay_parts)).lower()
                if q_norm not in hay:
                    continue
            filtered.append(r)

        total = len(rows)
        archived_count = sum(1 for r in rows if r.get("archived"))
        lim = max(1, min(500, int(limit or 100)))
        return {
            "ok": True,
            "updated_at": cat.get("updated_at") or "",
            "total": total,
            "archived_count": archived_count,
            "unarchived_count": total - archived_count,
            "matched": len(filtered),
            "items": filtered[:lim],
        }

    def record_session(
        self,
        task_id: str,
        current_url: str,
        sender: str = "",
        *,
        title: str = "",
        msg_id: str = "",
        from_addr: str = "",
        to_addr: str = "",
    ) -> str:
        canon = canonical_conv_url(current_url)
        if not canon:
            return ""
        cid = extract_conv_id(canon)
        sessions = self.load_sessions()
        prev = sessions.get("tasks", {}).get(task_id) if task_id else None
        clean_t = clean_catalog_title(title) or (str(prev.get("title") or "") if isinstance(prev, dict) else "")
        entry = {
            "conv_id": cid,
            "conversation_url": canon,
            "task_id": task_id,
            "sender": sender,
            "title": clean_t,
            "msg_id": msg_id,
            "from_addr": from_addr,
            "to_addr": to_addr,
            "updated_at": now_iso(),
        }
        if task_id:
            sessions["tasks"][task_id] = entry
        recent = [r for r in sessions.get("recent", []) if r.get("conv_id") != cid]
        recent.insert(0, entry)
        sessions["recent"] = recent[:50]
        self.save_sessions(sessions)
        self.upsert_catalog_entries([{
            "conv_id": cid,
            "conversation_url": canon,
            "title": clean_t,
            "task_id": task_id,
            "source": "session",
            "updated_at": entry["updated_at"],
        }])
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
        cat_info = self.load_catalog()
        return {
            "ok": True,
            "service": "web_ai_browser_bridge",
            "port": port,
            "pending": len(list(self.pending_dir.glob("*.json"))),
            "processing": len(list(self.processing_dir.glob("*.json"))),
            "done": len(list(self.done_dir.glob("*.json"))),
            "failed": len(list(self.failed_dir.glob("*.json"))),
            "bound_tasks": len(sessions.get("tasks", {})),
            "catalog_count": len(cat_info.get("items") or {}),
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
        self.upsert_catalog_entries([{
            "conv_id": res.get("conv_id") or payload.get("conv_id") or "",
            "conversation_url": res.get("url") or payload.get("url") or "",
            "title": res.get("title") or payload.get("title") or "",
            "source": "transcript",
            "archived": True,
            "turn_count": int(res.get("turn_count") or 0),
            "md_file": res.get("md_file") or "",
            "last_archived_at": now_iso(),
        }])
        return 200, res

    def list_transcripts(self, limit: int = 30) -> dict:
        return BTS.list_transcripts(self.transcripts_dir, limit=limit)

    def get_live_state(self) -> dict:
        return BTS.get_live_state(self.transcripts_dir)

    def enqueue(self, payload: dict) -> tuple[int, dict]:
        action = str(payload.get("action") or "send").strip().lower()
        if action not in ("send", "inspect", "reload", "read", "tabs", "archive"):
            return 400, {"ok": False, "error": f"unsupported_action: {action}"}

        text = str(payload.get("text") or "").strip()
        if action == "send" and not text:
            return 400, {"ok": False, "error": "text is required"}

        new_chat = bool(payload.get("new_chat", False))
        allow_new = bool(payload.get("allow_new", False)) or bool(str(payload.get("confirmed_by") or "").strip())
        # 普通 send / archive 严禁借助 allow_active_tab 绕过目标核验；仅 inspect/reload/read/tabs 允许操作当前活跃标签页
        allow_active = bool(payload.get("allow_active_tab", True)) if action in ("inspect", "reload", "read", "tabs") else False
        task_id = str(payload.get("task_id") or "").strip()
        conv_url = str(payload.get("conversation_url") or "").strip()
        resolved_by = "explicit_url" if conv_url else ""

        sessions_snapshot = self.load_sessions()
        bound = sessions_snapshot.get("tasks", {}).get(task_id) if task_id else None

        new_chat_url = str(payload.get("new_chat_url") or self.config.get("new_chat_url") or DEFAULT_NEW_CHAT_URL).strip()
        if new_chat:
            if action not in ("send", "inspect"):
                return 400, {"ok": False, "error": "new_chat_not_allowed_for_action"}
            if conv_url:
                return 400, {
                    "ok": False,
                    "error": "conflicting_target",
                    "detail": "new_chat=true 与 conversation_url 互斥；续聊请去掉 --new，新建请去掉 --url",
                }
            if action == "send" and bound and bound.get("conversation_url"):
                return 400, {
                    "ok": False,
                    "error": "task_already_bound",
                    "conversation_url": str(bound["conversation_url"]),
                    "detail": f"task_id={task_id} 已绑定既有对话 {bound['conversation_url']}，拒绝误建新对话；续聊请去掉 --new",
                }
            if action == "send" and not allow_new:
                return 400, {
                    "ok": False,
                    "error": "new_chat_confirmation_required",
                    "detail": "新建对话必须显式传 allow_new=true（CLI 加 --allow-new 或 --confirmed-by）；回信或续聊请用 --url / --task-id / --title",
                }
            conv_url = new_chat_url
            resolved_by = "new_chat"
        elif not conv_url and task_id:
            if bound and bound.get("conversation_url"):
                conv_url = str(bound["conversation_url"])
                resolved_by = "task_id_binding"

        if not new_chat and not conv_url and not allow_active:
            return 400, {
                "ok": False,
                "error": "target_required",
                "detail": "未指定 conversation_url、未命中 task_id 绑定且未声明 new_chat=true，拒绝盲投当前页（请先用 --tabs 或 --catalog 查找目标对话）",
            }

        def_mode = str(self.config.get("default_new_chat_mode") or "").strip()
        def_model = str(self.config.get("default_new_chat_model") or "").strip()
        def_mquery = str(self.config.get("default_mention_query") or "").strip()
        def_mmatch = str(self.config.get("default_mention_match") or "").strip()

        if action in ("inspect", "reload", "read", "tabs", "archive"):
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

        if action == "send" and require_mcp and not (mention_query or mention_match) and not text.lstrip().startswith("@"):
            return 400, {
                "ok": False,
                "error": "mcp_mention_config_required",
                "detail": "require_mcp=true 时必须配置 mention_query/mention_match 或以 @MCP 前缀开头，防止静默退化成普通文本发送",
            }

        ts = int(time.time() * 1000)
        msg_id = f"{ts}_{uuid.uuid4().hex[:8]}"
        record = {
            "msg_id": msg_id,
            "action": action,
            "conversation_url": conv_url,
            "new_chat": new_chat,
            "allow_new": allow_new,
            "confirmed_by": str(payload.get("confirmed_by") or "").strip(),
            "require_mode": require_mode,
            "require_model": require_model,
            "require_mcp": require_mcp,
            "mention_query": mention_query,
            "mention_match": mention_match,
            "probe_at": bool(payload.get("probe_at", False)),
            "probe_model_menu": bool(payload.get("probe_model_menu", False)),
            "turns": max(1, min(8, int(payload.get("turns") or 4))),
            "expand_sidebar": bool(payload.get("expand_sidebar", False)),
            "scroll_rounds": max(0, min(20, int(payload.get("scroll_rounds") or 0))),
            "resolved_by": resolved_by or ("active_tab" if allow_active else ""),
            "text": text,
            "sender": str(payload.get("sender") or "local").strip(),
            "task_id": task_id,
            "title": clean_catalog_title(payload.get("title") or ""),
            "client_msg_id": str(payload.get("client_msg_id") or "").strip(),
            "from_addr": str(payload.get("from_addr") or "").strip(),
            "to_addr": str(payload.get("to_addr") or "").strip(),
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
        if "mcp_selected" in payload:
            data["mcp_selected"] = bool(payload.get("mcp_selected"))
        elif isinstance(data.get("result_data"), dict) and "mcp_selected" in data["result_data"]:
            data["mcp_selected"] = bool(data["result_data"]["mcp_selected"])
        cur_url = str(payload.get("current_url") or "")
        data["current_url"] = cur_url
        data["finished_at"] = now_iso()

        canon_url = ""
        if ok:
            act = data.get("action", "send")
            rd = data.get("result_data") if isinstance(data.get("result_data"), dict) else {}
            if act == "send":
                ack_title = str(rd.get("title") or data.get("title") or "")
                canon_url = self.record_session(
                    data.get("task_id") or "",
                    cur_url,
                    data.get("sender") or "",
                    title=ack_title,
                    msg_id=str(data.get("client_msg_id") or data.get("msg_id") or ""),
                    from_addr=str(data.get("from_addr") or ""),
                    to_addr=str(data.get("to_addr") or ""),
                )
                if canon_url:
                    data["canonical_url"] = canon_url
            elif act == "tabs" and rd:
                to_merge = []
                for item in rd.get("tabs") or []:
                    if isinstance(item, dict) and item.get("conv_id"):
                        to_merge.append({**item, "source": "open_tab"})
                for item in rd.get("sidebar_chats") or []:
                    if isinstance(item, dict) and item.get("conv_id"):
                        to_merge.append({**item, "source": "sidebar"})
                if to_merge:
                    self.upsert_catalog_entries(to_merge)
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


STRICT_TOKEN_PATHS = frozenset({"/transcript", "/transcripts", "/live-state", "/catalog"})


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
                if path == "/catalog":
                    q = (qs.get("q") or [""])[0]
                    arch = (qs.get("archived") or ["all"])[0]
                    limit_raw = (qs.get("limit") or ["100"])[0]
                    try:
                        limit = int(limit_raw)
                    except Exception:
                        limit = 100
                    self._send_json(200, store.query_catalog(query=q, archived_filter=arch, limit=limit))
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
                if path == "/catalog":
                    items = payload.get("items")
                    if not isinstance(items, list):
                        self._send_json(400, {"ok": False, "error": "items list is required"})
                        return
                    src = str(payload.get("source") or "ext_catalog").strip()
                    stats = store.upsert_catalog_entries(items, default_source=src)
                    self._send_json(200, {"ok": True, **stats})
                    return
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
