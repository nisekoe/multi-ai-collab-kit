#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Web AI 1:1 Realtime Transcript & Diagnostics Store (Zero external dependencies).

Stores live-captured web AI conversations into:
  <root>/live_state.json                          (real-time troubleshooting telemetry panel)
  <root>/index.json                               (session index sorted by updated_at)
  <root>/<YYYY-MM-DD>-<title>-<conv_id>.md        (human-readable 1:1 transcript with diagnostics)
  <root>/raw/<conv_id>.json                       (authoritative merged state)
  <root>/raw/<conv_id>.jsonl                      (append-only event log: turns, page_state_changed)

Key guarantees:
  - Append/merge only: virtualized DOM windows never erase earlier saved turns, thinking, tool calls, or attachments.
  - Reverse backfill: scrolling up in an older conversation prepends earlier turns cleanly.
  - Captures diagnostics: model, mode, streaming state, pending MCP approval card, error banners, input draft.
  - Strict conv_id whitelist prevents path traversal; atomic writes for .json/.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

CONV_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
CONV_URL_RE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([A-Za-z0-9_-]{4,128})")
PLACEHOLDER_TITLES = frozenset({
    "",
    "gemini",
    "google gemini",
    "未命名",
    "新对话",
    "new chat",
    "untitled",
})


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def extract_conv_id(conv_id: str = "", url: str = "") -> str:
    cid = (conv_id or "").strip()
    if cid and CONV_ID_RE.match(cid):
        return cid
    m = CONV_URL_RE.search(url or "")
    if m and CONV_ID_RE.match(m.group(1)):
        return m.group(1)
    return ""


def canonical_url(conv_id: str, url: str = "") -> str:
    cid = extract_conv_id(conv_id, url)
    return f"https://gemini.google.com/app/{cid}" if cid else ""


def clean_title(raw: str) -> str:
    s = re.sub(r"\s+", " ", (raw or "")).strip()
    s = re.sub(r"\s*[-–—|]\s*(?:Google\s+)?Gemini\s*$", "", s, flags=re.IGNORECASE).strip()
    if s.lower() in PLACEHOLDER_TITLES:
        return ""
    return s[:120]


def sanitize_filename(name: str, limit: int = 56) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", (name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" ._")
    return (s[:limit].rstrip(" ._") or "未命名")


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _norm_prefix(text: str, length: int = 120) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()[:length]


def _texts_related(a: str, b: str) -> bool:
    na = _norm_prefix(a, 140)
    nb = _norm_prefix(b, 140)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 12 and longer.startswith(shorter):
        return True
    if len(shorter) >= 24 and shorter[:24] == longer[:24]:
        return True
    return False


def _dom_ids_conflict(existing_turn: dict[str, Any], incoming_turn: dict[str, Any]) -> bool:
    ed = (existing_turn.get("dom_id") or "").strip()
    id_ = (incoming_turn.get("dom_id") or "").strip()
    return bool(ed and id_ and ed != id_)


def _turns_match(existing_turn: dict[str, Any], incoming_turn: dict[str, Any]) -> bool:
    if existing_turn.get("role") != incoming_turn.get("role"):
        return False
    ed = (existing_turn.get("dom_id") or "").strip()
    id_ = (incoming_turn.get("dom_id") or "").strip()
    if ed and id_:
        return ed == id_
    if _texts_related(existing_turn.get("text", ""), incoming_turn.get("text", "")):
        return True
    e_tools = [str(x.get("summary") or "") for x in (existing_turn.get("tool_calls") or []) if isinstance(x, dict)]
    i_tools = [str(x.get("summary") or "") for x in (incoming_turn.get("tool_calls") or []) if isinstance(x, dict)]
    if e_tools and i_tools and e_tools[0] == i_tools[0]:
        return True
    return False


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _append_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.flush()


