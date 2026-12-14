# Environment Setup Guide (SETUP)

> **Language**: **English** | [简体中文](../../SETUP.md)

This guide explains **what you need locally**, **how to initialize a hub workspace**, and **how to connect your AI clients**.

---

## Step 0: Local Toolchain Check

Before starting on a fresh machine, run these read-only checks:

```bash
python --version   # Required: Python 3.10+
node -v            # Optional: Node.js 20+ (only for Local Super-MCP or DSH Harbor plugin)
git --version      # Optional: required for git clone and release packaging
```

On Windows 10/11, missing runtimes can be installed via `winget` (open a new terminal afterward so `PATH` refreshes):

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id OpenJS.NodeJS.LTS
winget install -e --id Git.Git
```

---

## Quick Start

Run the following from the repository root (or extracted archive directory):

```bash
# 1. Run isolated offline tests (never touches real workspaces)
python run_tests.py

# 2. Option A (Recommended): Initialize a full Hub (MAR rules, role workspaces, AI-BOOTSTRAP.md)
python init_hub.py ./my-hub --profile full --owner "YourName"
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write

# 2. Option B (Minimal): Lightweight cross-window delivery root only
# python init_hub.py ./my-hub
# python tools/init_rules.py --root ./my-hub

# 3. Validate channel config and list supported platforms
python tools/channel_params.py
python tools/collab_send.py --list-platforms
```

To install CLI entry points inside a virtual environment:

```bash
python -m pip install .
```

This exposes `mack-init-hub`, `mack-init-rules`, `mack-mar`, `mack-onboard`, `mack-send`, `mack-browser-bridge`, and `mack-browser-send`.

> **Wheel vs. Full Archive**: The Python wheel installs core Python CLIs and built-in Hub/MAR templates. For the Node.js local Super-MCP (`tools/local_mcp_bridge/`), browser extension (`extensions/web-ai-bridge/`), DSH Harbor plugin (`plugins/dsh-plugin-harbor/`), or Windows second-desktop scripts (`extras/second-desktop/`), use `git clone` or the full release archive (`kit-1.1.1.zip`).

---

## 1. Prerequisites (Bring Your Own)

1. **Python 3.10+**: Core modules (MAR engine, multi-platform adapters, browser bridge server) use only the Python standard library. Install `zstandard` (`pip install zstandard`) only if you need to read compressed DSH session logs.
2. **Node.js 20+ (Optional)**: Required only for `tools/local_mcp_bridge/` and `plugins/dsh-plugin-harbor/` (both have zero third-party npm dependencies).
3. **AI Clients & Accounts (Any 2+ to start)**:
   - **DSH Desktop** + `plugins/dsh-plugin-harbor/`
   - **Antigravity** (direct local Language Server connection via Python stdlib)
   - **Codex Desktop** (`send_codex.py` / `reach_gpt.py`, default `--mode queue` with desktop wake-up)
   - **Web Gemini** (`tools/local_mcp_bridge/` + `extensions/web-ai-bridge/` + optional `extras/second-desktop/`)
   - Other platforms (Cursor, Claude Code, ChatGPT) can be integrated via [New Platform Onboarding (ZH)](../new-platform-onboarding.md) or the optional async cloud-drive doorbell.

---

## 2. Hub Root & Rule Synchronization

`init_hub.py` initializes `.archive-root.json` (sentinel), `AGENTS.md`, `_state/通道.json`, `cordis.patch.yml`, and `_local/` without overwriting existing files.

- `python init_hub.py ./my-hub --id team-hub`: specify a custom archive ID.
- `python tools/paths.py --write`: inspect the active write root; `--set-pointer ./my-hub` binds a local pointer.
- `python tools/init_rules.py`: idempotently injects `rules/core.md` into `AGENTS.md`; use `--check` to detect drift.

---

## 3. Channel Configuration & Externalized Secrets

1. Configure `<hub-root>/_state/通道.json` (or override via `DSH_CHANNEL_FILE`).
2. Ports `18097` / `18098` in templates are placeholders—update them to match your machine, and never enable `allowLan: true` without strong authentication.
3. Keep credentials out of the repository: leave `token` blank in channel config, reference `token_secret` (e.g., `harbor_desktop`), and place the actual secret in `%LOCALAPPDATA%\agent-archive\secrets\harbor_desktop.txt` (override directory with `ARCHIVE_SECRETS_DIR`).

---

## 4. Environment Variables Reference

| Variable | Purpose | Default |
| :--- | :--- | :--- |
| `ARCHIVE_ROOT` | Hub root directory | Local pointer file |
| `ARCHIVE_ID_EXPECTED` | Expected `archive_id` in `.archive-root.json` | `user-multiagent-hub` |
| `ARCHIVE_SECRETS_DIR` | External directory for `.txt` secret files | `%LOCALAPPDATA%\agent-archive\secrets` |
| `DSH_CHANNEL_FILE` | Override path to channel config JSON | `<hub-root>/_state/通道.json` |
| `CARD_DIR` / `CARD_PORT` | Visual picker card state dir & port | `%LOCALAPPDATA%/.multi-ai-collab-kit/cards` / `8790` |
| `DELIVERY_HISTORY` | Four-state delivery receipt log (`.jsonl`) | Sibling of `CARD_DIR` |
| `KIT_CODEX_BIN` / `CODEX_HOME` | Codex executable and local session store | `PATH` / `~/.codex` |
| `ANTIGRAVITY_TRANSPORT` | Pure Python direct transport (`direct` / `direct-only`) | `direct` |
| `ANTIGRAVITY_BINDING` | Explicitly bound Antigravity session ID | Empty |
| `ANTIGRAVITY_NEW_WORKSPACE` | Workspace URI for newly created windows | Configured hub root or CWD |
| `PROTECTED_WORKSPACES` | Comma-separated protected workspace keywords | `protected-workspace,private-zone` |
| `FEISHU_LEGACY_SESSION_PREFIX` | Legacy Feishu session ID prefix | `dfc:` |

---

## 5. Mounting the DSH Harbor Plugin

1. Copy `plugins/dsh-plugin-harbor/` into your DSH plugin directory.
2. Mount it in your profile following `templates/cordis.patch.yml` (`name: dsh-plugin-harbor` required).
3. Restart DSH, verify `/api/harbor/health`, and run `python tools/channel_params.py --live`.
