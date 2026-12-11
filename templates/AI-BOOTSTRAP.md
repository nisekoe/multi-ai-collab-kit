# AI 助手开机引导手册（AI-BOOTSTRAP）

> **给人类用户的使用方式**：初始化完本工作根后，直接把下面这句话复制发给你正在使用的主力 AI 助手（例如桌面端 DSH），让它结合你电脑的真实情况，陪你完成“从零搭建”或“存量资料迁移”，并把选中的两端真正连通：
>
> ```text
> 请先阅读本目录下的 AI-BOOTSTRAP.md，先按第 0 步检测我的基础工具，再只读盘点我目前的工具、旧笔记/历史资料和正在使用的 AI 客户端，给出「从零搭建」或「存量迁移」的定制方案，经我确认后再动手落盘并帮我完成首次双端连通测试。
> ```

### 本机路径坐标（由 `init_hub.py` 自动填入，请直接引用）

- **协作包目录（`KIT_ROOT`）**：`{{KIT_ROOT}}`
- **当前 Hub 根目录（`HUB_ROOT`）**：`{{HUB_ROOT}}`（内含 `mar/`、`_state/`、`archive/`、`roles/`、`ledger/`）
- **安装包覆盖说明**：{{KIT_DISTRIBUTION_NOTE}}
- 若在任意工作目录执行下方脚本，**务必使用 `{{KIT_ROOT}}/tools/...` 绝对路径**（切勿假设 `{{HUB_ROOT}}` 下存在 `tools/` 目录）。若用户已通过 `pip install .` 安装命令行入口，也可改用对应的 `mack-mar`、`mack-onboard`、`mack-send` 命令。

---

## 一、给 AI 助手的总原则（执行前必读）

1. **先检测、先盘点、后出方案，经人类确认再动手**：绝不擅自安装软件，也绝不擅自移动、重命名或删除用户原有目录和旧笔记。
2. **绝不生搬硬套**：不同用户的操作系统、常用 AI 客户端、已有笔记软件（Obsidian/Notion/纯 Markdown 文件夹）各不相同；必须按用户的实际情况裁剪目录与规矩。
3. **最小化常驻规矩**：核心规矩（`{{HUB_ROOT}}/mar/core/CORE.md`）控制在 **1000 字以内**，详细流程拆到按需读取的场景包（`{{HUB_ROOT}}/mar/packs/*.md`），避免把每个 AI 的首轮上下文塞爆。
4. **所有改动可回滚**：写入托管规则文件走 `mar sync --write`；修改已登记规则或角色卡走 `mar patch`（自动留快照和流水号，支持 `mar rollback`）。
5. **端口避让优先**：启动任何本地服务（Harbor、选窗卡片、浏览器桥、Super-MCP）前，先检查本机端口是否已被占用；若冲突则选用空闲端口并同步写入配置，切勿杀掉用户既有进程。

---

## 二、第 0 步：基底工具零基础自检与安装引导（面向新电脑）

在执行任何协作脚本前，请先**只读检测**本机是否具备运行基底：

```bash
python --version   # 需要 Python 3.10+（核心模块纯标准库，零第三方依赖）
node -v            # 需要 Node.js 20+（启用本地 Super-MCP 或 DSH Harbor 插件时必需）
git --version      # 可选（克隆源码或维护版本时需要）
```

若任一必需工具缺失或版本过低：
1. 把缺失清单与将要执行的安装命令清晰告知用户，**征得用户明确同意后再安装**；
2. Windows 10/11 可直接通过系统内置 `winget` 帮用户安装：
   ```powershell
   winget install -e --id Python.Python.3.12
   winget install -e --id OpenJS.NodeJS.LTS
   winget install -e --id Git.Git
   ```
3. macOS 可在用户同意后使用 Homebrew（`brew install python node git`）或引导下载官方安装包；
4. 安装完成后提醒重新加载 PATH / 新开终端，再次运行 `python --version` 与 `node -v` 核验通过后再进入第 1 步。

---

## 三、第 1 步：只读环境盘点（向用户提问＋本地检查）

请向用户确认并只读检查以下 5 件事，整理成一份 10 行以内的《现状盘点表》：

