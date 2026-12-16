# 变更记录

## 1.2.0（2026-12-16 · 最终封存版）

> **项目正式封存声明**：本版本为 `multi-ai-collab-kit` 对照现行 CodexHost 协作结构完成的最后一次脱敏更新；发布后仓库进入只读封存状态，不再继续迭代。

- **A. Codex 全面切换至 CodexHost 本地通道（`host-only` 主路）**：
  - 新增脱敏模块 `tools/channel.py`（支持 `CODEX_HOST_ROOT` / `CODEX_HOST_VERSION` / `CODEX_HOST_DATA` 环境变量配置与本机服务进程/回环端口/64 位 Bearer Token 校验，惰性导入 `psutil` 保持核心零依赖）、`tools/host_members.py`（过滤 subagent、临时线程、附属子线程、CodexHost 委派子会话与群聊席位）、`tools/host_create.py`（`thread/start` → `thread/name/set` → `thread/read` 回读核验新建普通本地会话）与 `tools/host_transport.py`（`auto` 忙时 `turn/steer` / 闲时 `turn/start`、`steer`、`queue` 三模式、单消息号 SQLite 幂等账本与 `evidence()` 深度核查）。
  - 同步升级 `tools/send_codex.py`、`tools/codex_picker_adapter.py`、`tools/picker.py`、`tools/collab_send.py` 与 `tools/local_mcp_bridge/tools.mjs`：全面对齐 CodexHost `auto`/`steer`/`queue`、目标互斥强校验、`--check --message-id` 深度回查、回信默认收口（需继续往返时显式传 `--request-reply`）及 `codexhost/workspace/read` 项目归属；`tools/reach_gpt.py` 精简为纯会话登记与只读查询工具（`--list` / `--sync` / `--check` / `--tail` / `--note`）；历史直投/草稿模块 `codex_direct.py` / `codex_draft.py` 保留作归档参考。
- **B. 系统级选窗卡片服务 v6 与安全加固**：
  - `tools/card_service.py` 升级至 **v6**（`/api/health` 返回 `version=6` 与 `codex_route="host-only"`），Windows 下启用 `SO_EXCLUSIVEADDRUSE` 防止同端口多进程争抢；长卡片顶部新增固定「＋ 新建窗口」快捷栏/项目下拉菜单（桌面弹窗与网页兜底页同步支持），`_visible_rows` 确保新建按钮始终可见不被截断；`tools/service_ensure.py` 同步校验 v6 + `host-only`。
  - `tools/msg_envelope.py` 加强回信卡地址字符集校验与异机 Codex 地址拦截，`tools/receipt_tri.py` 改用 `safe_write.append_text` 安全追加历史。
- **C. 模板、文档与封存收口**：
  - 同步更新 `templates/hub_mar/packs/投递包.md`、`templates/hub_mar/packs/收工包.md`、`docs/codex-delivery.md`、`docs/card-service.md` 及中/英/日三语 `README` 封存说明，补齐 CodexHost 与卡片 v6 离线单元测试，并通过全量测试与正文隐私扫描门禁。

## 1.1.1（2026-12-14）

- **A. 全量审计稳定性加固（Super-MCP / 跨窗投递 / 浏览器扩展 / MAR 脚本）**：
  - **本地 Super-MCP 与 Cloudflare Worker（`tools/local_mcp_bridge/`）**：修复 `fast_search` / `quick_outline` 调用 `cfg.fastCliPath` 传参错位；Worker `GET /mcp` 补齐 `mcp-session-id` 请求与 SSE 响应头透传；`server.mjs` 加固 Windows 并发读写 `sessions.json`（内存缓存 + 锁退避安全替换，绝不误清空）；`ws_bridge.mjs` 与 `cf_worker/worker.mjs` 增加 30s 心跳断线自愈与断连立即 503 止损；Windows 超时与 `bg_job(kill)` 升级为 `taskkill /T /F` 整树清理。
  - **跨窗投递与弹窗卡片（`tools/ask_card.py` / `tools/card_service.py` / `tools/msg_envelope.py` / `tools/collab_send.py`）**：修复 Antigravity 桌面选窗卡点「新建窗口」时因附加字段引发的 `ValueError` 崩溃；云端回信卡目标映射将 `harbor` 对齐 `dsh`；卡片网页兜底页补齐 HTML 转义、`parse_qs` 查询解析与建窗联动；补齐 `collab_send` 反重力分支 `--dry-run` 透传。
  - **网页 AI 桥接与浏览器扩展（`extensions/web-ai-bridge/background.js` / `tools/browser_bridge_cli.py`）**：扩展领出任务后全分支加统一 `ackOnce` 异常兜底，避免异常时卡死 90 秒；精准识别真正 `/app` 空白首页防误复用 `/devmode` 等非对话页；`chrome.alarms` 周期调整至 MV3 合规 `0.5` 分钟；CLI `--file` 兼容 UTF-8 BOM，`--archive-missing` 在扩展离线时快速退出不再逐条干等。
  - **MAR 与 Windows 入口（`bin/mar.cmd` / `tools/mar_core.py`）**：`bin/mar.cmd` 补齐 `PYTHONUTF8=1` 与 `PYTHONIOENCODING=utf-8`，清理未用导入。
- **B. 发版安全门禁增强与规则精华合流**：
  - `tools/make_release.py`：文件名门禁新增拦截 `cf_worker/wrangler.toml` 与 `.secrets.json` / `.tokens.json`；吸收原 `multi-ai-rules` 的正文隐私正则扫描（凭据格式、非占位密钥赋值、真实个人路径、真实邮箱及 `--deny-file` 库外词表），支持 `python tools/make_release.py --check-only` 独立预检。
  - `templates/hub_mar/packs/收工包.md`：补齐「方案 → 落实 → 固化」三态追踪规范。
- **C. 成熟开源三语文档体系（English / 简体中文 / 日本語）**：
  - 新增并全面对齐 `README.md`、`README.zh-CN.md`、`README.ja.md`、`CONTRIBUTING.md`、`SECURITY.md` 以及英文核心文档链 `docs/en/SETUP.md`、`docs/en/GOVERNANCE.md`、`docs/en/SANITIZATION.md`，同步完善 `pyproject.toml` 项目描述。
- **D. 回归测试**：新增并发 `sessions.json`、Worker 透传与断线 503、`fastCliPath`、反重力新建卡防崩、`dsh` 回信卡映射、卡片网页转义及发版正文隐私扫描等回归单测，全量 203 项单测与 8 组独立脚本测试全部通过。

## 1.1.0（2026-12-14）

