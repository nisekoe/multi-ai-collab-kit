#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""context_pack.py — Deterministic, read-only knowledge-pack builder for remote AI agents.

Builds a compact, sanitized, versioned context pack (5 Markdown files + ``manifest.json``)
from explicitly whitelisted local Markdown/JSON sources so cloud/web AI agents can read
stable role, architecture, skill, milestone, and recent-change summaries without ever
touching raw chat transcripts, personal profiles, or credentials.

Key guarantees (aligned with security review):
- Default-deny source path admission: explicit relative files only (no directories, globs,
  absolute paths, ``..``, UNC/device paths, symlinks/junctions, secrets, or binaries).
- Dual-view security scan: inspects BOTH raw text and a normalized view (NFKC + strip
  zero-width Cf chars + bounded HTML entity & percent decoding) across full source records,
  extracted fields, final rendered files, and ``manifest.json``.
- Hard-block on credentials, known secret shapes, credentialed URLs, phones, and checksum-
  validated 18-digit resident IDs — stops publication, keeps previous verified pack intact,
  and NEVER prints or logs matched secret values (reports rule_id/source_ref/field/count only).
- Deterministic windowing: explicit ``as_of`` date (90-day = [as_of-89d, as_of]; 14-day =
  [as_of-13d, as_of]), stable dedup/ordering, strict per-file & total UTF-8 byte caps
  (default 35,000 bytes including headers, LF newlines, and manifest.json).
- Out-of-band build + final scan -> versioned publish to ``versions/<pack_id>/`` ->
  re-verify sha256 -> atomic root ``manifest.json`` switch. ``dry-run`` writes zero bytes.

License: MIT.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import ipaddress
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import parse_qsl, unquote, urlparse

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import remote_bridge as rb  # noqa: E402

SCHEMA_VERSION = 1
ALLOWED_CONTENT_FILES = (
    "README.md",
    "framework.md",
    "skills.md",
    "timeline.md",
    "recent.md",
)
DEFAULT_FILE_BUDGETS: dict[str, int] = {
    "README.md": 3000,
    "framework.md": 6000,
    "skills.md": 5000,
    "timeline.md": 15000,
    "recent.md": 4000,
    "manifest.json": 2000,
}
DEFAULT_TOTAL_BUDGET = 35000
DEFAULT_MILESTONE_MAX_ITEMS = 15
DEFAULT_MILESTONE_MAX_BYTES = 3000
DEFAULT_TIMELINE_INDEX_MAX_BYTES = 12000

FORBIDDEN_PATH_PARTS = frozenset({
    ".git",
    "00-config",
    "_state",
    "_local",
    "secrets",
    "inbox",
    "outbox",
    "memory",
})
FORBIDDEN_FILE_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*.key",
    "*.pem",
    "*.pfx",
    "*.p12",
    "*.bak",
    "*.bak-*",
    "*secret*",
    "*token*",
    "*password*",
    "*passwd*",
    "*credential*",
)
ALLOWED_SOURCE_EXTS = frozenset({".md", ".json"})

# ── Hard-block regexes (NEVER print matched values!) ─────────────────────
_CREDENTIAL_KV_RE = re.compile(
    r"(?i)(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|session[_ -]?token|"
    r"client[_ -]?secret|app[_ -]?password|password|passwd|密码|密钥|口令|令牌|私钥|恢复码)"
    r"[\"']?\s*[:=]\s*[\"']?[^\s\"'`]{4,}"
)
_AUTH_HEADER_RE = re.compile(
    r"(?im)^(?:authorization|proxy-authorization|cookie|set-cookie)\s*:\s*\S+"
)
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KNOWN_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SECRET_OPENAI_SK", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("SECRET_GH_PAT", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("SECRET_GOOGLE_API", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("SECRET_SLACK", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("SECRET_AWS_AKIA", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("SECRET_JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
)
_URL_RE = re.compile(r"(?i)\bhttps?://[^\s\"'<>)\]]+")
_SENSITIVE_QUERY_KEYS = frozenset({
    "token", "access_token", "key", "api_key", "apikey", "sig", "signature",
    "secret", "password", "passwd", "auth", "x-amz-signature",
})
_CN_PHONE_RE = re.compile(r"(?<![0-9A-Za-z])(?:\+?86[ -]?)?1[3-9]\d(?:[ -]?\d){8}(?![0-9A-Za-z])")
_CN_ID_CANDIDATE_RE = re.compile(r"(?<![0-9A-Za-z])(\d{17}[0-9Xx])(?![0-9A-Za-z])")
_MANIFEST_ALLOWED_KEYS = frozenset({
    "schema_version",
    "pack_id",
    "policy_version",
    "as_of",
    "version_dir",
    "files",
})
_MANIFEST_FILE_ENTRY_KEYS = frozenset({"rel_path", "bytes", "sha256"})
_MANIFEST_SHA256_PATH_RE = re.compile(r"^files\[\d+\]\.sha256$")
_PACK_ID_RE = re.compile(r"^\d{8}-[0-9a-f]{10}$")
_SENSITIVE_SEMANTIC_KEYS = frozenset({
    "medical", "health", "diagnosis", "financial", "bank_account", "id_card",
    "home_address", "family", "student_id", "personal_account",
    "病历", "财务", "家庭", "学籍", "住址", "身份证",
})

# ── Safe technical placeholder redaction regexes ─────────────────────────
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_IPV4_PORT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?(?![\d.])")
_LOCALHOST_RE = re.compile(r"(?i)\blocalhost(?::\d{1,5})?\b")
_FILE_URI_RE = re.compile(r"file:///[^\s\"'<>|)\]]+", re.IGNORECASE)
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9_.-]+\\[^\s\"'<>|)\]]+")
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|)\]]+")
_TILDE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])~[\\/][^\s\"'<>|)\]]+")
_POSIX_HOME_RE = re.compile(r"/(?:Users|home|etc|var/log|root)/[^\s\"'<>|)\]]+")


