#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""remote_bridge.py — Generic asynchronous remote-AI collaboration bridge (Storage + Doorbell).

Bridges local multi-AI workspaces with cloud/web AI agents that cannot listen on local ports
(e.g., web/desktop chat apps with cloud-drive read access + email trigger automation).

Core guarantees:
- Task Bundle layout: ``active/<task_id>/r<N>/`` with payload written first and
  ``manifest.json`` written atomically LAST (schema_version=1).
- Immutable revisions: same task_id + same content digest skips idempotently; same task_id
  + different content refuses unless ``new_revision=True`` (allocates ``r2``, never
  overwrites ``r1``).
- Single-entry dual-channel routing: ``drive`` (synced cloud folder + doorbell) vs
  ``manual`` (local manual inbox for oversized/video payloads), sharing one task ledger.
- Cross-process file lock guarding throttle gap, 5h/daily send budgets (with exempt kinds
  isolated from ordinary counters), 24h content dedup, and WAL send intents.
- Strict ``receipt_tri`` alignment: SMTP/IMAP acceptance is at most ``queued``; post-DATA
  ambiguity is ``unknown`` (stops auto-retry); only explicit evidence-backed ``ack`` or
  verified ``collect`` advances to ``consumed``.
- Standard ``ORIGIN`` trust header on both ``brief.md`` and doorbell payloads.
- Clean standalone import with zero host-specific paths or personal identifiers.

License: MIT.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol, Sequence

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import origin_envelope  # noqa: E402
import receipt_tri  # noqa: E402

SCHEMA_VERSION = 1

TEXT_EXTS = {
    ".txt", ".md", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css", ".scss",
    ".ps1", ".cmd", ".bat", ".sh", ".sql", ".csv", ".xml", ".rst", ".log",
}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}

SENSITIVE_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    "*secret*",
    "*token*",
    "*password*",
    "*credential*",
    "id_rsa*",
    "id_ed25519*",
)

DEFAULT_MAX_FILES = 10
DEFAULT_MAX_DOC_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_VIDEO_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MIN_GAP_SEC = 60.0
DEFAULT_BUDGET_5H = 12
DEFAULT_BUDGET_DAILY = 30
DEFAULT_DEDUPE_HOURS = 24.0
WAIT_MIN_SEC = 25
WAIT_PER_FILE_SEC = 5
WAIT_CAP_SEC = 120
EXEMPT_BUDGET_KINDS = frozenset({"daily", "scheduled_digest"})


class BridgeError(RuntimeError):
    """Base error for remote_bridge."""


class ValidationError(BridgeError):
    """Input validation failed (missing file, sensitive file, or oversize)."""


class RevisionConflictError(BridgeError):
    """Same task_id with different content without explicit new_revision=True."""


class LockTimeoutError(BridgeError):
    """Failed to acquire cross-process file lock before timeout."""


class QuotaExceededError(BridgeError):
    """Configured outbound doorbell budget exceeded."""


class DuplicateHandoffError(BridgeError):
    """Identical payload was already belled within the dedup window."""


class StateCorruptError(BridgeError):
    """Persistent state file is corrupted; refuse to proceed silently."""


class StorageProvider(Protocol):
    """Abstract storage layer for publishing and archiving task bundles."""

    def root_path(self) -> Path: ...
    def rel_path(self, target: Path) -> str: ...
    def active_dir(self, task_id: str, rev: str) -> Path: ...
    def archive_dir(self, task_id: str, month: str) -> Path: ...
    def outbox_dir(self) -> Path: ...
    def index_file(self) -> Path: ...


class SyncVerifier(Protocol):
    """Pluggable remote-sync verification step between staging and ringing the bell."""

    def verify(self, bundle_dir: Path, manifest: dict[str, Any], wait_override: float | None = None) -> dict[str, Any]: ...


class BellProvider(Protocol):
    """Pluggable one-way doorbell provider."""

    def send(self, *, subject: str, body: str, message_id: str | None = None) -> Any: ...
    def verify_message_id(self, message_id: str, mailbox: str = "INBOX") -> dict[str, Any]: ...