- **A. 通用选窗卡片服务升级（四方普惠：`tools/card_service.py`）**：
  - 修正分组右上角计数口径：仅统计真实会话条数，不再把末尾「＋ 新建窗口」或辅助操作计入会话数（空项目干净显示 `0 条` + 新建按钮）。
  - 单组展示上限放宽至 12 条，超限时在组头明确标出 `显示 X/Y 条` 并始终钉住末尾新建按钮不被裁切；新增 `action` 分组徽章（快捷操作）；将滚轮事件绑定到整个弹窗，确保多项目长列表随时顺滑滚动。
  - 按 `option.app` 区分新建行为（`dsh` / `codex` / `antigravity` / `browser` 互不干扰），为四端共享同一张通用卡片打好底座。
- **B. Codex 项目账本对齐、脏线程过滤、标题修正与后台脱钩护送（`tools/codex_picker_adapter.py` / `tools/send_codex.py` / `tools/codex_direct.py` / `tools/reach_gpt.py`）**：
  - 只读接入 `.codex-global-state.sqlite`（回退 `.codex-global-state.json`）读取 `local-projects`、`project-order`、`thread-project-assignments` 与 `projectless-thread-ids`，优先按显式归属分项目，彻底解决共享根目录（如多项目共用同一工作根）时会话串项目、新项目不显示的问题。
  - `verify_target()` 过滤后台 `subagent` 子代理线程与 `attached_thread_parent_id` 非空的附属分支线程，消除「无标题」脏条与数量虚高；`send_codex.py` 统一采用 `别名 > catalog.display_title > threads.name > threads.title` 显示标题并按最近活动倒序，彻底对齐桌面侧边栏。
  - 选窗卡片按侧边栏顺序展示全部项目（含 0 会话空项目），**每个项目组及无项目会话区末尾均固定附带「＋ 在本项目新建窗口并直投首条」**。
  - 新增 `--project <项目名/ID>`：配 `--new` 直接按项目根目录建新窗投递不弹卡；配 `--confirmed` 单窗项目唯一命中直投（多窗/空项目明确拒猜并列候选）；配 `--window-title --confirmed` 可限定项目内精准匹配。
  - 合并 `codex_direct.py` 无黑窗后台脱钩护送与空闲心跳超时（`IdleTimeoutError`、`--detach`、`wait_for_completion`），`send_codex.py` 默认 `queue` 模式下受理即返、后台护送完成自动唤醒桌面；`reach_gpt.py` 新增通用 `infer_peer_agent()` 避免非桌面端发件误标角色。
- **C. Antigravity / DSH / Browser 三端卡片与项目直投全面对齐**：
  - **Antigravity（`tools/ask_card.py`）**：读取 `~/.gemini/config/projects/*.json` 补齐全部用户项目（含 0 会话空项目，排除内部 `sidecar` 插件项目），每个项目组末尾均附带携带专属 `project_id` 的「＋ 在「项目名」新建窗口」；新增 `--project <项目名/ID>`，彻底解决多项目共享同一目录时新建窗口误落第一个项目的问题。
  - **DSH（`tools/dsh_draft.py` / `tools/reach_dsh.py`）**：读取 `workspace.json` 全部工作区，多工作区时按工作区分组（含空工作区）且每组末尾附专属新建按钮；新增 `--title`（按活跃窗口标题唯一匹配直投）与 `--project`（按工作区名/ID 指定新建）。
  - **Browser（`tools/browser_bridge_cli.py`）**：正式接入通用弹窗卡片（`--ask` / `--card-timeout`），拉取已开标签页、侧边栏最近对话与本地永久链接库分组展示，并在末尾附带「＋ 新建网页对话并投递」。
- **D. 统一门面、Super-MCP 与本机兼容底座增强**：
  - `tools/collab_send.py` 与 `tools/local_mcp_bridge/tools.mjs`：全线打通 `--project`（MCP `project`）、四端 `--title` 转发及 `browser --ask`；修复 MCP 平台别名归一化、`antigravity_direct.py --list --json` 纯净 JSON 输出与 `--tail` 异常收口、`msg_envelope.py` 残缺回程地址校验。
  - `tools/service_ensure.py` 兼容 `_state/services.json` 与 `00-config/services.json`；`tools/channel_params.py` 通用支持自定义桌面段名与 `token_secret` 库外秘钥指针（零硬编码私人称呼）。
- **E. 回归测试**：新增 `tests/test_card_and_project_dispatch.py`，覆盖通用卡片计数辅助、Codex 全局状态归属/空项目/噪声过滤/`--project` 直投、Antigravity 空项目/每组新建/共享目录 `project_id` 精确绑定、DSH 多工作区卡片/`--title` 直投、Browser `--ask` 卡片及 `collab_send` 路由；全量 199 项离线测试通过。

## 1.0.4（2026-12-14）

- **A. 全平台奉命直建新窗并投递（`--new` / `--new-window`，全程不弹选窗卡）**：
  - `tools/reach_dsh.py`：新增 `--new` / `--new-window`（可选 `--cwd` / `--workspace-id` / `--agent-preset`）与 `--no-ask`；直接走 Harbor `/api/harbor/new-session` 建新会话 → `refresh_identity(force=True)` → 走原信封/回执链直投，Harbor 不可用时再降级提示或走卡片；`--dry-run` 仅预览不建窗。
  - `tools/ask_card.py`：新增 `--new` / `--new-window`、`--target <UUID/别名/精确标题/唯一关键词>`、`--reply-to antigravity/antigravity/<convId>`、`--confirmed-by`、`--basis`、`--dry-run`，支持不弹卡片直接建新窗或精确回信/点名直投；`--new-workspace` 同时兼容本地路径与 `file:///` URI。
  - `tools/send_codex.py` 与 `tools/browser_bridge_cli.py`：统一补齐 `--new-window` 别名，四端建新窗参数一致。
  - `tools/collab_send.py` 与 `tools/local_mcp_bridge/tools.mjs`：补齐 `dsh --new` 与 `antigravity --new` 委托路由，修复 MCP `create_new=true` 对 `browser` 透传 `--allow-new`。
