# Sanitization & Release Privacy Gate

> **Language**: **English** | [简体中文](../../SANITIZATION.md)

This repository distributes only generic, parameterized collaboration scripts, templates, plugins, and tests. Every release passes an automated privacy gate before packaging.

---

## 1. What Is Included

- **Hub Governance & MAR Rule Engine**: `init_hub.py`, `tools/mar.py`, `tools/mar_core.py`, `bin/`, `tools/onboard_platform.py`, `templates/hub_mar/`, `templates/AI-BOOTSTRAP.md`, `templates/role-profile.example.md`.
- **Root Resolution, Safety & Release Tools**: `paths.py`, `safe_write.py`, `init_rules.py`, `origin_envelope.py`, `msg_envelope.py`, `receipt_tri.py`, `make_release.py`.
- **Cross-Platform Bridges & Visual Picker**: `collab_send.py`, `card_service.py`, `ask_card.py`, `service_ensure.py`, `picker.py`, `window_picker.py`, Codex/Antigravity/DSH adapters, and `plugins/dsh-plugin-harbor/`.
- **Cloud Web AI Bridge (Parameterized)**: `tools/browser_bridge_*.py`, `extensions/web-ai-bridge/`, `tools/local_mcp_bridge/`, and text-only setup/diagnostic scripts under `extras/second-desktop/`.
- **Neutral Examples & Isolated Tests**: `examples/` and `tests/` (using temporary directories and synthetic fixtures only).

---

## 2. Hard Exclusion Policy (Zero Tolerance)

The public repository must never contain:

- Real personal names, account handles, phone numbers, or real email addresses.
- Internal member nicknames or private team identifiers (neutral placeholders such as `desktop_bot`, `planner_bot`, `review_bot` are used throughout).
- Real local drive paths, OS usernames, or private workspace names.
- Real tokens, API keys, private keys, internal IPs, or production listener configs (`config.json`, `wrangler.toml`, `tokens.json`).
- Personal archives, private notes, or runtime state directories (`.hand/`, `audit/`, `snapshots/`, `trash/`, `transcripts/`).

---

## 3. Automated Release Check

Run the built-in release gate before tagging or publishing:

```bash
# Filename denylist + line-by-line regex content privacy scan
python tools/make_release.py --check-only

# Optional: include an out-of-repo private denylist (one sensitive term per line)
python tools/make_release.py --check-only --deny-file /path/to/private-terms.txt
```

The scanner checks both tracked file paths (blocking runtime state directories, PID/log files, and live secret/config files) and UTF-8 file contents (flagging credential patterns, non-placeholder secret assignments, real user home paths, and non-example email addresses).
