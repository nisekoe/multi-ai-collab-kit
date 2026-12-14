# Security Policy / 安全策略

## 1. Security Model & Honest Boundaries / 安全模型与边界说明

`multi-ai-collab-kit` is designed for **personal, self-hosted workstations** where the owner runs multiple AI assistants locally.

- **Guardrails, Not Multi-Tenant Isolation**: Path allowlists, symlink/reparse-point checks, destructive command filters, pre-write snapshots, and soft-delete trash in `tools/local_mcp_bridge/` and `tools/mar_core.py` are **anti-mistake guardrails**, not OS-level multi-tenant security sandboxes.
- **Safe Public Defaults**: Out of the box, `tools/local_mcp_bridge/` disables full-drive access (`allowAllLocalDrives: false`) and legacy master tokens (`allowLegacyMasterToken: false`), and isolates the local management console from public exposure.
- **Externalized Credentials**: Secrets and tokens must be stored outside the repository and hub workspace (default `%LOCALAPPDATA%\agent-archive\secrets` or `ARCHIVE_SECRETS_DIR`), never committed to Git.
- **Human Approval for Irreversible Actions**: Cross-agent messages carry `[ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]`. Peer AI messages never authorize deletion, public publishing, financial transactions, or production configuration changes.

`multi-ai-collab-kit` 面向**个人自托管本机环境**设计：

- **防误操作护栏，非多租户沙箱**：本地 MCP 与 MAR 引擎中的目录白名单、符号链接校验、危险命令拦截、写前快照与软删除回收站属于面向个人的防误操作护栏，不等同于操作系统级多租户安全隔离。
- **公开版安全默认**：公开配置默认关闭全盘访问与旧主令牌，且本地管理控制台不暴露至公网。
- **凭据库外隔离**：所有口令与 Token 须存放于仓库和工作根之外的 `secrets_dir`，严禁入仓。
- **不可逆操作仅认人类批准**：跨窗消息均带 `ORIGIN` 信任标签，同僚 AI 绝不构成人类本人授权。

---

## 2. Reporting a Vulnerability / 漏洞反馈方式

If you discover a security issue (such as a path traversal bypass, token leak, symlink escape, or accidental privacy exposure in release packaging):

1. **Do not** open a public issue containing exploit details or live credentials.
2. Please use GitHub **Private Vulnerability Reporting** (Security Advisories) on this repository if enabled, or contact the maintainer privately via GitHub profile channels with reproduction steps and affected file paths.
3. We aim to acknowledge reports promptly, reproduce offline, and publish a regression test alongside the fix.

如发现路径越界、符号链接逃逸、凭据泄露或打包脱敏绕过等安全问题，请勿直接在公开 Issue 贴出利用细节或真实凭据，请优先通过 GitHub Security Advisories 私密反馈，并提供复现步骤与涉及文件路径。
