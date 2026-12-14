# 环境接入指南（SETUP）

> **语言 / Language**：**简体中文** | [English](docs/en/SETUP.md)

本指南说明**本机需要自备什么**、**如何初始化最小工作根**以及**如何接入实际使用的 AI 客户端**。

---

## Step 0：基底工具零基础自检（纯新电脑先跑这一步）

如果你是第一次在电脑上搭协作环境，不确定有没有装过 Python、Node.js 或 Git，可以先让 AI 助手（或你自己）在终端里跑下面三条只读检测：

```bash
python --version   # 需要 Python 3.10+
node -v            # 需要 Node.js 20+（启用本地 Super-MCP 或 DSH Harbor 插件时需要）
git --version      # 可选（源码克隆与打包时需要）
```

在 Windows 10/11 上，如果缺哪一个，征得你确认后可以直接让 AI 助手用系统自带的 `winget` 帮你装好（装完新开一个终端窗口让 PATH 生效即可）：

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id OpenJS.NodeJS.LTS
winget install -e --id Git.Git
```

---

## 快速开始

在仓库或解压后的工具目录执行以下命令：

```bash
python run_tests.py
# 方式 A（v1.0 推荐）：一键初始化完整 Hub 核心区（含 MAR 规则库、历史区、角色区、共享账本与 AI 开机引导）
python init_hub.py ./my-hub --profile full --owner "你的称呼"
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write

# 方式 B（极简兼容模式）：仅创建跨窗传话最小工作根
# python init_hub.py ./my-hub
# python tools/init_rules.py --root ./my-hub

python tools/channel_params.py
python tools/collab_send.py --list-platforms
```

`init_hub.py --profile full` 会创建完整 Hub 核心区并落地 `AI-BOOTSTRAP.md`（可交给你的 AI 助手结合实际环境完成从零搭建或存量迁移）；`mar.py` 负责分层规则同步与检索；`onboard_platform.py` 负责按标准流纳入新 AI 平台；`channel_params.py` 离线校验通道配置。

如需安装命令行入口，先创建并激活虚拟环境，再运行 `python -m pip install .`。安装后可在任意目录使用 `mack-init-hub`、`mack-init-rules`、`mack-mar`、`mack-onboard`、`mack-send`、`mack-browser-bridge` 和 `mack-browser-send`。

> **两种成品覆盖面说明**：`pip` 安装的 wheel 包含 Python 核心 CLI 与内置 Hub/MAR 模板；若需同时使用 Node.js 本地 Super-MCP（`tools/local_mcp_bridge/`）、浏览器桥接扩展（`extensions/web-ai-bridge/`）、DSH Harbor 插件（`plugins/dsh-plugin-harbor/`）或 Windows 第二桌面脚本（`extras/second-desktop/`），请直接下载完整源码包（`kit-1.1.1.zip`）或 `git clone` 仓库。

---

## 一、你需要自备的东西

1. **Python 3.10+**
   - 核心模块（含 MAR 规则引擎、多端互联、浏览器桥接服务）仅依赖 Python 标准库，零外部依赖即可运行。
   - 若要读取 DSH 压缩会话日志（`session_identity.py`），可按需安装 `zstandard`：`pip install zstandard`。
2. **Node.js 20+（按需，仅启用本地 Super-MCP 或 DSH Harbor 插件时需要）**
   - `tools/local_mcp_bridge/` 与 `plugins/dsh-plugin-harbor/` 均零第三方 npm 运行依赖。
3. **你实际使用的 AI 客户端与对应账号（已实测打通的 4 个端，任选两端即可起步）**
   - **桌面端 DSH** ＋ 本仓库 `plugins/dsh-plugin-harbor` 插件；
   - **IDE Antigravity**（纯 Python 直连本机 Language Server，自动读取当前用户 `~/.gemini/antigravity*/daemon/hub_*.json` 与 `ls_*.json`，无需常驻第三方代理）；
   - **Codex 桌面端**（可见窗口交互；`reach_gpt.py` / `send_codex.py` 默认 `--mode queue` 并通过 `codex://threads/<id>` 拉起桌面会话，`--mode sync` 仅作桌面端未运行时的兜底；底层调用 Codex 桌面端内置或 PATH 中的 `codex` 可执行文件）；
   - **网页版 Gemini**（搭配 `tools/local_mcp_bridge/` ＋ `extensions/web-ai-bridge/` ＋ 可选 `extras/second-desktop/`）。
   - 不必全装，只用其中任意两端也可独立工作。
   - **其他平台扩展参考思路**：Cursor、Claude Code、ChatGPT 等目前未内置现成直连适配器，请参考 [新平台接入标准工作流](docs/new-platform-onboarding.md) 与 [跨平台互联架构手册](docs/platform-interconnect-architecture.md) 自行扩展或使用异步云盘门铃兜底。