def _normalize_page_state(raw: Any, is_streaming: bool) -> dict[str, Any]:
    ps = raw if isinstance(raw, dict) else {}
    ac = ps.get("approval_card") if isinstance(ps.get("approval_card"), dict) else {}
    approval_active = bool(ac.get("active", False))
    approval_card: dict[str, Any] = {"active": approval_active}
    if approval_active:
        approval_card["text"] = str(ac.get("text") or "").strip()[:600]
        approval_card["buttons"] = [
            str(b).strip()[:40] for b in (ac.get("buttons") or []) if str(b).strip()
        ][:8]
    errors = [
        str(e).strip()[:300]
        for e in (ps.get("error_banners") or [])
        if str(e).strip()
    ][:6]
    return {
        "model": str(ps.get("model") or "").strip()[:60],
        "mode": str(ps.get("mode") or "").strip()[:40],
        "is_streaming": bool(ps.get("is_streaming", is_streaming)),
        "approval_card": approval_card,
        "error_banners": errors,
        "input_draft": str(ps.get("input_draft") or "").strip()[:400],
        "tab_visible": bool(ps.get("tab_visible", True)),
    }


def _normalize_tool_calls(item: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    raw_calls = item.get("tool_calls")
    if isinstance(raw_calls, list):
        for c in raw_calls[:20]:
            if isinstance(c, dict):
                summary = str(c.get("summary") or "").strip()[:240]
                detail = str(c.get("detail") or "").replace("\r\n", "\n").strip()[:2500]
                if not summary and not detail:
                    continue
                key = (summary, detail[:120])
                if key in seen:
                    continue
                seen.add(key)
                out.append({"summary": summary or "tool_call", "detail": detail})
            elif isinstance(c, str) and c.strip():
                summary = c.strip()[:240]
                key = (summary, "")
                if key not in seen:
                    seen.add(key)
                    out.append({"summary": summary, "detail": ""})
    raw_notes = item.get("tool_notes")
    if isinstance(raw_notes, list):
        for n in raw_notes[:20]:
            summary = str(n or "").strip()[:240]
            if not summary:
                continue
            if not any(x["summary"] == summary for x in out):
                out.append({"summary": summary, "detail": ""})
    return out


def _normalize_attachments(item: dict[str, Any]) -> list[dict[str, str]]:
    raw = item.get("attachments")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for a in raw[:20]:
        if not isinstance(a, dict):
            continue
        kind = str(a.get("kind") or "attachment").strip()[:32]
        label = str(a.get("label") or "").strip()[:200]
        src_hint = str(a.get("src_hint") or "").strip()[:240]
        if not label and not src_hint:
            continue
        key = (kind, label or src_hint)
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "label": label, "src_hint": src_hint})
    return out