class ContextPackError(RuntimeError):
    """Base error for context_pack."""


class SourceAdmissionError(ContextPackError):
    """Source path failed default-deny admission gate."""


class PolicyBlockError(ContextPackError):
    """Hard security/privacy rule triggered; publication aborted without leaking values."""

    def __init__(self, findings: Sequence[dict[str, Any]]) -> None:
        self.findings = list(findings)
        summary = ", ".join(f"{f['rule_id']}@{f['source_ref']}:{f['field']}(x{f['count']})" for f in self.findings)
        super().__init__(f"命中高危脱敏阻断规则，已中止发布：{summary}")


class BudgetExceededError(ContextPackError):
    """Rendered file or total pack exceeded configured UTF-8 byte budget."""


def normalize_for_scan(text: str) -> str:
    """Produce normalized scan view: NFKC + strip zero-width Cf + bounded HTML/URL decode."""
    cur = unicodedata.normalize("NFKC", text or "")
    cur = "".join(ch for ch in cur if unicodedata.category(ch) != "Cf")
    for _ in range(2):
        nxt = html.unescape(cur)
        if nxt == cur:
            break
        cur = nxt
    for _ in range(2):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    cur = unicodedata.normalize("NFKC", cur)
    cur = "".join(ch for ch in cur if unicodedata.category(ch) != "Cf")
    return cur


def is_valid_cn_resident_id(candidate: str) -> bool:
    """Validate 18-digit GB 11643-1999 resident ID (calendar date + checksum)."""
    s = candidate.upper()
    if len(s) != 18 or not s[:17].isdigit() or s[17] not in "0123456789X":
        return False
    try:
        yr = int(s[6:10])
        mo = int(s[10:12])
        dy = int(s[12:14])
        if yr < 1900 or yr > 2100:
            return False
        date(yr, mo, dy)
    except ValueError:
        return False
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check_map = "10X98765432"
    total = sum(int(s[i]) * weights[i] for i in range(17))
    return check_map[total % 11] == s[17]


def _check_credentialed_urls(text: str) -> int:
    hits = 0
    for m in _URL_RE.finditer(text):
        try:
            parsed = urlparse(m.group(0))
        except ValueError:
            continue
        if parsed.username or parsed.password:
            hits += 1
            continue
        for k, _ in parse_qsl(parsed.query, keep_blank_values=True):
            if k.lower() in _SENSITIVE_QUERY_KEYS:
                hits += 1
                break
    return hits


def scan_hard_rules(
    text: str,
    *,
    source_ref: str,
    field_name: str,
) -> list[dict[str, Any]]:
    """Scan BOTH raw and normalized views for hard-block rules. Never includes matched values."""
    findings: list[dict[str, Any]] = []
    raw_text = text or ""
    norm_text = normalize_for_scan(raw_text)

    def _record(rule_id: str, raw_cnt: int, norm_cnt: int) -> None:
        if raw_cnt > 0:
            findings.append({
                "rule_id": rule_id,
                "source_ref": source_ref,
                "field": field_name,
                "count": raw_cnt,
            })
        elif norm_cnt > 0:
            findings.append({
                "rule_id": f"{rule_id}_OBFUSCATED",
                "source_ref": source_ref,
                "field": field_name,
                "count": norm_cnt,
            })

    _record("CREDENTIAL_KV", len(_CREDENTIAL_KV_RE.findall(raw_text)), len(_CREDENTIAL_KV_RE.findall(norm_text)))
    _record("AUTH_HEADER", len(_AUTH_HEADER_RE.findall(raw_text)), len(_AUTH_HEADER_RE.findall(norm_text)))
    _record("PRIVATE_KEY_BLOCK", len(_PRIVATE_KEY_RE.findall(raw_text)), len(_PRIVATE_KEY_RE.findall(norm_text)))

    for rule_id, pat in _KNOWN_SECRET_PATTERNS:
        _record(rule_id, len(pat.findall(raw_text)), len(pat.findall(norm_text)))

    _record("URL_CREDENTIALS", _check_credentialed_urls(raw_text), _check_credentialed_urls(norm_text))
    _record("PII_PHONE", len(_CN_PHONE_RE.findall(raw_text)), len(_CN_PHONE_RE.findall(norm_text)))

    raw_ids = sum(1 for m in _CN_ID_CANDIDATE_RE.finditer(raw_text) if is_valid_cn_resident_id(m.group(1)))
    norm_ids = sum(1 for m in _CN_ID_CANDIDATE_RE.finditer(norm_text) if is_valid_cn_resident_id(m.group(1)))
    _record("PII_CN_ID", raw_ids, norm_ids)

    return findings


def _replace_ipv4(match: re.Match[str]) -> str:
    ip_str = match.group(1)
    try:
        ipaddress.IPv4Address(ip_str)
    except ValueError:
        return match.group(0)
    return "[本机地址]"


def redact_technical_fields(text: str) -> tuple[str, int]:
    """Replace safe technical emails, local IPs/localhost, and local paths with placeholders."""
    hits = 0
    out = text or ""

    out, n = _EMAIL_RE.subn("[邮箱]", out)
    hits += n

    out, n = _FILE_URI_RE.subn("[本机路径]", out)
    hits += n
    out, n = _UNC_PATH_RE.subn("[本机路径]", out)
    hits += n
    out, n = _WIN_PATH_RE.subn("[本机路径]", out)
    hits += n
    out, n = _TILDE_PATH_RE.subn("[本机路径]", out)
    hits += n
    out, n = _POSIX_HOME_RE.subn("[本机路径]", out)
    hits += n

    out, n = _LOCALHOST_RE.subn("[本机地址]", out)
    hits += n

    def _ip_sub(m: re.Match[str]) -> str:
        nonlocal hits
        rep = _replace_ipv4(m)
        if rep != m.group(0):
            hits += 1
        return rep

    out = _IPV4_PORT_RE.sub(_ip_sub, out)
    return out, hits


