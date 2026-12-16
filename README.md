<div align="center">

# multi-ai-collab-kit

**Unified Governance, Layered Rule Sync, and Cross-Platform Live-Window Collaboration for Multi-AI Workflows**

[![Version](https://img.shields.io/badge/version-1.2.0-blue.svg)](VERSION)
[![Status](https://img.shields.io/badge/status-archived-lightgrey.svg)](#project-status-archived)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](pyproject.toml)
[![Node.js](https://img.shields.io/badge/node.js-20%2B%20(optional)-339933.svg)](tools/local_mcp_bridge/README.md)
[![Dependencies](https://img.shields.io/badge/core%20dependencies-zero-brightgreen.svg)](pyproject.toml)

**English** | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

</div>

---

## Project Status (Archived)

> **This repository is archived as of `v1.2.0` (2026-12-16) and will no longer receive feature updates.**
>
> Building this toolkit from scratch was a genuinely rewarding engineering journey—from layered rule sync (MAR) and `ORIGIN` trust boundaries to visual picker cards, local Super-MCP, and live-window delivery gates. Over time, adopting **CodexHost** and converging day-to-day workflows onto three primary models (Antigravity / Gemini Web / GPT via CodexHost) reduced the need to maintain a broad custom multi-client orchestration layer.
>
> `v1.2.0` is the final sanitized snapshot aligned with the CodexHost-backed architecture (`host-only` route + Card Service v6). The code, docs, and offline tests remain open under MIT for reference or forking.

---

## Overview

`multi-ai-collab-kit` is a local-first toolkit for organizing, governing, and connecting multiple heterogeneous AI assistants running across desktop apps, editors, and web browsers. It unifies two core layers in a single repository:

1. **Hub Governance & Layered Rule Synchronization (MAR Engine)** — Absorbs and supersedes the former standalone [`multi-ai-rules`](https://github.com/nisekoe/multi-ai-rules) repository. Keeps always-loaded core instructions compact, moves scenario-specific procedures into on-demand packs, tracks rule versions with handshake checks, and enables snapshot-backed, rollback-capable cross-agent edits with protected identity blocks.
2. **Cross-Platform Live-Window & Cloud Web AI Interconnection** — Routes structured messages across already-open AI sessions without blind window guessing, backed by a local visual picker card, `ORIGIN` trust boundaries, four-state evidence receipts, and a real-time browser bridge + local MCP gateway for cloud web AI.

> **Scope & Prior Art**: Excellent open-source projects already explore cross-agent messaging and rule sync (such as [cospan](https://github.com/keli-wen/cospan), [dsh-baton](https://github.com/JialaoLiu/dsh-baton), and [rulesync](https://github.com/dyoshikawa/rulesync)). This kit focuses specifically on governing **live desktop windows and cloud web AI sessions** under one verifiable set of rules and delivery gates, with zero third-party runtime dependencies in its core.

---

## Why This Exists

When running multiple AI assistants side by side across different platforms, four operational failure modes quickly emerge:

- **Prompt Bloat & Rule Drift**: Copying thousands of words into each client's system prompt wastes context every turn and causes stale rules to linger across platforms.
- **Cross-Window Misdelivery**: Sending tasks across multiple open sessions without explicit target verification leads to messages landing in archived, protected, or wrong project windows.
- **Unbounded Peer Trust**: Without an explicit provenance boundary, one AI assistant's message can be misinterpreted by another as human approval for destructive or irreversible actions.
- **Disconnected Cloud Web AI**: Web-only AI sessions remain isolated from local files and desktop teammates unless bridged safely without fragile screen-scraping or clipboard hijacking.

---

## Architecture at a Glance

```mermaid
flowchart TB
    User["Human Owner (Final Authority for Irreversible Actions)"]
    Hub["Shared Hub Root (MAR Core + On-Demand Packs + Role Cards)"]
    Facade["Unified Facade (tools/collab_send.py + ORIGIN Envelope)"]
    Gate["Delivery Gate & Visual Picker (card_service.py + receipt_tri.py)"]

    User --> Hub
    User --> Gate
    Hub --> Facade
    Facade --> Gate

    Gate --> DSH["DSH Desktop (Harbor Plugin)"]
    Gate --> AG["Antigravity (Direct Local LS)"]
    Gate --> Codex["CodexHost (Local RPC: auto / steer / queue)"]
    Gate --> WebAI["Web Gemini (Browser Bridge + Local Super-MCP)"]
```

---

## Core Capabilities

### 1. Hub Bootstrap & MAR Layered Rule Engine
- **Compact Core + On-Demand Packs** (`tools/mar.py`, `tools/mar_core.py`, `templates/hub_mar/`): Keep always-injected rules concise while loading `delivery`, `closeout`, and `lookup` packs only when needed.
- **Version Handshake & Net Delta**: `mar bump` computes slice-level diffs across versions; `mar check` validates the caller's rule version, auto-fixes migrated paths/flags when safe, and delivers net diffs on substantive rule changes.
- **Safe Cross-Agent Edits**: `mar patch` enforces `<!-- PROTECTED:BEGIN --> ... <!-- PROTECTED:END -->` identity locks, saves pre/post snapshots, logs an append-only journal, and supports one-command `mar rollback`.
- **AI-Assisted Onboarding**: `init_hub.py --profile full` drops an `AI-BOOTSTRAP.md` guide so your primary AI assistant can audit your local environment in read-only mode before proposing a setup or migration plan.

### 2. Standardized 7-Step Platform Onboarding
- Run `tools/onboard_platform.py` to scaffold an isolated workspace (`roles/<id>/workspace/{notes,review,draft,outbox_msgs}`), a protected role card (`profile.md`), `mar/local/hosts.json` registration, and a first-handshake checklist in one command.
- See [New Platform Onboarding Workflow (ZH)](docs/new-platform-onboarding.md).

### 3. Thin Unified Facade + Independent Platform Adapters
- `tools/collab_send.py` provides a single routing entry point with idempotent `ORIGIN` headers, `--file` payload support, and `--dry-run` previews, while delegating to independent platform adapters so you only install what you use.
- Verified end-to-end across four heterogeneous platforms, with asynchronous cloud-drive + email doorbell (`tools/remote_bridge.py`, `tools/remote_doorbell.py`) and deterministic read-only context packs (`tools/context_pack.py`) as optional fallbacks.

### 4. Real-Time Cloud Web AI Bridge
- **Local Super-MCP (`tools/local_mcp_bridge/`)**: Zero-dependency Node.js Streamable HTTP + OAuth 2.1 (PKCE `S256`) local server with Cloudflare Tunnel / self-hosted Cloudflare Worker WebSocket reverse proxy, path allowlisting, pre-write snapshots, and soft-delete trash.
- **Browser Bridge Extension & Queue (`extensions/web-ai-bridge/`, `tools/browser_bridge_server.py`, `tools/browser_bridge_cli.py`)**: DOM-native messaging without OCR or clipboard hijacking, dual guardrails against accidental new chats, permanent conversation catalog, 1:1 transcript archiving, and human-in-the-loop tool confirmation.
- **Optional Windows Second Interactive Desktop (`extras/second-desktop/`)**: Not required for standard usage (a background browser window on a single desktop works out of the box); provided as transparent PowerShell scripts and troubleshooting guides for users wanting OS-level session isolation.

### 5. ORIGIN Trust Boundary, Visual Picker & Four-State Receipts
- Every cross-agent message carries `[ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]` so peer messages never authorize deletion, public publishing, spending, or irreversible changes.
- `tools/card_service.py` + `tools/service_ensure.py` provide a local visual window picker with self-healing startup.
- `tools/receipt_tri.py` classifies every delivery strictly by persisted evidence (`refused`, `queued`, `consumed`, `unknown`) rather than treating exit code `0` as delivery.

---

## Supported Platforms

| Platform | Transport / Integration | Status | Notes |
| :--- | :--- | :--- | :--- |
| **DSH Desktop** | `plugins/dsh-plugin-harbor/` + `tools/reach_dsh.py` | Verified | Supports session identity, window picker, and one-click new window |
| **Antigravity** | `tools/antigravity_direct.py` + `tools/antigravity_adapter.py` | Verified | Pure Python stdlib local Language Server connection |
| **CodexHost (Codex)** | `tools/channel.py` + `tools/host_transport.py` + `tools/host_create.py` + `tools/host_members.py` + `tools/send_codex.py` | Verified | Local `host-only` RPC (`auto` steer/start, `queue`, single-message-ID receipt check, member filtering) |
| **Web Gemini** | `extensions/web-ai-bridge/` + `tools/local_mcp_bridge/` | Verified | Real-time browser queue + local MCP with human tool approval |
| **Cursor / Claude Code / ChatGPT** | Reference onboarding workflow + async bridge fallback | Extensible | No built-in direct adapter yet; see onboarding guide |

---

## Quick Start

Requires **Python 3.10+** (zero third-party dependencies for the core). **Node.js 20+** is only needed if you enable the local Super-MCP server or the DSH Harbor plugin.

```bash
# 1. Run the isolated offline test suite (never touches real workspaces)
python run_tests.py

# 2. Initialize a complete Hub with MAR rules, role directories, and AI-BOOTSTRAP.md
python init_hub.py ./my-hub --profile full --owner "YourName"

# 3. Verify MAR rule sync, channel configuration, and available platforms
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write
python tools/channel_params.py
python tools/collab_send.py --list-platforms
```

To install CLI entry points (`mack-init-hub`, `mack-init-rules`, `mack-mar`, `mack-onboard`, `mack-send`, `mack-browser-bridge`, `mack-browser-send`) inside a virtual environment:

```bash
python -m pip install .
```

> **Distribution Coverage**: The Python wheel installs the core Python CLIs and built-in Hub/MAR templates. To also use the Node.js local Super-MCP (`tools/local_mcp_bridge/`), browser extension (`extensions/web-ai-bridge/`), DSH Harbor plugin (`plugins/dsh-plugin-harbor/`), or Windows second-desktop scripts (`extras/second-desktop/`), clone this repository or download the full release archive (`kit-1.2.0.zip`).

Once initialized, hand `./my-hub/AI-BOOTSTRAP.md` to your primary AI assistant so it can inspect your existing setup read-only and propose a tailored plan before writing files.

---

## Repository Layout

| Path | Purpose |
| :--- | :--- |
| `init_hub.py`, `tools/paths.py`, `tools/safe_write.py` | Hub initialization (`minimal` / `full`), zero-hardcode root resolution, externalized secrets, atomic safe writes |
| `tools/mar.py`, `tools/mar_core.py`, `bin/`, `templates/hub_mar/` | Layered rule engine (MAR): core + packs, version handshake, protected patches, snapshot rollback, catalog search |
| `tools/onboard_platform.py`, `templates/AI-BOOTSTRAP.md` | 7-step platform onboarding scaffolder, AI bootstrap guide, and role card template |
| `tools/collab_send.py` | Unified cross-platform routing facade |
| `tools/card_service.py`, `tools/ask_card.py`, `tools/picker.py`, `tools/service_ensure.py` | Visual window picker service, candidate aggregation, and service self-healing |
| `tools/browser_bridge_*.py`, `extensions/web-ai-bridge/` | Cloud web AI browser bridge queue server, CLI, transcript store, and MV3 extension |
| `tools/local_mcp_bridge/` | Zero-dependency Node.js local Super-MCP server + Cloudflare Worker WS proxy |
| `tools/codex_*.py`, `tools/send_codex.py`, `tools/reach_gpt.py` | Codex Desktop direct/queue delivery, picker adapter, and draft fallback |
| `tools/antigravity_*.py` | Antigravity direct local Language Server transport and delivery gate |
| `tools/reach_dsh.py`, `tools/channel_params.py`, `plugins/dsh-plugin-harbor/` | DSH Desktop Harbor plugin and session management |
| `tools/remote_bridge.py`, `tools/remote_doorbell.py`, `tools/context_pack.py` | Optional async cloud-drive + email doorbell and read-only context packs |
| `extras/second-desktop/` | Optional Windows second interactive desktop scripts and troubleshooting guides |
| `docs/`, `docs/en/` | Architecture, setup, governance, and sanitization documentation (EN & ZH) |
| `tests/`, `run_tests.py` | Isolated offline test suite (203 unit tests + 8 standalone script suites) |

---

## Documentation

| Topic | English | 简体中文 |
| :--- | :--- | :--- |
| **Environment Setup & Env Vars** | [docs/en/SETUP.md](docs/en/SETUP.md) | [SETUP.md](SETUP.md) |
| **Governance, Gates & Receipts** | [docs/en/GOVERNANCE.md](docs/en/GOVERNANCE.md) | [GOVERNANCE.md](GOVERNANCE.md) |
| **Sanitization & Release Privacy Gate** | [docs/en/SANITIZATION.md](docs/en/SANITIZATION.md) | [SANITIZATION.md](SANITIZATION.md) |
| **Contributing Guide** | [CONTRIBUTING.md](CONTRIBUTING.md) | [CONTRIBUTING.md](CONTRIBUTING.md) |
| **Security Policy** | [SECURITY.md](SECURITY.md) | [SECURITY.md](SECURITY.md) |
| **Deep-Dive Technical Docs** | — | [docs/hub-bootstrap-and-migration.md](docs/hub-bootstrap-and-migration.md), [docs/platform-interconnect-architecture.md](docs/platform-interconnect-architecture.md), [docs/cloud-ai-realtime-bridge.md](docs/cloud-ai-realtime-bridge.md), [docs/mar-design.md](docs/mar-design.md) |

---

## Security, Privacy & Honest Boundaries

1. **Bring Your Own Clients & Accounts**: This repository ships local governance scripts, bridge tools, plugins, extensions, and templates only. No model accounts or API keys are included.
2. **Self-Hosted Guardrails, Not Multi-Tenant Isolation**: Local MCP path allowlists and command filters are designed as guardrails against accidental mistakes in personal self-hosted environments—not OS-level multi-tenant sandboxes. Public defaults disable full-drive access (`allowAllLocalDrives: false`) and legacy master tokens (`allowLegacyMasterToken: false`). See [SECURITY.md](SECURITY.md).
3. **Automated Release Privacy Gate**: Every release passes both filename denylists and line-by-line regex content scanning (`python tools/make_release.py --check-only`) to prevent accidental leakage of credentials, personal paths, or private identifiers.

---

## License

MIT License. See [LICENSE](LICENSE). Third-party upstream tools referenced in `extras/second-desktop/` documentation remain governed by their respective licenses.
