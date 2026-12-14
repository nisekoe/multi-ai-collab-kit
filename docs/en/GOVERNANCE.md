# Collaboration Boundaries & Core Governance Mechanisms

> **Language**: **English** | [简体中文](../../GOVERNANCE.md)

`multi-ai-collab-kit` focuses on **deterministic, verifiable minimum governance primitives** for cross-window multi-AI collaboration, structured around four pillars:

---

## 1. Window Picker & Delivery Gates (No Blind Guessing)

Before a message leaves the sender, the delivery layer verifies who should receive it and whether human confirmation is required:

1. **Unified Picker Entry**: Codex delivery routes through `tools/send_codex.py` (`--ask` opens the local visual picker card; `--thread <id> --confirmed` sends directly to an explicitly named session). The UI displays human-readable titles only; raw session IDs stay inside the routing layer.
2. **Task Reuse & New-Window Re-Confirmation**: `--task` remembers a confirmed target for the same task, but automatically invalidates and asks again whenever a new eligible window appears in the same workspace.
3. **Reply-to-Origin Routing**: Incoming messages carrying a machine-readable return address (`platform|host|session_id`) are answered directly to the original session. If the original window is gone, the sender prompts the human before switching windows.
4. **Pre-Delivery Re-Verification**: Every send re-checks whether the target exists, is archived, belongs to a protected workspace, drifted to a different working directory, or ended its previous turn interrupted.

Supporting modules: `tools/card_service.py`, `tools/ask_card.py`, `tools/send_codex.py`, `tools/route_policy.py`, `tools/picker.py`.

---

## 2. ORIGIN Trust Boundary & Message Envelopes

Every cross-agent payload is wrapped by `tools/origin_envelope.py` and `tools/msg_envelope.py` with an idempotent deduplication envelope and a top-line trust header:

```text
[ORIGIN peer_agent=planner_bot | trust=peer_only | no_irreversible_approval]
```

- **Rule**: A message from a peer AI **never** constitutes approval from the human owner.
- Any irreversible action—deletion, public publishing, financial spending, or production config modification—requires explicit authorization from the human owner in the current turn.

---

## 3. Four-State Evidence Receipts

`tools/receipt_tri.py` records delivery outcomes strictly from persisted evidence and never equates process exit code `0` with delivery:

- **`refused`**: Concrete rejection evidence (archived, protected workspace, conflict); message was not sent.
- **`queued`**: Accepted by the transport layer, but no evidence yet that the payload entered the target session.
- **`consumed`**: Confirmed evidence that the payload entered the target session (or produced a reply).
- **`unknown`**: Timeout, disconnect, or missing evidence—recorded honestly as unknown without blind auto-resend.

---

## 4. Zero-Hardcode Root Resolution & Deterministic Rule Sync

1. **Root Resolution & Secret Isolation (`tools/paths.py`)**: Resolves the active hub in order: CLI `--root` → `ARCHIVE_ROOT` env var → upward `.archive-root.json` sentinel (read-only) → local pointer file. Credentials live outside the repository in `secrets_dir`.
2. **Layered Rule Engine (`tools/mar.py`, `tools/mar_core.py`, `tools/init_rules.py`)**: Keep always-injected core rules concise, load scenario packs on demand (`delivery`, `closeout`, `lookup`), verify rule drift with `--check`, and protect role identity blocks with `<!-- PROTECTED:BEGIN --> ... <!-- PROTECTED:END -->` and snapshot-backed rollback (`mar patch` / `mar rollback`).