def _scan_technical_residuals(text: str, *, source_ref: str, field_name: str) -> list[dict[str, Any]]:
    """Detect residual technical identifiers (emails, local IPs, local paths) in raw or normalized view."""
    findings: list[dict[str, Any]] = []
    raw = text or ""
    norm = normalize_for_scan(raw)

    def _cnt_paths(s: str) -> int:
        return (
            len(_FILE_URI_RE.findall(s))
            + len(_UNC_PATH_RE.findall(s))
            + len(_WIN_PATH_RE.findall(s))
            + len(_TILDE_PATH_RE.findall(s))
            + len(_POSIX_HOME_RE.findall(s))
        )

    def _cnt_ips(s: str) -> int:
        c = len(_LOCALHOST_RE.findall(s))
        for m in _IPV4_PORT_RE.finditer(s):
            try:
                ipaddress.IPv4Address(m.group(1))
                c += 1
            except ValueError:
                pass
        return c

    def _rec(rule_id: str, r_cnt: int, n_cnt: int) -> None:
        if r_cnt > 0:
            findings.append({"rule_id": rule_id, "source_ref": source_ref, "field": field_name, "count": r_cnt})
        elif n_cnt > 0:
            findings.append({"rule_id": f"{rule_id}_OBFUSCATED", "source_ref": source_ref, "field": field_name, "count": n_cnt})

    _rec("TECH_EMAIL_RESIDUAL", len(_EMAIL_RE.findall(raw)), len(_EMAIL_RE.findall(norm)))
    _rec("TECH_ADDR_RESIDUAL", _cnt_ips(raw), _cnt_ips(norm))
    _rec("TECH_PATH_RESIDUAL", _cnt_paths(raw), _cnt_paths(norm))
    return findings


def sanitize_text(
    text: str,
    *,
    source_ref: str,
    field_name: str,
) -> tuple[str, int]:
    """Run hard-block dual-view scan first; redact technical IDs; block any obfuscated residual."""
    findings = scan_hard_rules(text, source_ref=source_ref, field_name=field_name)
    if findings:
        raise PolicyBlockError(findings)
    cleaned, redactions = redact_technical_fields(text)
    post = scan_hard_rules(cleaned, source_ref=source_ref, field_name=f"{field_name}:post")
    post.extend(_scan_technical_residuals(cleaned, source_ref=source_ref, field_name=f"{field_name}:post"))
    if post:
        raise PolicyBlockError(post)
    return cleaned, redactions


def _is_junction(path: Path) -> bool:
    fn = getattr(os.path, "isjunction", None)
    if callable(fn):
        try:
            return bool(fn(path))
        except OSError:
            return False
    return False