4. **Git（可选）**：仅源码克隆与 `make_release.py` 打包需要。

---

## 二、工作根与规则同步

`init_hub.py` 在指定目录下生成最小结构：`.archive-root.json`（哨兵）、`AGENTS.md`、`_state/通道.json`、`cordis.patch.yml` 以及 `_local/` 目录。重复初始化不会覆盖已有文件。

- `python init_hub.py ./my-hub --id team-hub`：为新工作根指定自定义 ID。
- 已有其他工作根指针时，可设 `ARCHIVE_ROOT` 临时覆盖，或用 `python init_hub.py ./my-hub --force` 切换本机绑定。
- `python tools/paths.py --write`：核对当前写根；`python tools/paths.py --set-pointer ./my-hub`：手动绑定已有工作根。
- `python tools/init_rules.py`：把 `rules/core.md` 写入绑定工作根的 `AGENTS.md`；`--target <文件>` 可写入其他客户端的规则文件；`--check` 核对漂移。详见 [安装与校验共享规则](docs/agents-injection.md)。

---

## 三、通道配置与凭据隔离

1. **统一通道配置**：编辑 `<工作根>/_state/通道.json`（或通过 `DSH_CHANNEL_FILE` 环境变量指定路径）。
2. **端口按需修改**：模板中的 `18097` / `18098` 为示例占位端口，请改成你本机实际端口（未设强口令前切勿开启 `allowLan: true`）。
3. **凭据不入仓（`secrets_dir`）**：
   - `通道.json` 中的 `token` 可留空，改填 `token_secret`（如 `harbor_desktop`）；
   - 把真实口令单独放进库外目录 `%LOCALAPPDATA%\agent-archive\secrets\harbor_desktop.txt`（可用 `ARCHIVE_SECRETS_DIR` 覆盖）。

---

## 四、常用环境变量一览

| 环境变量 | 作用 | 默认值 |
| :--- | :--- | :--- |
| `ARCHIVE_ROOT` | 工作根路径 | 无（可由本机指针提供） |
| `ARCHIVE_ID_EXPECTED` | 哨兵校验期望的 `archive_id` | `user-multiagent-hub` |
| `ARCHIVE_SECRETS_DIR` | 库外凭据目录（放 `.txt` 口令文件） | `%LOCALAPPDATA%\agent-archive\secrets` |
| `DSH_CHANNEL_FILE` | 覆盖 `通道.json` 路径 | `<工作根>/_state/通道.json` |
| `CARD_DIR` / `CARD_PORT` | 选窗卡片数据目录和端口（端口优先级：`CARD_PORT` ＞ `_state/通道.json` 的 `card_port` ＞ 默认 `8790`） | Windows 优先 `%LOCALAPPDATA%/.multi-ai-collab-kit/cards`，否则 `~/.multi-ai-collab-kit/cards`；端口 `8790` |
| `DELIVERY_HISTORY` | 四态投递历史文件 | 与卡片目录同级的 `投递历史.jsonl` |
| `KIT_CODEX_BIN` / `CODEX_HOME` | Codex 二进制与本机会话存储 | PATH 或 Windows 桌面端默认位置；存储默认 `~/.codex` |
| `ANTIGRAVITY_TRANSPORT` | 纯 Python 直连模式，接受 `direct` / `direct-only` | `direct` |
| `ANTIGRAVITY_BINDING` | 用户已选择的 Antigravity 会话编号 | 空 |
| `ANTIGRAVITY_NEW_WORKSPACE` | 选窗卡片新建窗口的工作区 URI | 已配置工作根，否则当前目录 |
| `PROTECTED_WORKSPACES` | 受保护工作区关键词（逗号分隔，选窗器强制预排除） | `protected-workspace,private-zone` |
| `FEISHU_LEGACY_SESSION_PREFIX` | 飞书历史会话 ID 前缀约定（可覆盖） | `dfc:` |

---

## 五、挂载 Harbor 插件（DSH 侧）

1. 将 `plugins/dsh-plugin-harbor/` 复制到 DSH 插件加载目录；
2. 参考 `templates/cordis.patch.yml` 在你的 profile 中挂载插件（`name: dsh-plugin-harbor` 必填）；
3. 重启 DSH 后访问 `/api/harbor/health`，再运行 `python tools/channel_params.py --live` 验证目标会话。
