#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""remote_bridge.py — Generic asynchronous remote-AI collaboration bridge (Storage + Doorbell).

Bridges local multi-AI workspaces with cloud/web AI agents that cannot listen on local ports
(e.g., web/desktop chat apps with cloud-drive read access + email trigger automation).

Core guarantees:
- Task Bundle layout: ``active/<task_id>/r<N>/`` with payload written first and
  ``manifest.json`` written atomically LAST (schema_version=1).
- Split fingerprints: ``input_sha256`` (deterministic input digest for idempotency) and
  ``content_sha256`` (rendered bundle files digest for integrity verification).
- Immutable revisions & task locking: same task_id + same input_sha256 skips idempotently
  once belled/acked/archived (or resumes cleanly if previously staged with ``--no-send``);
  same task_id + different content refuses unless ``new_revision=True`` (allocates ``r2``,
  never overwrites ``r1``).
- Cross-channel fork protection: one ``task_id`` cannot fork into both ``drive`` and
  ``manual`` channels, and any unresolved WAL intent or ``send_unknown`` blocks further
  sends until reconciled via exact ``Message-ID`` ``verify``.
- Pre-send fixed Message-ID in WAL (``send_intents.jsonl``) + PID-aware cross-process lock
  (never steals a live holder's lock).
- Strict ``receipt_tri`` alignment: SMTP/IMAP acceptance is at most ``queued``; post-DATA
  ambiguity is ``unknown``; only explicit evidence-backed ``ack`` or verified ``collect``
  advances to ``consumed``.
- Standard ``ORIGIN`` trust header on both ``brief.md`` and doorbell payloads.
- Clean standalone import with zero host-specific paths or personal identifiers.

License: MIT.
"""
from __future__ import annotations

import argparse
import ctypes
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
import smtp_bell  # noqa: E402

SCHEMA_VERSION = 1

TEXT_EXTS = {
    ".txt", ".md", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css", ".scss",
    ".ps1", ".cmd", ".bat", ".sh", ".sql", ".csv", ".xml", ".rst", ".log",
}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
CLOUD_POINTER_EXTS = {".gdoc", ".gsheet", ".gslides", ".gsite", ".gdraw", ".gform"}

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

_FILE_URI_RE = re.compile(r"file:///[^\s\"'<>|)\]]+", re.IGNORECASE)
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9_.-]+\\[^\s\"'<>|)\]]+")
_WIN_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|)\]]+")
_UNIX_HOME_RE = re.compile(r"/(?:Users|home)/[^/\s\"'<>|)\]]+(?:/[^\s\"'<>|)\]]*)?")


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


def compute_bundle_content_sha256(bundle_dir: Path, file_entries: Sequence[dict[str, Any]]) -> str:
    """Deterministic digest of rendered bundle files ordered by ``rel_path``."""
    h = hashlib.sha256()
    for entry in sorted(file_entries, key=lambda e: str(e.get("rel_path") or "")):
        rel = str(entry["rel_path"])
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update((bundle_dir / rel).read_bytes())
        h.update(b"\0")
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


def redact_local_paths(text: str) -> str:
    """Replace Windows drive paths, UNC paths, file URIs, and user home paths inside text."""
    def _keep_leaf(match: re.Match[str]) -> str:
        raw = match.group(0).rstrip(".,;:")
        leaf = re.split(r"[\\/]", raw)[-1]
        return f"<LOCAL_PATH>/{leaf}" if leaf else "<LOCAL_PATH>"

    out = _FILE_URI_RE.sub(_keep_leaf, text)
    out = _UNC_PATH_RE.sub(_keep_leaf, out)
    out = _WIN_ABS_PATH_RE.sub(_keep_leaf, out)
    out = _UNIX_HOME_RE.sub(_keep_leaf, out)
    return out


def validate_inputs(
    files: Sequence[str | Path],
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_doc_bytes: int = DEFAULT_MAX_DOC_BYTES,
    max_video_bytes: int = DEFAULT_MAX_VIDEO_BYTES,
    allow_sensitive: bool = False,
    allow_oversize: bool = False,
) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]], dict[str, Any]]:
    """Validate and classify input files BEFORE writing anything to disk."""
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
    """Merge multiple text files into one clean context blob with local absolute paths redacted."""
    parts: list[str] = []
    for path, safe_label in text_items:
        content = path.read_text(encoding="utf-8", errors="replace")
        cleaned = redact_local_paths(content).rstrip()
        parts.append(f"===== FILE: {safe_label} =====\n{cleaned}\n")
    return "\n".join(parts).strip() + ("\n" if parts else "")


def _pid_is_alive(pid: int) -> bool:
    """Check whether a local process ID is still running."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # Error 5 (ACCESS_DENIED) means process exists but owned by another user/elevated.
            return ctypes.get_last_error() == 5 or kernel32.GetLastError() == 5
        try:
            exit_code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@contextmanager
def file_lock(
    name: str,
    state_dir: Path,
    *,
    timeout: float = 15.0,
    stale_after: float = 120.0,
    now_fn: Callable[[], float] = time.time,
    sleep_fn: Callable[[float], None] = time.sleep,
    pid_alive_fn: Callable[[int], bool] = _pid_is_alive,
) -> Iterator[Path]:
    """Cross-process exclusive lock file.

    Never steals a lock held by a live local PID (even if a simulated clock advances);
    only reclaims expired locks whose owning PID is no longer alive.
    """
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
                owner_pid = -1
                lock_age = None
                raw_txt = lock_path.read_text(encoding="ascii", errors="ignore").strip().split()
                if len(raw_txt) >= 1:
                    owner_pid = int(raw_txt[0])
                if len(raw_txt) >= 2:
                    lock_age = now_fn() - float(raw_txt[1])
                if lock_age is None:
                    lock_age = now_fn() - lock_path.stat().st_mtime
                if lock_age > stale_after and not pid_alive_fn(owner_pid):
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
    """Storage provider backed by any locally mounted cloud-sync folder."""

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
    """Honest local-mirror staging check: verifies file bytes & sha256 against manifest,
    waits ``min(120, max(25, n*5))``, and explicitly marks ``verified_remote=False``."""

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
            rel = str(entry.get("rel_path") or "")
            fp = bundle_dir / rel
            if not fp.is_file():
                return {
                    "ok": False,
                    "mode": "wait_hint",
                    "verified_remote": False,
                    "wait_sec": 0,
                    "reason": f"missing_staged_file:{rel}",
                }
            expected_bytes = entry.get("bytes")
            if expected_bytes is not None and fp.stat().st_size != int(expected_bytes):
                return {
                    "ok": False,
                    "mode": "wait_hint",
                    "verified_remote": False,
                    "wait_sec": 0,
                    "reason": f"size_mismatch:{rel}",
                }
            expected_sha = str(entry.get("sha256") or "")
            if expected_sha and sha256_file(fp) != expected_sha:
                return {
                    "ok": False,
                    "mode": "wait_hint",
                    "verified_remote": False,
                    "wait_sec": 0,
                    "reason": f"sha256_mismatch:{rel}",
                }
        wait_sec = compute_sync_wait(len(files), override=wait_override)
        if wait_sec > 0:
            self._sleep(wait_sec)
        return {
            "ok": True,
            "mode": "wait_hint",
            "verified_remote": False,
            "wait_sec": wait_sec,
            "reason": "local_manifest_digest_verified_wait_hint_elapsed",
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
    msgid_domain: str = smtp_bell.DEFAULT_MSGID_DOMAIN
    secrets_file: Path | None = None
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

        sf_raw = raw.get("secrets_file")
        sf = None
        if sf_raw:
            sf_p = Path(str(sf_raw)).expanduser()
            sf = sf_p if sf_p.is_absolute() else (base / sf_p).resolve()

        return cls(
            state_dir=_p("state_dir", "./_state/remote_bridge"),
            storage_root=_p("storage_root", "./cloud_mirror"),
            manual_inbox_root=_p("manual_inbox_root", "./manual/inbox"),
            manual_outbox_root=_p("manual_outbox_root", "./manual/outbox"),
            handoff_namespace=str(raw.get("handoff_namespace") or "AI-Handoff"),
            tag_handoff=str(raw.get("tag_handoff") or "[BRIDGE-HANDOFF]"),
            tag_test=str(raw.get("tag_test") or "[BRIDGE-TEST]"),
            msgid_domain=str(raw.get("msgid_domain") or smtp_bell.DEFAULT_MSGID_DOMAIN),
            secrets_file=sf,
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

    # ── Quota, Dedup & Unresolved WAL Intents ────────────────────────────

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

    def _find_recent_dedupe(self, input_sha256: str) -> dict[str, Any] | None:
        cutoff = self._now() - self.cfg.dedupe_hours * 3600.0
        for row in reversed(read_jsonl(self.dedupe_log)):
            key = row.get("input_sha256") or row.get("content_sha256")
            if key != input_sha256:
                continue
            if float(row.get("ts_unix") or 0) >= cutoff:
                return row
        return None

    def unresolved_intents(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """Return WAL send intents that have NOT reached a terminal resolved state."""
        resolved_attempts: set[str] = set()
        resolved_mids: set[str] = set()
        for row in read_jsonl(self.send_log):
            st = row.get("status")
            if st in ("queued", "refused"):
                if row.get("attempt_id"):
                    resolved_attempts.add(str(row["attempt_id"]))
                if row.get("message_id"):
                    resolved_mids.add(smtp_bell.normalize_message_id(str(row["message_id"])))
        for row in read_jsonl(self.handoffs_log):
            if row.get("imap_verified") is True and row.get("message_id"):
                resolved_mids.add(smtp_bell.normalize_message_id(str(row["message_id"])))

        pending: list[dict[str, Any]] = []
        for intent in read_jsonl(self.intents_log):
            if task_id and intent.get("task_id") != task_id:
                continue
            att = str(intent.get("attempt_id") or "")
            mid_norm = smtp_bell.normalize_message_id(str(intent.get("message_id") or ""))
            if att in resolved_attempts or (mid_norm and mid_norm in resolved_mids):
                continue
            pending.append(intent)
        return pending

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

    def _resolve_origin_addr(self, task_id: str, rev: str, trace_id: str, explicit: str = "") -> str:
        """同一 (task_id, rev, trace_id) 三元组固定首次非空精确回程地址；缺任一项不继承。"""
        fallback = (explicit or "").strip()
        if not (task_id and rev and trace_id):
            return fallback
        for row in read_jsonl(self.handoffs_log):
            if str(row.get("task_id") or "") != task_id:
                continue
            if str(row.get("rev") or "") != rev:
                continue
            if str(row.get("trace_id") or "") != trace_id:
                continue
            addr = str(row.get("origin_addr") or "").strip()
            if addr:
                return addr
        return fallback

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
        origin_addr: str = "",
        auto_wake: bool | None = None,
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

        chosen_channel = channel
        if channel == "auto":
            if stats["has_video"] or stats["oversize_warnings"]:
                chosen_channel = "manual"
            else:
                chosen_channel = "drive"

        # Fail fast BEFORE staging anything if drive bell is requested without a BellProvider.
        if chosen_channel == "drive" and not no_send and self.bell is None:
            raise BridgeError("未配置 BellProvider，无法发送门铃（请配置 SMTP 凭据或传 no_send=True/--no-send）")

        now = self._now()
        tid = sanitize_slug(task_id) if task_id else make_task_id(task_name or objective[:20], task_type, now_ts=now)

        origin_tag = origin_envelope.origin_line(owner)
        context_text = bundle_text_files(text_items) if text_items else ""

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
        input_digest = fp_hasher.hexdigest()

        # Lock per task_id so concurrent writers cannot fork channels or race on rN creation.
        with file_lock(f"task-{tid}", self.state_dir, timeout=15.0, now_fn=self._now, sleep_fn=self._sleep):
            existing = self.latest_tasks().get(tid)

            # Block if ANY unresolved WAL intent or send_unknown exists for this task_id.
            pending_intents = self.unresolved_intents(tid)
            if (existing and existing.get("state") == "send_unknown") or pending_intents:
                mid = (existing or {}).get("message_id") or (pending_intents[-1].get("message_id") if pending_intents else "")
                raise BridgeError(
                    f"任务 {tid} 存在未决或 unknown 发送意图（message_id={mid}），"
                    "禁止重发或跨通道分叉，请先执行 verify 查证。"
                )

            # Prevent cross-channel fork: existing task on drive cannot be created on manual (and vice versa).
            drive_root = self.storage.task_active_root(tid)
            manual_root = Path(self.cfg.manual_inbox_root) / tid
            existing_ch = (existing or {}).get("channel")
            if existing_ch and existing_ch != chosen_channel:
                raise BridgeError(
                    f"任务 {tid} 已登记在通道 {existing_ch}，禁止分叉到通道 {chosen_channel}。"
                )
            if chosen_channel == "manual" and drive_root.exists():
                raise BridgeError(f"任务 {tid} 已在云盘 active 目录存在，禁止分叉到手工通道。")
            if chosen_channel == "drive" and manual_root.exists():
                raise BridgeError(f"任务 {tid} 已在手工 inbox 目录存在，禁止分叉到云盘通道。")

            task_root = drive_root if chosen_channel == "drive" else manual_root
            max_rev, latest_dir = self._latest_revision_dir(task_root)
            resume_manifest: dict[str, Any] | None = None
            resume_dir: Path | None = None

            if latest_dir is not None:
                old_manifest_path = latest_dir / "manifest.json"
                if old_manifest_path.is_file():
                    old_manifest = json.loads(old_manifest_path.read_text(encoding="utf-8"))
                    old_input_sha = old_manifest.get("input_sha256") or old_manifest.get("content_sha256")
                    if old_input_sha == input_digest and not force:
                        cur_state = (existing or {}).get("state") or old_manifest.get("state")
                        # If previously staged with --no-send, and now caller wants to send on drive -> resume!
                        if chosen_channel == "drive" and not no_send and cur_state in {"staged", "ready_to_bell"}:
                            resume_manifest = old_manifest
                            resume_dir = latest_dir
                        else:
                            return {
                                "ok": True,
                                "idempotent_skip": True,
                                "task_id": tid,
                                "rev": old_manifest.get("rev", f"r{max_rev}"),
                                "trace_id": old_manifest.get("trace_id"),
                                "channel": chosen_channel,
                                "state": cur_state,
                                "reason": "same_task_same_digest_skipped",
                            }
                if resume_manifest is None:
                    if not new_revision:
                        raise RevisionConflictError(
                            f"任务 {tid} 已存在修订 r{max_rev} 且内容不同，禁止覆盖已发布版本；"
                            "如需发新修订请显式传 new_revision=True/--rev。"
                        )
                    rev = f"r{max_rev + 1}"
                else:
                    rev = str(resume_manifest.get("rev") or f"r{max_rev}")
            else:
                rev = "r1"

            # Pre-flight quota and 24h global content dedup BEFORE staging files to disk.
            if chosen_channel == "drive" and not no_send:
                self.check_quota(kind=task_type, force=force)
                if not force:
                    dup = self._find_recent_dedupe(input_digest)
                    if dup is not None:
                        raise DuplicateHandoffError(
                            f"24 小时内已发过完全相同内容（trace_id={dup.get('trace_id')}）；"
                            "如需强制重发请显式传 force=True/--force。"
                        )

            if resume_manifest is not None and resume_dir is not None:
                manifest = resume_manifest
                bundle_dir = resume_dir
                trace_id = str(manifest["trace_id"])
                drive_rel = str(manifest.get("drive_path") or "")
            else:
                trace_id = make_trace_id(task_type, now_ts=now)
                bundle_dir = task_root / rev
                if bundle_dir.exists():
                    raise RevisionConflictError(f"目标修订目录已存在，拒绝覆盖：{bundle_dir}")

                # Stage into sibling temp dir and atomically publish via os.replace / rename (no partial rN).
                task_root.mkdir(parents=True, exist_ok=True)
                staging_dir = Path(tempfile.mkdtemp(prefix=f".{rev}.staging.", dir=str(task_root)))
                try:
                    manifest_files: list[dict[str, Any]] = []
                    rel_attachment_list: list[str] = []

                    if context_text:
                        ctx_path = staging_dir / "context.txt"
                        atomic_write_text(ctx_path, context_text)
                        manifest_files.append({
                            "rel_path": "context.txt",
                            "bytes": ctx_path.stat().st_size,
                            "sha256": sha256_file(ctx_path),
                        })
                        rel_attachment_list.append("context.txt")

                    if binary_items:
                        att_dir = staging_dir / "attachments"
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
                        brief_lines.extend(["## 详细说明", "", redact_local_paths(prompt_text.strip()), ""])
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
                    brief_path = staging_dir / "brief.md"
                    atomic_write_text(brief_path, "\n".join(brief_lines))
                    manifest_files.insert(0, {
                        "rel_path": "brief.md",
                        "bytes": brief_path.stat().st_size,
                        "sha256": sha256_file(brief_path),
                    })

                    bundle_content_sha = compute_bundle_content_sha256(staging_dir, manifest_files)
                    drive_rel = self.storage.rel_path(bundle_dir / "brief.md") if chosen_channel == "drive" else ""
                    manifest = {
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
                        "input_sha256": input_digest,
                        "content_sha256": bundle_content_sha,
                        "files": manifest_files,
                        "expected_deliverable": expected_deliverable,
                        "state": "staged",
                        "sync_check": {"mode": "manual" if chosen_channel == "manual" else "none", "verified_remote": False, "wait_sec": 0},
                    }
                    # Commit marker: manifest.json written LAST atomically inside staging dir, then publish dir.
                    atomic_write_json(staging_dir / "manifest.json", manifest)
                    if bundle_dir.exists():
                        raise RevisionConflictError(f"目标修订目录已存在，拒绝覆盖：{bundle_dir}")
                    os.rename(staging_dir, bundle_dir)
                except Exception:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise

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
                    "input_sha256": input_digest,
                    "content_sha256": manifest["content_sha256"],
                    "state": "staged",
                    "created_at": manifest["created_at"],
                    "created_unix": now,
                    **({"origin_addr": self._resolve_origin_addr(tid, rev, trace_id, origin_addr)}
                       if self._resolve_origin_addr(tid, rev, trace_id, origin_addr) else {}),
                })

            resolved_origin_addr = self._resolve_origin_addr(tid, rev, trace_id, origin_addr)
            resolved_auto_wake = (chosen_channel == "drive") if auto_wake is None else bool(auto_wake)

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
                    "bundle_dir": str(bundle_dir),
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
                **({"origin_addr": resolved_origin_addr} if resolved_origin_addr else {}),
            }, update_index=False)

            return self._send_bell_transaction(
                manifest=manifest,
                bundle_dir=bundle_dir,
                kind=task_type,
                tag=tag or self.cfg.tag_handoff,
                force=force,
                origin_addr=resolved_origin_addr,
                auto_wake=resolved_auto_wake,
            )

    def _send_bell_transaction(
        self,
        *,
        manifest: dict[str, Any],
        bundle_dir: Path,
        kind: str,
        tag: str,
        force: bool,
        origin_addr: str = "",
        auto_wake: bool = True,
    ) -> dict[str, Any]:
        tid = manifest["task_id"]
        rev = manifest["rev"]
        trace_id = manifest["trace_id"]
        drive_rel = manifest["drive_path"]
        owner = manifest["owner"]
        input_sha = manifest.get("input_sha256") or manifest["content_sha256"]
        msg_id = origin_envelope.new_id("m")
        attempt_id = make_attempt_id(self._now())
        # Pre-generate deterministic Message-ID BEFORE writing WAL intent so crash recovery knows the exact ID!
        planned_message_id = smtp_bell.generate_message_id(domain=self.cfg.msgid_domain)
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
            if self.unresolved_intents(tid):
                raise BridgeError(f"任务 {tid} 存在未决发送意图，已阻断重发。")
            self.check_quota(kind=kind, force=force)
            if not force:
                dup = self._find_recent_dedupe(input_sha)
                if dup is not None:
                    raise DuplicateHandoffError(
                        f"24 小时内已发过相同内容（trace_id={dup.get('trace_id')}）"
                    )

            waited = self._wait_throttle_unlocked()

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
                    "message_id": planned_message_id,
                    "subject": subject,
                    "kind": kind,
                    "status": "pending",
                },
                self.state_dir,
            )

            res = self.bell.send(subject=subject, body=bell_body, message_id=planned_message_id)
            res_status = str(getattr(res, "status", "unknown"))
            res_mid = str(getattr(res, "message_id", "") or planned_message_id)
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
                        "input_sha256": input_sha,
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
            "auto_wake": bool(auto_wake),
            **({"origin_addr": origin_addr} if origin_addr else {}),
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

    def _task_pending_message_ids(self, task_id: str, rev: str = "") -> set[str]:
        """Return ONLY unresolved/unknown Message-IDs bound to ``task_id`` (and ``rev``)."""
        pending: set[str] = set()
        for intent in self.unresolved_intents(task_id):
            if rev and str(intent.get("rev") or "") != rev:
                continue
            mid = smtp_bell.normalize_message_id(str(intent.get("message_id") or ""))
            if mid:
                pending.add(mid)
        row = self.latest_tasks().get(task_id)
        if row and row.get("state") == "send_unknown":
            if not rev or str(row.get("rev") or "") == rev:
                mid = smtp_bell.normalize_message_id(str(row.get("message_id") or ""))
                if mid:
                    pending.add(mid)
        return pending

    def _task_known_message_ids(self, task_id: str, rev: str = "") -> set[str]:
        known: set[str] = set()
        row = self.latest_tasks().get(task_id)
        if row and row.get("message_id") and (not rev or str(row.get("rev") or "") == rev):
            known.add(smtp_bell.normalize_message_id(str(row["message_id"])))
        for intent in read_jsonl(self.intents_log):
            if intent.get("task_id") == task_id and intent.get("message_id"):
                if not rev or str(intent.get("rev") or "") == rev:
                    known.add(smtp_bell.normalize_message_id(str(intent["message_id"])))
        for srow in read_jsonl(self.send_log):
            if srow.get("task_id") == task_id and srow.get("message_id"):
                if not rev or str(srow.get("rev") or "") == rev:
                    known.add(smtp_bell.normalize_message_id(str(srow["message_id"])))
        return {m for m in known if m}

    def verify(self, *, message_id: str, task_id: str = "", rev: str = "") -> dict[str, Any]:
        """Verify an exact Message-ID in IMAP to resolve an ``unknown``/pending send.

        When ``task_id`` is provided, ``message_id`` MUST match the specific target
        revision's recorded attempt (defaulting to the latest revision). If the task
        is in ``send_unknown`` or has unresolved intents, ONLY an unresolved Message-ID
        for that revision can reconcile it — an older resolved revision's ID (e.g. r1)
        is strictly rejected and can NEVER promote a newer unknown revision (e.g. r2).
        """
        if self.bell is None:
            raise BridgeError("未配置 BellProvider，无法执行回查")
        norm_mid = smtp_bell.normalize_message_id(message_id)
        if not norm_mid:
            raise ValidationError("message_id 不能为空")

        target_rev = rev
        pending_for_rev: set[str] = set()
        if task_id:
            row = self.latest_tasks().get(task_id)
            if not target_rev and row:
                target_rev = str(row.get("rev") or "")
            pending_for_rev = self._task_pending_message_ids(task_id, rev=target_rev)
            if pending_for_rev:
                if norm_mid not in pending_for_rev:
                    raise ValidationError(
                        f"message_id={message_id} 不属于任务 {task_id} 修订 {target_rev or 'latest'} "
                        "当前未决/unknown 发送尝试，拒绝串修订误推进。"
                    )
            else:
                known = self._task_known_message_ids(task_id, rev=target_rev)
                if not known or norm_mid not in known:
                    raise ValidationError(
                        f"message_id={message_id} 不属于任务 {task_id} 修订 {target_rev or 'latest'} "
                        "的已登记发信意图，拒绝误关联。"
                    )

        res = self.bell.verify_message_id(message_id)
        if res.get("ok") and res.get("found") and task_id and norm_mid in pending_for_rev:
            row = self.latest_tasks().get(task_id)
            if row:
                self._record_transition({
                    "task_id": task_id,
                    "rev": target_rev or row.get("rev", "r1"),
                    "trace_id": row.get("trace_id"),
                    "message_id": message_id,
                    "channel": row.get("channel", "drive"),
                    "state": "belled",
                    "imap_verified": True,
                    "auto_wake": row.get("auto_wake") is True,
                    **({"origin_addr": str(row.get("origin_addr") or "").strip()}
                       if str(row.get("origin_addr") or "").strip() else {}),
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
        """Collect remote agent output for ``task_id`` without overwriting existing deliverables.

        When ``source_file`` is omitted, ONLY scans task-scoped subdirectories
        (``<storage>/outbox/<task_id>/`` and ``<manual_outbox>/<task_id>/``) so unrelated
        tasks' files are never swept accidentally.
        """
        tasks = self.latest_tasks()
        row = tasks.get(task_id)
        if row is None:
            raise BridgeError(f"找不到 task_id={task_id} 的交接记录")

        candidates: list[Path] = []
        skipped_pointers: list[str] = []
        if source_file is not None:
            p = Path(source_file).resolve()
            if not p.is_file():
                raise ValidationError(f"指定收货文件不存在：{source_file}")
            if p.suffix.lower() in CLOUD_POINTER_EXTS:
                raise ValidationError(f"指定文件为云端文档指针（{p.suffix}），非纯文本/二进制交付件：{p.name}")
            candidates.append(p)
        else:
            for root in (self.storage.outbox_dir() / task_id, Path(self.cfg.manual_outbox_root) / task_id):
                if not root.is_dir():
                    continue
                scan_dirs = [root]
                for sub in sorted(root.iterdir()):
                    if sub.is_dir() and re.fullmatch(r"r\d+", sub.name):
                        scan_dirs.append(sub)
                for sdir in scan_dirs:
                    for child in sorted(sdir.iterdir()):
                        if not child.is_file() or child.name.lower() == "readme.md":
                            continue
                        if child.suffix.lower() in CLOUD_POINTER_EXTS:
                            skipped_pointers.append(child.name)
                            continue
                        candidates.append(child)
        if not candidates:
            hint = f"（已跳过云端指针：{', '.join(skipped_pointers)}）" if skipped_pointers else ""
            raise BridgeError(
                f"outbox 中未找到任务 {task_id} 专属目录下的待收货文件{hint}（或请显式传 --source-file）"
            )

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

            # Collision-safe destination path: never overwrite existing differing files!
            target = dest_dir / src.name
            if target.exists():
                if target.is_file() and sha256_file(target) == digest:
                    skipped_dups.append(src.name)
                    continue
                target = dest_dir / f"{src.stem}_{task_id}{src.suffix}"
                suffix_n = 2
                while target.exists():
                    if target.is_file() and sha256_file(target) == digest:
                        skipped_dups.append(src.name)
                        target = None  # type: ignore[assignment]
                        break
                    target = dest_dir / f"{src.stem}_{task_id}_{suffix_n}{src.suffix}"
                    suffix_n += 1
                if target is None:
                    continue

            shutil.copy2(src, target)
            outbox_arch = src.parent / "archived" / month
            outbox_arch.mkdir(parents=True, exist_ok=True)
            arch_dst = outbox_arch / src.name
            idx = 2
            while arch_dst.exists():
                arch_dst = outbox_arch / f"{src.stem}_{idx}{src.suffix}"
                idx += 1
            shutil.move(str(src), str(arch_dst))
            append_jsonl(
                self.collect_log,
                {
                    "ts": local_now_text(self._now()),
                    "ts_unix": self._now(),
                    "task_id": task_id,
                    "trace_id": row.get("trace_id"),
                    "sha256": digest,
                    "delivered_to": str(target),
                    "archived_source": str(arch_dst),
                    "collected_by": by,
                },
                self.state_dir,
            )
            moved_files.append(str(target))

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
            "skipped_pointers": skipped_pointers,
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
            "unresolved_intents": len(self.unresolved_intents()),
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
            "unresolved_intents": len(self.unresolved_intents()),
            "quota": self.quota_usage(),
        }


def _build_default_bell(cfg: BridgeConfig, secrets_file: Path | None = None) -> smtp_bell.SmtpImapBell | None:
    """Build an SmtpImapBell from env vars or optional external secrets file if configured."""
    settings = smtp_bell.load_smtp_settings(secrets_file=secrets_file or cfg.secrets_file)
    if not (settings.get("address") and settings.get("password") and settings.get("smtp_host")):
        return None
    return smtp_bell.SmtpImapBell(
        address=settings["address"],
        recipient=settings.get("recipient") or settings["address"],
        password=settings["password"],
        smtp_host=settings["smtp_host"],
        imap_host=settings.get("imap_host") or "imap.gmail.com",
        proxy=settings.get("proxy") or "",
        msgid_domain=settings.get("msgid_domain") or cfg.msgid_domain,
    )


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generic asynchronous remote-AI bridge CLI.")
    p.add_argument("--config", type=Path, required=True, help="Path to remote-bridge JSON config")
    p.add_argument("--secrets-file", type=Path, default=None, help="Optional external secrets .env file")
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
    h.add_argument("--origin-addr", default="", help="Origin return address (e.g. antigravity|antigravity|<id> or codex|local|<id>)")
    h.add_argument("--no-auto-wake", action="store_true", help="Disable automatic reverse wakeup on remote reply")

    v = sub.add_parser("verify", help="Verify exact Message-ID in IMAP to reconcile unknown sends")
    v.add_argument("--message-id", required=True)
    v.add_argument("--task-id", default="")
    v.add_argument("--rev", default="")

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


def main(argv: Sequence[str] | None = None, *, bell: BellProvider | None = None) -> int:
    args = _build_cli().parse_args(argv)
    cfg = BridgeConfig.from_file(args.config)
    active_bell = bell if bell is not None else _build_default_bell(cfg, secrets_file=args.secrets_file)
    bridge = RemoteBridge(cfg, bell=active_bell)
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
            origin_addr=args.origin_addr,
            auto_wake=False if args.no_auto_wake else None,
        )
    elif args.cmd == "verify":
        out = bridge.verify(message_id=args.message_id, task_id=args.task_id, rev=args.rev)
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
