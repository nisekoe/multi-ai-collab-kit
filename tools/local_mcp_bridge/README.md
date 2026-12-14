# 本地 Super-MCP 服务（Local Hub MCP Bridge）

纯 Node.js（20+，零 npm 第三方依赖）实现的 **Streamable HTTP + OAuth 2.1（PKCE S256）** 本地 MCP 服务端，配套 **Cloudflare Tunnel** 与自托管 **Cloudflare Worker WebSocket 反向代理**，让云端网页 AI（Gemini / ChatGPT 等支持自定义远程 MCP 连接器的客户端）安全直连你本机的 Hub 目录与工程工作区。

---

## 核心安全加固（默认即生效）

1. **严格白名单根目录**：默认 `allowAllLocalDrives: false`，只允许访问 `config.json` 中显式声明的 `roots`（区分 `rw` 可读写执行 / `ro` 严格只读禁命令）；系统核心目录（Windows/System32/etc 等）硬拦截，防符号链接逃逸。
2. **库外密钥隔离**：`mcpToken`、`ownerPasscode`、`oauthSigningKey`、`workerSecret`、`tunnelToken` 自动存放在仓库外的 `%LOCALAPPDATA%\agent-archive\secrets\local_mcp_bridge.secrets.json`（不落仓库）。
3. **OAuth 2.1 + PKCE `S256` 强制校验**：拒绝无 PKCE 或明文 `plain`；回调域名白名单仅放行 Google / OpenAI / Anthropic 官方域名及本机 `127.0.0.1`/`localhost`。
4. **防暴力破解 + HMAC CSRF**：授权页带一次性 HMAC CSRF 令牌；连续输错 5 次负责人授权口令锁定 5 分钟。
5. **可吊销独立客户端 Token**：每次 OAuth 签发独立 `hmcp_` 前缀 Token（服务端仅存 SHA-256 哈希，支持按 ID 或一键全量吊销）。
6. **本地控制台公网隔离**：`/` 管理页严格检查 `isDirectLocalRequest`（拒绝任何带 `x-hub-mcp-via-bridge`、`cf-connecting-ip`、`x-forwarded-*` 的代理流量），公网无法打开管理面板。
7. **写前快照 + 软删除回收站 + 每日审计（库外隔离）**：所有覆写前自动存快照、删除先移回收站、全操作记每日审计日志，默认存放于用户库外状态目录（Windows 为 `%LOCALAPPDATA%\multi-ai-collab-kit\local_mcp_bridge\.hand`，可用 `LOCAL_MCP_HAND_DIR` 覆盖，绝不污染源码目录），且禁止 `hub_archive` 直写共享账本或受管角色卡。

---

## 快速上手（3 种公网出口任选）

### 第 1 步：准备配置
复制 `config.example.json` 为 `config.json`，把 `hubRoot`、`roots`、`workspaceDir`、`promptFile`、`marRoot` 改成你本机的 Hub 路径（**千万不要把 `config.json` 或密钥提交到公开仓库**）。

### 第 2 步：显式选择 `tunnelMode` 并启动服务
> **为什么长期使用需要稳定的固定域名？**
> 网页版 Gemini 的自定义 MCP 连接器、OAuth 绑定以及后续扩展协同都依赖固定不变的 HTTPS 端点。如果使用临时 Quick Tunnel（`trycloudflare.com`），每次重启本机服务都会换随机网址，导致云端连接器直接失联、OAuth 与工具授权全部作废重配。**因此长期使用请优先选方式 B（零域名费的 Cloudflare Worker 固定 `*.workers.dev`）或方式 C（自有域名 Named Tunnel）；方式 A 仅用于首次快速试跑。**
>
> `launcher.mjs` 要求在 `config.json` 中显式指定 `"tunnelMode": "worker" | "named" | "quick"`（或环境变量 `LOCAL_MCP_TUNNEL_MODE`），缺必填项直接报错拒启，避免填错配置意外开了公网 Quick Tunnel。

- **方式 A（零成本快速试跑，免注册域名）**：在 `config.json` 将 `"tunnelMode"` 设为 `"quick"`，安装 `cloudflared` 后运行：
  ```bash
  node tools/local_mcp_bridge/launcher.mjs
  ```
  终端会打印临时 `https://xxxx.trycloudflare.com/mcp` 和本地控制台 `http://127.0.0.1:8899`（含负责人授权口令）。*注：临时隧道重启会换网址，适合先体验验证。*