def _normalize_incoming_turns(raw_turns: Any, is_streaming: bool) -> list[dict[str, Any]]:
    if not isinstance(raw_turns, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_turns:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in ("user", "model"):
            continue
        text = str(item.get("text") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        thinking = str(item.get("thinking") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        tool_calls = _normalize_tool_calls(item)
        attachments = _normalize_attachments(item)
        if not text and not thinking and not tool_calls and not attachments:
            continue
        dom_id = str(item.get("dom_id") or "").strip()[:120]
        out.append(
            {
                "role": role,
                "text": text,
                "thinking": thinking,
                "dom_id": dom_id,
                "tool_calls": tool_calls,
                "tool_notes": [c["summary"] for c in tool_calls],
                "attachments": attachments,
                "streaming": False,
            }
        )
    if out and is_streaming and out[-1]["role"] == "model":
        out[-1]["streaming"] = True
    return out


def _make_stored_turn(inc: dict[str, Any], now: str) -> dict[str, Any]:
    text = inc["text"]
    tool_calls = list(inc.get("tool_calls") or [])
    return {
        "role": inc["role"],
        "text": text,
        "thinking": inc.get("thinking", ""),
        "dom_id": inc.get("dom_id", ""),
        "tool_calls": tool_calls,
        "tool_notes": [c["summary"] for c in tool_calls],
        "attachments": list(inc.get("attachments") or []),
        "streaming": bool(inc.get("streaming", False)),
        "first_seen_at": now,
        "updated_at": now,
        "text_sha256": _sha256_text(text),
    }


def _merge_tool_calls(old_calls: list[dict[str, str]], new_calls: list[dict[str, str]]) -> list[dict[str, str]]:
    merged = [dict(c) for c in old_calls if isinstance(c, dict)]
    for nc in new_calls:
        if not isinstance(nc, dict):
            continue
        matched = None
        for mc in merged:
            if mc.get("summary") == nc.get("summary"):
                matched = mc
                break
        if matched is None:
            merged.append(dict(nc))
        elif len(nc.get("detail") or "") > len(matched.get("detail") or ""):
            matched["detail"] = nc.get("detail") or ""
    return merged


def _merge_attachments(old_att: list[dict[str, str]], new_att: list[dict[str, str]]) -> list[dict[str, str]]:
    merged = [dict(a) for a in old_att if isinstance(a, dict)]
    seen = {(a.get("kind"), a.get("label") or a.get("src_hint")) for a in merged}
    for na in new_att:
        key = (na.get("kind"), na.get("label") or na.get("src_hint"))
        if key not in seen:
            seen.add(key)
            merged.append(dict(na))
    return merged


def _merge_single_turn(
    cur: dict[str, Any],
    inc: dict[str, Any],
    now: str,
    is_last_existing: bool,
) -> tuple[dict[str, Any], str]:
    old_text = cur.get("text", "")
    new_text = inc.get("text", "")
    old_thinking = cur.get("thinking", "")
    new_thinking = inc.get("thinking", "")
    old_streaming = bool(cur.get("streaming", False))
    new_streaming = bool(inc.get("streaming", False))
    old_calls = _normalize_tool_calls(cur)
    new_calls = _normalize_tool_calls(inc)
    merged_calls = _merge_tool_calls(old_calls, new_calls)
    old_att = _normalize_attachments(cur)
    new_att = _normalize_attachments(inc)
    merged_att = _merge_attachments(old_att, new_att)

    updated = dict(cur)
    if inc.get("dom_id") and not updated.get("dom_id"):
        updated["dom_id"] = inc["dom_id"]

    merged_thinking = old_thinking
    if new_thinking and (len(new_thinking) >= len(old_thinking) or old_streaming):
        merged_thinking = new_thinking

    extras_changed = (
        merged_calls != old_calls
        or merged_att != old_att
        or merged_thinking != old_thinking
    )

    if new_text == old_text:
        changed = False
        change_kind = ""
        if extras_changed:
            updated["thinking"] = merged_thinking
            updated["tool_calls"] = merged_calls
            updated["tool_notes"] = [c["summary"] for c in merged_calls]
            updated["attachments"] = merged_att
            updated["updated_at"] = now
            changed = True
            change_kind = "turn_updated"
        if old_streaming != new_streaming:
            updated["streaming"] = new_streaming
            updated["updated_at"] = now
            changed = True
            if old_streaming and not new_streaming:
                change_kind = "turn_finalized"
            elif not change_kind:
                change_kind = "turn_streaming"
        return updated, (change_kind if changed else "")

    if (
        not is_last_existing
        and not old_streaming
        and old_text
        and len(new_text) < int(len(old_text) * 0.65)
    ):
        if extras_changed:
            updated["thinking"] = merged_thinking
            updated["tool_calls"] = merged_calls
            updated["tool_notes"] = [c["summary"] for c in merged_calls]
            updated["attachments"] = merged_att
            updated["updated_at"] = now
            return updated, "turn_updated"
        return updated, ""

    updated["text"] = new_text
    updated["text_sha256"] = _sha256_text(new_text)
    updated["thinking"] = merged_thinking
    updated["tool_calls"] = merged_calls
    updated["tool_notes"] = [c["summary"] for c in merged_calls]
    updated["attachments"] = merged_att
    updated["streaming"] = new_streaming
    updated["updated_at"] = now
    if old_streaming and not new_streaming:
        return updated, "turn_finalized"
    if new_streaming:
        return updated, "turn_streaming"
    return updated, "turn_updated"


def _find_forward_offset(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> int | None:
    if not existing or not incoming:
        return None
    best_offset: int | None = None
    best_score = 0
    m = len(existing)
    n = len(incoming)

    for offset in range(m):
        if not _turns_match(existing[offset], incoming[0]):
            continue
        score = 0
        max_k = min(m - offset, n)
        for k in range(max_k):
            if _turns_match(existing[offset + k], incoming[k]):
                score += 1
            elif (
                existing[offset + k].get("role") == incoming[k].get("role")
                and offset + k == m - 1
                and not _dom_ids_conflict(existing[offset + k], incoming[k])
            ):
                score += 1
            else:
                break
        if score == max_k and score > best_score:
            best_score = score
            best_offset = offset
    return best_offset


def _find_prepend_offset(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> int | None:
    if not existing or len(incoming) <= 1:
        return None
    m = len(existing)
    n = len(incoming)
    best_pre: int | None = None
    best_score = 0
    for pre in range(1, n):
        if not _turns_match(existing[0], incoming[pre]):
            continue
        score = 0
        max_k = min(m, n - pre)
        for k in range(max_k):
            if _turns_match(existing[k], incoming[pre + k]):
                score += 1
            elif (
                existing[k].get("role") == incoming[pre + k].get("role")
                and k == m - 1
                and not _dom_ids_conflict(existing[k], incoming[pre + k])
            ):
                score += 1
            else:
                break
        if score == max_k and score > best_score:
            best_score = score
            best_pre = pre
    return best_pre


def merge_turns(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    now: str,
) -> tuple[list[dict[str, Any]], list[tuple[int, str, dict[str, Any]]], bool]:
    if not incoming:
        return list(existing), [], False

    if not existing:
        merged = [_make_stored_turn(inc, now) for inc in incoming]
        events = [(i, "turn_added", t) for i, t in enumerate(merged)]
        return merged, events, True

    events: list[tuple[int, str, dict[str, Any]]] = []
    any_changed = False

    offset = _find_forward_offset(existing, incoming)
    if offset is not None:
        merged = [dict(t) for t in existing]
        m = len(merged)
        n = len(incoming)
        for k, inc in enumerate(incoming):
            pos = offset + k
            if pos < m:
                if merged[pos].get("role") == inc["role"]:
                    is_tail = (pos == m - 1) and (k == n - 1)
                    new_t, kind = _merge_single_turn(merged[pos], inc, now, is_last_existing=is_tail)
                    if kind:
                        merged[pos] = new_t
                        any_changed = True
                        if kind in ("turn_finalized", "turn_updated"):
                            events.append((pos, kind, new_t))
                else:
                    continue
            else:
                new_t = _make_stored_turn(inc, now)
                merged.append(new_t)
                any_changed = True
                events.append((len(merged) - 1, "turn_added", new_t))
        return merged, events, any_changed

    pre = _find_prepend_offset(existing, incoming)
    if pre is not None:
        prepended = [_make_stored_turn(inc, now) for inc in incoming[:pre]]
        tail_existing = [dict(t) for t in existing]
        m_old = len(tail_existing)
        merged = prepended + tail_existing
        any_changed = True
        for idx, t in enumerate(prepended):
            events.append((idx, "turn_backfilled", t))
        n = len(incoming)
        for k in range(pre, n):
            inc = incoming[k]
            pos = k
            if pos < len(merged):
                if merged[pos].get("role") == inc["role"]:
                    is_tail = (pos == pre + m_old - 1) and (k == n - 1)
                    new_t, kind = _merge_single_turn(
                        merged[pos], inc, now, is_last_existing=is_tail
                    )
                    if kind:
                        merged[pos] = new_t
                        if kind in ("turn_finalized", "turn_updated"):
                            events.append((pos, kind, new_t))
            else:
                new_t = _make_stored_turn(inc, now)
                merged.append(new_t)
                events.append((len(merged) - 1, "turn_added", new_t))
        return merged, events, any_changed

    merged = [dict(t) for t in existing]
    for inc in incoming:
        new_t = _make_stored_turn(inc, now)
        merged.append(new_t)
        any_changed = True
        events.append((len(merged) - 1, "turn_added", new_t))
    return merged, events, any_changed


def render_markdown(state: dict[str, Any]) -> str:
    conv_id = state["conv_id"]
    title = state.get("title") or "未命名"
    url = state.get("url") or canonical_url(conv_id)
    created_at = state.get("created_at") or ""
    updated_at = state.get("updated_at") or ""
    turns = state.get("turns") or []
    ps = state.get("page_state") if isinstance(state.get("page_state"), dict) else {}
    is_streaming = bool(ps.get("is_streaming")) or any(bool(t.get("streaming")) for t in turns)
    approval = ps.get("approval_card") if isinstance(ps.get("approval_card"), dict) else {}
    errors = ps.get("error_banners") or []
    model_str = ps.get("model") or "未知"
    mode_str = ps.get("mode") or ""
    model_line = f"{model_str}（{mode_str}）" if mode_str else model_str

    status_flags = ["生成中" if is_streaming else "空闲/已同步"]
    if approval.get("active"):
        status_flags.append("⚠ 挂着工具授权卡")
    if errors:
        status_flags.append(f"⚠ 页面报错({len(errors)})")
    if ps.get("input_draft"):
        status_flags.append("输入框有未发草稿")

    lines = [
        f"# Web AI · {title}（{conv_id[:8]}）",
        "",
        f"- 会话 ID：`{conv_id}`",
        f"- 对话链接：{url}",
        f"- 模型 / 模式：{model_line}",
        f"- 现场状态：{' ｜ '.join(status_flags)}",
        f"- 首次记录：{created_at}",
        f"- 最近更新：{updated_at}",
        f"- 轮次数：{len(turns)} 轮",
        f"- 原始流水：`raw/{conv_id}.jsonl`",
        "",
    ]

    if approval.get("active"):
        lines.append("> **⚠ 页面当前挂着工具授权弹窗**")
        if approval.get("text"):
            lines.append(f"> {approval['text']}")
        if approval.get("buttons"):
            lines.append(f"> 可点按钮：`{' / '.join(approval['buttons'])}`")
        lines.append("")

    if errors:
        lines.append("> **⚠ 页面检测到错误提示**")
        for err in errors:
            lines.append(f"> - {err}")
        lines.append("")

    if ps.get("input_draft"):
        lines.append(f"> **输入框残留草稿**：`{ps['input_draft'][:200]}`")
        lines.append("")

    lines.append("---")
    lines.append("")

    for idx, turn in enumerate(turns, start=1):
        role_label = "用户" if turn.get("role") == "user" else "AI"
        t_first = turn.get("first_seen_at") or ""
        t_upd = turn.get("updated_at") or ""
        time_part = t_first if (not t_upd or t_upd == t_first) else f"{t_first} → {t_upd}"
        stream_tag = " · 生成中" if turn.get("streaming") else ""
        lines.append(f"## 第 {idx} 轮 · {role_label}（{time_part}{stream_tag}）")
        lines.append("")

        thinking = (turn.get("thinking") or "").strip()
        if thinking:
            lines.append(f"<details><summary>思考过程（{len(thinking)} 字）</summary>")
            lines.append("")
            lines.append(thinking)
            lines.append("")
            lines.append("</details>")
            lines.append("")

        tool_calls = _normalize_tool_calls(turn)
        if tool_calls:
            for tc in tool_calls:
                lines.append(f"> **[工具调用]** {tc['summary']}")
                if tc.get("detail"):
                    for dln in tc["detail"].splitlines()[:40]:
                        lines.append(f"> {dln}")
            lines.append("")

        attachments = _normalize_attachments(turn)
        if attachments:
            for att in attachments:
                label = att.get("label") or att.get("src_hint") or "附件"
                lines.append(f"> **[附件/{att.get('kind', 'file')}]** {label}")
            lines.append("")

        body = (turn.get("text") or "").rstrip()
        if body:
            lines.append(body)
            lines.append("")

        lines.append("---")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _load_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _page_state_diag_key(ps: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": ps.get("model") or "",
        "mode": ps.get("mode") or "",
        "is_streaming": bool(ps.get("is_streaming")),
        "approval_card": ps.get("approval_card") or {"active": False},
        "error_banners": ps.get("error_banners") or [],
        "input_draft": ps.get("input_draft") or "",
    }


def _compute_state_fingerprint(
    title: str,
    turns: list[dict[str, Any]],
    page_state: dict[str, Any],
) -> str:
    payload = {
        "title": title,
        "page_state": _page_state_diag_key(page_state),
        "turns": [
            {
                "role": t.get("role"),
                "text": t.get("text"),
                "thinking": t.get("thinking") or "",
                "tool_calls": _normalize_tool_calls(t),
                "attachments": _normalize_attachments(t),
                "streaming": bool(t.get("streaming")),
            }
            for t in turns
        ],
    }
    return _sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _write_live_state(
    root: Path,
    *,
    now: str,
    conv_id: str,
    url: str,
    title: str,
    md_file: str,
    turns: list[dict[str, Any]],
    page_state: dict[str, Any],
    source: str,
) -> None:
    last_turn = turns[-1] if turns else {}
    live = {
        "schema_version": 1,
        "updated_at": now,
        "conv_id": conv_id,
        "url": url,
        "title": title or "未命名",
        "md_file": md_file,
        "md_path": str(root / md_file) if md_file else "",
        "raw_jsonl": f"raw/{conv_id}.jsonl" if conv_id else "",
        "turn_count": len(turns),
        "last_turn_role": last_turn.get("role") or "",
        "last_turn_updated_at": last_turn.get("updated_at") or "",
        "last_turn_preview": (last_turn.get("text") or "")[:300],
        "page_state": page_state,
        "source": source,
    }
    _atomic_write_text(root / "live_state.json", json.dumps(live, ensure_ascii=False, indent=2) + "\n")


def upsert_transcript(
    payload: dict[str, Any],
    root_dir: Path | str,
) -> dict[str, Any]:
    root = Path(root_dir).resolve()
    raw_dir = root / "raw"

    conv_id = extract_conv_id(str(payload.get("conv_id") or ""), str(payload.get("url") or ""))
    if not conv_id:
        return {"ok": False, "error": "invalid_or_missing_conv_id"}

    url = canonical_url(conv_id, str(payload.get("url") or ""))
    incoming_title = clean_title(str(payload.get("title") or ""))
    is_streaming = bool(payload.get("is_streaming", False))
    source = str(payload.get("source") or "extension").strip()[:80]
    page_state = _normalize_page_state(payload.get("page_state"), is_streaming=is_streaming)
    incoming_turns = _normalize_incoming_turns(payload.get("turns"), is_streaming=page_state["is_streaming"])

    now = _now_iso()
    raw_json_path = raw_dir / f"{conv_id}.json"
    raw_jsonl_path = raw_dir / f"{conv_id}.jsonl"
    index_path = root / "index.json"

    prev = _load_json_dict(raw_json_path)
    is_new_session = prev is None
    prev_turns = prev.get("turns", []) if (prev and isinstance(prev.get("turns"), list)) else []
    prev_title = clean_title(str((prev or {}).get("title") or ""))
    prev_md_file = str((prev or {}).get("md_file") or "")
    prev_ps = _normalize_page_state((prev or {}).get("page_state"), is_streaming=False)
    created_at = str((prev or {}).get("created_at") or now)

    if not incoming_turns and is_new_session:
        if page_state["approval_card"]["active"] or page_state["error_banners"]:
            _write_live_state(
                root,
                now=now,
                conv_id=conv_id,
                url=url,
                title=incoming_title or "未命名",
                md_file="",
                turns=[],
                page_state=page_state,
                source=source,
            )
        return {"ok": True, "changed": False, "skipped": "empty_turns", "conv_id": conv_id}

    final_title = incoming_title or prev_title
    merged_turns, turn_events, turns_changed = merge_turns(prev_turns, incoming_turns, now)

    title_changed = bool(final_title and final_title != prev_title)
    ps_changed = _page_state_diag_key(page_state) != _page_state_diag_key(prev_ps)
    new_fp = _compute_state_fingerprint(final_title, merged_turns, page_state)
    prev_fp = str((prev or {}).get("content_sha256") or "")

    day = created_at[:10] if len(created_at) >= 10 else now[:10]
    md_name = f"{day}-{sanitize_filename(final_title, limit=48)}-{conv_id}.md"
    md_path = root / md_name

    prev_md_sha = str((prev or {}).get("md_sha256") or "")
    md_intact = False
    if prev_md_file and prev_md_file == md_name and md_path.exists() and prev_md_sha:
        try:
            md_intact = _sha256_text(md_path.read_text(encoding="utf-8")) == prev_md_sha
        except Exception:
            md_intact = False
    index_intact = False
    if md_intact:
        idx_cur = _load_json_dict(index_path) or {}
        idx_sess = idx_cur.get("sessions") if isinstance(idx_cur.get("sessions"), dict) else {}
        idx_entry = idx_sess.get(conv_id) if isinstance(idx_sess.get(conv_id), dict) else {}
        index_intact = (
            idx_entry.get("md_file") == md_name
            and int(idx_entry.get("turn_count") or -1) == len(merged_turns)
        )

    if (
        not is_new_session
        and not turns_changed
        and not title_changed
        and not ps_changed
        and new_fp == prev_fp
        and md_intact
        and index_intact
    ):
        return {
            "ok": True,
            "changed": False,
            "conv_id": conv_id,
            "title": final_title or "未命名",
            "turn_count": len(merged_turns),
            "streaming": page_state["is_streaming"],
            "approval_active": page_state["approval_card"]["active"],
            "md_file": prev_md_file,
            "md_path": str(root / prev_md_file),
            "raw_jsonl": str(raw_jsonl_path),
        }

    state = {
        "schema_version": 2,
        "conv_id": conv_id,
        "url": url,
        "title": final_title or "未命名",
        "created_at": created_at,
        "updated_at": now,
        "source": source,
        "md_file": md_name,
        "turn_count": len(merged_turns),
        "streaming": page_state["is_streaming"],
        "page_state": page_state,
        "content_sha256": new_fp,
        "turns": merged_turns,
    }
    md_text = render_markdown(state)
    state["md_sha256"] = _sha256_text(md_text)

    # 先落盘可读 Markdown，再更新 raw/<conv_id>.json 作为提交点，确保写断后同内容重试可自愈
    _atomic_write_text(md_path, md_text)

    jsonl_records: list[dict[str, Any]] = []
    if is_new_session or title_changed:
        jsonl_records.append(
            {
                "ts": now,
                "event": "session_meta",
                "conv_id": conv_id,
                "url": url,
                "title": state["title"],
                "md_file": md_name,
                "model": page_state["model"],
                "mode": page_state["mode"],
                "source": source,
            }
        )
    if is_new_session or ps_changed:
        jsonl_records.append(
            {
                "ts": now,
                "event": "page_state_changed",
                "conv_id": conv_id,
                "page_state": _page_state_diag_key(page_state),
                "source": source,
            }
        )
    for turn_idx, event_kind, turn in turn_events:
        jsonl_records.append(
            {
                "ts": now,
                "event": event_kind,
                "conv_id": conv_id,
                "turn_index": turn_idx + 1,
                "role": turn.get("role"),
                "text": turn.get("text"),
                "thinking": turn.get("thinking") or "",
                "tool_calls": _normalize_tool_calls(turn),
                "attachments": _normalize_attachments(turn),
                "streaming": bool(turn.get("streaming")),
                "text_sha256": turn.get("text_sha256"),
                "source": source,
            }
        )
    _append_jsonl(raw_jsonl_path, jsonl_records)
    _atomic_write_text(raw_json_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    _write_live_state(
        root,
        now=now,
        conv_id=conv_id,
        url=url,
        title=state["title"],
        md_file=md_name,
        turns=merged_turns,
        page_state=page_state,
        source=source,
    )

    index_data = _load_json_dict(index_path) or {"schema_version": 2, "sessions": {}}
    sessions_map = index_data.get("sessions")
    if not isinstance(sessions_map, dict):
        sessions_map = {}
    sessions_map[conv_id] = {
        "conv_id": conv_id,
        "title": state["title"],
        "url": url,
        "md_file": md_name,
        "raw_json": f"raw/{conv_id}.json",
        "raw_jsonl": f"raw/{conv_id}.jsonl",
        "turn_count": len(merged_turns),
        "streaming": state["streaming"],
        "approval_active": page_state["approval_card"]["active"],
        "error_count": len(page_state["error_banners"]),
        "model": page_state["model"],
        "created_at": created_at,
        "updated_at": now,
    }
    ordered = dict(
        sorted(
            sessions_map.items(),
            key=lambda kv: str((kv[1] or {}).get("updated_at") or ""),
            reverse=True,
        )
    )
    index_out = {
        "schema_version": 2,
        "updated_at": now,
        "count": len(ordered),
        "sessions": ordered,
    }
    _atomic_write_text(index_path, json.dumps(index_out, ensure_ascii=False, indent=2) + "\n")

    if prev_md_file and prev_md_file != md_name:
        still_referenced = any(
            cid_other != conv_id and isinstance(entry, dict) and entry.get("md_file") == prev_md_file
            for cid_other, entry in ordered.items()
        )
        if not still_referenced:
            old_md = (root / prev_md_file).resolve()
            try:
                if old_md.parent == root and old_md.suffix == ".md" and old_md.exists():
                    old_md.unlink(missing_ok=True)
            except Exception:
                pass

    return {
        "ok": True,
        "changed": True,
        "conv_id": conv_id,
        "title": state["title"],
        "turn_count": len(merged_turns),
        "streaming": state["streaming"],
        "approval_active": page_state["approval_card"]["active"],
        "events_appended": len(jsonl_records),
        "md_file": md_name,
        "md_path": str(md_path),
        "raw_jsonl": str(raw_jsonl_path),
    }


def list_transcripts(root_dir: Path | str, limit: int = 30) -> dict[str, Any]:
    root = Path(root_dir).resolve()
    index_data = _load_json_dict(root / "index.json") or {"sessions": {}}
    sessions_map = index_data.get("sessions") if isinstance(index_data.get("sessions"), dict) else {}
    items = list(sessions_map.values())
    items.sort(key=lambda x: str((x or {}).get("updated_at") or ""), reverse=True)
    return {
        "ok": True,
        "root": str(root),
        "count": len(items),
        "items": items[: max(1, min(200, int(limit or 30)))],
    }


def get_live_state(root_dir: Path | str) -> dict[str, Any]:
    root = Path(root_dir).resolve()
    data = _load_json_dict(root / "live_state.json")
    if not data:
        return {"ok": True, "root": str(root), "live": None}
    return {"ok": True, "root": str(root), "live": data}