- **B. 二元回传规范（消除「简单回信」歧义）＋ 跨平台回程地址自动推导**：
  - `tools/msg_envelope.py`：新增 `infer_from_addr()`（按显式 > `KIT_FROM_ADDR` > `DSH_SESSION_ID` > `CODEX_THREAD_ID` > `ANTIGRAVITY_CONVERSATION_ID` 自动推导，绝不生成空会话的残缺 `harbor|local|`）；`reply_card()` / `append_reply_card()` / `for_delivery()` 新增 `reply_mode`（默认 `required` 明确写明 `回传：完成后回传原窗（勿仅在本窗汇报）`，并为 `antigravity` 输出可执行的一行 `ask_card -- --from-antigravity --reply-to ...` 命令；显式 `none` 写明 `回传：无需回信（仅在本窗处理或落盘，勿跨窗回发）` 且不附回传命令）。
  - `tools/reach_dsh.py`、`tools/send_codex.py`、`tools/reach_gpt.py`、`tools/ask_card.py`、`tools/antigravity_adapter.py`、`tools/browser_bridge_cli.py`、`tools/collab_send.py` 与 `tools/local_mcp_bridge/tools.mjs` 全链接入 `--no-reply`（MCP 参数 `no_reply`）及自动回程地址推导；`reach_dsh.py` 自动补齐 R09 档位标签与标准回信卡。
- **C. Antigravity 一行只读查看最近步正文（`--tail`）**：
  - `tools/antigravity_direct.py`：新增 `--conv-id`、`--tail N`、`--max-chars`、`--json`，一行命令直接格式化输出 `[USER]` / `[PLANNER]` / `[ERROR]` 最近步正文，不再需要手写临时 Python 脚本读取。
- **D. 回归测试补齐**：新增 `tests/test_direct_new_window_and_reply_policy.py`，覆盖 DSH/Antigravity 直建新窗、二元回信卡、回程地址自动推导、`antigravity_direct --tail` 与 `collab_send` 委托路由；同时包含此前本地 MCP 桥接 Google OAuth 沙箱与测试回调修复。

## 1.0.3（2026-12-13）

- **A. `bin/mar.ps1` 原生 PowerShell 入口 ＋ 跨窗地址多分隔符兼容 ＋ 自动回信后缀卡**：
  - 新增 `bin/mar.ps1`（UTF-8 BOM），通过 `@args` 原生透传参数，彻底规避 Windows 下经 `cmd.exe` 调用 `mar.cmd` 时 `leg|host|session` 中竖线 `|` 被当管道切碎的问题。
  - `tools/msg_envelope.py` 新增 `normalize_addr()`、`cli_safe_addr()`、`reply_card()`、`append_reply_card()`：`split_addr()` 与 `for_delivery()` 统一兼容 `leg|host|session`、`leg/host/session` 与 `leg:host:session`；投递时自动幂等追加单行 `〔回信卡｜...〕`（带命令行安全斜杠地址与发件窗口名提示），`tools/reach_gpt.py` 新建窗口正文同步接入。
- **B. 网页 AI 桥接扩展 MCP 续聊防漏 ＋ Chrome 独立应用窗保护（`extensions/web-ai-bridge/` `1.0.3`）**：
  - `tools/browser_bridge_cli.py` 与 `tools/browser_bridge_server.py`：自动补 `@MCP` 前缀（先去重防叠加）与 `require_mcp=true` 校验覆盖新建与续聊全流程（显式 `--no-mcp` / `--allow-plain-mcp` 可关闭），新增 `--from-addr` / `--from-title` 自动附带回信卡；服务端拦截无前缀且无匹配配置的 `require_mcp=true`（`mcp_mention_config_required`），`/ack` 持久化记录 `mcp_selected`。
  - `extensions/web-ai-bridge/background.js`：新增窗口类型识别与空闲态探活，新建对话或切换目标会话时绝不抢占用户正在使用的 Chrome 独立应用窗（PWA/App window），优先复用普通浏览器窗空闲标签或另开后台普通窗；新增 `GET_BOUND_BRIDGE_CONVS`（带令牌鉴权）。
  - `extensions/web-ai-bridge/content.js`、`popup.html`、`popup.js`：严格核验 Gemini `data-at-mention-chip="true"` 真实芯片 DOM；新增可选配置的**人工续聊 MCP 芯片防漏守卫**（在弹窗配置触发词与匹配名后生效，支持 `Enter` / `Ctrl+Enter` 自动补挂芯片发送、`Alt+Enter` 单次跳过、失败完整保留草稿并允许 8 秒内再按一次纯文本发送、跨扩展热重载代际令牌自动清理残留悬浮胶囊）；保持工具授权人工确认安全边界不变。
- **C. Codex 按窗口标题精确唯一匹配（`tools/send_codex.py`）**：
  - 新增 `--window-title <标题> --confirmed`（与 `--thread` / `--reply-to` / `--ask` / `--new` 互斥），优先完全匹配、其次子串唯一匹配；0 命中（`window_title_not_found`）或多窗重名（`window_title_ambiguous`）一律拒投并列候选，绝不静默回退旧窗口 UUID。
- **离线单元测试补齐**：`tests/test_msg_envelope.py`、`tests/test_delivery_entry.py`、`tests/test_browser_bridge.py` 新增多分隔符地址、回信卡幂等、Codex 窗口名路由、续聊 MCP 防漏校验与 `mcp_selected` 回执回归用例。

## 1.0.2（2026-12-12）

- **浏览器桥接：防误建新对话双层护栏 ＋ 永久对话链接库 ＋ 后台非打扰按需/批量留档**：
  - **防回信误建新对话双层硬护栏（CLI ＋ 服务端）**：`tools/browser_bridge_server.py` 与 `tools/browser_bridge_cli.py` 强制要求新建对话（`--new` / `new_chat=true`）必须同时显式确认 `--allow-new`（或 `--confirmed-by`），否则返回 HTTP 400 / 退出码 4（`new_chat_confirmation_required`）；`--new` 与 `--url`、`--title` 或已在 `sessions.json` 绑定既有网址的 `--task-id` 互斥（分别拦截为 `conflicting_target` 与 `task_already_bound`），彻底杜绝同僚回信找不到目标时顺手开新对话。`tools/collab_send.py` 同步支持 `--allow-new` 与 `--title` 透传。
  - **已开标签页 ＋ 侧边栏云端最近对话双源发现与永久对话链接库（`catalog.json`）**：
    - `extensions/web-ai-bridge/`（升级 `1.0.2`）新增 `action="tabs"` 与被动侧边栏抓取：同时解析打开的 Gemini 标签页真实 DOM 标题与左侧边栏相对路径 `a[data-test-id="conversation"]` / `a[href*="/app/"]` 云端最近对话列表，自动过滤通用名及账号头像等噪声标题，签名去重推送至本地 `POST /catalog`（纳入 `STRICT_TOKEN_PATHS`，无条件强制校验 `X-Bridge-Token`）。
    - 服务端持久化维护 `catalog.json`（与 `sessions.json`、`transcripts` 实时联动，记录 `conv_id`、永久 `conversation_url`、当前标题与改名历史 `title_history`、来源标签、绑定 `task_ids` 以及 `archived / turn_count / md_file` 状态）；提供 `GET /catalog` 与 CLI `--tabs` / `--catalog` / `--title <关键词>`（融合实时标签＋侧边栏＋永久链接库，仅唯一命中放行，0 命中或 ≥2 命中一律退出码 3 并列出候选，绝不猜最近一个）。
  - **只读 `--read` 首页拦截 ＋ 后台非打扰按需/批量 1:1 留档（`--archive` / `--archive-missing`）**：
    - 新增只读 `--read`（在 `/app` 新对话首页未指定目标时明确返回 `no_target_conversation`，不再静默返回 `count=0`）；`--inspect` 同步补齐 `conv_id / title / has_conversation / is_new_chat_page` 字段且保持 `/app` 探测兼容。
    - 新增 `--archive` 单条按需留档与 `--archive-missing` 限流批量补档：对未打开的对话在后台新建非激活标签页（`active: false`）温和上滚补齐早期轮次、强制写入 1:1 `.md` + `raw/*.jsonl` 并自动关闭临时标签页，全程不切焦点；批量模式检测流式输出或待处理授权卡时自动避让中止，默认限流 `--limit 5`、`--interval 3.5s`。
  - **离线单元测试扩展**：`tests/test_browser_bridge.py` 新增 `test_new_chat_requires_confirmation_and_rejects_conflicts` 与 `test_catalog_strict_token_tabs_merge_and_cli_title_lookup`，覆盖双层护栏、严格令牌拦截、改名历史、噪声标题过滤及 `--title` 唯一/未命中/歧义分支。