1. **当前想先打通哪 2 个（或以上）已实测平台**？（本套件已实测打通并内置现成直连方案的 **4 个平台**，不必全装，任选两端即可起步）：
   - **桌面端 DSH**（搭配 `{{KIT_ROOT}}/plugins/dsh-plugin-harbor/` 插件）；
   - **IDE Antigravity**（纯 Python 直连本机 Language Server，自动发现 `hub_*.json` / `ls_*.json`）；
   - **Codex 桌面端**（可见窗口交互；`reach_gpt.py` / `send_codex.py` 默认 `--mode queue` 并通过 `codex://threads/<id>` 拉起桌面会话，`--mode sync` 仅作桌面端未运行时的兜底）；
   - **网页版 Gemini**（本地 Super-MCP ＋ 浏览器桥接扩展 `extensions/web-ai-bridge/` ＋ 可选 Windows 第二交互桌面）。
   > **其他平台扩展参考思路**：若用户同时在使用 Cursor、Claude Code、ChatGPT 等暂未内置现成直连适配器的平台，请**不要**将其列为直接接入选项，而是向用户说明可参考 `{{KIT_ROOT}}/docs/new-platform-onboarding.md` 与 `{{KIT_ROOT}}/docs/platform-interconnect-architecture.md` 自行扩展或使用异步云盘门铃备选。
2. **是否已有历史笔记/知识库/旧规则目录**？位置在哪？希望**就地挂载（只读索引）**，还是**复制整理进本 Hub 的 `archive/`**？
3. **是否已有常用脚本/工具库**？位置在哪？哪些脚本适合登记进 `{{HUB_ROOT}}/mar/local/hosts.json` 的 `tool_dirs`，让所有 AI 通过 `mar find` / `mar run` 统一复用？
4. **人类负责人的偏好与红线**：称呼、表达风格、哪些目录属于受保护禁区（`PROTECTED_WORKSPACES`）、哪些操作必须经人类批准（删除/外发/推送/付费等）。
5. **选定模式**：
   - **模式 A（从零搭建）**：直接在当前 Hub 根使用 `archive/`、`ledger/`、`roles/`、`mar/`。
   - **模式 B（存量迁移 / 温和挂接）**：先不动原目录，把原路径填进 `{{HUB_ROOT}}/mar/local/hosts.json` 的 `vars` 与 `tool_dirs`，用 `mar scan` 只读建目录，确认无误后再按需把核心文档迁入或归档。

---

## 四、第 2 步：分块落地清单（人类确认后逐项执行）

> **五层目录设计思路**：`mar/` 是**核心治理区**（千字常驻规矩＋按需场景包）；`roles/<角色>/workspace/` 是**多个平行角色工作区**（草稿/复审/笔记物理隔离，互不覆盖）；`roles/<角色>/profile.md` 是**受保护角色卡**；`archive/tools/`＋`tool_dirs` 是**统一工具区**；`archive/{rules,frameworks,onepagers,adr,events}`＋`ledger/` 是**额外规范与沉淀资产区**；`_state/`、`_local/`、`mar/local/` 是本机运行态与缓存（不入公开库）。

### 1. 核心规矩区（`mar/`）
- 检查 `{{HUB_ROOT}}/mar/local/hosts.json` 中的 `vars.OWNER`、`vars.KIT_ROOT`、`vars.ARCHIVE_ROOT` 及各目录路径是否正确。
- 根据用户的日常习惯精简或微调 `{{HUB_ROOT}}/mar/core/CORE.md`（保持千字内），把发消息、收工记账、查资料、排错等细节放到 `{{HUB_ROOT}}/mar/packs/*.md`。
- 运行以下两条命令验证核心块可幂等写入各客户端的注入文件（如 `AGENTS.md`）：
  ```bash
  python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" status
  python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" sync --write
  ```

### 2. 额外规范与历史沉淀区（`archive/`）
- 建议按职责分层，而非堆成一锅粥（不把所有细节塞进千字核心，而是放到这里由 `mar scan` 统一索引、按需 `mar find` 检索）：
  - `archive/rules/`：长期生效的额外专项规范；
  - `archive/frameworks/`：工作框架与标准操作流程（SOP）；
  - `archive/onepagers/`：一页纸速查卡、对外简报与核心口径；
  - `archive/adr/`：关键架构决策记录（为什么选 A 不选 B）；
  - `archive/events/`：踩坑复盘与事故事件记录。
- 整理后运行扫描与检索校验：
  ```bash
  python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" scan
  python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" find 投递
  ```

### 3. 统一工具区登记（`archive/tools/` 与 `tool_dirs`）
- 将用户常用脚本目录加入 `{{HUB_ROOT}}/mar/local/hosts.json` 的 `tool_dirs`（默认已包含 `{{HUB_ROOT}}/archive/tools` 与 `{{KIT_ROOT}}/tools`），并在脚本顶部保留清晰的中文一句 docstring，方便 `mar scan` 自动提取用途说明；动手写新脚本前先 `mar find` 复用现成工具。
- 再跑一次 `python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" scan` 确认工具进入统一目录。

