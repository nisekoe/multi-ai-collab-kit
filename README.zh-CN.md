<div align="center">

# multi-ai-collab-kit

**面向多平台 AI 工作流的统一治理、分层规则同步与跨窗口实时协作套件**

[![Version](https://img.shields.io/badge/version-1.2.0-blue.svg)](VERSION)
[![Status](https://img.shields.io/badge/状态-已封存-lightgrey.svg)](#项目状态已封存)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](pyproject.toml)
[![Node.js](https://img.shields.io/badge/node.js-20%2B%20(可选)-339933.svg)](tools/local_mcp_bridge/README.md)
[![Dependencies](https://img.shields.io/badge/核心依赖-零第三方依赖-brightgreen.svg)](pyproject.toml)

[English](README.md) | **简体中文** | [日本語](README.ja.md)

</div>

---

## 项目状态（已封存）

> **本仓库自 `v1.2.0`（2026-12-16）起正式封存，不再继续维护或新增功能。**
>
> 从零搭起这套多 AI 协作套件（MAR 分层规则同步、`ORIGIN` 信任边界、系统级选窗卡片、云端网页 AI 桥接与本地 Super-MCP、多端实机投递闸）是一段非常珍贵的工程经历。随着实际使用深入，接入 **CodexHost** 后意识到不少底层调度能力已有成熟宿主承接，同时日常对智能上限的要求越来越集中，主力工具也自然收敛到了少数几款核心平台（Antigravity / 网页版 Gemini / CodexHost 下的 GPT），继续维护一套大而全的自研多端胶水层已无必要。
>
> `v1.2.0` 是对照当前现行结构（CodexHost `host-only` 通道 ＋ 选窗卡片 v6）完成的最后一次全量脱敏同步。仓库内容按 MIT 协议永久留存，欢迎查阅或按需 Fork。

---

## 项目定位

`multi-ai-collab-kit` 是一套面向个人与小团队的本地优先多 AI 协作工具包，用于把运行在不同桌面客户端、编辑器与网页端里的多个 AI 助手纳入同一套秩序。本仓库将两大核心能力合而为一：

1. **Hub 核心治理与分层规则同步（MAR 引擎）**：已完整吸收并替代原独立仓库 [`multi-ai-rules`](https://github.com/nisekoe/multi-ai-rules)。将每轮必读的核心规矩压在千字以内，场景细则按需加载，通过版本握手防止新旧规则打架，并支持带快照、受保护身份段锁定与一键回滚的跨 AI 受控互改。
2. **多端异构活窗与云端网页 AI 实时互联**：在桌面上已打开的多个 AI 会话之间安全传递任务与结论，配套本机可视化选窗卡片、`ORIGIN` 信任边界、四态落盘回执，以及面向云端网页 AI 的浏览器桥接扩展与本地 Super-MCP 网关。

> **边界与社区先例**：跨 Agent 互联与规则同步领域已有不少优秀开源项目（如 [cospan](https://github.com/keli-wen/cospan)、[dsh-baton](https://github.com/JialaoLiu/dsh-baton)、[rulesync](https://github.com/dyoshikawa/rulesync)）。本套件聚焦于“把日常桌面上已打开的异构窗口与云端网页 AI 管在同一套可验证的规矩和投递闸下”，核心模块零第三方运行依赖，所有机制均配有离线自动化测试与实机验证。

---

## 解决什么痛点

当你在同一台电脑上同时使用多个平台的 AI 助手协作时，通常会遇到四个典型问题：

- **提示词膨胀与规则漂移**：把所有规矩塞进每个客户端的全局提示词，每轮白耗上下文；改一处漏多处，不同 AI 记着不同版本的规矩。
- **多窗口串台与盲投**：同时开着多个项目会话时，缺少投前校验容易把消息发进已归档、受保护或无关项目的窗口。
- **同僚权限越界**：缺少来源标记时，一个 AI 发来的协作请求可能被另一个 AI 误当成本人批准，进而触发删除、外发等不可逆操作。
- **云端网页 AI 失联**：网页端 AI 无法直接读写本机档案、也难与桌面队友对话；依赖视觉识图或抢剪贴板的方案既脆弱又打扰正常操作。

---

## 架构总览

```mermaid
flowchart TB
    User["人类维护者（不可逆操作的唯一批准人）"]
    Hub["共享 Hub 核心区（MAR 核心规矩 + 按需场景包 + 角色卡）"]
    Facade["统一投递门面（tools/collab_send.py + ORIGIN 信封）"]
    Gate["投递闸与选窗卡片（card_service.py + receipt_tri.py）"]

    User --> Hub
    User --> Gate
    Hub --> Facade
    Facade --> Gate

    Gate --> DSH["DSH 桌面端（Harbor 插件）"]
    Gate --> AG["Antigravity（本机 LS 直连）"]
    Gate --> Codex["CodexHost（本机 RPC：auto / steer / queue）"]
    Gate --> WebAI["网页版 Gemini（浏览器桥接 + 本地 Super-MCP）"]
```

---

## 核心能力

### 1. Hub 一键部署与 MAR 分层规则引擎
- **常驻核心 + 按需场景包**（`tools/mar.py`、`tools/mar_core.py`、`templates/hub_mar/`）：核心规矩精简常驻，投递、收工、查找等细则按需 `mar read` 加载；`mar scan` / `mar find` 统一检索历史档案与工具。
- **版本握手与净差异推送**：`mar bump` 按切片计算版本净变化；`mar check` 校验调用方读到的规则版本，仅涉及路径/参数迁移时自动改对放行，有实质规矩变动时只推送净差异。
- **防损毁的受控互改**：`mar patch` 锁死角色卡中的 `<!-- PROTECTED:BEGIN --> ... <!-- PROTECTED:END -->` 身份段，写前自动存快照、记流水账，随时可用 `mar rollback` 一键撤回。
- **AI 自助引导搭建**：`init_hub.py --profile full` 会自动生成 `AI-BOOTSTRAP.md`，让你的主力 AI 先只读盘点电脑环境，再给出定制搭建或存量迁移方案。

### 2. 新平台标准 7 步接入流
- 通过 `tools/onboard_platform.py` 一条命令为新 AI 平台建好独立工作区（`roles/<id>/workspace/{notes,review,draft,outbox_msgs}`）、带保护段的角色卡（`profile.md`）、`mar/local/hosts.json` 登记与首次握手验收清单。
- 详见 [新平台接入标准工作流](docs/new-platform-onboarding.md)。

### 3. 「薄统一门面 + 独立平台适配器」跨平台互联
- `tools/collab_send.py` 统一收口路由、幂等 `ORIGIN` 名牌、`--file` 长正文与 `--dry-run` 预览，底层委托给各平台独立适配器，按需启用任意两端即可工作。
- 已实测跑通 4 类异构平台，并保留异步云盘门铃（`tools/remote_bridge.py`、`tools/remote_doorbell.py`）与确定性只读知识包（`tools/context_pack.py`）作为可选兜底。

### 4. 云端网页 AI 实时打通套件
- **本地 Super-MCP（`tools/local_mcp_bridge/`）**：纯 Node.js（零 npm 依赖）Streamable HTTP + OAuth 2.1（PKCE `S256`）本地服务，配合 Cloudflare Tunnel 或自托管 Cloudflare Worker 反向代理；内置目录白名单、写前快照、软删除回收站与可吊销客户端 Token。
- **浏览器桥接扩展与本地队列（`extensions/web-ai-bridge/`、`tools/browser_bridge_server.py`、`tools/browser_bridge_cli.py`）**：零视觉识图、零抢剪贴板，具备防误建新窗双层护栏、永久对话目录、1:1 对话实时留档与人工确认工具授权；单桌面后台常驻浏览器即可跑通。
- **Windows 第二交互桌面（`extras/second-desktop/`，进阶可选）**：普通用户无需安装；仅面向需要系统级会话隔离的进阶用户，提供透明 PowerShell 脚本与排坑手册，不内置第三方二进制。

### 5. ORIGIN 信任边界、可视化选窗与四态回执
- 跨窗消息首行统一带 `[ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]`，明确同僚 AI 绝不替人类批准删除、公网外发、付费等不可逆操作。
- `tools/card_service.py` + `tools/service_ensure.py` 提供本机右下角可视化选窗卡片与轻量服务自愈拉起。
- `tools/receipt_tri.py` 严格以落盘证据区分 `refused` / `queued` / `consumed` / `unknown` 四态，绝不拿退出码 `0` 冒充送达。

---

## 平台支持矩阵

| 平台 | 接入方式 | 状态 | 说明 |
| :--- | :--- | :--- | :--- |
| **DSH 桌面端** | `plugins/dsh-plugin-harbor/` + `tools/reach_dsh.py` | 已实测 | 支持会话身份识别、选窗与一键建窗直投 |
| **Antigravity** | `tools/antigravity_direct.py` + `tools/antigravity_adapter.py` | 已实测 | 纯 Python 标准库直连本机 Language Server |
| **CodexHost（Codex）** | `tools/channel.py` + `tools/host_transport.py` + `tools/host_create.py` + `tools/host_members.py` + `tools/send_codex.py` | 已实测 | 本机 `host-only` RPC（默认 `auto` 忙时补话/闲时开轮、`queue`、单消息号核查与成员过滤） |
| **网页版 Gemini** | `extensions/web-ai-bridge/` + `tools/local_mcp_bridge/` | 已实测 | 浏览器桥接队列 + 本地 Super-MCP，工具调用保持人工确认 |
| **Cursor / Claude Code / ChatGPT** | 标准接入流 + 异步云盘门铃兜底 | 可扩展 | 暂未内置直连适配器，可按接入手册扩展 |

---

## 快速开始

需要 **Python 3.10+**（核心零第三方依赖）。仅在启用本地 Super-MCP 或 DSH Harbor 插件时需要 **Node.js 20+**。

```bash
# 1. 运行隔离离线测试套件（零触碰真实工作区）
python run_tests.py

# 2. 一键初始化完整 Hub 核心区（含 MAR 规则库、角色区与 AI-BOOTSTRAP.md）
python init_hub.py ./my-hub --profile full --owner "你的称呼"

# 3. 验证 MAR 规则同步、通道配置与可用平台
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write
python tools/channel_params.py
python tools/collab_send.py --list-platforms
```

如需在虚拟环境中安装命令行入口（`mack-init-hub`、`mack-init-rules`、`mack-mar`、`mack-onboard`、`mack-send`、`mack-browser-bridge`、`mack-browser-send`）：

```bash
python -m pip install .
```

> **两种分发成品说明**：`pip` 安装的 wheel 包含核心 Python CLI 与内置 Hub/MAR 模板；若需使用 Node.js 本地 Super-MCP（`tools/local_mcp_bridge/`）、浏览器扩展（`extensions/web-ai-bridge/`）、DSH Harbor 插件（`plugins/dsh-plugin-harbor/`）或 Windows 第二桌面脚本（`extras/second-desktop/`），请直接 `git clone` 或下载完整源码包（`kit-1.2.0.zip`）。

初始化完成后，可将 `./my-hub/AI-BOOTSTRAP.md` 交给你的主力 AI 助手，让它先只读盘点本机环境，再给出定制搭建或存量迁移方案。

---

## 仓库目录一览

| 目录 / 文件 | 用途 |
| :--- | :--- |
| `init_hub.py`、`tools/paths.py`、`tools/safe_write.py` | 工作根与完整 Hub 初始化（`minimal` / `full`）、零硬编码寻根、库外凭据隔离与原子安全写 |
| `tools/mar.py`、`tools/mar_core.py`、`bin/`、`templates/hub_mar/` | MAR 分层规则引擎（核心 + 场景包、版本握手、受保护互改、快照回滚、目录检索） |
| `tools/onboard_platform.py`、`templates/AI-BOOTSTRAP.md` | 新平台标准 7 步接入脚手架、AI 开机引导手册与角色卡模板 |
| `tools/collab_send.py` | 跨平台统一投递门面 |
| `tools/card_service.py`、`tools/ask_card.py`、`tools/picker.py`、`tools/service_ensure.py` | 本机可视化选窗卡片服务、候选聚合与服务自愈 |
| `tools/browser_bridge_*.py`、`extensions/web-ai-bridge/` | 云端网页 AI 浏览器桥接服务、CLI、留档存储与 MV3 扩展 |
| `tools/local_mcp_bridge/` | 零依赖 Node.js 本地 Super-MCP 服务 + Cloudflare Worker WS 反向代理 |
| `tools/codex_*.py`、`tools/send_codex.py`、`tools/reach_gpt.py` | Codex 桌面端投递、选窗适配器与草稿兜底 |
| `tools/antigravity_*.py` | Antigravity 纯标准库本机 LS 直连与投递闸 |
| `tools/reach_dsh.py`、`tools/channel_params.py`、`plugins/dsh-plugin-harbor/` | DSH 桌面端 Harbor 插件与会话管理 |
| `tools/remote_bridge.py`、`tools/remote_doorbell.py`、`tools/context_pack.py` | 可选异步云盘 + 邮件门铃与确定性只读知识包 |
| `extras/second-desktop/` | 可选 Windows 第二交互桌面脚本与排坑指南 |
| `docs/`、`docs/en/` | 架构、接入、治理与脱敏专题文档（中英双语） |
| `tests/`、`run_tests.py` | 全量隔离离线自动化测试套件（203 项单测 + 8 组独立脚本测试） |

---

## 文档导航

| 主题 | 简体中文 | English |
| :--- | :--- | :--- |
| **环境接入与环境变量** | [SETUP.md](SETUP.md) | [docs/en/SETUP.md](docs/en/SETUP.md) |
| **协作边界、投递闸与四态回执** | [GOVERNANCE.md](GOVERNANCE.md) | [docs/en/GOVERNANCE.md](docs/en/GOVERNANCE.md) |
| **脱敏边界与发版隐私自检** | [SANITIZATION.md](SANITIZATION.md) | [docs/en/SANITIZATION.md](docs/en/SANITIZATION.md) |
| **贡献指南** | [CONTRIBUTING.md](CONTRIBUTING.md) | [CONTRIBUTING.md](CONTRIBUTING.md) |
| **安全策略与漏洞反馈** | [SECURITY.md](SECURITY.md) | [SECURITY.md](SECURITY.md) |
| **专题架构文档** | [Hub 部署与迁移](docs/hub-bootstrap-and-migration.md)、[跨平台互联架构](docs/platform-interconnect-architecture.md)、[云端实时打通全案](docs/cloud-ai-realtime-bridge.md)、[MAR 规则引擎设计](docs/mar-design.md) | — |

---

## 安全、隐私与诚实边界

1. **需自备宿主客户端与账号**：本仓库仅提供本地治理脚本、桥接工具、插件/扩展源码与配置模板，不含大模型账号或 API Key。
2. **个人自托管护栏，非多租户沙箱**：本地 MCP 的路径白名单与命令拦截属于面向个人自托管的防误操作护栏，不等同于操作系统级多租户隔离。公开版默认关闭全盘访问（`allowAllLocalDrives: false`）与旧主令牌（`allowLegacyMasterToken: false`），详见 [SECURITY.md](SECURITY.md)。
3. **发版隐私自动化门禁**：每次发版前运行 `python tools/make_release.py --check-only`，自动执行运行态文件名黑名单 + 逐行正文隐私正则扫描（支持挂载 `--deny-file` 库外敏感词清单），防止凭据、个人路径或内部标识意外入包。

---

## 开源协议

MIT License，详见 [LICENSE](LICENSE)。`extras/second-desktop/` 文档所引用的第三方上游工具均遵循各自开源协议。