## 1.0.1（2026-12-11）

> 合并原 `1.0.0` 双仓合体候选与全部实机盲测、多轮安全审计加固，跳过未对外发布的 `1.0.0` 直接以 `1.0.1` 正式定版。

- **双仓合体：Hub 核心治理框架（MAR）与多端互联协作包正式整合**：
  - 将原 `multi-ai-rules` 核心引擎（`tools/mar.py`、`tools/mar_core.py`、`bin/mar.cmd`、`templates/hub_mar/`、`docs/mar-design.md`）无缝并入本仓，支持自动定位已绑定 Hub 的 `mar/` 目录。
  - 升级 `init_hub.py`：保留默认 `--profile minimal` 100% 向后兼容，新增 `--profile full` 一键部署完整 Hub 核心区（`mar/`、`archive/`、`ledger/`、`roles/`），自动将本机 `KIT_ROOT`/`HUB_ROOT` 绝对路径渲染进 `AI-BOOTSTRAP.md` 与 `mar/local/hosts.json` 消除新环境路径断层；`AI-BOOTSTRAP.md` 与 `SETUP.md` 补齐 Step 0 基底工具零基础自检（`winget` 引导）、已实测 4 端清单（桌面端 DSH / IDE Antigravity / Codex 桌面端 / 网页版 Gemini）及首次双端连通闭环；新增 [Hub 核心区极速部署与 AI 引导迁移指南](docs/hub-bootstrap-and-migration.md)。
- **纳入新平台标准工作流与脚手架**：
  - 新增 `tools/onboard_platform.py`、`templates/role-profile.example.md` 与 [新平台标准 7 步接入工作流](docs/new-platform-onboarding.md)，一条命令自动建平行工作区、带 `PROTECTED` 保护段与 `MAR` 注入槽的角色卡、自动注册 `mar/local/hosts.json` 并生成首次握手验收清单。
- **跨平台互联架构收口（薄统一门面＋独立平台适配器）与全平台备选方案手册**：
  - 新增 `tools/collab_send.py` 统一投递门面（路由 `dsh / codex / antigravity / browser / remote`，统一 `--from-agent` 幂等 `ORIGIN`、UTF-8 `--file`、`--dry-run` 与 `KIT_FROM_ADDR` 防管道符截断，底层透传各平台适配器退出码与回执）；完成前期遗留 Porta 下线清理并全面收敛至 `antigravity_adapter.py` 纯 Python 直连。
  - 新增 [跨平台互联架构评判与全平台备选方案手册](docs/platform-interconnect-architecture.md)，完整梳理脚本分层取舍及 GPT/Codex 等特殊场景主备方案。
- **云端网页 AI 实时打通全案（Super-MCP ＋ 浏览器桥接 ＋ Windows 第二桌面）**：
  - 新增脱敏参数化 **浏览器桥接套件**（`tools/browser_bridge_server.py`、`tools/browser_bridge_cli.py`、`tools/browser_transcript_store.py`、`extensions/web-ai-bridge/`、`templates/browser-bridge.example.json`）：仅监听回环地址、强令牌 fail-closed 鉴权（新增留档与状态端点无条件强制令牌，不受旧版免令牌参数豁免）、CORS 收窄至扩展源、`target_required` 防盲投、`task_id ↔ 永久网址` 自动绑定、保信封头正文单行压缩（`--keep-lines` 可选，扩展侧逐行写入 Quill 防丢正文）、向上语义 DOM 硬自检（模式/模型/MCP 芯片不达标即中止）、只读探针 `--inspect`、远程热重载 `--reload-ext`、**1:1 实时对话留档与只读排障状态面板**（`/transcript`、`/transcripts`、`/live-state`、`--live-state`、`--list-transcripts`，工具授权保持人工确认）。单桌面后台独立窗口（不最小化＋防遮挡参数＋永不休眠）已实测跑通，第二桌面降级为进阶可选。
  - 新增脱敏参数化 **本地 Super-MCP 套件**（`tools/local_mcp_bridge/`，含 `cf_worker/`）：零 npm 依赖 Streamable HTTP + OAuth 2.1（PKCE `S256`），默认关闭 `allowAllLocalDrives`、`allowShellExec` 与 `allowLegacyMasterToken`，按 MCP 2025-11-25 规范为独立客户端签发并库外持久化 `mcp-session-id`（支持 `DELETE` 终止与跨重启保活）、全 16 工具按实际副作用诚实声明 4 项 MCP `annotations`，动态保护库外密钥目录防写，保留写前快照、软删回收站、本地控制台公网隔离与 6 大一线踩坑说明。
  - 新增 **Windows 第二交互桌面指引与助手**（`extras/second-desktop/`）与 [云端网页 AI 实时打通全案](docs/cloud-ai-realtime-bridge.md)：提供透明 PowerShell 本地账户/家庭版组策略/只读体检脚本、`.rdp` 与 Sunshine 守护模板，以及面向 AI 助手的端到端配置导航与上游开源仓库索引（零第三方二进制打包）。