def validate_source_path(source_root: Path, rel_path: str) -> Path:
    """Default-deny source admission gate for a single relative file path.

    Never echoes rejected paths verbatim in error messages so local absolute paths or
    secret filenames cannot leak into logs/diagnostics.
    """
    raw = (rel_path or "").strip()
    if not raw:
        raise SourceAdmissionError("来源路径拒绝：EMPTY_PATH")
    if any(ch in raw for ch in ("*", "?", "[", "]")):
        raise SourceAdmissionError("来源路径拒绝：WILDCARD_FORBIDDEN")
    if raw.startswith(("/", "\\")) or raw.startswith(("\\\\", "//")):
        raise SourceAdmissionError("来源路径拒绝：ABSOLUTE_OR_UNC_FORBIDDEN")
    if ":" in raw:
        raise SourceAdmissionError("来源路径拒绝：DRIVE_OR_SCHEME_FORBIDDEN")

    parts = [p for p in raw.replace("\\", "/").split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise SourceAdmissionError("来源路径拒绝：TRAVERSAL_FORBIDDEN")
    for part in parts[:-1]:
        if part.lower() in FORBIDDEN_PATH_PARTS:
            raise SourceAdmissionError("来源路径拒绝：FORBIDDEN_DIR")

    filename_lower = parts[-1].lower()
    import fnmatch
    for pat in FORBIDDEN_FILE_PATTERNS:
        if fnmatch.fnmatch(filename_lower, pat):
            raise SourceAdmissionError("来源路径拒绝：FORBIDDEN_FILENAME")

    root_raw = Path(source_root).expanduser()
    # Walk every component of source_root BEFORE resolving so symlinks/junctions anywhere in
    # source_root (including relative paths loaded from config) are rejected!
    check_parts = list(root_raw.parts)
    if check_parts:
        cur_root = Path(check_parts[0])
        for part in check_parts[1:]:
            cur_root = cur_root / part
            if cur_root.is_symlink() or _is_junction(cur_root):
                raise SourceAdmissionError("来源根目录拒绝：ROOT_SYMLINK_FORBIDDEN")
    if root_raw.is_symlink() or _is_junction(root_raw):
        raise SourceAdmissionError("来源根目录拒绝：ROOT_SYMLINK_FORBIDDEN")
    root_resolved = root_raw.resolve()
    if any(part.lower() in FORBIDDEN_PATH_PARTS for part in root_resolved.parts):
        raise SourceAdmissionError("来源根目录拒绝：FORBIDDEN_SOURCE_ROOT")

    cur = root_resolved
    for part in parts:
        cur = cur / part
        if cur.is_symlink() or _is_junction(cur):
            raise SourceAdmissionError("来源路径拒绝：SYMLINK_OR_JUNCTION_FORBIDDEN")

    if not cur.exists():
        raise SourceAdmissionError("来源路径拒绝：FILE_NOT_FOUND")
    if cur.is_dir():
        raise SourceAdmissionError("来源路径拒绝：DIRECTORY_FORBIDDEN")
    if cur.suffix.lower() not in ALLOWED_SOURCE_EXTS:
        raise SourceAdmissionError("来源路径拒绝：UNSUPPORTED_EXTENSION")

    resolved = cur.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise SourceAdmissionError("来源路径拒绝：ROOT_ESCAPE_FORBIDDEN") from exc

    raw_bytes = resolved.read_bytes()
    if b"\x00" in raw_bytes:
        raise SourceAdmissionError("来源路径拒绝：BINARY_NUL_DETECTED")
    try:
        raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SourceAdmissionError("来源路径拒绝：INVALID_UTF8") from exc
    return resolved


_SAFE_SCHEMA_KEYS = frozenset({
    "id", "name", "stage", "priority", "updated_date", "next_step",
    "date", "title", "conclusion", "summary", "status",
    "schema_version", "pack_id", "policy_version", "as_of", "version_dir",
    "files", "rel_path", "bytes", "sha256",
})


def _scan_object_recursively(
    obj: Any,
    *,
    source_ref: str,
    prefix: str = "",
    exempt_sha256_path_re: re.Pattern[str] | None = None,
) -> list[dict[str, Any]]:
    """Scan every key and string value of a parsed JSON object without leaking raw key names."""
    findings: list[dict[str, Any]] = []
    if isinstance(obj, dict):
        for idx, (k, v) in enumerate(obj.items()):
            k_str = str(k)
            safe_key = k_str if k_str in _SAFE_SCHEMA_KEYS else f"key#{idx}"
            field_path = f"{prefix}.{safe_key}" if prefix else safe_key
            if k_str.lower() in _SENSITIVE_SEMANTIC_KEYS:
                findings.append({
                    "rule_id": "PII_SENSITIVE_FIELD",
                    "source_ref": source_ref,
                    "field": field_path,
                    "count": 1,
                })
            findings.extend(scan_hard_rules(k_str, source_ref=source_ref, field_name=f"{field_path}:key"))
            if (
                exempt_sha256_path_re is not None
                and exempt_sha256_path_re.fullmatch(field_path)
                and isinstance(v, str)
                and re.fullmatch(r"[0-9a-f]{64}", v)
            ):
                continue
            findings.extend(
                _scan_object_recursively(
                    v,
                    source_ref=source_ref,
                    prefix=field_path,
                    exempt_sha256_path_re=exempt_sha256_path_re,
                )
            )
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            findings.extend(
                _scan_object_recursively(
                    item,
                    source_ref=source_ref,
                    prefix=f"{prefix}[{idx}]",
                    exempt_sha256_path_re=exempt_sha256_path_re,
                )
            )
    elif isinstance(obj, str):
        findings.extend(scan_hard_rules(obj, source_ref=source_ref, field_name=prefix or "value"))
    return findings


def parse_iso_date(value: str) -> date:
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError as exc:
        raise ContextPackError(f"无效日期格式（需 YYYY-MM-DD）：{value}") from exc


def in_day_window(item_date: date, as_of: date, days: int) -> bool:
    """Inclusive date window: ``days=90`` covers ``[as_of - 89d, as_of]``."""
    start = as_of - timedelta(days=days - 1)
    return start <= item_date <= as_of


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _fit_lines_to_budget(header: str, items: Sequence[str], max_bytes: int) -> tuple[str, int]:
    """Append whole records in order until budget is reached; never cuts mid-record."""
    out = header
    if _utf8_len(out) > max_bytes:
        raise BudgetExceededError(f"固定页眉已超出预算上限（{_utf8_len(out)} > {max_bytes}）")
    kept = 0
    for item in items:
        candidate = out + item
        if _utf8_len(candidate) <= max_bytes:
            out = candidate
            kept += 1
        else:
            break
    dropped = len(items) - kept
    return out, dropped


@dataclass
class ContextPackSpec:
    """Explicit caller-provided specification for building a deterministic context pack."""

    source_root: Path
    output_root: Path
    as_of: str
    policy_version: str = "1.0"
    sources: dict[str, str] = field(default_factory=dict)  # logical_name -> relative path under source_root
    file_budgets: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_FILE_BUDGETS))
    total_budget: int = DEFAULT_TOTAL_BUDGET
    milestone_max_items: int = DEFAULT_MILESTONE_MAX_ITEMS
    milestone_max_bytes: int = DEFAULT_MILESTONE_MAX_BYTES
    timeline_index_max_bytes: int = DEFAULT_TIMELINE_INDEX_MAX_BYTES
    timeline_days: int = 90
    recent_days: int = 14

    @classmethod
    def from_file(cls, path: Path, *, as_of_override: str = "") -> "ContextPackSpec":
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        base = Path(path).resolve().parent

        def _p(key: str, default: str, *, resolve_path: bool = True) -> Path:
            val = raw.get(key) or default
            p = Path(str(val)).expanduser()
            joined = p if p.is_absolute() else Path(os.path.normpath(str(base / p)))
            return joined.resolve() if resolve_path else joined

        budgets = dict(DEFAULT_FILE_BUDGETS)
        for k, v in (raw.get("file_budgets") or {}).items():
            budgets[str(k)] = int(v)

        return cls(
            source_root=_p("source_root", "./sources", resolve_path=False),
            output_root=_p("output_root", "./AI-Brain", resolve_path=False),
            as_of=as_of_override or str(raw.get("as_of") or date.today().isoformat()),
            policy_version=str(raw.get("policy_version") or "1.0"),
            sources={str(k): str(v) for k, v in (raw.get("sources") or {}).items()},
            file_budgets=budgets,
            total_budget=int(raw.get("total_budget", DEFAULT_TOTAL_BUDGET)),
            milestone_max_items=int(raw.get("milestone_max_items", DEFAULT_MILESTONE_MAX_ITEMS)),
            milestone_max_bytes=int(raw.get("milestone_max_bytes", DEFAULT_MILESTONE_MAX_BYTES)),
            timeline_index_max_bytes=int(raw.get("timeline_index_max_bytes", DEFAULT_TIMELINE_INDEX_MAX_BYTES)),
            timeline_days=int(raw.get("timeline_days", 90)),
            recent_days=int(raw.get("recent_days", 14)),
        )


