# Hub 核心区极速部署与 AI 引导迁移指南

从 `v1.0.1` 起，`multi-ai-collab-kit` 将 **Hub 治理骨架（原 `multi-ai-rules` / MAR 规则引擎）** 与 **多端活窗互联工具集** 正式整合为同一套件。你不再需要在两套仓库间来回拼装：拿到一个包，几条命令就能立起核心区，然后把目录里的 `AI-BOOTSTRAP.md` 交给你的主力 AI 助手，由它结合你电脑的真实环境完成**从零搭建**或**存量迁移**。

---

## 一、3 分钟极速部署核心区

```bash
# 1. 先跑离线自检（零触碰真实环境）
python run_tests.py

# 2. 初始化完整 Hub 核心区（推荐 v1.0 用法）
python init_hub.py ./my-hub --profile full --owner "你的称呼"

# 3. 验证 MAR 规则引擎与通道配置
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write
python tools/channel_params.py
```

> 若你只需要最精简的跨窗传话运行目录（不启用 MAR 分层规则库），仍可沿用旧版最小模式：`python init_hub.py ./my-hub`（默认 `--profile minimal`），与历史版本 100% 兼容。

### `--profile full` 生成的核心区结构

```text
my-hub/
├── .archive-root.json        # 工作根哨兵（防止错写目录）
├── AI-BOOTSTRAP.md           # 给用户 AI 助手看的开机引导手册
├── AGENTS.md                 # 根目录规则注入文件
├── _state/                   # 通道配置、服务登记、会话登记与回执状态
├── _local/                   # 本机临时缓存（不入版本库）
├── mar/                      # 分层规则引擎正本（千字核心 CORE.md + 按需场景包 + 版本握手 + 快照回滚）
│   ├── core/CORE.md
│   ├── packs/                # 投递包 / 收工包 / 查找包
│   ├── index/                # 版本切片与变更日志
│   └── local/hosts.json      # 本机角色、目录映射与工具目录
├── archive/                  # 历史库与沉淀资产（rules / tools / frameworks / onepagers / adr / events）
├── ledger/工作台结果.md       # 全队共享成果账本（追加写）
└── roles/                    # 每位 AI 成员的平行工作区与受保护角色卡
    └── coordinator/
        ├── profile.md
        └── workspace/{notes,review,draft,outbox_msgs}/
```

### 为什么这么分文件夹？五层设计思路与推荐用法

多 AI 协作最容易翻车的四件事是：**互相覆盖草稿、满屏规矩塞爆首轮上下文、各写各的脚本满天飞、新开窗口不知道之前定过什么**。本目录结构围绕 **「核心区 ＋ 多个平行角色工作区 ＋ 角色卡 ＋ 工具区 ＋ 额外规范与沉淀资产」** 五层解耦来解决：

| 层次 | 对应目录 / 文件 | 用来干什么 | 推荐用法与写入边界 |
| :--- | :--- | :--- | :--- |
| **1. 核心治理区** | `mar/core/CORE.md`<br>`mar/packs/*.md`<br>`mar/index/`<br>`AGENTS.md` | 管全队共同底线与规则版本握手 | `CORE.md` 始终压在 **1000 字以内**（常驻必读）；投递/收工/查找等长流程拆到 `mar/packs/` 按需读取；改规矩走 `mar bump` + `mar sync --write` 一键同步全队，旧版窗口调用工具会被版本闸拦下提醒先读差异。 |
| **2. 多个平行角色工作区** | `roles/<角色>/workspace/`<br>├ `draft/`<br>├ `review/`<br>├ `notes/`<br>└ `outbox_msgs/` | 给每位 AI 成员一块互不干扰的自留地 | **每人只写自己的工作区，对同僚工作区只读不乱改**：`draft/` 放未定稿方案与阶段产出；`review/` 放独立复审意见与验收报告（写作者与复核者物理分开）；`notes/` 放零散笔记与排障记录；`outbox_msgs/` 放跨窗投递 `--file` 的 UTF-8 长正文。 |
| **3. 受保护角色卡** | `roles/<角色>/profile.md` | 声明该 AI 的职责分工、工作风格与保护边界 | 包含 `PROTECTED` 受保护身份段：公共协作段可按授权走 `mar patch` 更新（自动留快照、可 `mar rollback`），**`PROTECTED` 段由机器闸硬锁死**，任何同僚 AI 无法越权篡改。 |
| **4. 统一工具区** | `archive/tools/`<br>＋ `KIT_ROOT/tools/`<br>（登记于 `mar/local/hosts.json` 的 `tool_dirs`） | 集中沉淀团队复用脚本，避免重复造轮子 | 脚本顶部写一句清晰中文说明并跑 `mar scan` 入库；所有 AI 动手写新脚本前先跑 `mar find <关键词>` 找现成工具，跨窗通道脚本经 `mar run` 调用以受版本闸保护。 |
| **5. 额外规范与沉淀资产** | `archive/rules/`<br>`archive/frameworks/`<br>`archive/onepagers/`<br>`archive/adr/`<br>`archive/events/`<br>`ledger/工作台结果.md` | 存放不塞进千字核心的**额外专项规范**、定稿资产与全局进度 | **`rules/`** 放长期专项规矩；**`frameworks/`** 放工作框架与 SOP；**`onepagers/`** 放一页纸速查卡与对外简报；**`adr/`** 放架构决策记录（记清为什么选 A 不选 B）；**`events/`** 放踩坑复盘与事故事件；**`ledger/工作台结果.md`** 由各角色单条追加交付证据，任意新窗口一眼对齐进度。 |
| **运行态与临时区** | `.archive-root.json`<br>`_state/`<br>`_local/`<br>`mar/local/` | 工作根哨兵、本机通道配置、运行态状态与缓存 | `.archive-root.json` 防止认错根目录；`_state/` 放本机通道配置与服务/回执状态；`_local/` 与 `mar/local/` 放本机路径映射、目录索引与临时缓存——**三者均属本机运行态，不要提交进公开版本库**。 |