- **全量离线自动化测试**：补齐 `test_mar.py`、`test_hub_onboarding.py`、`test_browser_bridge.py` 与 `test_collab_send.py`，全量 `run_tests.py` 与 Node 语法检查全部通过，隐私脱敏静态扫描 0 命中。
- **投递不被忙态硬拦 ＋ Antigravity v2.39 hub 注册兼容**：
  - `tools/antigravity_direct.py`：`discover_ls` 同时扫描 `daemon/hub_*.json`（v2.39 起）与 `ls_*.json`（旧版），按 `pid` 取最新注册去重、坏 JSON 跳过；避免新版被判 `degraded`/`antigravity_unhealthy`。
  - `tools/antigravity_adapter.py`：`verify_target`/`resolve`/`_deliver_impl` 的 `allow_running`、`force_busy` 默认改为 `True`（显式传 `False` 仍按旧严格模式）；忙态只记 `preStatus`/`busySecondsAgo`/`busyNotice`、不阻断；目标 RUNNING、HTTP 200 但观察窗内未落 `USER_INPUT` 时回执记 `status="queued"` 并提示勿重投、查本地轨迹。
  - `tools/reach_gpt.py`：`--mode queue`（默认插入式）下 60s 活跃仅提示、不阻断；仅 `--mode sync` 保留 `busy_window` 保护。
  - `tools/remote_doorbell.py`：去掉 `verify_target(..., allow_running=False, force_busy=False)` 硬编码，忙态默认放行。
  - `tools/local_mcp_bridge/tools.mjs`：Super-MCP `collab_send` 默认 `mode` 由 `queue` 改为 `steer`（Codex 仍安全落回 `queue`，仅显式才 `sync`）。
  - `tools/reach_dsh.py`：新增可选 `--from-addr` 参数并在回执中记录 `fromAddr`（默认行为 100% 向后兼容）。
  - 离线测试新增 `hub_*.json` 单文件发现 / 同 PID 去重 / 坏 JSON 跳过、忙态默认放行 / 严格模式兼容 / `queued` 分流、浏览器桥回环（含 `::1`）与占位/空令牌拒收（含留档接口在免令牌配置下强制 401）/ 丢回执防双发及 CLI `unknown` 透传、1:1 实时留档合并（含同文异 DOM ID 独立轮次、同前缀会话文件独占、Markdown 写断重试自愈）与排障遥测 / CLI 保信封头正文压缩及 `origin_envelope.parse()` 往返解析 / 门铃四态贯通、Hub 新手引导绝对路径与打包运行态门禁 / MCP MAR 写目标与 `check` 收件箱权限边界及 TOCTOU 写护栏回归及 Codex `queue` 忙窗回归用例。

## 0.12.1（2026-12-10）

- **Antigravity 新建窗口首条投递与项目归属修复**：
  - `tools/antigravity_direct.py`：`get_conversations()` 排序截断前 100 时对无 `lastModifiedTime` 的 0 步新窗回退按 `createdTime` 排序（不伪造写回 `lastModifiedTime`，保留 F3 空窗不顶替在用绑定的口径）；新增 `get_conversation(conv_id)` 单窗详情合并（`GetCascadeTrajectory` + 官方 `ConversationService/GetConversation`）；新增 `resolve_project_id_for_workspace()` 与 `create_conversation()`，工作区命中 `~/.gemini/config/projects/*.json` 时优先走官方 `CreateConversation(projectId=...)` 保留项目归属，未登记目录回退 `StartCascade`。
  - `tools/porta_adapter.py`：`PortaHttpClient` 与 `FallbackAntigravityClient` 补齐 `get_conversation()` 与 `create_conversation()`；`PortaAdapter` 新增 `_hydrate_missing_candidate()`，在 100 条摘要漏项时按单窗详情补齐候选再走同一套 `binding_verdict` + `verify_target` 投递闸（归档窗、受保护工作区与未确认投递仍严格拦截），并修正 0 步空窗 `row["last"]` 口径防止 F3 排序泄漏。
  - `tools/ask_card.py`：`create_conversation()` 与 `porta_groups()` 优先走 `porta_adapter.build_transport_client()`（直连优先、Porta 回退），新建窗自动绑定对应 `projectId`。
- **三端隐患排查与规则同步**：
  - `tools/send_codex.py`：`_resolve_from_addr()` 补充自动识别 `ANTIGRAVITY_CONVERSATION_ID` 环境变量。
  - `rules/core.md` 与 `docs/gate-coverage.md`：补充 Windows `.cmd` 下含 `|` 回程地址优先走 `KIT_FROM_ADDR` 环境变量、Antigravity 新建窗 `projectId` 归属与单窗回查说明。
- **离线测试补齐**：扩展 `tests/test_antigravity_direct.py` 与 `tests/test_porta_adapter.py`，覆盖 105 条老会话＋0 步新窗不截断、`CreateConversation` 绑定 `projectId`、详情有新窗但摘要漏项时的确认放行 / 归档拦截 / 未确认拦截及 F3 口径。

## 0.11.0（2026-12-10）

- **插入式对话三端语义适配**：
  - DSH 侧：`tools/reach_dsh.py` 保持默认 `--mode steer`，港湾插件 `plugins/dsh-plugin-harbor/lib/index.js` 透传 `steer` 且仅对 `!checked.live` 冷会话触发 `resolveAgent()` 唤醒。
  - Codex 侧：`tools/reach_gpt.py` 将默认模式由 `sync` 切换为 `queue`（非阻塞追加＋`codex://threads/<id>` 唤醒现存活桌面端，新增 `--no-wake` 开关；`--mode sync` 留作阻塞兜底），文档如实说明 Codex 无运行中中途插话接口的结构性约束。
  - Antigravity 侧：明确并维持 `IDLE` 起回合、`RUNNING` 忙态拒收（退出码 `7`）的平台语义，同步补充至 `docs/gate-coverage.md`。
- **GPT / Codex 正统直投路线升主路（原前台草稿退作备用）**：
  - 新增 `tools/codex_direct.py`：基于官方 `codex app-server --listen stdio://` JSON-RPC 一键新建持久对话、投递首条并校验 rollout 原文＋非空回复双证，随后在桌面端激活并日志确证同一会话 ID；内置 `_state/codex_direct/dispatch.sqlite3` 原子占位防重投账本（固定 `attemptId`，遇 `attempt_mismatch` 同步失效占位库行并剥离 `threadId` 防止误报成功）。
  - 升级 `tools/codex_draft.py`：内置 Windows 受限令牌降权能力（`CreateRestrictedToken` + 补齐当前用户默认 DACL + 显式 Medium 完整性 `S-1-16-8192`），支持关闭 UAC / 管理员终端环境下稳定拉起 `codex_direct` worker 与 MSIX 桌面端；并补齐 `_win_error()` 定义。
  - 升级 `tools/send_codex.py`：`--new` 与 `--ask` 点选「新建窗口并直投首条」默认走 `codex_direct.send_once()`；仅在创建请求发出前的环境失败（`code == 2` 且 `creationStarted == False`）时回退 `codex_draft.request_draft()` 前台草稿，越过创建边界绝不回退。
  - 同步改写 `docs/codex-delivery.md`、`docs/card-service.md` 与 `README.md` 主备路线说明。
