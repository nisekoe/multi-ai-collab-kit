# 跨平台互联脚本架构评判与全平台备选方案手册

## 一、架构评判：不同平台的互联脚本，应该分开，还是整合成一坨？

在把协作包升级到 `v1.0.1` 时，我们认真评估了三种路线：
1. **继续完全分散（现状）**：每个平台各自一套脚本与命令行参数（`reach_dsh.py`、`send_codex.py`、`antigravity_adapter.py`、`browser_bridge_cli.py`、`remote_bridge.py`），用户和 AI 必须分别记忆 5 套参数，上手心智负担重。
2. **揉成一个巨型单体脚本**：把 5 种协议全部塞进一个几千行大文件。**结论：明确反对！** 原因很现实：
   - 5 类平台的底层机制、生命周期与故障语义完全异构（HTTP 宿主插件 / CLI JSON-RPC + SQLite 账本 + Windows 受限令牌 / 本机 LS 双轨 / 浏览器扩展 DOM 队列 / 云盘 + SMTP 异步门铃）；
   - 揉成一坨会让单端微调波及全端、破坏「用户不必五端全装、按需启用任意两端」的轻量化原则，还会让排障和测试耦合爆炸。
3. **v1.0.1 最终定案：「薄统一门面（`tools/collab_send.py`）＋ 独立平台适配器」分层架构**：
   - **上层统一门面 `tools/collab_send.py`**：负责统一的 `--to <平台或地址>`、`--from-agent`（自动幂等加 `ORIGIN` 名牌）、`--file`（UTF-8 长正文防命令行转义）、`--dry-run` 预览与平台发现（`--list-platforms`）；
   - **底层保持独立适配器**：各自维护自己的投递闸、防重投账本与四态回执，**`collab_send.py` 原样透传底层退出码与证据回执、绝不吞错**；老脚本 100% 保留兼容，排障时随时可直调单端脚本。

```text
                ┌────────────────────────────────────────────┐
                │   统一投递门面：tools/collab_send.py        │
                │   (--to / --from-agent / --file / --dry-run)│
                └─────┬────────┬────────┬────────┬───────────┘
                      │        │        │        │
      ┌───────────────┘        │        │        └──────────────┐
      ▼                        ▼        ▼                       ▼
  [DSH 适配器]          [Codex 适配器] [Antigravity 适配器] [云端网页 AI 双轨]
  reach_dsh.py          send_codex.py  antigravity_adapter  主路: browser_bridge_cli
  + dsh_draft.py        + codex_direct + antigravity_direct 备选: remote_bridge + doorbell
  + harbor 插件         + reach_gpt    + ask_card 卡片      保底: context_pack 只读包
                        + codex_draft
```

---

## 二、全平台主路与备选方案总表

| 平台 | 主路（日常默认） | 备选 / 降级方案 | 绝不妥协的底线 |
| :--- | :--- | :--- | :--- |
| **桌面端 DSH** | `reach_dsh.py`（默认 `--mode steer` 插入式对话，可选 `--mode queue`）；新建会话走 Harbor `/api/harbor/new-session` | Harbor 插件未就绪或离线时，自动降级 `dsh://open` 拉起前台由人新建后再重扫 | 已归档会话拒投；歧义多窗不瞎猜 |
| **CLI / 桌面端 Codex（GPT）** | 新建：`codex_direct.py` 一键直投；续聊：`reach_gpt.py --mode queue` 非阻塞追加＋深链唤醒桌面端 | 见下文第三节 **Codex/GPT 特殊情况完整备选矩阵** | 越过创建边界绝不回退草稿；不把退出码 0 当送达 |
| **IDE Antigravity** | `antigravity_direct.py` ＋ `antigravity_adapter.py` 纯 Python 直连本机 LS（零常驻代理），同时发现 `hub_*.json`/`ls_*.json` | 未点名或新建窗口走 `ask_card.py --from-antigravity` 桌面小卡片点选 | 忙态默认放行、按插入式投递不阻断；观察窗内未落 `USER_INPUT` 记 `queued` 勿重投；错误步 `ERROR_MESSAGE` 强制拦下（exit 9） |
| **云端网页 AI（Gemini 等）** | 本地 Super-MCP（读写本机）＋ 第二桌面浏览器桥接扩展（`browser_bridge_cli.py` 秒级实时收发） | ① 异步云盘＋邮件门铃（`remote_bridge.py` + `remote_doorbell.py`）；<br>② 确定性只读知识包手工投喂（`context_pack.py`） | 无目标且无 `--new` 时 `target_required` 拒盲投；模式/模型/MCP 芯片未确认直接中止拒发；同任务主备互斥不双发 |