### 4. 共享成果账本（`ledger/工作台结果.md`）
- 约定每个 AI 完成实质交付后，向 `{{HUB_ROOT}}/ledger/工作台结果.md` **追加**一条精炼记录（时间 + 角色 + 做了什么 + 文件路径证据），让不同窗口随时对齐进度。

### 5. 平行角色工作区与受保护角色卡（`roles/<角色>/`）
- 对用户选中的每一个已打通平台，使用标准脚手架一键建平行工作区与角色卡：
  ```bash
  python "{{KIT_ROOT}}/tools/onboard_platform.py" --root "{{HUB_ROOT}}" --agent <角色ID> --platform <dsh|codex|antigravity|web-ai>
  ```
- 每个角色目录下自动生成：
  - `profile.md`：受保护角色卡（职责、偏好与 `PROTECTED` 保护段，防止同僚越权改写）；
  - `workspace/draft/`（未定稿方案与中间产物）、`workspace/review/`（独立复审与验收报告）、`workspace/notes/`（日常笔记与排障记录）、`workspace/outbox_msgs/`（跨窗投递 `--file` 的 UTF-8 长正文）。
- 约定各 AI 默认只写自己的 `workspace/`、对同僚工作区只读；经人类确认定稿后再沉淀进 `archive/` 并在 `ledger/` 记账。
- 建档后跑一次 `python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" sync --write` 把规则核心同步进该成员目标文件。详见 `{{KIT_ROOT}}/docs/new-platform-onboarding.md`。

---

## 五、第 3 步：双端实配与首次连通闭环（必做收尾）

不要停在列出平台！请按顺序完成基础体检、把用户选中的 2 个端实际配置好，并互发第一条真实测试消息确认跑通。

### 3.1 基础离线体检
```bash
python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" status
python "{{KIT_ROOT}}/tools/mar.py" --root "{{HUB_ROOT}}/mar" scan
python "{{KIT_ROOT}}/tools/channel_params.py"
python "{{KIT_ROOT}}/tools/collab_send.py" --list-platforms
```

### 3.2 按用户选中的平台完成真实配置（4 个已实测端配置方案）

按用户实际选中的组合逐一配置（只需配选中的端，无需全配）：

1. **桌面端 DSH**
   - 将 `{{KIT_ROOT}}/plugins/dsh-plugin-harbor/` 复制到用户的 DSH 插件目录，参考 `{{KIT_ROOT}}/templates/cordis.patch.yml` 在 DSH profile 中挂载（`name: dsh-plugin-harbor` 必填）。
   - 先检查目标端口（示例 `18097`）是否空闲；若有冲突则换用空闲端口，并在 `{{HUB_ROOT}}/_state/通道.json` 中填写一致的端口、URL 及口令（推荐走 `token_secret` 放库外凭据目录，不写明文入仓）。
   - 重启 DSH，访问 `/api/harbor/health` 确认存活，再运行：
     ```bash
     python "{{KIT_ROOT}}/tools/channel_params.py" --live
     ```

2. **IDE Antigravity**
   - 请用户先打开 Antigravity 并保持至少一个目标工作区窗口在线。
   - 本套件使用纯 Python 直连 Antigravity 本机 Language Server，自动扫描当前用户的 `~/.gemini/antigravity*/daemon/hub_*.json`（v2.39+）与 `ls_*.json`（旧版），无需额外常驻代理。
   - 运行健康与列表核验，确认 `health=ok` 且能列出目标窗口：
     ```bash
     python "{{KIT_ROOT}}/tools/antigravity_direct.py" --health
     python "{{KIT_ROOT}}/tools/antigravity_direct.py" --list
     ```

3. **Codex 桌面端**
   - 确认本机已安装并登录 **Codex 桌面端**（工具优先读取 `KIT_CODEX_BIN`，其次自动从 PATH 或 Windows 桌面端安装目录定位内置 `codex` 可执行文件）。
   - 默认走可见窗口交互：`reach_gpt.py` / `send_codex.py` 默认 `--mode queue` 非阻塞追加并通过 `codex://threads/<id>` 唤醒桌面会话（新开窗口走 `codex_direct.py` / `send_codex.py --new --new-cwd "<目录>"`；`--mode sync` 仅作桌面端未运行时的兜底）。
   - 运行候选核验，确认可识别本机会话列表（详见 `{{KIT_ROOT}}/docs/codex-delivery.md`）：
     ```bash
     python "{{KIT_ROOT}}/tools/reach_gpt.py" --list
     ```