- **Antigravity 纯 Python 直连原生指纹与并发探活修复**：
  - `tools/antigravity_direct.py`：`LSInstance` 记录 `lsVersion`，`post_message` 动态使用原生 `ideName=antigravity / ideVersion=lsVersion / extensionVersion=lsVersion` 客户端指纹，移除自定义客户端标识；`discover_ls` 升级为 `ThreadPoolExecutor` 并发限时探活（`probe_timeout=0.45s`）＋连接拒绝短路，防止残留僵尸 `ls_*.json` 拖慢发现。
- **离线测试补齐**：新增 `tests/test_codex_direct.py`（覆盖占位/重放/同号异文、`attempt_mismatch` 失效占位库行、受保护目录与 dry-run、rollout 双证与 `_wake_thread`），更新 `tests/test_codex_draft.py`、`tests/test_delivery_entry.py` 与 `tests/test_antigravity_direct.py`。

## 0.10.0（2026-12-09）

- **Antigravity 纯 Python 标准库直连架构（替代第三方 Porta 常驻代理）**：
  - 新增 `tools/antigravity_direct.py`：零第三方依赖、零常驻进程，自动扫描 `~/.gemini/antigravity*/daemon/ls_*.json`（Windows 下用 `kernel32.OpenProcess` 微秒级批量查活、POSIX 用 `os.kill(pid, 0)`，HTTP 优先、HTTPS 兜底探活），在同端口以同一 `csrfToken` 实现双轨调用——合并官方 `product.v1.ConversationService`（权威标题/归档/`runState`）与内部 `exa.language_server_pb.LanguageServerService`（工作区元数据、模型列表、步骤拉取与续发消息）。
  - `tools/porta_adapter.py`：新增 `FallbackAntigravityClient` 与 `build_transport_client()`，将 `PortaAdapter` 默认切换为 `direct` 直连后端，同时保留 `porta` 自动回退与 `PORTA_TRANSPORT` / `ANTIGRAVITY_TRANSPORT` 环境变量开关（`direct` / `direct-only` / `porta`）；写请求 `post_message` 仅在连接建立前失败（`status == 0`）时回退，HTTP 4xx/5xx 不盲目重发保幂等；上层选窗、四层身份保护、忙检与四态回执零改动。
- **Codex Windows UAC 三路径文档补充**：
  - `README.md` 与 `docs/codex-delivery.md` 明确列出当前默认主路，以及面向“Windows 开启 UAC 标准环境”与“Windows 关闭 UAC / 默认管理员环境（降权启动 MSIX）”的两条备选说明。
- **测试补齐**：新增纯离线单元测试 `tests/test_antigravity_direct.py`（本地临时 mock LS 验证 `discover_ls`、双轨合并、5 接口契约、回退与写幂等）。

## 0.9.0（2026-12-01）

- **异步远端 AI 桥接（Storage + Doorbell）**：
  - 新增 `tools/remote_bridge.py`、`tools/smtp_bell.py`、`templates/remote-bridge.example.json` 与 `docs/remote-bridge.md`：实现“存储层（同步云盘/本地镜像 Task Bundle + 不可变 `rN` 修订）与门铃信号层（极短 SMTP/IMAP 邮件触发）”分离。
  - 内置跨进程 `file_lock`（带存活 PID 核查）、`send_intents.jsonl` 预写 WAL（先落确定性 `Message-ID` 再进 SMTP `DATA`）、Pre-DATA vs Post-DATA 不重发安全闸、精确 `HEADER Message-ID` IMAP 回查（严格绑定目标修订未决意图）、敏感文件黑名单、路径脱敏、自动跳过 `.gdoc` 等云端指针文件的 `collect` 验收归档，以及 `--origin-addr` / `--no-auto-wake` 本机回程绑定（绝不写入邮件或云端简报）。
- **确定性只读知识包（`context_pack.py`）**：
  - 新增 `tools/context_pack.py`、`templates/context-pack.example.json` 与 `docs/context-pack.md`：支持双视图归一化隐私扫描（NFKC + 剥离零宽控制符 + URL/HTML 解码，覆盖技术残余与混淆邮箱/IP/路径）、单条历史记录降级跳过与整包硬拦截、严格大小预算与不可变 `versions/<pack_id>/` + `manifest.json`（`sha256`）原子发布，以及符号链接/联接点逃逸校验。
- **云盘反向唤醒与三端主动弹卡（`remote_doorbell.py`）**：
  - 新增 `tools/remote_doorbell.py` 与 `docs/remote-doorbell.md`：监听 `outbox/` 纯文本 `.md` 回件，严格按 `(task_id, rev, trace_id)` 三元组与 `auto_wake` 契约精准回叫原窗口（支持 Porta / Codex / DSH 三端）；`_direct/` 远端主动来件不绕过人自动唤醒，自动弹出三端分组选窗卡片并支持 `reply_mode: none | doorbell` 约定、8 秒安静窗＋只读快照隔离（绝不注入云端正文）及 WAL 崩溃防重投。
- **测试补齐**：新增 `tests/test_remote_bridge.py`、`tests/test_context_pack.py` 与 `tests/test_remote_doorbell.py`，全量 `run_tests.py`（106 项 unittest ＋ 8 组独立脚本）全部通过。

## 0.8.2（2026-12-01）

- **Porta 选窗卡片「新建窗口」与冷启动超时加固**：
  - `tools/ask_card.py`：`--from-porta` 卡片顶部默认增加「新建窗口」分组（「＋ 新建一个窗口」），点选后自动调 `POST /api/conversations` 创建新会话并继续投递；新增 `--new-workspace`（默认优先读 `PORTA_NEW_WORKSPACE`、其次已配置工作根或当前目录 URI）与 `--no-new` 参数；`/api/conversations` 与 `/api/projects` 超时分别提升至 `30s` / `10s`，loopback 请求绕过系统代理。