def _load_json_source(source_root: Path, rel_path: str, source_ref: str) -> Any:
    path = validate_source_path(source_root, rel_path)
    if path.suffix.lower() != ".json":
        raise SourceAdmissionError(f"结构化来源必须为 .json：{rel_path}")
    raw_text = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SourceAdmissionError(f"JSON 解析失败：{rel_path}（{exc}）") from exc
    findings = _scan_object_recursively(data, source_ref=source_ref)
    if findings:
        raise PolicyBlockError(findings)
    return data


def _load_md_source(source_root: Path, rel_path: str, source_ref: str) -> tuple[str, int]:
    path = validate_source_path(source_root, rel_path)
    if path.suffix.lower() != ".md":
        raise SourceAdmissionError(f"Markdown 来源必须为 .md：{rel_path}")
    raw_text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    return sanitize_text(raw_text, source_ref=source_ref, field_name="body")


def _clean_field(value: Any, *, source_ref: str, field_name: str, counter: list[int]) -> str:
    cleaned, hits = sanitize_text(str(value or "").strip(), source_ref=source_ref, field_name=field_name)
    counter[0] += hits
    return cleaned.replace("\r\n", "\n").replace("\r", "\n")


def _render_pack(spec: ContextPackSpec) -> tuple[dict[str, str], dict[str, Any]]:
    """Build all 5 Markdown files and manifest deterministically in memory."""
    as_of_dt = parse_iso_date(spec.as_of)
    redactions = [0]
    dropped_counts: dict[str, int] = {}

    # 1. README.md (role/navigation summary)
    readme_src = spec.sources.get("readme")
    if readme_src:
        readme_body, h = _load_md_source(spec.source_root, readme_src, "src:readme")
        redactions[0] += h
    else:
        readme_body = "- 只读共享上下文库：先读本页，再按任务需要查阅其余 4 份文档。\n"
    readme_text = (
        f"# AI-Brain 只读上下文导航\n\n"
        f"- `as_of`: `{spec.as_of}`\n"
        f"- `policy_version`: `{spec.policy_version}`\n"
        f"- 新鲜度规则：若 `as_of` 距当前超过 48 小时，请在回复开头注明「背景可能过期」。\n\n"
        f"{readme_body.strip()}\n"
    )

    # 2. framework.md (architecture + active projects)
    fw_parts = [f"# 当前技术框架与活跃项目\n\n> 基准日：`{spec.as_of}`\n\n"]
    fw_src = spec.sources.get("framework")
    if fw_src:
        fw_body, h = _load_md_source(spec.source_root, fw_src, "src:framework")
        redactions[0] += h
        fw_parts.append(fw_body.strip() + "\n\n")
    proj_src = spec.sources.get("projects")
    proj_lines: list[str] = []
    if proj_src:
        projects = _load_json_source(spec.source_root, proj_src, "src:projects")
        if not isinstance(projects, list):
            raise SourceAdmissionError("projects 来源必须为 JSON 列表")
        seen_ids: set[str] = set()
        ordered = sorted(
            projects,
            key=lambda r: (int(r.get("priority", 100)), str(r.get("updated_date", "")), str(r.get("id", ""))),
        )
        for p in ordered:
            pid = _clean_field(p.get("id"), source_ref="src:projects", field_name="id", counter=redactions)
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            name = _clean_field(p.get("name"), source_ref=f"proj:{pid}", field_name="name", counter=redactions)
            stage = _clean_field(p.get("stage"), source_ref=f"proj:{pid}", field_name="stage", counter=redactions)
            nxt = _clean_field(p.get("next_step"), source_ref=f"proj:{pid}", field_name="next_step", counter=redactions)
            proj_lines.append(f"- `{pid}` **{name}**（{stage}）：{nxt}\n")
    fw_header = "".join(fw_parts) + ("## 活跃项目\n\n" if proj_lines else "")
    framework_text, dropped = _fit_lines_to_budget(fw_header, proj_lines, spec.file_budgets["framework.md"])
    dropped_counts["projects"] = dropped

    # 3. skills.md (capabilities + workflows + context-request protocol)
    skills_src = spec.sources.get("skills")
    if skills_src:
        skills_body, h = _load_md_source(spec.source_root, skills_src, "src:skills")
        redactions[0] += h
    else:
        skills_body = (
            "## 按需索取本地上下文协议\n\n"
            "若只读知识包信息不足，请在回复中列出需要补充的日期、关键词或项目名，由本地队友脱敏抽取后定向投递。\n"
        )
    skills_text = f"# 能力索引、流程与边界\n\n> 基准日：`{spec.as_of}`\n\n{skills_body.strip()}\n"

    # 4. timeline.md (permanent milestones + 90-day event index)
    ms_lines: list[str] = []
    ms_src = spec.sources.get("milestones")
    if ms_src:
        milestones = _load_json_source(spec.source_root, ms_src, "src:milestones")
        if not isinstance(milestones, list):
            raise SourceAdmissionError("milestones 来源必须为 JSON 列表")
        seen_ms: set[str] = set()
        ordered_ms = sorted(
            milestones,
            key=lambda r: (int(r.get("priority", 100)), str(r.get("date", "")), str(r.get("id", ""))),
        )
        for m in ordered_ms:
            if len(ms_lines) >= spec.milestone_max_items:
                break
            mid = _clean_field(m.get("id"), source_ref="src:milestones", field_name="id", counter=redactions)
            if not mid or mid in seen_ms:
                continue
            seen_ms.add(mid)
            dt_s = _clean_field(m.get("date"), source_ref=f"ms:{mid}", field_name="date", counter=redactions)
            parse_iso_date(dt_s)
            title = _clean_field(m.get("title"), source_ref=f"ms:{mid}", field_name="title", counter=redactions)
            conc = _clean_field(m.get("conclusion"), source_ref=f"ms:{mid}", field_name="conclusion", counter=redactions)
            ms_lines.append(f"- `{dt_s}` [`{mid}`] **{title}**：{conc}\n")
    ms_section, ms_drop = _fit_lines_to_budget("## 永久关键里程碑\n\n", ms_lines, spec.milestone_max_bytes)
    dropped_counts["milestones"] = ms_drop

    ev_lines: list[str] = []
    ev_src = spec.sources.get("events")
    if ev_src:
        events = _load_json_source(spec.source_root, ev_src, "src:events")
        if not isinstance(events, list):
            raise SourceAdmissionError("events 来源必须为 JSON 列表")
        seen_ev: set[str] = set()
        valid_ev: list[tuple[int, date, str, dict[str, Any]]] = []
        for ev in events:
            eid = _clean_field(ev.get("id"), source_ref="src:events", field_name="id", counter=redactions)
            if not eid or eid in seen_ev:
                continue
            dt_s = _clean_field(ev.get("date"), source_ref=f"ev:{eid}", field_name="date", counter=redactions)
            ev_dt = parse_iso_date(dt_s)
            if not in_day_window(ev_dt, as_of_dt, spec.timeline_days):
                continue
            seen_ev.add(eid)
            valid_ev.append((int(ev.get("priority", 100)), ev_dt, eid, ev))
        # Sort by priority asc, date desc, id asc
        valid_ev.sort(key=lambda t: (t[0], -t[1].toordinal(), t[2]))
        for _, ev_dt, eid, ev in valid_ev:
            title = _clean_field(ev.get("title"), source_ref=f"ev:{eid}", field_name="title", counter=redactions)
            conc = _clean_field(ev.get("conclusion"), source_ref=f"ev:{eid}", field_name="conclusion", counter=redactions)
            ev_lines.append(f"- `{ev_dt.isoformat()}` [`{eid}`] {title} — {conc}\n")
    idx_header = f"\n## 近 {spec.timeline_days} 天事件索引\n\n"
    idx_section, ev_drop = _fit_lines_to_budget(idx_header, ev_lines, spec.timeline_index_max_bytes)
    dropped_counts["events"] = ev_drop

    timeline_text = f"# 历史时间线\n\n> 基准日：`{spec.as_of}`\n\n{ms_section}{idx_section}"

    # 5. recent.md (14-day window)
    rec_lines: list[str] = []
    rec_src = spec.sources.get("recent")
    if rec_src:
        recent_rows = _load_json_source(spec.source_root, rec_src, "src:recent")
        if not isinstance(recent_rows, list):
            raise SourceAdmissionError("recent 来源必须为 JSON 列表")
        seen_rec: set[str] = set()
        valid_rec: list[tuple[int, date, str, dict[str, Any]]] = []
        for r in recent_rows:
            rid = _clean_field(r.get("id"), source_ref="src:recent", field_name="id", counter=redactions)
            if not rid or rid in seen_rec:
                continue
            dt_s = _clean_field(r.get("date"), source_ref=f"rec:{rid}", field_name="date", counter=redactions)
            r_dt = parse_iso_date(dt_s)
            if not in_day_window(r_dt, as_of_dt, spec.recent_days):
                continue
            seen_rec.add(rid)
            valid_rec.append((int(r.get("priority", 100)), r_dt, rid, r))
        valid_rec.sort(key=lambda t: (t[0], -t[1].toordinal(), t[2]))
        for _, r_dt, rid, r in valid_rec:
            summary = _clean_field(r.get("summary"), source_ref=f"rec:{rid}", field_name="summary", counter=redactions)
            status = _clean_field(r.get("status", "verified"), source_ref=f"rec:{rid}", field_name="status", counter=redactions)
            rec_lines.append(f"- `{r_dt.isoformat()}` [`{rid}`|{status}] {summary}\n")
    rec_header = f"# 近 {spec.recent_days} 天重要变更\n\n> 基准日：`{spec.as_of}`\n\n"
    recent_text, rec_drop = _fit_lines_to_budget(rec_header, rec_lines, spec.file_budgets["recent.md"])
    dropped_counts["recent"] = rec_drop

    files_map = {
        "README.md": readme_text,
        "framework.md": framework_text,
        "skills.md": skills_text,
        "timeline.md": timeline_text,
        "recent.md": recent_text,
    }

    # Final scan (hard rules + technical residual check) + per-file byte budget verification.
    for fname in ALLOWED_CONTENT_FILES:
        text = files_map[fname]
        findings = scan_hard_rules(text, source_ref=f"rendered:{fname}", field_name="final")
        findings.extend(_scan_technical_residuals(text, source_ref=f"rendered:{fname}", field_name="final"))
        if findings:
            raise PolicyBlockError(findings)
        size = _utf8_len(text)
        limit = spec.file_budgets[fname]
        if size > limit:
            raise BudgetExceededError(f"{fname} 超出单文件字节上限（{size} > {limit}）")

    # Deterministic pack_id from as_of + policy_version + ordered file digests.
    id_hash = hashlib.sha256()
    id_hash.update(f"{spec.as_of}|{spec.policy_version}|".encode("utf-8"))
    file_entries: list[dict[str, Any]] = []
    content_bytes_total = 0
    for fname in ALLOWED_CONTENT_FILES:
        raw = files_map[fname].encode("utf-8")
        digest = rb.sha256_bytes(raw)
        id_hash.update(f"{fname}:{digest}|".encode("utf-8"))
        content_bytes_total += len(raw)
        file_entries.append({
            "rel_path": fname,
            "bytes": len(raw),
            "sha256": digest,
        })
    pack_id = f"{spec.as_of.replace('-', '')}-{id_hash.hexdigest()[:10]}"

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "pack_id": pack_id,
        "policy_version": spec.policy_version,
        "as_of": spec.as_of,
        "version_dir": f"versions/{pack_id}",
        "files": file_entries,
    }
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    manifest_findings = _scan_object_recursively(
        manifest,
        source_ref="rendered:manifest.json",
        exempt_sha256_path_re=_MANIFEST_SHA256_PATH_RE,
    )
    if manifest_findings:
        raise PolicyBlockError(manifest_findings)

    manifest_bytes = _utf8_len(manifest_text)
    if manifest_bytes > spec.file_budgets["manifest.json"]:
        raise BudgetExceededError(f"manifest.json 超出字节上限（{manifest_bytes} > {spec.file_budgets['manifest.json']}）")
    total_bytes = content_bytes_total + manifest_bytes
    if total_bytes > spec.total_budget:
        raise BudgetExceededError(f"知识包总字节超出上限（{total_bytes} > {spec.total_budget}）")

    stats = {
        "pack_id": pack_id,
        "as_of": spec.as_of,
        "policy_version": spec.policy_version,
        "content_bytes": content_bytes_total,
        "manifest_bytes": manifest_bytes,
        "total_bytes": total_bytes,
        "redaction_hits": redactions[0],
        "dropped_counts": dropped_counts,
        "manifest": manifest,
    }
    return files_map, stats