4. **网页版 Gemini（云端实时打通，需使用完整源码包 / `git clone` 目录）**
   - 完整步骤见 `{{KIT_ROOT}}/docs/cloud-ai-realtime-bridge.md` 与 `{{KIT_ROOT}}/tools/local_mcp_bridge/README.md`，核心由三块组成：
     1. **本地浏览器桥接服务 + 扩展**（主动发消息给网页版 Gemini）：先检测空闲端口（默认 `8796`，若被占则改用如 `8797`），生成一段随机高熵 `bridge_token`（切勿使用样例占位值 `replace-with-random-secret`，服务端会自动 401 拒收占位符与空令牌），启动服务：
        ```bash
        python "{{KIT_ROOT}}/tools/browser_bridge_server.py" --host 127.0.0.1 --port <空闲端口> --token <随机口令>
        ```
        引导用户在 Chrome/Edge 扩展页开启开发者模式，加载已解压扩展 `{{KIT_ROOT}}/extensions/web-ai-bridge/`，在扩展弹窗填入同一端口与口令，再用带凭据的 CLI 核验 `extension_online: true`（注意：启用令牌后浏览器直接裸访问 `/health` 会返回 401，请用 CLI 携带 `--bridge-token` 体检）：
        ```bash
        python "{{KIT_ROOT}}/tools/browser_bridge_cli.py" --base-url http://127.0.0.1:<空闲端口> --bridge-token <随机口令> --health
        ```
     2. **本地 Super-MCP**（让网页版 Gemini 读写你授权的本地目录并回传消息）：参考 `{{KIT_ROOT}}/tools/local_mcp_bridge/config.example.json` 配置 `roots` 白名单目录（保持默认 `allowShellExec: false`、安全口令与空闲端口）。**稳定域名提示**：长期对接网页版 Gemini 必须使用固定不变的公网 HTTPS 域名——请优先帮用户部署免费 Cloudflare Worker（`tunnelMode: "worker"`，获得永久固定 `*.workers.dev` 地址，免买域名）或自有域名 Cloudflare Named Tunnel（`tunnelMode: "named"`）；临时 `trycloudflare.com` Quick Tunnel 重启即换址、会导致云端连接器与授权失效，仅用于首次试跑。完成后在 Gemini 连接器 / MCP 设置中完成 OAuth 授权绑定。
     3. **后台运行与可选第二桌面**：单桌面下只需单独开一个不最小化的浏览器窗口放后台（或放 `Win+Tab` 虚拟桌面），建议给该浏览器快捷方式加上 `--disable-backgrounding-occluded-windows --disable-renderer-backgrounding` 启动参数，并将 `gemini.google.com` 加入浏览器「永不休眠 / 始终保持活动状态」白名单，即可稳稳跑通后台发消息与开新对话（注意：窗口被遮挡可通、最小化到任务栏不可通）；**普通用户无需安装第二桌面**。仅当用户明确要求重度环境隔离时，再按 `{{KIT_ROOT}}/extras/second-desktop/README.md` 配置进阶第二桌面。

### 3.3 互发第一条真实测试消息（连通验收与收工记账）

1. **先只读预演（零实发）**：把一句简短握手测试写入 UTF-8 临时文件（如 `{{HUB_ROOT}}/_local/first_ping.txt`，内容如“你好，这是首次双端连通测试，收到请简短回复 OK”），先加 `--dry-run` 核对目标窗口、`ORIGIN` 名牌与参数：
   ```bash
   python "{{KIT_ROOT}}/tools/collab_send.py" --to <dsh|antigravity|codex|browser> <目标参数> --from-agent coordinator --file "{{HUB_ROOT}}/_local/first_ping.txt" --dry-run
   ```
2. **经人类确认目标窗口后实发第一条**：去掉 `--dry-run` 执行真实投递，确认命令返回状态为 `consumed` 或 `queued`，并核对对端窗口确实收到消息并作出回复（若选了网页版 Gemini ＋ 本地端，也请让对端通过 MCP 回传一条消息验证双向闭环）。
3. **记账收工**：把「已连通的 2 个平台、最终端口/配置路径、首条握手测试回执」追加写入 `{{HUB_ROOT}}/ledger/工作台结果.md`，并用通俗易懂的语言向人类汇报搭建完成！