- **Porta 空窗首投自动补默认模型与 `ERROR_MESSAGE` 防假绿**：
  - `tools/porta_adapter.py`：`PortaHttpClient` 默认超时提升至 `30s` 并对 `127.0.0.1` / `localhost` / `::1` 自动绕过系统代理；新增 `get_models()`（`GET /api/models`）及 `post_message(..., model=...)`。
  - 新增退出码 `8`（`EXIT_MODEL_RESOLVE_FAIL`：空窗未显式传模型且 `/api/models` 解析默认模型失败，严禁静默降级）与 `9`（`EXIT_AGENT_ERROR`：投后本轮新增步出现 `CORTEX_STEP_TYPE_ERROR_MESSAGE`）。
  - 老窗（`pre_step > 0`）不强传 `model`，保留用户手选模型；空窗（`pre_step == 0`）自动从 `defaultOverrideModelConfig` / `clientModelConfigs` 解析默认模型；`_inspect_delivery_steps(..., tail=24)` 扫描本轮 `abs_idx >= pre_step` 全量错误步并带回原始 `shortError`，`--no-wait` 首次仅见单步 `USER_INPUT` 时做一次 `0.5s` 短复查；命中错误步时强制 `verified=False`、`status="refused"`，杜绝假绿。
- **测试与文档**：新增 `tests/test_porta_adapter.py`（10 项空窗模型/错误步回归 ＋ 4 项 `ask_card` 新建窗口用例），并在 `docs/gate-coverage.md` 与 `README.md` 补充退出码 `8`/`9` 与已知边界说明。

## 0.8.1（2026-11-30）

- **Codex 冷启动草稿补发与 DSH 新会话工作区钉住**（含 `a799411`）：
  - `tools/codex_draft.py`：唤起前枚举 Win32 可见 Codex 桌面端窗口；冷启动时后台轮询（0.3 秒间隔、20 秒上限）并在窗口可见 1.5 秒后补发一次 `codex://threads/new` 深链，避免冷启动草稿静默丢失。
  - `tools/dsh_draft.py` / `tools/reach_dsh.py` / `tools/card_service.py`：一键新建 DSH 会话时从 `workspace.json` 反查真实 `workspaceId` 归组（回落默认工作区），并在卡片选项描述展示 `cordis.patch.yml` 的当前默认模型。
- **`safe_write.py` 支持 `.bat` / `.cmd` 强制 CRLF**：
  - `tools/safe_write.py` 新增 `CRLF_REQUIRED_EXTS = {".bat", ".cmd"}`，写入与追加时先归一再统一转为 CRLF，`--check` 体检按 CRLF 校验，避免 `cmd.exe` 遇 LF 换行解析报错。
- **测试补齐**：新增 `tests/test_codex_draft.py`、扩展 `tests/test_dsh_card.py` 与 `tests/test_safe_write.py`（`.bat/.cmd` CRLF 用例）。

## 0.8.0（2026-11-26）

- **轻量核心服务统一自愈底座（`service_ensure.py` v2）＋真实桌面与 Tk 心跳健康检查（`card_service.py` v5）**：
  - 新增 `templates/services.json`（由 `init_hub.py` 初始化至 `_state/services.json`）与 `tools/service_ensure.py`（v2）：提供 `check()` / `ensure()`、按 `task_name` 聚合的跨进程文件锁（锁超时严禁重复触发调度）、单调时钟总超时预算、受限响应体读取，以及 CLI `--list` / `--check` / `--register-card-task`；严禁在 AI 进程树内直接 `Popen` 桌面 GUI，统一经 Windows 交互式计划任务拉起并严格校验 `service`、`desktop_ok` 与 `tk_ready`。
  - `tools/card_service.py` 升级 v5：`/api/health` 新增 `service="card_service"`、`version=5`、`tk_ready`、`tk_heartbeat_age_s`、`tk_error`；Tk 弹窗循环未就绪时 `/api/request` 返回 `503`；端口绑定或 Tk 初始化失败主流程直接非零退出；卡片编号改为服务端强制生成，落盘改为锁内 `mkstemp` + `fsync` + `os.replace` 原子写入。
  - `tools/ensure_card_service.py` 保留原有 Python 与 CLI 接口 100% 兼容，底层委托 `service_ensure.ensure("card_service")`。
  - `tools/ask_card.py` 发卡前自动调用 `service_ensure.ensure("card_service")`，自愈失败时抛出明确中文故障原因。
- **DSH 候选会话标题自动补全与输入加固**：
  - `tools/channel_params.py` 新增 `_clean_title()`、`_dsh_session_title()` 与 `_enrich_candidates()`，严格校验 `sessionId` 合法文件名、清洗换行与控制字符，从本机 DSH `session_projcache` 读取标题或首轮提示前 24 字补齐 `candidates[].title`。
  - `tools/reach_dsh.py` 在打印 `binding_invalid` / `ambiguous` 候选时同步展示 `「<title>」`。

## 0.6.0（2026-11-24）

- **DSH 选窗卡片与一键新建会话直投**：
  - `plugins/dsh-plugin-harbor` 新增 `POST /api/harbor/new-session`（基于宿主 `sessionController.create()`，需鉴权），支持在 DSH 内直接创建新会话并返回 `sessionId`。
  - 新增 `tools/dsh_draft.py`，并在 `tools/card_service.py`、`tools/ask_card.py`、`tools/reach_dsh.py` 接入 `--ask` 分组选窗与「＋ 一键在 DSH 新建对话并投递」（优先调 Harbor 自动建窗并拉前台直投，Harbor 不可达时优雅降级 `dsh://open` 拉起前台）。
  - `tools/channel_params.py` 全部请求改为绕过系统代理（`ProxyHandler({})`），修复局域网 Harbor 请求误走系统代理导致 `HTTP 502` / 超时的问题。
- **Porta 绑定判定单一正本、人点名一步直投与档位标签**：
  - `tools/porta_adapter.py` 的 `binding_verdict()` 升级为单一正本：统一排除归档与不可达会话，改按 `lastModifiedTime` 排序（新建空窗 `stepCount=0` 不再顶掉在用窗口），接入相关度判定（无关工作区/任务新窗只提示不拦原绑定），并开放 `confirmed=True` 人点名放行口（回执落 `humanConfirmation`）。
  - `tools/ask_card.py --from-porta` 新增 `--send-file` / `--send-text` / `--peer-agent`，卡片点选后自动带 `confirmed=True, confirmed_by="card_pick"` 一步直投，消除选窗与发件两段式死锁。
  - `tools/msg_envelope.py` 新增 `ensure_tier_tag()`，`porta_adapter` 发件时正文首行缺 `[速答]`/`[判断]`/`[详解]` 会自动补 `[判断] ` 并在回执记 `tierTagAutoFilled: true`。
