# Codex 投递方式（CodexHost 主路）

`tools/send_codex.py` 是本机 Codex 的统一投递入口，自 `v1.2.0` 起全面切换为 **CodexHost 本地通道（`host-only`）**：
- `tools/channel.py`：连接本机已验证的 CodexHost 服务（仅回环 `127.0.0.1` + 64 位十六进制 Bearer Token + 进程身份校验；支持 `CODEX_HOST_ROOT` / `CODEX_HOST_VERSION` / `CODEX_HOST_DATA` 环境变量覆盖）。
- `tools/host_members.py`：读取 CodexHost 委派与群聊成员元数据，自动过滤后台 subagent、临时线程、附属子线程与群聊席位，确保选窗卡片只列主会话。
- `tools/host_create.py`：通过 `thread/start` → `thread/name/set` → `thread/read` 回读核验新建普通本地会话，对 `unknown` 绝不盲目重试。
- `tools/host_transport.py`：提供 `auto`（忙时 `turn/steer` 同轮补话、闲时 `turn/start` 开新轮）、`steer`（仅补指定进行中轮次）、`queue`（入队等待下轮）三种模式，内置单消息号防重投 SQLite 账本与 `evidence()` 深度历史核查。
- `tools/reach_gpt.py`：收口为纯只读会话列表、登记册同步与 rollout 尾行查看工具（`--list` / `--sync` / `--check` / `--tail` / `--note`）。

常用命令：

- `--ask`：通过本机卡片服务（v6，`codex_route=host-only`）按 CodexHost 项目顺序选已有会话，或在任意项目（含空项目）与顶部快捷栏点击「＋ 新建窗口」直建并投递首条；支持 `--project <项目名/ID>` 置顶该项目。
- `--new --project <项目名/ID>`（或 `--new --new-cwd <目录>`）：不弹卡片，直接通过 CodexHost 新建持久对话并投递首条。
- `--thread <会话号> --confirmed`、`--window-title <标题> --confirmed` 或单窗项目 `--project <项目名/ID> --confirmed`：用于用户已明确点名的目标。
- `--reply-to "codex/local/<会话号>"`：按来件回程地址原址回复（默认收口不再要求对方回信；仍需对方继续办理时加 `--request-reply`）。
- `--mode auto|steer|queue`：默认 `auto`；仅允许补当前轮用 `steer`（可配 `--expected-turn-id`）；明确要排到下一轮用 `queue`。
- `--check --message-id <原消息号>`：超时或结果不明时，只读查本机回执账本并向 CodexHost 历史深度核实，严禁换号重投。
- `--dry-run`：复验目标并预览将走的路由（`turn/steer` / `turn/start` / `thread/queue/add` / `thread/start`），不弹卡、不发信、不恢复未加载会话。

## 历史参考路线（v0.11–v1.1）

仓库内仍保留旧版独立 Codex 桌面直投模块 `tools/codex_direct.py` 与前台草稿模块 `tools/codex_draft.py`（及对应离线测试）供历史参考；自 `v1.2.0` 起日常投递与卡片服务均已收敛至 CodexHost 单一主路。具体的目标检查与回执口径见 [投递闸覆盖范围](gate-coverage.md)。