---

## 三、GPT / Codex 特殊情况主备方案大全（排坑必查）

Codex 桌面端与 CLI 的底层架构有若干结构性特殊约束，本套件已将所有实测过的特例收敛进主备策略：

### 1. 「运行中插话」不存在 → `queue`（默认） vs `sync`（兜底）
- **现状约束**：Codex 桌面端不提供运行中实时 `steer` 插话接口。
- **默认主路（`--mode queue`）**：非阻塞追加到目标线程队列，并通过 `codex://threads/<id>` 唤醒现存活桌面端独立消费；
- **备选兜底（`--mode sync`）**：当桌面端未打开、或在无桌面环境跑批处理时，显式传 `--mode sync` 走 `codex exec resume` 同步阻塞续跑一轮。

### 2. 新建对话主路（`codex_direct.py`） vs 前台草稿备用（`codex_draft.py`）
- **主路**：走官方 `codex app-server --listen stdio://` 完成建窗、命名、发首条并核验 rollout 原文＋非空回复双证，再写入 `_state/codex_direct/dispatch.sqlite3` 原子防重投账本；
- **备用触发条件（严格划界）**：**只有**在任何创建请求发出之前就发生环境失败（`exit == 2` 且 `creationStarted == False`）且正文长度适合深链时，才自动回退打开 `codex://threads/new` 前台草稿（内置冷启动 20 秒轮询补发防丢失），由用户手动点发送；
- **越过边界绝不回退草稿**：一旦创建请求已发出却超时/状态未知，严禁回退开草稿或盲目重投，统一按消息编号用 `codex_direct.py status --message-id <id>` 或翻 rollout 日志回查。

### 3. Windows 关闭 UAC（`EnableLUA=0`）或管理员 High 完整性终端
- **症状**：在高权限管理员终端直接拉起 MSIX 打包的 Codex 桌面端或 `app-server` 时，容易触发权限错配、沙箱隔离报错或重复起实例。
- **内置解法**：`codex_draft.py` 与 `codex_direct.py` 已内置 Win32 `CreateRestrictedToken`（`DISABLE_MAX_PRIVILEGE | LUA_TOKEN` + 补齐当前用户默认 DACL + 显式 Medium 完整性 `S-1-16-8192`）自动降权拉起，无需用户手动切回普通终端。

### 4. Windows `socket directory is not private` 与历史回合异常拦截
- **Socket 目录权限报错**：若 Codex CLI 报 `socket directory is not private`，检查 `%TEMP%` 或 `~/.codex` 下 socket 目录的 NTFS ACL 是否被授予了 `Everyone` / `Users` 写权限，用 `icacls` 收窄至仅当前用户即可恢复。
- **上一轮中断（interrupted turn）或已有未消费排队项**：`reach_gpt.py` 会按投递闸拦截拒绝继续硬塞，避免把新任务叠在坏掉的上下文上；此时先人工在 Codex 桌面端确认/结束中断回合，或另开新对话（`--new`）。

### 5. Windows `.cmd` 外壳下含 `|` 管道符的回程地址
- 在 Windows `cmd.exe` 或 `.cmd` 包装脚本里，把 `antigravity|local|<id>` 直接传命令行参数容易被解释为管道符截断。
- **解法**：使用 `tools/collab_send.py` 或将完整回程地址写入环境变量 `KIT_FROM_ADDR`（各脚本均已支持优先/回退读取），长正文一律走 `--file`。

---

## 四、其他重要文档导航

- Hub 核心区部署与 AI 引导迁移：[docs/hub-bootstrap-and-migration.md](hub-bootstrap-and-migration.md)
- 新平台标准 7 步接入流：[docs/new-platform-onboarding.md](new-platform-onboarding.md)
- 云端网页 AI 实时打通全案（Super-MCP + 浏览器桥接 + 第二桌面）：[docs/cloud-ai-realtime-bridge.md](cloud-ai-realtime-bridge.md)
- 投递闸覆盖范围与退出码表：[docs/gate-coverage.md](gate-coverage.md)
- 异步远端 AI 桥接（备选）：[docs/remote-bridge.md](remote-bridge.md)