def build_pack(spec: ContextPackSpec, *, dry_run: bool = False) -> dict[str, Any]:
    """Build (and optionally version-publish) a deterministic context pack.

    ``dry_run=True`` performs ZERO writes to ``spec.output_root``.
    On failure during build/scan, any previously published pack in ``spec.output_root``
    remains completely untouched.
    """
    files_map, stats = _render_pack(spec)
    manifest = stats["manifest"]
    pack_id = stats["pack_id"]

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "pack_id": pack_id,
            "as_of": spec.as_of,
            "total_bytes": stats["total_bytes"],
            "redaction_hits": stats["redaction_hits"],
            "dropped_counts": stats["dropped_counts"],
            "files": manifest["files"],
        }

    # Out-of-band build in a temporary directory outside output_root first.
    out_root = Path(spec.output_root).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    versions_root = out_root / "versions"
    versions_root.mkdir(parents=True, exist_ok=True)
    target_version_dir = versions_root / pack_id

    with tempfile.TemporaryDirectory(prefix="ctxpack-stage-") as stage_raw:
        stage_dir = Path(stage_raw)
        for fname in ALLOWED_CONTENT_FILES:
            rb.atomic_write_text(stage_dir / fname, files_map[fname])

        # Verify every staged file matches expected bytes and sha256 before moving into output_root.
        for entry in manifest["files"]:
            fp = stage_dir / entry["rel_path"]
            if fp.stat().st_size != entry["bytes"] or rb.sha256_file(fp) != entry["sha256"]:
                raise ContextPackError(f"暂存文件自检失败：{entry['rel_path']}")

        # Publish into versions/<pack_id>/ atomically without clobbering an identical existing version.
        if not target_version_dir.exists():
            tmp_dest = versions_root / f".{pack_id}.tmp.{os.getpid()}"
            shutil.rmtree(tmp_dest, ignore_errors=True)
            shutil.copytree(stage_dir, tmp_dest)
            try:
                os.rename(tmp_dest, target_version_dir)
            except FileExistsError:
                shutil.rmtree(tmp_dest, ignore_errors=True)

    # Re-verify published version files BEFORE switching root manifest.json!
    for entry in manifest["files"]:
        fp = target_version_dir / entry["rel_path"]
        if not fp.is_file() or fp.stat().st_size != entry["bytes"] or rb.sha256_file(fp) != entry["sha256"]:
            raise ContextPackError(f"发布目录复核失败，未切换根 manifest：{entry['rel_path']}")

    rb.atomic_write_json(out_root / "manifest.json", manifest)
    return {
        "ok": True,
        "dry_run": False,
        "pack_id": pack_id,
        "as_of": spec.as_of,
        "version_dir": str(target_version_dir),
        "manifest_path": str(out_root / "manifest.json"),
        "total_bytes": stats["total_bytes"],
        "redaction_hits": stats["redaction_hits"],
        "dropped_counts": stats["dropped_counts"],
    }


