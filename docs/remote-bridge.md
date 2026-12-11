# 异步远端 AI 桥接（Storage + Doorbell）

> 面向无法监听本机端口的云端/网页端 AI（例如支持云盘读取与邮件自动化触发的桌面/网页聊天应用），提供**存储层与门铃信号层分离**的通用异步协作桥接模块。

---

## 一、定位与诚实边界

1. **分钟级单向异步唤醒**：本地写入同步云盘目录，再发一封极短的「门铃」信号触发远端 AI 自动读取并输出结果；不用于秒级实时调度。
2. **不暴露本机端口**：云端 AI 不需要、也不允许直连本机 `127.0.0.1` 端口；产物回收通过受控的本地或云盘 `outbox/` 经 `collect` 验收归位。
3. **以证据为准（对齐 `receipt_tri`）**：SMTP 受理与 IMAP 命中最高只记 `queued`（已入箱排队），**绝不谎称 `consumed`**；只有人工确认看到带 `trace_id` 的回复（`ack`）或完成收货验收（`collect`）才推进为 `consumed`。

---

## 二、防散乱工作区（Task Bundle）

所有交接统一按「一任务一目录＋不可变修订」组织，严禁平铺散落：

```text
<storage_root>/AI-Handoff/
├── active/
│   └── <task_id>/
│       └── r1/                     # 不可变修订目录；改内容需显式 --rev 建 r2，绝不覆写 r1
│           ├── brief.md            # 门铃指向的主入口（首行带 ORIGIN 信任头）
│           ├── context.txt         # 可选：多份散文本合并包（已剥离本机绝对路径）
│           ├── attachments/        # 可选：图片/PDF 等少量二进制附件
│           └── manifest.json       # 最后原子写入：出现即代表任务包完整（schema_version=1）
├── outbox/                         # 可选：远端 AI 回传目录（若授予云盘写权限）
├── archive/
│   └── YYYY-MM/
│       └── <task_id>/              # 收货/过期后整目录原子移入，零孤儿文件
└── _index.md                       # 仅在状态变更时在锁内重生成的活跃一览表
```

- **单入口自动分流**：标准文档/代码/少量附件自动走 `drive` 通道；大视频或超限包自动降级到 `manual_inbox_root/<task_id>/rN/`，但**共用同一套 `task_id`、台账与收货归档流**。
- **隐私硬闸**：内置敏感文件黑名单（`.env`、`*.key`、`*.pem`、`*secret*`、`*token*`、`*password*` 等），缺文件与超限默认前置拒包返回非 0，合并文本不写入本机盘符绝对路径。

---

## 三、六阶段生命周期与四态回执映射

```text
draft → staged → ready_to_bell → belled (queued) → acked (consumed) → archived
                        │              ├─→ send_refused (refused)
                        │              └─→ send_unknown (unknown，停重发先查证)
                        └─→ sync_failed (refused)
```

| 关键机制 | 实现文件 | 保护目标 |
| :--- | :--- | :--- |
| 跨进程独占锁 (`file_lock`) | `tools/remote_bridge.py` | 保护 60 秒最小间隔、5h/日预算计数、WAL 与 `_index.md` 重写 |
| 先写意图（WAL `send_intents.jsonl`） | `tools/remote_bridge.py` | 进程崩溃后可追溯发信意图，避免静默丢单或误重发 |
| Pre-DATA vs Post-DATA 安全闸 | `tools/smtp_bell.py` | 仅在 SMTP `DATA` 提交前允许切端口/SOCKS5 代理重试；`DATA` 提交后超时一律标 `unknown` 并停重发 |
| 精确 `Message-ID` IMAP 回查 | `tools/smtp_bell.py` | 严格按 `HEADER Message-ID` 匹配，杜绝同标题旧信造成假绿 |
| `ORIGIN` 信任头 | `tools/origin_envelope.py` | `brief.md` 与门铃正文首行统一标注同僚身份，明确不等于用户本人对不可逆操作的批准 |

---

## 四、配置与凭据隔离

1. 复制 `templates/remote-bridge.example.json` 到你的工作目录并填写本地云盘同步目录与状态目录。
2. SMTP/IMAP 凭据严禁写入仓库或配置模板，统一放在库外凭据目录（`paths.secrets_dir()`）或通过环境变量传入：
   - `REMOTE_BRIDGE_EMAIL` / `REMOTE_BRIDGE_PASSWORD`
   - `REMOTE_BRIDGE_SMTP_HOST` / `REMOTE_BRIDGE_IMAP_HOST`
   - `REMOTE_BRIDGE_PROXY`（可选，`socks5://host:port`）

---

## 五、反向唤醒与扩展

- **反向唤醒与 `_direct/` 主动弹卡**：派单时传入 `--origin-addr`（如 `codex|local|<threadId>` 或 `antigravity|antigravity|<convId>`；默认开启 `auto_wake`，可用 `--no-auto-wake` 关闭），配合 [云盘反向唤醒与三端主动弹卡](remote-doorbell.md)（`tools/remote_doorbell.py`）即可在远端写回 `outbox/` 后自动回叫原窗口或弹卡选窗。
- 本模块内置纯本地镜像存储、可注入的 `SyncVerifier`（默认 `WaitHintVerifier` 明确标 `verified_remote: false`，可替换为云盘 API 校验器）和可注入的 `BellProvider`，零网络、零宿主状态即可跑通全量测试：

```bash
python run_tests.py
```
