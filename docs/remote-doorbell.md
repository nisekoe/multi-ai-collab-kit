# 云盘反向唤醒与三端主动弹卡（`remote_doorbell.py`）

> 面向“远端 AI 写回本地云盘同步目录 → 本机自动回叫原发起窗，或无地址来件主动弹桌面选窗卡”的通用反向门铃模块。

---

## 一、两种来件模式

1. **任务回件（`outbox/<task_id>/<rev>/*.md`）—— 精准回叫原窗口**
   - 派单时通过 `tools/remote_bridge.py handoff --origin-addr <leg|host|session>` 在本机台账绑定原发起窗（如 `antigravity|antigravity|<convId>` 或 `codex|local|<threadId>` 或 `dsh|local|<sessionId>`）。
   - `origin_addr` **绝不**写进邮件正文或 `brief.md`。
   - `remote_doorbell.py` 仅对本机登记且处于 `state == "belled"`、最新修订且 `auto_wake == true` 的任务回件自动叫醒，严格按 `(task_id, rev, trace_id)` 三元组精确匹配，绝不跨平台盲猜。
2. **主动来件（`outbox/_direct/*.md`）—— 无地址三端弹卡选窗**
   - 当远端 AI 主动发起协作、且不知道本机开了哪些窗口时，在 `outbox/_direct/` 下新建纯文本 `.md`（不要建 `.gdoc` 等云端指针）：
     ```yaml
     ---
     trace_id: direct-20261202-0900-a1b2
     title: 请核查一个边界问题
     suggest_target: codex      # 可选：codex / antigravity / dsh（仅影响卡片分组排序）
     priority: normal
     summary: 一句话摘要（最多 60 字，用于卡片副标题）
     reply_mode: none           # none（默认，本机结案即可） | doorbell（处理完走 remote_bridge 发门铃回传）
     ---

     正文写具体背景与目标。
     ```
   - 监听扫到后经过 8 秒安静窗与只读快照落盘，自动通过 `ask_card` 弹出**三端分组卡片**（Codex / Antigravity / DSH / 暂不唤醒），由用户点选目标窗口后再唤醒。

---

## 二、安全、防重投与额度护栏

- **绝不注入云端正文**：唤醒提示词只包含 `ORIGIN` 信任名牌、本机只读快照路径和白名单 `reply_mode` 约定，不把云端 `.md` 正文拼进提示词。
- **WAL 防崩重投**：唤醒前先写入 `wake_intents.jsonl`；进程崩溃或超时时状态停在 `unknown`，重启恢复合并同一 `msg_id` 保留初始批成员并阻断自动重投。
- **云端指针告警**：遇到 `.gdoc` / `.gsheet` / `.gslides` / `.gsite` 指针文件只写一次去重告警（`alerts.jsonl`），不自动唤醒。
- **限流与成本经验**：
  - 常规自动叫醒：最小间隔 `120s`、每日上限 `6` 次；`_direct/` 弹窗：最小间隔 `60s`、每日上限 `6` 次。
  - 远端对话额度通常按小时/周期计费：**把重活打包成一次任务包，少碎嘴来回传信**；默认使用 `reply_mode: none`，仅双向协作时再标 `doorbell`。

---

## 三、常用命令

```bash
# 单次试跑（严格 0 写入）
python tools/remote_doorbell.py --config ./remote-bridge.json --once --dry-run

# 常驻监听（默认每 3 秒扫描，开启 _direct 桌面选窗卡）
python tools/remote_doorbell.py --config ./remote-bridge.json --interval 3 --card

# 查看队列与状态
python tools/remote_doorbell.py --config ./remote-bridge.json --status
```