def validate_pack(
    output_root: Path,
    *,
    file_budgets: dict[str, int] | None = None,
    total_budget: int = DEFAULT_TOTAL_BUDGET,
) -> dict[str, Any]:
    """Validate an already-published context pack on disk (schema, version binding, digests, scan)."""
    out_raw = Path(output_root).expanduser()
    if out_raw.is_symlink() or _is_junction(out_raw):
        raise ContextPackError("输出根目录禁止符号链接或联接点")
    out_root = out_raw.resolve()
    manifest_path = out_root / "manifest.json"
    if manifest_path.is_symlink() or _is_junction(manifest_path):
        raise ContextPackError("根 manifest.json 禁止符号链接")
    if not manifest_path.is_file():
        raise ContextPackError("找不到根 manifest.json")

    manifest_raw = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_raw)
    if not isinstance(manifest, dict):
        raise ContextPackError("manifest.json 顶层必须为 JSON 对象")
    if set(manifest.keys()) != _MANIFEST_ALLOWED_KEYS:
        raise ContextPackError("manifest.json 字段集合不符合固定 schema")
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ContextPackError("manifest.json schema_version 不受支持")

    pack_id = str(manifest.get("pack_id") or "")
    if not _PACK_ID_RE.fullmatch(pack_id):
        raise ContextPackError("manifest.json pack_id 格式非法")
    expected_vdir = f"versions/{pack_id}"
    if str(manifest.get("version_dir") or "") != expected_vdir:
        raise ContextPackError("manifest.json pack_id 与 version_dir 绑定不一致")

    manifest_findings = _scan_object_recursively(
        manifest,
        source_ref="validate:manifest.json",
        exempt_sha256_path_re=_MANIFEST_SHA256_PATH_RE,
    )
    if manifest_findings:
        raise PolicyBlockError(manifest_findings)

    budgets = dict(DEFAULT_FILE_BUDGETS)
    if file_budgets:
        budgets.update(file_budgets)

    versions_raw = out_root / "versions"
    if versions_raw.is_symlink() or _is_junction(versions_raw):
        raise ContextPackError("versions 目录禁止符号链接或联接点")
    versions_root = versions_raw.resolve()
    try:
        versions_root.relative_to(out_root)
    except ValueError as exc:
        raise ContextPackError("versions 物理路径逃逸出包根") from exc

    ver_raw = versions_raw / pack_id
    if ver_raw.is_symlink() or _is_junction(ver_raw):
        raise ContextPackError("版本目录禁止符号链接或联接点")
    ver_dir = ver_raw.resolve()
    try:
        ver_dir.relative_to(versions_root)
        ver_dir.relative_to(out_root)
    except ValueError as exc:
        raise ContextPackError("version_dir 逃逸出版本目录根") from exc
    if not ver_dir.is_dir():
        raise ContextPackError("版本目录不存在")

    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != len(ALLOWED_CONTENT_FILES):
        raise ContextPackError("manifest.json files 条目数必须严格等于 5")

    seen_names: list[str] = []
    total = _utf8_len(manifest_raw)
    if total > budgets["manifest.json"]:
        raise BudgetExceededError(f"manifest.json 超出字节上限（{total} > {budgets['manifest.json']}）")

    for entry in entries:
        if not isinstance(entry, dict) or set(entry.keys()) != _MANIFEST_FILE_ENTRY_KEYS:
            raise ContextPackError("manifest.json 文件条目结构非法")
        rel = str(entry.get("rel_path") or "")
        if rel not in ALLOWED_CONTENT_FILES or rel in seen_names:
            raise ContextPackError("manifest 包含未授权或重复文件名")
        seen_names.append(rel)
        fp_raw = ver_raw / rel
        if fp_raw.is_symlink() or _is_junction(fp_raw):
            raise ContextPackError(f"版本文件禁止符号链接：{rel}")
        fp = fp_raw.resolve()
        try:
            fp.relative_to(ver_dir)
            fp.relative_to(out_root)
        except ValueError as exc:
            raise ContextPackError("文件路径逃逸出版本目录") from exc
        if not fp.is_file():
            raise ContextPackError(f"版本目录缺失文件：{rel}")
        raw_bytes = fp.read_bytes()
        if len(raw_bytes) != int(entry["bytes"]):
            raise ContextPackError(f"文件字节数不匹配：{rel}")
        if rb.sha256_bytes(raw_bytes) != str(entry["sha256"]):
            raise ContextPackError(f"文件 sha256 不匹配：{rel}")
        if len(raw_bytes) > budgets[rel]:
            raise BudgetExceededError(f"{rel} 超出字节上限（{len(raw_bytes)} > {budgets[rel]}）")
        text = raw_bytes.decode("utf-8")
        findings = scan_hard_rules(text, source_ref=f"validate:{rel}", field_name="body")
        findings.extend(_scan_technical_residuals(text, source_ref=f"validate:{rel}", field_name="body"))
        if findings:
            raise PolicyBlockError(findings)
        total += len(raw_bytes)

    if set(seen_names) != set(ALLOWED_CONTENT_FILES):
        raise ContextPackError("文件集合不完整")
    if total > total_budget:
        raise BudgetExceededError(f"知识包总字节超限（{total} > {total_budget}）")

    return {
        "ok": True,
        "pack_id": pack_id,
        "as_of": manifest.get("as_of"),
        "file_count": len(seen_names),
        "total_bytes": total,
    }


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deterministic read-only context-pack builder.")
    sub = p.add_subparsers(dest="cmd", required=True)

    for cmd_name, help_txt in (
        ("build", "Build and atomically publish a versioned context pack"),
        ("dry-run", "Validate and render in memory with ZERO disk writes"),
    ):
        s = sub.add_parser(cmd_name, help=help_txt)
        s.add_argument("--config", type=Path, required=True, help="Path to context-pack JSON config")
        s.add_argument("--as-of", default="", help="Override reference date YYYY-MM-DD")

    v = sub.add_parser("validate", help="Validate an already-published context pack directory")
    v.add_argument("--output-root", type=Path, required=True, help="Path to published AI-Brain directory")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    if args.cmd in ("build", "dry-run"):
        spec = ContextPackSpec.from_file(args.config, as_of_override=args.as_of)
        out = build_pack(spec, dry_run=(args.cmd == "dry-run"))
    else:
        out = validate_pack(args.output_root)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