- **测试补齐**：新增 `tests/test_dsh_card.py` 并扩展 `tests/test_porta_binding.py`，全量 `run_tests.py`（41 项 unittest ＋ 8 组独立脚本）与 Node 插件测试全部通过。

## 0.5.0（2026-11-24）

- **分组选窗 ＋ 每组底部「＋ 新建窗口并发送」**：
  - `send_codex.py --ask` 升级为按「项目 · XXX」（按项目 ID/根目录区分同名项目）与「会话区（无项目分类）」分组出卡，每组末尾附带青绿色「新建」小标签的「＋ 新建窗口并发送」选项（无活跃窗口时也可直接在无项目分类新建；受保护目录绝不生成新建项）。
  - `reach_gpt.py` 新增 `create_and_send()` 与 `send_codex.py --new --new-cwd <目录>`，新建 Codex 对话后自动登记 `created_by_kit: true`（`--sync` 刷新时保留），支持后续 `--task` 续聊复用；损坏登记册前置拒投不覆盖；新建回执严格解析 rollout 的 `role=user` 完整正文，准确区分 `consumed / refused / unknown` 与超时落盘恢复。
  - 修复 `card_service.py` 每组超过 10 条截断后的跨组全局序号错位问题，并保证末尾新建项不被截断隐藏。
- **选窗卡片拉起规范与端口三级配置**：
  - 明确桌面小卡片优先、禁止 AI 主动拉起浏览器，网页版仅作无桌面兜底。
  - `paths.py` 新增 `card_port()`：端口按 `CARD_PORT` 环境变量 ＞ `_state/通道.json` 的 `card_port` ＞ 默认 `8790` 解析，`card_service.py` / `ensure_card_service.py` / `ask_card.py` 全仓统一生效。

## 0.4.0（2026-11-24）

- **公开包瘦身划界**：移除 18 个非通用脚本（重型档案库治理仪式、槽位实验原型、整机备份还原、后台规则监视器、自制更新器及六区路径映射），以及对应测试、非通用中文模板和 `docs/hooks.md`，只保留面向外部用户的通用最小核心。
- **极简工作根与安全寻根**：`init_hub.py` 改为只初始化 `_state/`、`_local/`、最小通用模板与空 Codex 登记册（同时兼容已有旧版登记册，重跑不覆盖）；`paths.py` 新增 `state_path()` / `cache_path()` / `codex_registry_path()`，显式根、空指针或损坏哨兵一律严格抛错，绝不静默回退。
- **Harbor 与 Python 寻根对齐**：`plugins/dsh-plugin-harbor/lib/index.js` 移除旧过渡开关 `write_mode.txt` 依赖，优先读 `ARCHIVE_ROOT`，其次读 `root.txt`。
- **测试全覆盖与默认离线隔离**：修正 3 个独立脚本源码路径，将全部 8 个独立脚本接入 `run_tests.py`；分组卡片测试的活宿主冒烟收敛至 `MACK_HOST_TESTS=1`，默认运行零触碰宿主 Porta 与 Codex 数据库。
- **确定性规则同步与文档精简**：修复 `init_rules.py` 重复同步多写换行问题，实现严格字节幂等；同步精简 `README.md`、`GOVERNANCE.md`、`SETUP.md`、`SANITIZATION.md`、`rules/core.md`、`templates/AGENTS.md` 及 `docs/`。

## 0.3.3（2026-11-24）

- 打包按 Git 的 NUL 分隔清单读取文件名，包含中文模板。发布清单作为 ZIP 外的独立文件，记录实际附件字节数和 SHA-256。
- 初始化按六区结构放置通道、判据与账本，保留自定义档案 ID。规则默认写到绑定档案根，通道检查默认离线。
- 修复 Python 3.10+ 的 pip 安装与版本元数据。补齐传球测试、修正宿主测试开关、关闭规则测试文件句柄。
- Codex 统一入口接入选窗、任务选择、原址回信与中断回合检查。Codex 和 Porta 用四态回执记录实际证据。
- 清理备份与 Git 的本机默认绑定，修复无效计划任务误报。文档补齐路径、参数和卡片接入步骤。

## 0.3.2（2026-11-24）
- 修复：`rules_watch.py` 首次同步时，若状态文件里的摘要已与正本一致（例如误带入维护者的旧状态），新目标会被判“没变”而拿不到规则；现在新目标一律写一次
- 移除：误提交的本机 `rules/.sync-state.json`（已加入 `.gitignore`；它是本机状态，不应随仓库分发）
- 修复：`card_service.py` / `ensure_card_service.py` / `receipt_tri.py` 的默认路径不再写死维护者本机的绝对路径，改用用户目录下的 `.multi-ai-collab-kit`（可用 `CARD_DIR` / `DELIVERY_HISTORY` 环境变量覆盖）
- 修复：`card_service.py` 的保护色关键词去掉内部项目名（普通标题不会再被误标为受保护）
- 修复：`reach_gpt.py` 的 `GPT_DIR` 改为环境变量（不再默认指向维护者的旧目录）
- 修复：`backup_all.py` 遇到本机不存在的来源时跳过而不是拒绝整包；非 Windows／无对应计划任务时不再调 `schtasks`
- 修复：卡片服务端口可用 `CARD_PORT` 环境变量改；卡片数据目录与文档一致（`~/.multi-ai-collab-kit/cards`）
- 文档：`docs/gate-coverage.md` 与仓库实际发送层对齐（去掉未随仓库提供的内部私有脚本引用）
- 文档：插件安装路径、去重表路径、Codex 受保护工作区示例改为通用说法

## 0.3.1（2026-11-24）
- 修复：更新器的 Windows 保留名判断改用标准库接口，Python 3.15 下不再报弃用警告（旧版本行为不变）

## 0.3.0（2026-11-24）
- 新增：规则正本 `rules/core.md` + 幂等安装器 `tools/init_rules.py` + 自动监视 `tools/rules_watch.py`
- 新增：投递回执四态 `tools/receipt_tri.py`（覆盖检查脚本为本机扩展，未随仓库提供）
- 新增：发布与自动更新 `tools/kit_update.py`、`tools/make_release.py`
- 重构：脚本进 `tools/`、测试进 `tests/`、文档进 `docs/`；`run_tests.py` 一条命令跑全量
- 修复：回执模块局部导入导致的崩溃；`guard.py` 不再写死 Git 路径

## 0.2.0（2026-11-23）
- 首版：四层治理甲、选窗卡片、投递闸、Codex 投递约束文档