> **推荐日常流转闭环**：
> 1. 负责起草的 AI 在自己的 `roles/<A>/workspace/draft/` 产出初稿；
> 2. 需要独立验收时，交由另一位 AI 把复核报告写到 `roles/<B>/workspace/review/`；
> 3. 经人类拍板定稿后，将长期有效的规范/框架/决策沉淀进 `archive/` 对应子目录，并在 `ledger/工作台结果.md` 追加一条带文件路径的交付记录；
> 4. 若涉及全队协作规矩变化，走 `mar patch` → `mar bump` → `mar sync --write` 统一生效。

---

## 二、把搭建与迁移交给你的 AI 助手（而不是人肉搬砖）

每个人的电脑目录、历史笔记工具（Obsidian、本地 Markdown 文件夹、零散脚本）和常用 AI 客户端都不同，硬套模板往往水土不服。因此 `init_hub.py --profile full` 会在工作根自动生成 **`AI-BOOTSTRAP.md`**，并把本机协作包目录（`KIT_ROOT`）与 Hub 根目录（`HUB_ROOT`）的**绝对路径**自动填入文档与 `mar/local/hosts.json`，避免新环境在 Hub 目录里直接执行脚本时出现路径断层。

打开你平时最顺手的主力 AI 助手，直接发送下面这句话：

```text
请先阅读 ./my-hub/AI-BOOTSTRAP.md，先按第 0 步检测我的基础工具，再只读盘点我目前的工具、旧笔记/历史资料和正在使用的 AI 客户端，给出「从零搭建」或「存量迁移」的定制方案，经我确认后再动手落盘并帮我完成首次双端连通测试。
```

你的 AI 助手会按 `AI-BOOTSTRAP.md` 的规矩执行四步：

0. **基底自检（面向新电脑）**：先只读检测 `python --version`（3.10+）、`node -v`（20+）与 `git --version`，缺失时征得你确认后通过 `winget` 等方式装齐；
1. **只读盘点**：询问并检查你现有的笔记目录、脚本库、已实测打通的 4 端（桌面端 DSH、IDE Antigravity、Codex 桌面端、网页版 Gemini）选择和隐私禁区，先给出一份简洁的《现状盘点表》；
2. **二选一落地**：
   - **从零搭建**：直接启用 `my-hub/archive/`、`my-hub/ledger/`、`my-hub/mar/`；
   - **存量迁移 / 温和挂接**：**绝不强行搬家删旧目录**——先把你原有资料夹和脚本目录填进 `mar/local/hosts.json` 的 `vars` 与 `tool_dirs`，跑 `mar.py scan` 只读建立索引，验证 `mar find <关键词>` 好用后，再按你确认的范围逐步归档或迁移；
3. **版本化治理与首次双端连通闭环**：
   - 常驻核心规矩压在 **1000 字以内**，其余放进 `mar/packs/*.md` 按需读取；
   - 任何一次改规矩用 `mar bump --author <角色> --note "<原因>"` 生成净差异，再用 `mar sync --write` 一键同步全队；
   - AI 之间互相改规则或角色卡必须走 `mar patch`（自动检查防损毁、锁死 `PROTECTED` 身份段、写前留快照，出问题一条 `mar rollback --id <流水号>` 撤回）；
   - 按选中的 2 个端实际完成配置并互发第一条真实测试消息，确认对端收发跑通并写入共享账本。

---

## 三、MAR 常用命令速查

| 场景 | 命令（Windows 也可用 `bin\mar.cmd ...`） |
| :--- | :--- |
| 查看当前版本、核心字数与同步状态 | `python tools/mar.py status` |
| 检查/写入各 AI 的规则注入文件 | `python tools/mar.py sync --check` / `sync --write` |
| 读取场景包（投递/收工/查找） | `python tools/mar.py read delivery` |
| 扫描历史库与工具库、查漏标孤儿 | `python tools/mar.py scan` |
| 按关键词检索规矩、工具、框架、事件 | `python tools/mar.py find 关键词` |
| 规则改完发新版并生成净差异 | `python tools/mar.py bump --author coordinator --note "说明"` |
| AI 互改已登记文件（带快照与保护段检查） | `python tools/mar.py patch --author A --target <文件> --file <新内容> --reason "理由"` |
| 按流水号撤回改动 | `python tools/mar.py rollback --id J0001 --author coordinator` |

更底层的 MAR 设计契约与防损毁机制见：[MAR 规则引擎设计说明](mar-design.md)。
