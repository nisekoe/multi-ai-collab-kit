# Codex 投递方式

`tools/send_codex.py` 是统一投递入口：已有对话交由 `tools/reach_gpt.py` 复验与队列投递，新建对话默认交由 `tools/codex_direct.py` 一键直投。先运行 `python tools/reach_gpt.py --list` 查看本机候选，或者按 [卡片说明](setup-card-service.md) 启动本机选窗服务。

- `--ask` 由用户在卡片上选已有会话，或点击任意项目（含空项目）与会话区末尾的「＋ 在本项目新建窗口并直投首条」直接建窗并投递首条；支持 `--project <项目名/ID>` 置顶该项目。
- `--new --project <项目名/ID>`（或 `--new --new-cwd <目录>`）直接按目标项目或指定工作目录新建持久对话、直投首条并在桌面端打开同一条会话（不弹卡片）。
- `--thread <会话号> --confirmed`、`--window-title <标题> --confirmed`（可配 `--project` 收窄范围）或单窗项目 `--project <项目名/ID> --confirmed` 用于用户已点名的目标；有来件回程地址时用 `--reply-to "codex|local|<会话号>"` 原址回复。
- `--mode queue`（`reach_gpt.py` 与 `send_codex.py` 均已设为默认）：续聊非阻塞追加到 Codex 队列并自动通过 `codex://threads/<id>` 唤醒现存活桌面实例（可用 `--no-wake` 关闭）；新建走 `codex_direct.py` 无黑窗后台脱钩护送（受理即返、按空闲心跳防卡死、完成自动在桌面打开）。上一轮中断或已有待处理项时会按闸拦截。
- `--mode sync`（需显式指定，阻塞兜底）：通过 `codex exec resume` 同步续跑一轮，用于桌面端未运行时的兜底。
- `--dry-run` 复验并预览正文，不弹卡、不落库、不启动后端。`--file <文件>` 可读取 UTF-8 长文。

真实投递需要安装 **Codex 桌面端**（可见窗口交互，内置 `codex` 可执行文件）或 PATH 中支持相应命令的 `codex` 可执行文件。工具优先读取 `KIT_CODEX_BIN`，其次从 PATH 或 Windows 桌面安装定位。只有本机可核实的窗口能用此桥接方式。具体的目标检查与回执见 [投递闸覆盖范围](gate-coverage.md)。

## 主备投递路线与 Windows UAC 适配

本协作包从 `v0.11.0` 起将**正统直投＋默认非阻塞队列**升为主路，原前台草稿方案退为备用：

1. **正统主路（新建：`codex_direct.py` 一键直投；续聊：`reach_gpt.py --mode queue` 默认）**：
   - **一键新建直投**：通过官方 `codex app-server --listen stdio://` 完成 `initialize → thread/start → thread/name/set → turn/start → turn/completed → thread/read` 全链路，校验 rollout 原文一次与非空新回复双证后，通过 `codex://threads/<id>` 在桌面端打开同一条持久会话。
   - **原子防重投账本**：发前写入 `_state/codex_direct/dispatch.sqlite3` 原子占位（`message_id` 主键 + 不可变输入稳定 `digest` + 每次尝试 `attemptId`）；同号同文重放零启动、同号异文拒投（exit 6）、遇 `attempt_mismatch` 时同步将占位库行置为 `unknown` 并剥离 `threadId`，绝不误报成功。
   - **Windows 令牌与关 UAC 适配**：开启 UAC 的标准 Medium 完整性环境下直接运行；在关闭 UAC（`EnableLUA=0`）或管理员 High 完整性终端下，自动通过 `CreateRestrictedToken`（`DISABLE_MAX_PRIVILEGE | LUA_TOKEN` + 补齐当前用户默认 DACL + 显式 Medium 完整性 `S-1-16-8192`）降权拉起 `codex_direct` worker 与 MSIX 桌面端可执行文件，避免权限错配或重复实例。
2. **备用路径（前台草稿 `codex_draft.py`）**：
   - 保留原 `codex://threads/new` 前台草稿唤起与冷启动补发能力作为备用；仅当 `codex_direct` 在**任何创建请求发出之前**发生环境失败（`exit == 2` 且 `creationStarted == False`）且正文适合草稿长度时自动回退打开前台草稿，由用户手动确认发送。一旦越过创建边界，绝不回退草稿，统一按消息编号通过 `replay` / `status` 回查。
