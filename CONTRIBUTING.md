# Contributing to multi-ai-collab-kit / 贡献指南

Thank you for your interest in improving `multi-ai-collab-kit`. This project aims to stay practical, dependency-light, and verifiable.

感谢你对 `multi-ai-collab-kit` 的关注与贡献。本项目坚持实用、零冗余依赖和可离线验证的原则。

---

## 1. Core Principles / 核心原则

- **Stay Within Scope / 保持清晰边界**: Changes should directly serve either (1) smooth cross-platform multi-AI collaboration, or (2) rigorous, verifiable workflow governance (MAR rules, delivery gates, receipts, safety guards).
- **Zero-Dependency Core / 核心零第三方依赖**: Core Python tools (`tools/*.py`, `init_hub.py`) and Node.js bridges (`tools/local_mcp_bridge/`, `plugins/dsh-plugin-harbor/`) must remain standard-library / built-in runtime only unless there is a compelling, optional-only reason.
- **No Personal Data / 严禁夹带隐私**: Never commit real usernames, local drive paths, private workspace names, tokens, emails, or internal nicknames.

---

## 2. Local Verification Before Opening a PR / 提交前本地自检

Run both the isolated offline test suite and the release privacy gate before submitting changes:

提交 PR 前，请务必运行离线测试套件与发版隐私门禁：

```bash
# 1. Full isolated offline test suite (never touches real workspaces)
python run_tests.py

# 2. Filename denylist + line-by-line regex privacy scan
python tools/make_release.py --check-only
```

If you maintain a local out-of-repo private denylist (one sensitive term per line), you can also run:

```bash
python tools/make_release.py --check-only --deny-file /path/to/private-terms.txt
```

---

## 3. Code & Documentation Style / 代码与文档规范

- Python target: **3.10+** (line length 120, compatible with `ruff` config in `pyproject.toml`).
- Scripts intended for Windows execution: `.bat`/`.cmd` must use CRLF; `.ps1` must use UTF-8 with BOM.
- Keep user-facing documentation accurate—update both English (`README.md`, `docs/en/`) and Simplified Chinese (`README.zh-CN.md`, root docs) when changing CLI flags, environment variables, or architecture.
- Every bug fix or new safety gate should include an isolated offline regression test under `tests/`.

---

## 4. Pull Request Checklist / PR 自查清单

- [ ] `python run_tests.py` passes with 0 failures.
- [ ] `python tools/make_release.py --check-only` passes with 0 findings.
- [ ] No hardcoded personal paths, credentials, or runtime artifacts (`.hand/`, `*.pid`, `tokens.json`, `wrangler.toml`).
- [ ] Relevant documentation (`README.md` / `README.zh-CN.md` / `SETUP.md`) is updated if behavior changed.
