# multi-ai-collab-kit v1.0.2

> **一体化多 AI 协作总套件**：将 **Hub 核心治理框架（原 `multi-ai-rules` / MAR 分层规则同步）** 与 **多端异构 AI 活窗＋云端实时互联工具链** 完整合体——一个仓库搞定「极速搭 Hub → AI 助手自助迁移/建库 → 纳入新平台标准流 → 五端跨平台互联 → 云端网页 AI 实时直连」。

实测跑通 **桌面端 DSH / IDE Antigravity / Codex 桌面端 / 网页版 Gemini** 四类异构平台实时协同（其他平台如 Cursor、Claude Code、ChatGPT 等扩展参考思路见 [新平台接入标准工作流](docs/new-platform-onboarding.md)），并保留异步云盘门铃与只读知识包作为兜底备选；**不必全装，按需启用任意两端即可工作**。

> 跨 Agent 互联与规则同步社区已有不少优秀开源先例（如 [cospan](https://github.com/keli-wen/cospan)、[dsh-baton](https://github.com/JialaoLiu/dsh-baton)、[rulesync](https://github.com/dyoshikawa/rulesync) 等）。本套件聚焦“把日常桌面上已经开着的异构窗口＋云端网页 AI 管在同一套规则与防误投秩序下”，不虚构对比定论，所有机制均有离线自动化测试与实机验证依据。

---

## 快速开始（3 分钟立起 Hub 核心区）

使用 Python 3.10+（核心模块纯标准库、零第三方依赖；本地 MCP 桥接需要 Node.js 20+）：

```bash
# 1. 跑全量离线自检（零触碰真实工作区）
python run_tests.py

# 2. 一键初始化完整 Hub 核心区（含 MAR 规则库、历史区、角色区、共享账本与 AI 开机引导）
python init_hub.py ./my-hub --profile full --owner "你的称呼"

# 3. 验证 MAR 规则同步与通道配置
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write
python tools/channel_params.py
```

随后打开你平时最顺手的主力 AI 助手，把下面这句话复制发给它，让它结合你电脑的真实环境完成**从零搭建**或**存量资料迁移**：

```text
请先阅读 ./my-hub/AI-BOOTSTRAP.md，先只读盘点我目前的工具、旧笔记/历史资料和正在使用的 AI 客户端，给出「从零搭建」或「存量迁移」的定制方案，经我确认后再动手落盘。
```

> 若只需轻量化跨窗传话工作根（不启用完整 MAR 目录），仍可用 `python init_hub.py ./my-hub`（默认 `--profile minimal`，向后 100% 兼容）。
>
> **两种分发成品覆盖面**：
> - **Python wheel（`python -m pip install .`）**：包含核心 Python CLI（`mack-init-hub`、`mack-mar`、`mack-onboard`、`mack-send`、`mack-browser-bridge`、`mack-browser-send`）及内置 Hub/MAR 模板；
> - **完整源码包（`kit-1.0.2.zip` / `git clone`）**：在 Python CLI 之外，完整包含 Node.js Super-MCP（`tools/local_mcp_bridge/`）、Chrome/Edge 扩展（`extensions/web-ai-bridge/`）、DSH Harbor 插件（`plugins/dsh-plugin-harbor/`）与 Windows 第二桌面脚本（`extras/second-desktop/`）。

---

## 一、v1.0.2 五大核心能力

### 1. Hub 核心区一键部署 ＋ AI 引导搭建/迁移（整合原 `multi-ai-rules`）
- 内置完整 **MAR 规则同步引擎**（`tools/mar.py` + `tools/mar_core.py` + `bin/mar.cmd`）：常驻核心规矩压在千字以内，其余拆成按需读取的场景包（投递/收工/查找）；改一处 `mar bump` 自动生成净差异，`mar sync --write` 一键同步全队；AI 互改规则/角色卡经 `mar patch`（锁死 `PROTECTED` 身份段、写前快照、`mar rollback` 一键撤回）；`mar scan` / `mar find` 统一索引历史库与工具库。
- 随根目录自动落地 `AI-BOOTSTRAP.md`，教你的 AI 助手先只读盘点再按你的实际情况定制落地，详见 [Hub 部署与迁移指南](docs/hub-bootstrap-and-migration.md)。

### 2. 纳入新平台的标准 7 步工作流
- 提供一键脚手架 **`tools/onboard_platform.py`**，一条命令为新接入的 AI 平台建独立平行工作区（`roles/<id>/workspace/{notes,review,draft,outbox_msgs}`）、带 `PROTECTED` 保护段与 `MAR` 注入槽的角色卡（`profile.md`）、自动登记 `mar/local/hosts.json` 并生成首次握手验收清单：
  ```bash
  python tools/onboard_platform.py --root ./my-hub --agent web_reviewer --platform web-ai --display-name "云端审校助手"
  ```
- 完整 7 步 SOP 与 4 类平台对照见 [新平台接入标准工作流](docs/new-platform-onboarding.md)。

### 3. 「薄统一门面 ＋ 独立平台适配器」跨平台互联与完整备选矩阵
- **架构定案**：不把五类异构协议硬揉成大单体，而是新增薄统一门面 **`tools/collab_send.py`** 统一路由、幂等 `ORIGIN` 名牌、`--file` 长正文与 `--dry-run` 预览，底层保留独立、可按需安装且原样透传退出码与证据回执的成熟适配器（旧脚本 100% 保留兼容）：
  ```bash
  python tools/collab_send.py --list-platforms
  python tools/collab_send.py --to codex --new --cwd ./my-project --from-agent planner --file msg.md --dry-run
  python tools/collab_send.py --to browser --new --allow-new --task-id T01 --from-agent planner --file msg.md --wait 25
  python tools/collab_send.py --to browser --title "架构讨论" --from-agent planner --file msg.md --wait 25
  ```
- 详尽的架构评判与全平台主备方案（含 Codex `queue` vs `sync`、`codex_direct` vs `codex_draft`、Windows 关 UAC 降权 Medium 令牌、`socket directory is not private`、interrupted turn 等全量特例）见 [跨平台互联架构与备选方案手册](docs/platform-interconnect-architecture.md) 与 [Codex 投递方式](docs/codex-delivery.md)。

### 4. 云端网页 AI 实时打通套件（Super-MCP ＋ 浏览器桥接 ＋ Windows 第二桌面）
- **本地 Super-MCP（`tools/local_mcp_bridge/`）**：纯 Node.js（零 npm 依赖）Streamable HTTP + OAuth 2.1（PKCE `S256`）本地服务 ＋ Cloudflare Tunnel / 自托管 Cloudflare Worker WebSocket 反向代理；内置 14 项安全加固（库外密钥隔离、默认白名单目录、写前快照、软删除回收站、本地控制台公网隔离、可吊销独立客户端 Token），详见 [local_mcp_bridge/README.md](tools/local_mcp_bridge/README.md)。**稳定域名备注**：长期对接网页版 Gemini 与扩展协作需要固定不变的 HTTPS 域名，首选免费 Cloudflare Worker（`*.workers.dev`，零域名费且永久固定）或自有域名 Named Tunnel；临时 `trycloudflare.com` Quick Tunnel 重启即换址，仅适合首次尝鲜。
- **浏览器桥接扩展＋本地队列（`tools/browser_bridge_server.py` + `tools/browser_bridge_cli.py` + `tools/browser_transcript_store.py` + `extensions/web-ai-bridge/`）**：零视觉识图、零抢剪贴板，支持**防误建新对话双层护栏**（`--new` 必须显式 `--allow-new`/`--confirmed-by` 且与 `--url`/`--title`/已绑定 `--task-id` 互斥）、**跨标签与侧边栏云端对话自动发现（`--tabs`）＋永久对话链接库（`catalog.json` / `--catalog` / `--title` 唯一命中定位，0 或 ≥2 命中严禁猜测）**、向上语义 DOM 自检（模式/模型/MCP `@` 芯片不达标直接拒发）、保信封头正文单行压缩（`--keep-lines` 可选，扩展侧逐行安全写入 Quill 防丢行）、`task_id ↔ 永久网址` 自动绑定、`target_required` 防盲投、只读 `--read` / `--inspect`、远程热重载 `--reload-ext`；内置 **1:1 实时对话留档 ＋ 后台非打扰按需/批量补档（`--archive` / `--archive-missing`，后台非激活标签页温和上滚拉档并自动关闭、忙态自动避让）** 与只读排障遥测（`live_state.json` + 独占 `.md` + `raw/*.jsonl`，强制令牌校验），工具授权保持人工确认；**单桌面后台常驻 Chrome/Edge 已实测跑通**（窗口被遮挡可通、最小化不可通）。
- **Windows 第二交互桌面（`extras/second-desktop/`，进阶可选）**：**普通用户无需安装**（单桌面后台浏览器已可直接跑通）；仅适合有重度环境隔离需求或后续桌面级自动化的进阶玩家。利用独立纯净本地账户＋本机回环 `127.0.0.2` RDP 会话，把云端浏览器隔离在后台第二桌面，借助 Windows `127.0.0.1` 跨会话共享实现完全物理级隔离；本仓**不内置第三方二进制**，提供透明 PowerShell 账户/家庭版组策略/体检脚本、详细 AI 可执行排坑指南，以及上游开源多会话工具与可选 Sunshine 串流仓库导航。
- 全链路总览见 [云端网页 AI 实时打通全案](docs/cloud-ai-realtime-bridge.md)。

### 5. ORIGIN 信任边界、可视化选窗与四态证据回执
- 跨窗消息首行统一带 `[ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]`，明确同僚 AI 绝不替人类批准删除、外发、推送、付费等不可逆操作；
- 选窗卡片服务 `tools/card_service.py` ＋ `tools/service_ensure.py` 自愈底座防止多窗盲猜串台；
- 四态回执 `receipt_tri.py`（`refused / queued / consumed / unknown`）只认落盘证据，不把退出码 0 冒充送达。

---

## 二、仓库目录一览

| 目录 / 文件 | 用途 |
| :--- | :--- |
| `init_hub.py` / `tools/paths.py` / `tools/safe_write.py` | 工作根与完整 Hub 核心区初始化（`--profile minimal\|full`）、零硬编码寻根、库外凭据隔离与原子安全写 |
| `tools/mar.py` / `tools/mar_core.py` / `bin/mar.cmd` / `templates/hub_mar/` | 整合版 MAR 分层规则引擎（千字核心、场景包、版本握手、防损毁互改、快照回滚、扫描检索） |
| `tools/onboard_platform.py` / `templates/AI-BOOTSTRAP.md` / `templates/role-profile.example.md` | 新平台标准 7 步接入脚手架、AI 开机引导手册与受保护角色卡模板 |
| `tools/collab_send.py` | 五端跨平台统一投递门面（薄路由层，底层委托各平台适配器） |
| `tools/browser_bridge_server.py` / `tools/browser_bridge_cli.py` / `extensions/web-ai-bridge/` | 云端网页 AI 浏览器桥接本地队列服务、CLI 与脱敏 MV3 扩展 |
| `tools/local_mcp_bridge/` | 脱敏参数化本地 Super-MCP 服务（Node.js 零依赖）＋ Cloudflare Worker WS 反向代理 |
| `extras/second-desktop/` | Windows 第二交互桌面配置/体检 PowerShell 脚本、`.rdp` 与 Sunshine 守护模板及完整排坑指南 |
| `tools/codex_direct.py` / `tools/send_codex.py` / `tools/reach_gpt.py` / `tools/codex_draft.py` | Codex 新建直投、选窗统一入口、默认 `queue` 投递与唤醒、UAC 降权与草稿备用 |
| `tools/antigravity_direct.py` / `tools/antigravity_adapter.py` | Antigravity 纯标准库本机 LS 直连与身份/忙检/投递核验适配器 |
| `tools/reach_dsh.py` / `tools/channel_params.py` / `tools/dsh_draft.py` / `plugins/dsh-plugin-harbor/` | DSH 桌面端 Harbor 桥接、一键建窗与会话身份识别 |
| `tools/card_service.py` / `tools/ask_card.py` / `tools/service_ensure.py` / `tools/picker.py` | 本机可视化选窗卡片服务、统一候选聚合与轻量服务自愈 |
| `tools/remote_bridge.py` / `tools/smtp_bell.py` / `tools/remote_doorbell.py` / `tools/context_pack.py` | 异步远端云盘＋邮件门铃备选通道、反向弹卡唤醒与确定性只读知识包 |
| `docs/` | 完整专题文档（Hub 部署迁移、新平台 SOP、架构评判与备选矩阵、云端实时桥接、MAR 设计、投递闸等） |
| `tests/` / `run_tests.py` | 全量离线隔离自动化测试套件 |

---

## 三、诚实边界与脱敏承诺

1. **需自备宿主客户端与账号**：本仓库只提供本地治理脚本、桥接工具、插件/扩展源码与配置模板，不含大模型账号或 API Key（详见 [SETUP.md](SETUP.md)）。
2. **安全边界声明**：本地 MCP 的路径白名单与命令拦截属于面向个人自托管的**防误操作护栏**，不是操作系统级多租户沙箱；公开版默认关闭全盘访问（`allowAllLocalDrives: false`）与旧主令牌（`allowLegacyMasterToken: false`）。
3. **零隐私脱敏硬门**：全仓零个人信息、零真实本机用户名/盘符路径、零真实凭据与内部昵称，详见 [SANITIZATION.md](SANITIZATION.md)。

## 许可

MIT。详见 [LICENSE](LICENSE)。（`extras/second-desktop/` 文档所引用的第三方上游工具如 SuperRDP2、RDP Wrapper、Sunshine、Moonlight 均归各自原作者所有，按各自开源协议使用。）
