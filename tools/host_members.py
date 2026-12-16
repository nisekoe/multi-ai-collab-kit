"""Local CodexHost membership data for the Hub picker.

Only read delegation and room metadata. Never open message logs, memory,
or credentials. Missing or invalid metadata must not imply an empty roster.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import UUID


def _records(folder: Path):
    # iterdir propagates a missing directory or access error, unlike glob.
    for path in folder.iterdir():
        if path.suffix != ".json":
            continue
        item = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(item, dict):
            raise ValueError("Invalid Host membership record")
        yield item


def _identifier(record: dict, field: str) -> str:
    value = record.get(field) if isinstance(record, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing Host membership field {field}")
    value = value.strip()
    try:
        return str(UUID(value))
    except ValueError:
        # Host identifiers also include non-UUIDs such as client:local-cli.
        return value


def _token(value: str) -> str:
    return value.strip().casefold().replace("_", "").replace("-", "")


def _source_reason(value) -> str | None:
    """Read nested variant keys and typed fields, never arbitrary display text."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            text = item.strip()
            if text.startswith(("{", "[", '"')):
                try:
                    stack.append(json.loads(text))
                    continue
                except (ValueError, RecursionError):
                    if "subagent" in _token(text):
                        return "subagent_thread"
            tag = _token(text)
            if tag.startswith("subagent"):
                return "subagent_thread"
            if tag == "threadtitle":
                return "thread_title"
        elif isinstance(item, dict):
            for key, child in item.items():
                field = _token(str(key))
                if field.startswith("subagent"):
                    return "subagent_thread"
                if field == "threadtitle":
                    return "thread_title"
                if field in ("kind", "type", "source", "threadsource") or isinstance(child, (dict, list)):
                    stack.append(child)
        elif isinstance(item, list):
            stack.extend(child for child in item if isinstance(child, (dict, list)))
    return None


def is_subagent_source(value) -> bool:
    return _source_reason(value) == "subagent_thread"


def non_primary_reason(row: dict) -> str | None:
    """Apply the same ownership checks to disk rows and live Host responses."""
    if row.get("ephemeral") not in (None, False, 0):
        return "ephemeral_thread"
    if any(
        row.get(k)
        for k in (
            "attached_thread_parent_id",
            "attachedToThreadId",
            "attachedThreadParentId",
            "parentThreadId",
            "parent_thread_id",
        )
    ):
        return "attached_child_thread"
    for field in ("source", "threadSource", "thread_source"):
        reason = _source_reason(row.get(field))
        if reason:
            return reason
    return None


def _host_data_dir() -> Path:
    override = (os.environ.get("CODEX_HOST_DATA") or "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise FileNotFoundError("No local Host data directory")
    return Path(base) / "CodexCollab" / "Host-046"


def read_exclusions() -> dict[str, str]:
    """Collect local member IDs once per snapshot, independently of activity."""
    store = _host_data_dir() / "mapping-store"
    excluded: dict[str, str] = {}
    for row in _records(store / "delegations"):
        parent = _identifier(row, "parentHostThreadId")
        child = _identifier(row, "childHostThreadId")
        if parent == child:
            raise ValueError("Invalid Host delegation loop")
        # Host's readWithDelegations treats client/peer launches as roots.
        # A real child remains a child after completion, even if pinned.
        if not parent.startswith(("client:", "peer:")):
            excluded[child] = "host_delegated_child"
    for room in _records(store / "groups"):
        members = room.get("members")
        if not isinstance(members, list):
            raise ValueError("Missing Host room members")
        for member in members:
            tid = _identifier(member, "threadId")
            # Local seats can omit the host or specify the local alias.
            # Muting and sidebar visibility do not release a seat.
            host = member.get("hostId")
            if host is not None and not isinstance(host, str):
                raise ValueError("Invalid group member host")
            if (host or "").strip().casefold() not in ("", "local") or member.get("status") == "removed":
                continue
            excluded.setdefault(tid, "host_group_member")
    return excluded