- **方式 B（推荐，零域名永久固定网址：Cloudflare Worker 免费版）**：
  1. 在 `tools/local_mcp_bridge/cf_worker/` 复制 `wrangler.toml.example` 为 `wrangler.toml`（可按需在 `[vars]` 设置 `BRIDGE_INSTANCE_ID`）；
  2. 运行 `npx wrangler deploy` 并设置强密钥 `npx wrangler secret put AGENT_SECRET`；
  3. 在 `config.json` 保持 `"tunnelMode": "worker"` 并填入 `workerUrl`，将同一强密钥填入库外 `local_mcp_bridge.secrets.json` 的 `workerSecret`；
  4. 运行 `node tools/local_mcp_bridge/launcher.mjs` 即可走 `ws_bridge.mjs` 长连。
- **方式 C（自有域名永久隧道：Cloudflare Named Tunnel）**：
  在 Cloudflare Zero Trust 创建隧道并指向 `http://127.0.0.1:8899`，在 `config.json` 设置 `"tunnelMode": "named"` 与 `publicUrl`、在库外密钥文件写入 `tunnelToken` 即可。

### 第 3 步：在云端网页 AI 绑定
在 Gemini / ChatGPT 网页端的「设置 → 自定义连接器 / Custom MCP」填入 `https://<你的地址>/mcp`，按 OAuth 弹窗输入本机控制台显示的**负责人授权口令**完成授权。

> **重要已知边界与实战避坑（必看）**：
> 1. **Gemini 网页端平台边界**：自定义 MCP 连接器仅在**普通对话 / 任务模式**中生效，首句必须触发 `@<MCP名称>` 工具芯片才挂载（长对话压缩后如丢挂载再 `@` 一次即可恢复）；**Notebook 类对话不支持调用自定义 MCP**。
> 2. **OAuth `/authorize` 故意不用 302 重定向**：表单 POST 授权成功后返回 HTTP 200 HTML ＋ `window.location.replace(...)` 顶级 GET 跳板，专门规避 Chromium 跨站 `POST → 302` 丢失 `SameSite=Lax` 状态 Cookie 的坑，二开时切勿改回 302。
> 3. **WebSocket 子协议与代理穿透**：`ws_bridge.mjs` 用标准 RFC 6455 `Sec-WebSocket-Protocol: ["hub-mcp-v1", "auth.<secret>"]` 鉴权（密钥绝不进 URL 查询串）；Worker 返回 101 时**只回显 `"hub-mcp-v1"`**，绝不回显 `auth.<secret>`；代理环境下需保留 `NODE_USE_ENV_PROXY=1`。客户端每 30 秒发心跳、超过 75 秒无回音自动断线重连；Worker 端已透传 `mcp-session-id` 并在本机断线时立即返回 503，不再干等超时（升级 `worker.mjs` 后请重新执行一次 `npx wrangler deploy`）。
> 4. **诚实的信任边界**：`run_shell` / `run_checks` / `batch_edit.verify` / `mar_exec run` 均**默认关闭（`allowShellExec: false`）**，仅在 `config.json` 显式设为 `true` 时开放；开启后属于面向个人可信自托管的**防误操作护栏**（路径白名单＋命令黑名单＋快照/软删），**不是操作系统级多租户沙箱**；默认同时关闭 `allowAllLocalDrives` 与 `allowLegacyMasterToken`，并强制保护库外密钥目录防误写。
> 5. **本地索引排除**：若本机开启了全文检索/网盘同步，请将库外 `secrets` 目录与 `.hand/`（审计日志/快照）加入排除列表。
> 6. **MCP 2025-11-25 会话生命周期与 Gemini `Sync schema`**：服务端严格按 MCP 2025-11-25 规范在每次 `initialize` 时为每个客户端签发独立 `mcp-session-id` 并绑定票据主体持久化到库外 `sessions.json`（跨重启有效；未签发、跨主体或经 `DELETE /mcp` 终止的会话一律返回 `404`）；全部 16 个工具按实际副作用诚实声明 4 项 `annotations`（7 只读 `readOnlyHint: true`、`collab_send` 为纯新增＋支持远端 `destructiveHint: false, openWorldHint: true`，所有可能覆盖/删改或执行命令的工具保守标 `destructiveHint: true`）。升级服务或调整工具定义重启后，请在 `gemini.google.com/devmode` 点击一次 **Sync schema** 刷新前端缓存。