def utc_now_iso(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_now_text(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def sanitize_slug(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\s]+', "-", (name or "").strip()).strip("-.")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned[:48] or "task"


def make_task_id(task_name: str, task_type: str = "handoff", now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    stamp = datetime.fromtimestamp(ts).astimezone().strftime("%Y%m%d-%H%M")
    t_slug = sanitize_slug(task_type).replace("handoff-", "")
    n_slug = sanitize_slug(task_name)
    return f"{stamp}-{t_slug}-{n_slug}"


def make_trace_id(task_type: str = "handoff", now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    stamp = datetime.fromtimestamp(ts).astimezone().strftime("%Y%m%d-%H%M%S")
    return f"{sanitize_slug(task_type)}-{stamp}-{secrets.token_hex(2)}"


def make_attempt_id(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    stamp = datetime.fromtimestamp(ts).astimezone().strftime("%Y%m%d-%H%M%S")
    return f"att-{stamp}-{secrets.token_hex(2)}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, obj: Any) -> None:
    payload = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, payload)


def is_sensitive_filename(path: Path) -> bool:
    name = path.name.lower()
    for pat in SENSITIVE_PATTERNS:
        if fnmatch.fnmatch(name, pat.lower()):
            return True
    return False


def is_text_file(path: Path) -> bool:
    if path.suffix.lower() in TEXT_EXTS:
        return True
    try:
        chunk = path.read_bytes()[:4096]
        if b"\x00" in chunk:
            return False
        chunk.decode("utf-8")
        return True
    except Exception:
        return False


def compute_sync_wait(file_count: int, override: float | None = None) -> int:
    """Compute staging wait seconds: min(120, max(25, file_count * 5))."""
    if override is not None and override >= 0:
        return int(override)
    count = max(1, int(file_count or 1))
    return int(min(WAIT_CAP_SEC, max(WAIT_MIN_SEC, count * WAIT_PER_FILE_SEC)))


def _safe_rel_label(path: Path, base_dir: Path | None = None) -> str:
    """Strip local drive letters and absolute prefixes before embedding labels in context."""
    if base_dir is not None:
        try:
            return path.resolve().relative_to(base_dir.resolve()).as_posix()
        except Exception:
            pass
    return path.name


def validate_inputs(
    files: Sequence[str | Path],
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_doc_bytes: int = DEFAULT_MAX_DOC_BYTES,
    max_video_bytes: int = DEFAULT_MAX_VIDEO_BYTES,
    allow_sensitive: bool = False,
    allow_oversize: bool = False,
) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]], dict[str, Any]]:
    """Validate and classify input files BEFORE writing anything to disk.

    Returns ``(text_items, binary_items, stats)`` where each item is ``(path, safe_label)``.
    Raises ``ValidationError`` on missing paths, sensitive files, or limit violations.
    """
    collected: list[tuple[Path, str]] = []
    for raw in files:
        p = Path(raw)
        if not p.exists():
            raise ValidationError(f"输入路径不存在，已拒包：{raw}")
        if p.is_dir():
            base = p.resolve()
            for child in sorted(base.rglob("*")):
                if child.is_file():
                    collected.append((child, _safe_rel_label(child, base)))
        else:
            collected.append((p.resolve(), _safe_rel_label(p)))

    text_items: list[tuple[Path, str]] = []
    binary_items: list[tuple[Path, str]] = []
    has_video = False
    oversize_reasons: list[str] = []

    for p, label in collected:
        if not allow_sensitive and is_sensitive_filename(p):
            raise ValidationError(f"命中敏感文件黑名单，已拒包：{label}")
        size = p.stat().st_size
        is_vid = p.suffix.lower() in VIDEO_EXTS
        if is_vid:
            has_video = True
            if size > max_video_bytes:
                oversize_reasons.append(f"{label} 超过视频上限（{size} > {max_video_bytes}）")
        elif size > max_doc_bytes:
            oversize_reasons.append(f"{label} 超过单文件上限（{size} > {max_doc_bytes}）")

        if is_text_file(p) and not is_vid:
            text_items.append((p, label))
        else:
            binary_items.append((p, label))

    # Output count = brief.md (1) + optional context.txt (1 if text_items) + binary attachments
    bundle_file_count = 1 + (1 if text_items else 0) + len(binary_items)
    if bundle_file_count > max_files:
        oversize_reasons.append(f"打包后文件数 {bundle_file_count} 超过上限 {max_files}")

    if oversize_reasons and not allow_oversize:
        raise ValidationError("；".join(oversize_reasons))

    stats = {
        "source_count": len(collected),
        "text_count": len(text_items),
        "binary_count": len(binary_items),
        "bundle_file_count": bundle_file_count,
        "has_video": has_video,
        "oversize_warnings": oversize_reasons,
    }
    return text_items, binary_items, stats


def bundle_text_files(text_items: Sequence[tuple[Path, str]]) -> str:
    """Merge multiple text files into one clean context blob with NO local absolute paths."""
    parts: list[str] = []
    for path, safe_label in text_items:
        content = path.read_text(encoding="utf-8", errors="replace")
        parts.append(f"===== FILE: {safe_label} =====\n{content.rstrip()}\n")
    return "\n".join(parts).strip() + ("\n" if parts else "")


@contextmanager
def file_lock(
    name: str,
    state_dir: Path,
    *,
    timeout: float = 15.0,
    stale_after: float = 120.0,
    now_fn: Callable[[], float] = time.time,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Iterator[Path]:
    """Cross-process exclusive lock file with stale lock reclamation."""
    lock_dir = Path(state_dir) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{sanitize_slug(name)}.lock"
    started = now_fn()
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, f"{os.getpid()} {now_fn():.3f}\n".encode("ascii"))
            finally:
                os.close(fd)
            break
        except FileExistsError:
            try:
                lock_age = None
                raw_txt = lock_path.read_text(encoding="ascii", errors="ignore").strip().split()
                if len(raw_txt) >= 2:
                    lock_age = now_fn() - float(raw_txt[1])
                if lock_age is None:
                    lock_age = now_fn() - lock_path.stat().st_mtime
                if lock_age > stale_after:
                    lock_path.unlink(missing_ok=True)
                    continue
            except (OSError, ValueError):
                pass
            if now_fn() - started >= timeout:
                raise LockTimeoutError(f"等待跨进程锁超时：{lock_path.name}（>{timeout:.1f}s）")
            sleep_fn(0.05)
    try:
        yield lock_path
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def read_jsonl(path: Path, *, strict: bool = False) -> list[dict[str, Any]]:
    path = Path(path)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for idx, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            if strict:
                raise StateCorruptError(f"状态文件第 {idx} 行 JSON 损坏：{path}（{exc}）") from exc
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def append_jsonl(path: Path, record: dict[str, Any], state_dir: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(f"append-{path.name}", state_dir, timeout=10.0):
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()


class LocalMirrorStorage:
    """Storage provider backed by any locally mounted cloud-sync folder (Drive/OneDrive/etc.)."""

    def __init__(self, mirror_root: str | Path, namespace: str = "AI-Handoff") -> None:
        self._mirror_root = Path(mirror_root).expanduser().resolve()
        self._namespace = namespace.strip("/\\") or "AI-Handoff"
        self._base = (self._mirror_root / self._namespace).resolve()

    def root_path(self) -> Path:
        return self._base

    def rel_path(self, target: Path) -> str:
        resolved = Path(target).resolve()
        try:
            return resolved.relative_to(self._mirror_root).as_posix()
        except ValueError as exc:
            raise ValidationError(f"路径逃逸出云盘根目录：{target}") from exc

    def active_dir(self, task_id: str, rev: str) -> Path:
        return self._base / "active" / sanitize_slug(task_id) / rev

    def task_active_root(self, task_id: str) -> Path:
        return self._base / "active" / sanitize_slug(task_id)

    def archive_dir(self, task_id: str, month: str) -> Path:
        return self._base / "archive" / month / sanitize_slug(task_id)

    def outbox_dir(self) -> Path:
        return self._base / "outbox"

    def index_file(self) -> Path:
        return self._base / "_index.md"


class WaitHintVerifier:
    """Default honest sync step: waits ``min(120, max(25, n*5))`` and marks ``verified_remote=False``."""

    def __init__(self, *, sleep_fn: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep_fn

    def verify(
        self,
        bundle_dir: Path,
        manifest: dict[str, Any],
        wait_override: float | None = None,
    ) -> dict[str, Any]:
        files = manifest.get("files") or []
        for entry in files:
            fp = bundle_dir / entry["rel_path"]
            if not fp.is_file():
                return {
                    "ok": False,
                    "mode": "wait_hint",
                    "verified_remote": False,
                    "wait_sec": 0,
                    "reason": f"missing_staged_file:{entry['rel_path']}",
                }
        wait_sec = compute_sync_wait(len(files), override=wait_override)
        if wait_sec > 0:
            self._sleep(wait_sec)
        return {
            "ok": True,
            "mode": "wait_hint",
            "verified_remote": False,
            "wait_sec": wait_sec,
            "reason": "local_manifest_ready_wait_hint_elapsed",
        }


@dataclass
class BridgeConfig:
    """Desensitized runtime configuration for RemoteBridge."""

    state_dir: Path
    storage_root: Path
    manual_inbox_root: Path
    manual_outbox_root: Path
    handoff_namespace: str = "AI-Handoff"
    tag_handoff: str = "[BRIDGE-HANDOFF]"
    tag_test: str = "[BRIDGE-TEST]"
    min_gap_sec: float = DEFAULT_MIN_GAP_SEC
    budget_5h: int = DEFAULT_BUDGET_5H
    budget_daily: int = DEFAULT_BUDGET_DAILY
    dedupe_hours: float = DEFAULT_DEDUPE_HOURS
    max_files: int = DEFAULT_MAX_FILES
    max_doc_bytes: int = DEFAULT_MAX_DOC_BYTES
    max_video_bytes: int = DEFAULT_MAX_VIDEO_BYTES
    exempt_kinds: frozenset[str] = field(default_factory=lambda: EXEMPT_BUDGET_KINDS)

    @classmethod
    def from_file(cls, path: Path) -> "BridgeConfig":
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        base = Path(path).resolve().parent
        def _p(key: str, default: str) -> Path:
            val = raw.get(key) or default
            p = Path(val).expanduser()
            return p if p.is_absolute() else (base / p).resolve()
        return cls(
            state_dir=_p("state_dir", "./_state/remote_bridge"),
            storage_root=_p("storage_root", "./cloud_mirror"),
            manual_inbox_root=_p("manual_inbox_root", "./manual/inbox"),
            manual_outbox_root=_p("manual_outbox_root", "./manual/outbox"),
            handoff_namespace=str(raw.get("handoff_namespace") or "AI-Handoff"),
            tag_handoff=str(raw.get("tag_handoff") or "[BRIDGE-HANDOFF]"),
            tag_test=str(raw.get("tag_test") or "[BRIDGE-TEST]"),
            min_gap_sec=float(raw.get("min_gap_sec", DEFAULT_MIN_GAP_SEC)),
            budget_5h=int(raw.get("budget_5h", DEFAULT_BUDGET_5H)),
            budget_daily=int(raw.get("budget_daily", DEFAULT_BUDGET_DAILY)),
            dedupe_hours=float(raw.get("dedupe_hours", DEFAULT_DEDUPE_HOURS)),
            max_files=int(raw.get("max_files", DEFAULT_MAX_FILES)),
            max_doc_bytes=int(raw.get("max_doc_bytes", DEFAULT_MAX_DOC_BYTES)),
            max_video_bytes=int(raw.get("max_video_bytes", DEFAULT_MAX_VIDEO_BYTES)),
        )


class RemoteBridge:
    """Unified engine for asynchronous remote-agent handoffs, receipts, and archiving."""

    def __init__(
        self,
        config: BridgeConfig,
        *,
        storage: LocalMirrorStorage | None = None,
        bell: BellProvider | None = None,
        verifier: SyncVerifier | None = None,
        now_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = config
        self.state_dir = Path(config.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.storage = storage or LocalMirrorStorage(config.storage_root, config.handoff_namespace)
        self.bell = bell
        self.verifier = verifier or WaitHintVerifier(sleep_fn=sleep_fn)
        self._now = now_fn
        self._sleep = sleep_fn

        self.handoffs_log = self.state_dir / "handoffs.jsonl"
        self.intents_log = self.state_dir / "send_intents.jsonl"
        self.send_log = self.state_dir / "send_log.jsonl"
        self.dedupe_log = self.state_dir / "dedupe.jsonl"
        self.collect_log = self.state_dir / "collections.jsonl"

    # ── Quota & Dedup ────────────────────────────────────────────────────

    def quota_usage(self, now_ts: float | None = None) -> dict[str, int]:
        """Count non-exempt outbound bells in 5h sliding window and current local day."""
        now = self._now() if now_ts is None else now_ts
        rows = read_jsonl(self.send_log)
        ordinary = [
            r for r in rows
            if r.get("status") in ("queued", "unknown")
            and str(r.get("kind") or "handoff") not in self.cfg.exempt_kinds
        ]
        five_h = sum(1 for r in ordinary if float(r.get("ts_unix") or 0) >= now - 5 * 3600)
        day_start = datetime.fromtimestamp(now).astimezone().replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp()
        daily = sum(1 for r in ordinary if float(r.get("ts_unix") or 0) >= day_start)
        return {
            "five_hour": five_h,
            "day": daily,
            "budget_5h": self.cfg.budget_5h,
            "budget_day": self.cfg.budget_daily,
        }

    def check_quota(self, kind: str = "handoff", *, force: bool = False) -> dict[str, int]:
        usage = self.quota_usage()
        if kind in self.cfg.exempt_kinds:
            return {**usage, "exempt": 1}
        if force:
            return {**usage, "forced": 1}
        if usage["five_hour"] >= usage["budget_5h"]:
            raise QuotaExceededError(
                f"5 小时普通发送已达预算上限（{usage['five_hour']}/{usage['budget_5h']}）；"
                "如需强制发送请显式传 force=True/--force。"
            )
        if usage["day"] >= usage["budget_day"]:
            raise QuotaExceededError(
                f"今日普通发送已达预算上限（{usage['day']}/{usage['budget_day']}）；"
                "如需强制发送请显式传 force=True/--force。"
            )
        return usage

    def _find_recent_dedupe(self, content_sha256: str) -> dict[str, Any] | None:
        cutoff = self._now() - self.cfg.dedupe_hours * 3600.0
        for row in reversed(read_jsonl(self.dedupe_log)):
            if row.get("content_sha256") != content_sha256:
                continue
            if float(row.get("ts_unix") or 0) >= cutoff:
                return row
        return None

    def _wait_throttle_unlocked(self) -> float:
        if self.cfg.min_gap_sec <= 0:
            return 0.0
        rows = read_jsonl(self.send_log)
        last_ts = 0.0
        for row in reversed(rows):
            if row.get("status") in ("queued", "unknown"):
                last_ts = float(row.get("ts_unix") or 0)
                if last_ts > 0:
                    break
        if last_ts <= 0:
            return 0.0
        gap = self.cfg.min_gap_sec - (self._now() - last_ts)
        if gap > 0:
            self._sleep(gap)
            return round(gap, 3)
        return 0.0

    # ── Task Ledger Helpers ──────────────────────────────────────────────

    def latest_tasks(self) -> dict[str, dict[str, Any]]:
        """Fold append-only handoffs.jsonl into latest view per task_id."""
        tasks: dict[str, dict[str, Any]] = {}
        for row in read_jsonl(self.handoffs_log):
            tid = str(row.get("task_id") or "").strip()
            if not tid:
                continue
            merged = dict(tasks.get(tid, {}))
            merged.update(row)
            tasks[tid] = merged
        return tasks

    def _latest_revision_dir(self, task_root: Path) -> tuple[int, Path | None]:
        if not task_root.is_dir():
            return 0, None
        max_n = 0
        latest: Path | None = None
        for child in task_root.iterdir():
            if not child.is_dir():
                continue
            m = re.fullmatch(r"r(\d+)", child.name)
            if m:
                n = int(m.group(1))
                if n > max_n:
                    max_n = n
                    latest = child
        return max_n, latest

    def _rewrite_index_unlocked(self) -> None:
        """Regenerate _index.md ONLY on task state transitions."""
        tasks = self.latest_tasks()
        active_rows = [
            t for t in tasks.values()
            if t.get("channel") == "drive" and t.get("state") not in {"archived", "cancelled"}
        ]
        active_rows.sort(key=lambda r: float(r.get("updated_unix") or r.get("created_unix") or 0), reverse=True)
        lines = [
            "# AI-Handoff 活跃交接一览（自动生成，勿手改）",
            "",
            f"> 更新时间：{local_now_text(self._now())}",
            "",
            "| task_id | rev | 状态 | owner | trace_id | 目标摘要 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        if not active_rows:
            lines.append("| （当前无活跃交接） | - | - | - | - | - |")
        else:
            for r in active_rows:
                obj = str(r.get("objective") or "").replace("|", "/").replace("\n", " ")[:60]
                lines.append(
                    f"| `{r.get('task_id')}` | `{r.get('rev', 'r1')}` | `{r.get('state')}` | "
                    f"{r.get('owner', '-')} | `{r.get('trace_id', '-')}` | {obj} |"
                )
        atomic_write_text(self.storage.index_file(), "\n".join(lines) + "\n")

    def _record_transition(self, record: dict[str, Any], *, update_index: bool = True) -> None:
        now = self._now()
        enriched = dict(record)
        enriched.setdefault("updated_at", local_now_text(now))
        enriched["updated_unix"] = now
        append_jsonl(self.handoffs_log, enriched, self.state_dir)
        if update_index and enriched.get("channel") == "drive":
            with file_lock("index-rewrite", self.state_dir, timeout=10.0, now_fn=self._now, sleep_fn=self._sleep):
                self._rewrite_index_unlocked()

    # ── Core Handoff Flow ────────────────────────────────────────────────

    def handoff(
        self,
        *,
        objective: str,
        owner: str = "planner_bot",
        task_name: str = "",
        task_id: str = "",
        task_type: str = "handoff_review",
        project: str = "unspecified",
        files: Sequence[str | Path] = (),
        prompt_text: str = "",
        channel: str = "auto",  # "auto" | "drive" | "manual"
        expected_deliverable: str = "在回复首行原样复述 trace_id 并按目标输出结果",
        new_revision: bool = False,
        wait_override: float | None = None,
        no_send: bool = False,
        force: bool = False,
        allow_sensitive: bool = False,
        allow_oversize: bool = False,
        tag: str | None = None,
    ) -> dict[str, Any]:
        """Stage a Task Bundle (files first, manifest.json last) and optionally ring the bell."""
        objective = (objective or "").strip()
        if not objective:
            raise ValidationError("objective 不能为空")
        if channel not in {"auto", "drive", "manual"}:
            raise ValidationError(f"不支持的通道类型：{channel}")

        text_items, binary_items, stats = validate_inputs(
            files,
            max_files=self.cfg.max_files,
            max_doc_bytes=self.cfg.max_doc_bytes,
            max_video_bytes=self.cfg.max_video_bytes,
            allow_sensitive=allow_sensitive,
            allow_oversize=allow_oversize,
        )

        # Auto-route: video or oversize goes to manual inbox; standard docs go to drive.
        chosen_channel = channel
        if channel == "auto":
            if stats["has_video"] or stats["oversize_warnings"]:
                chosen_channel = "manual"
            else:
                chosen_channel = "drive"

        now = self._now()
        tid = sanitize_slug(task_id) if task_id else make_task_id(task_name or objective[:20], task_type, now_ts=now)

        # Prevent cross-channel split-brain when an existing task has unknown/in-flight bell.
        existing = self.latest_tasks().get(tid)
        if existing and existing.get("state") == "send_unknown":
            raise BridgeError(
                f"任务 {tid} 上一次门铃处于 unknown 状态（message_id={existing.get('message_id')}），"
                "禁止自动重发或改走手动通道，请先执行 verify 查证。"
            )

        origin_tag = origin_envelope.origin_line(owner)
        context_text = bundle_text_files(text_items) if text_items else ""

        # Compute deterministic content fingerprint BEFORE allocating revision / writing disk.
        fp_hasher = hashlib.sha256()
        fp_hasher.update(objective.encode("utf-8"))
        fp_hasher.update(b"\0")
        fp_hasher.update((prompt_text or "").encode("utf-8"))
        fp_hasher.update(b"\0")
        fp_hasher.update(context_text.encode("utf-8"))
        for bp, label in binary_items:
            fp_hasher.update(b"\0")
            fp_hasher.update(label.encode("utf-8"))
            fp_hasher.update(sha256_file(bp).encode("ascii"))
        content_digest = fp_hasher.hexdigest()

        task_root = (
            self.storage.task_active_root(tid)
            if chosen_channel == "drive"
            else (Path(self.cfg.manual_inbox_root) / tid)
        )
        max_rev, latest_dir = self._latest_revision_dir(task_root)
        if latest_dir is not None:
            old_manifest_path = latest_dir / "manifest.json"
            if old_manifest_path.is_file():
                old_manifest = json.loads(old_manifest_path.read_text(encoding="utf-8"))
                if old_manifest.get("content_sha256") == content_digest and not force:
                    return {
                        "ok": True,
                        "idempotent_skip": True,
                        "task_id": tid,
                        "rev": old_manifest.get("rev", f"r{max_rev}"),
                        "trace_id": old_manifest.get("trace_id"),
                        "channel": chosen_channel,
                        "state": existing.get("state") if existing else old_manifest.get("state"),
                        "reason": "same_task_same_digest_skipped",
                    }
            if not new_revision:
                raise RevisionConflictError(
                    f"任务 {tid} 已存在修订 r{max_rev} 且内容不同，禁止覆盖已发布版本；"
                    "如需发新修订请显式传 new_revision=True/--rev。"
                )
            rev = f"r{max_rev + 1}"
        else:
            rev = "r1"

        # Pre-flight quota and 24h global content dedup BEFORE staging files to disk.
        if chosen_channel == "drive" and not no_send:
            self.check_quota(kind=task_type, force=force)
            if not force:
                dup = self._find_recent_dedupe(content_digest)
                if dup is not None:
                    raise DuplicateHandoffError(
                        f"24 小时内已发过完全相同内容（trace_id={dup.get('trace_id')}）；"
                        "如需强制重发请显式传 force=True/--force。"
                    )

        trace_id = make_trace_id(task_type, now_ts=now)
        bundle_dir = task_root / rev
        if bundle_dir.exists():
            raise RevisionConflictError(f"目标修订目录已存在，拒绝覆盖：{bundle_dir}")
        bundle_dir.mkdir(parents=True, exist_ok=False)

        # Write payload files FIRST, manifest.json LAST!
        manifest_files: list[dict[str, Any]] = []
        rel_attachment_list: list[str] = []

        if context_text:
            ctx_path = bundle_dir / "context.txt"
            atomic_write_text(ctx_path, context_text)
            manifest_files.append({
                "rel_path": "context.txt",
                "bytes": ctx_path.stat().st_size,
                "sha256": sha256_file(ctx_path),
            })
            rel_attachment_list.append("context.txt")

        if binary_items:
            att_dir = bundle_dir / "attachments"
            att_dir.mkdir(parents=True, exist_ok=True)
            used_names: set[str] = set()
            for src_path, safe_label in binary_items:
                dst_name = Path(safe_label).name
                stem, suffix = Path(dst_name).stem, Path(dst_name).suffix
                idx = 1
                while dst_name in used_names:
                    dst_name = f"{stem}_{idx}{suffix}"
                    idx += 1
                used_names.add(dst_name)
                dst_path = att_dir / dst_name
                shutil.copy2(src_path, dst_path)
                rel = f"attachments/{dst_name}"
                manifest_files.append({
                    "rel_path": rel,
                    "bytes": dst_path.stat().st_size,
                    "sha256": sha256_file(dst_path),
                })
                rel_attachment_list.append(rel)

        brief_lines = [
            origin_tag,
            "",
            f"# 跨端交接单 · {tid} ({rev})",
            "",
            f"- `trace_id`: `{trace_id}`",
            f"- `task_id`: `{tid}`",
            f"- `rev`: `{rev}`",
            f"- `task_type`: `{task_type}`",
            f"- `owner`: `{owner}`",
            f"- `project`: `{project}`",
            f"- `channel`: `{chosen_channel}`",
            f"- `created_at`: `{local_now_text(now)}`",
            "",
            "## 目标（Objective）",
            "",
            objective,
            "",
        ]
        if prompt_text.strip():
            brief_lines.extend(["## 详细说明", "", prompt_text.strip(), ""])
        if rel_attachment_list:
            brief_lines.append("## 同目录配套文件")
            brief_lines.append("")
            for r in rel_attachment_list:
                brief_lines.append(f"- `{r}`")
            brief_lines.append("")
        brief_lines.extend([
            "## 回复要求",
            "",
            f"- {expected_deliverable}",
            f"- 回复第一行请原样复述：`trace_id: {trace_id}`",
            "",
        ])
        brief_path = bundle_dir / "brief.md"
        atomic_write_text(brief_path, "\n".join(brief_lines))
        manifest_files.insert(0, {
            "rel_path": "brief.md",
            "bytes": brief_path.stat().st_size,
            "sha256": sha256_file(brief_path),
        })

        drive_rel = self.storage.rel_path(brief_path) if chosen_channel == "drive" else ""
        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "task_id": tid,
            "rev": rev,
            "trace_id": trace_id,
            "task_type": task_type,
            "channel": chosen_channel,
            "owner": owner,
            "project": project,
            "objective": objective,
            "origin": origin_tag,
            "created_at": local_now_text(now),
            "created_unix": now,
            "entry_file": "brief.md",
            "drive_path": drive_rel,
            "content_sha256": content_digest,
            "files": manifest_files,
            "expected_deliverable": expected_deliverable,
            "state": "staged",
            "sync_check": {"mode": "none", "verified_remote": False, "wait_sec": 0},
        }
        # Commit marker: manifest.json is written LAST atomically.
        atomic_write_json(bundle_dir / "manifest.json", manifest)

        self._record_transition({
            "task_id": tid,
            "rev": rev,
            "trace_id": trace_id,
            "task_type": task_type,
            "channel": chosen_channel,
            "owner": owner,
            "project": project,
            "objective": objective,
            "drive_path": drive_rel,
            "bundle_dir": str(bundle_dir),
            "content_sha256": content_digest,
            "state": "staged",
            "created_at": manifest["created_at"],
            "created_unix": now,
        })

        if chosen_channel == "manual" or no_send:
            return {
                "ok": True,
                "task_id": tid,
                "rev": rev,
                "trace_id": trace_id,
                "channel": chosen_channel,
                "bundle_dir": str(bundle_dir),
                "drive_path": drive_rel,
                "state": "staged",
                "receipt": {"status": None, "resultKnown": False},
            }

        # Sync verification step (wait_hint or pluggable remote verifier).
        sync_info = self.verifier.verify(bundle_dir, manifest, wait_override=wait_override)
        manifest["sync_check"] = {
            "mode": sync_info.get("mode", "wait_hint"),
            "verified_remote": bool(sync_info.get("verified_remote")),
            "wait_sec": int(sync_info.get("wait_sec") or 0),
        }
        if not sync_info.get("ok"):
            manifest["state"] = "sync_failed"
            atomic_write_json(bundle_dir / "manifest.json", manifest)
            self._record_transition({
                "task_id": tid,
                "rev": rev,
                "trace_id": trace_id,
                "channel": chosen_channel,
                "state": "sync_failed",
                "reason": sync_info.get("reason", "sync_check_failed"),
            })
            rec = receipt_tri.report("remote_bridge", tid, error=str(sync_info.get("reason") or "sync_failed"))
            return {
                "ok": False,
                "task_id": tid,
                "rev": rev,
                "trace_id": trace_id,
                "state": "sync_failed",
                "reason": sync_info.get("reason"),
                "receipt": rec,
            }

        manifest["state"] = "ready_to_bell"
        atomic_write_json(bundle_dir / "manifest.json", manifest)
        self._record_transition({
            "task_id": tid,
            "rev": rev,
            "trace_id": trace_id,
            "channel": chosen_channel,
            "state": "ready_to_bell",
            "sync_check": manifest["sync_check"],
        }, update_index=False)

        if self.bell is None:
            raise BridgeError("未配置 BellProvider，无法发送门铃（测试/只写盘请传 no_send=True）")

        return self._send_bell_transaction(
            manifest=manifest,
            bundle_dir=bundle_dir,
            kind=task_type,
            tag=tag or self.cfg.tag_handoff,
            force=force,
        )

    def _send_bell_transaction(
        self,
        *,
        manifest: dict[str, Any],
        bundle_dir: Path,
        kind: str,
        tag: str,
        force: bool,
    ) -> dict[str, Any]:
        tid = manifest["task_id"]
        rev = manifest["rev"]
        trace_id = manifest["trace_id"]
        drive_rel = manifest["drive_path"]
        owner = manifest["owner"]
        msg_id = origin_envelope.new_id("m")
        attempt_id = make_attempt_id(self._now())
        subject = f"{tag} {tid} ({rev})".strip()
        bell_body = (
            f"{origin_envelope.origin_line(owner)}\n"
            f"trace_id: {trace_id}\n"
            f"task_id: {tid}\n"
            f"rev: {rev}\n"
            f"msg_id: {msg_id}\n"
            f"task_type: {manifest['task_type']}\n"
            f"drive_path: {drive_rel}\n"
            f"objective: {manifest['objective']}\n\n"
            f"说明：正文仅放交接单，实际内容在云盘的 {drive_rel}，"
            "请先读取该文件再执行，回复首行原样复述 trace_id。\n"
        )

        with file_lock("bell-tx", self.state_dir, timeout=30.0, now_fn=self._now, sleep_fn=self._sleep):
            # Re-check quota and dedup INSIDE the cross-process lock.
            self.check_quota(kind=kind, force=force)
            if not force:
                dup = self._find_recent_dedupe(manifest["content_sha256"])
                if dup is not None:
                    raise DuplicateHandoffError(
                        f"24 小时内已发过相同内容（trace_id={dup.get('trace_id')}）"
                    )

            waited = self._wait_throttle_unlocked()

            # Write-Ahead Intent BEFORE invoking network bell.
            intent_ts = self._now()
            append_jsonl(
                self.intents_log,
                {
                    "ts": local_now_text(intent_ts),
                    "ts_unix": intent_ts,
                    "task_id": tid,
                    "rev": rev,
                    "trace_id": trace_id,
                    "msg_id": msg_id,
                    "attempt_id": attempt_id,
                    "subject": subject,
                    "kind": kind,
                    "status": "pending",
                },
                self.state_dir,
            )

            res = self.bell.send(subject=subject, body=bell_body)
            res_status = str(getattr(res, "status", "unknown"))
            res_mid = str(getattr(res, "message_id", "") or "")
            res_reason = str(getattr(res, "reason", "") or "")
            res_ok = bool(getattr(res, "ok", False))
            done_ts = self._now()

            append_jsonl(
                self.send_log,
                {
                    "ts": local_now_text(done_ts),
                    "ts_unix": done_ts,
                    "task_id": tid,
                    "rev": rev,
                    "trace_id": trace_id,
                    "msg_id": msg_id,
                    "attempt_id": attempt_id,
                    "message_id": res_mid,
                    "kind": kind,
                    "subject": subject,
                    "ok": res_ok,
                    "status": res_status,
                    "reason": res_reason,
                    "throttle_waited_sec": waited,
                },
                self.state_dir,
            )

            if res_status == "queued" and res_ok:
                append_jsonl(
                    self.dedupe_log,
                    {
                        "ts": local_now_text(done_ts),
                        "ts_unix": done_ts,
                        "content_sha256": manifest["content_sha256"],
                        "task_id": tid,
                        "trace_id": trace_id,
                    },
                    self.state_dir,
                )
                new_state = "belled"
                rec = receipt_tri.report(
                    "remote_bridge",
                    tid,
                    accepted=True,
                    landed=False,
                    reason=f"门铃已入箱排队（message_id={res_mid}），尚无进入云端会话证据",
                )
            elif res_status == "unknown":
                new_state = "send_unknown"
                rec = receipt_tri.report(
                    "remote_bridge",
                    tid,
                    timeout=True,
                    reason=f"DATA 提交后结果未知（message_id={res_mid}）：{res_reason}，已停自动重发",
                )
            else:
                new_state = "send_refused"
                rec = receipt_tri.report(
                    "remote_bridge",
                    tid,
                    error=res_reason or "bell_refused",
                )

        manifest["state"] = new_state
        manifest["message_id"] = res_mid
        manifest["msg_id"] = msg_id
        manifest["attempt_id"] = attempt_id
        atomic_write_json(bundle_dir / "manifest.json", manifest)
        self._record_transition({
            "task_id": tid,
            "rev": rev,
            "trace_id": trace_id,
            "msg_id": msg_id,
            "attempt_id": attempt_id,
            "message_id": res_mid,
            "channel": manifest["channel"],
            "state": new_state,
            "receipt_status": rec.get("status"),
            "reason": res_reason,
        })
        return {
            "ok": new_state == "belled",
            "task_id": tid,
            "rev": rev,
            "trace_id": trace_id,
            "msg_id": msg_id,
            "attempt_id": attempt_id,
            "message_id": res_mid,
            "state": new_state,
            "bundle_dir": str(bundle_dir),
            "drive_path": drive_rel,
            "receipt": rec,
        }

    # ── Verify / Ack / Collect / Archive ─────────────────────────────────

    def verify(self, *, message_id: str, task_id: str = "") -> dict[str, Any]:
        """Verify an exact Message-ID in IMAP to resolve an ``unknown`` send."""
        if self.bell is None:
            raise BridgeError("未配置 BellProvider，无法执行回查")
        res = self.bell.verify_message_id(message_id)
        if res.get("ok") and res.get("found") and task_id:
            tasks = self.latest_tasks()
            row = tasks.get(task_id)
            if row and row.get("state") == "send_unknown":
                self._record_transition({
                    "task_id": task_id,
                    "rev": row.get("rev", "r1"),
                    "trace_id": row.get("trace_id"),
                    "message_id": message_id,
                    "channel": row.get("channel", "drive"),
                    "state": "belled",
                    "imap_verified": True,
                    "reason": "exact_message_id_verified_in_inbox",
                })
        return res

    def ack(self, *, trace_id: str, by: str = "user", evidence: str = "") -> dict[str, Any]:
        """Record verified evidence that the remote agent replied with matching trace_id."""
        if not evidence.strip():
            raise ValidationError("ack 必须提供非空 evidence（例如回复定位/摘要）")
        tasks = self.latest_tasks()
        matched = None
        for row in tasks.values():
            if row.get("trace_id") == trace_id:
                matched = row
                break
        if matched is None:
            raise BridgeError(f"找不到 trace_id={trace_id} 的任务记录")

        now = self._now()
        tid = matched["task_id"]
        rec = receipt_tri.report(
            "remote_bridge",
            tid,
            accepted=True,
            landed=True,
            reply=True,
            reason=f"{by} 确认收到带 trace_id 的回复：{evidence}",
        )
        self._record_transition({
            "task_id": tid,
            "rev": matched.get("rev", "r1"),
            "trace_id": trace_id,
            "channel": matched.get("channel", "drive"),
            "state": "acked",
            "acked_by": by,
            "ack_evidence": evidence,
            "acked_at": local_now_text(now),
            "acked_unix": now,
            "receipt_status": rec.get("status"),
        })
        return {"ok": True, "task_id": tid, "trace_id": trace_id, "state": "acked", "receipt": rec}

    def collect(
        self,
        *,
        task_id: str,
        deliver_to: str | Path,
        source_file: str | Path | None = None,
        by: str = "planner_bot",
        evidence: str = "",
    ) -> dict[str, Any]:
        """Collect remote agent output from outbox, move into project, and archive active bundle."""
        tasks = self.latest_tasks()
        row = tasks.get(task_id)
        if row is None:
            raise BridgeError(f"找不到 task_id={task_id} 的交接记录")

        # Locate source deliverable (explicit file, cloud outbox/<task_id>/, or local manual outbox).
        candidates: list[Path] = []
        if source_file is not None:
            p = Path(source_file).resolve()
            if not p.is_file():
                raise ValidationError(f"指定收货文件不存在：{source_file}")
            candidates.append(p)
        else:
            for root in (self.storage.outbox_dir() / task_id, Path(self.cfg.manual_outbox_root)):
                if root.is_dir():
                    for child in sorted(root.iterdir()):
                        if child.is_file() and child.name.lower() != "readme.md":
                            candidates.append(child)
        if not candidates:
            raise BridgeError(f"outbox 中未找到待收货文件（task_id={task_id}）")

        dest_dir = Path(deliver_to).expanduser().resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
        month = datetime.fromtimestamp(self._now()).astimezone().strftime("%Y-%m")
        prev_collections = read_jsonl(self.collect_log)
        imported_keys = {(c.get("task_id"), c.get("sha256")) for c in prev_collections}

        moved_files: list[str] = []
        skipped_dups: list[str] = []
        for src in candidates:
            digest = sha256_file(src)
            if (task_id, digest) in imported_keys:
                skipped_dups.append(src.name)
                continue
            target = dest_dir / src.name
            if target.exists():
                target = dest_dir / f"{src.stem}_{task_id}{src.suffix}"
            shutil.copy2(src, target)
            # Move original outbox file into outbox/archived/YYYY-MM/
            outbox_arch = src.parent / "archived" / month
            outbox_arch.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(outbox_arch / src.name))
            append_jsonl(
                self.collect_log,
                {
                    "ts": local_now_text(self._now()),
                    "ts_unix": self._now(),
                    "task_id": task_id,
                    "trace_id": row.get("trace_id"),
                    "sha256": digest,
                    "delivered_to": str(target),
                    "collected_by": by,
                },
                self.state_dir,
            )
            moved_files.append(str(target))

        # Archive active bundle atomically if present.
        archived_bundle = self._archive_task_dir(task_id, row.get("channel", "drive"), month)
        self._record_transition({
            "task_id": task_id,
            "rev": row.get("rev", "r1"),
            "trace_id": row.get("trace_id"),
            "channel": row.get("channel", "drive"),
            "state": "archived",
            "collected_by": by,
            "ack_evidence": evidence or f"collected {len(moved_files)} file(s)",
            "archived_to": str(archived_bundle) if archived_bundle else "",
        })
        return {
            "ok": True,
            "task_id": task_id,
            "moved_files": moved_files,
            "skipped_duplicates": skipped_dups,
            "archived_bundle": str(archived_bundle) if archived_bundle else "",
            "state": "archived",
        }

    def _archive_task_dir(self, task_id: str, channel: str, month: str) -> Path | None:
        if channel == "drive":
            src = self.storage.task_active_root(task_id)
            dst = self.storage.archive_dir(task_id, month)
        else:
            src = Path(self.cfg.manual_inbox_root) / sanitize_slug(task_id)
            dst = Path(self.cfg.manual_inbox_root) / "archived" / month / sanitize_slug(task_id)
        if not src.exists():
            return None
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst = dst.with_name(f"{dst.name}-{secrets.token_hex(2)}")
        shutil.move(str(src), str(dst))
        return dst

    def archive(self, *, acked_hours: float = 24.0, stale_days: float = 7.0) -> dict[str, Any]:
        """Move acked tasks older than ``acked_hours`` to archive; warn on stale unacked tasks."""
        now = self._now()
        month = datetime.fromtimestamp(now).astimezone().strftime("%Y-%m")
        archived: list[str] = []
        stale_warnings: list[dict[str, Any]] = []

        for tid, row in self.latest_tasks().items():
            state = row.get("state")
            if state == "acked":
                acked_ts = float(row.get("acked_unix") or row.get("updated_unix") or 0)
                if now - acked_ts >= acked_hours * 3600.0:
                    dst = self._archive_task_dir(tid, row.get("channel", "drive"), month)
                    self._record_transition({
                        "task_id": tid,
                        "rev": row.get("rev", "r1"),
                        "trace_id": row.get("trace_id"),
                        "channel": row.get("channel", "drive"),
                        "state": "archived",
                        "archived_to": str(dst) if dst else "",
                    })
                    archived.append(tid)
            elif state in {"belled", "staged", "ready_to_bell", "send_unknown"}:
                created_ts = float(row.get("created_unix") or row.get("updated_unix") or 0)
                if created_ts > 0 and now - created_ts >= stale_days * 86400.0:
                    stale_warnings.append({
                        "task_id": tid,
                        "state": state,
                        "trace_id": row.get("trace_id"),
                        "age_days": round((now - created_ts) / 86400.0, 1),
                    })
        return {"archived": archived, "stale_warnings": stale_warnings}

    def status(self) -> dict[str, Any]:
        tasks = self.latest_tasks()
        by_state: dict[str, int] = {}
        for row in tasks.values():
            st = str(row.get("state") or "unknown")
            by_state[st] = by_state.get(st, 0) + 1
        bells = read_jsonl(self.send_log)
        return {
            "task_total": len(tasks),
            "by_state": by_state,
            "bell_total": len(bells),
            "quota": self.quota_usage(),
            "last_bell": bells[-1] if bells else None,
        }

    def doctor(self) -> dict[str, Any]:
        state_writable = False
        try:
            probe = self.state_dir / ".doctor_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            state_writable = True
        except OSError:
            state_writable = False
        return {
            "python": sys.version.split()[0],
            "state_dir": str(self.state_dir),
            "state_writable": state_writable,
            "storage_root_exists": self.cfg.storage_root.exists(),
            "manual_inbox_exists": self.cfg.manual_inbox_root.exists(),
            "bell_configured": self.bell is not None,
            "quota": self.quota_usage(),
        }


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generic asynchronous remote-AI bridge CLI.")
    p.add_argument("--config", type=Path, required=True, help="Path to remote-bridge JSON config")
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("handoff", help="Stage a Task Bundle and optionally ring the doorbell")
    h.add_argument("--task", default="", help="Short task name")
    h.add_argument("--task-id", default="", help="Explicit task_id (for revisions)")
    h.add_argument("--task-type", default="handoff_review")
    h.add_argument("--owner", default="planner_bot")
    h.add_argument("--project", default="unspecified")
    h.add_argument("--objective", required=True)
    h.add_argument("--files", nargs="*", default=[])
    h.add_argument("--channel", choices=("auto", "drive", "manual"), default="auto")
    h.add_argument("--rev", action="store_true", help="Create next immutable revision (r2, r3, ...)")
    h.add_argument("--wait", type=float, default=None)
    h.add_argument("--no-send", action="store_true")
    h.add_argument("--force", action="store_true")
    h.add_argument("--allow-sensitive", action="store_true")
    h.add_argument("--allow-oversize", action="store_true")

    a = sub.add_parser("ack", help="Mark a trace_id as acked/consumed with evidence")
    a.add_argument("--trace-id", required=True)
    a.add_argument("--by", default="user")
    a.add_argument("--evidence", required=True)

    c = sub.add_parser("collect", help="Collect output from outbox and archive task bundle")
    c.add_argument("--task-id", required=True)
    c.add_argument("--deliver-to", required=True)
    c.add_argument("--source-file", default=None)
    c.add_argument("--by", default="planner_bot")

    ar = sub.add_parser("archive", help="Archive aged acked tasks and report stale tasks")
    ar.add_argument("--acked-hours", type=float, default=24.0)
    ar.add_argument("--stale-days", type=float, default=7.0)

    sub.add_parser("status", help="Show bridge status summary")
    sub.add_parser("quota", help="Show current outbound budget usage")
    sub.add_parser("doctor", help="Check local runtime health")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    cfg = BridgeConfig.from_file(args.config)
    bridge = RemoteBridge(cfg)
    if args.cmd == "handoff":
        out = bridge.handoff(
            objective=args.objective,
            owner=args.owner,
            task_name=args.task,
            task_id=args.task_id,
            task_type=args.task_type,
            project=args.project,
            files=args.files,
            channel=args.channel,
            new_revision=args.rev,
            wait_override=args.wait,
            no_send=args.no_send,
            force=args.force,
            allow_sensitive=args.allow_sensitive,
            allow_oversize=args.allow_oversize,
        )
    elif args.cmd == "ack":
        out = bridge.ack(trace_id=args.trace_id, by=args.by, evidence=args.evidence)
    elif args.cmd == "collect":
        out = bridge.collect(
            task_id=args.task_id,
            deliver_to=args.deliver_to,
            source_file=args.source_file,
            by=args.by,
        )
    elif args.cmd == "archive":
        out = bridge.archive(acked_hours=args.acked_hours, stale_days=args.stale_days)
    elif args.cmd == "status":
        out = bridge.status()
    elif args.cmd == "quota":
        out = bridge.quota_usage()
    else:
        out = bridge.doctor()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
