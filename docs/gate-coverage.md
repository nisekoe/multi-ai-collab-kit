# 投递闸覆盖范围

| 入口 | 实际检查 |
| --- | --- |
| `tools/send_codex.py` | 核对手动确认、选窗卡片、任务选择或来件回程地址。保存任务选择之后，复用时检查同工作区有无新候选；新建窗口默认走 `codex_direct.py` 一键直投，仅创建前环境失败回退草稿。 |
| `tools/codex_direct.py` | 一键新建持久对话并直投首条：发前原子占位防重投、固定 `attemptId`（不符即失效占位行）、受保护目录拦截、rollout 原文＋回复双证与桌面同 ID 激活确证。 |
| `tools/reach_gpt.py` | 真投由统一入口调用，默认 `--mode queue` 非阻塞插入式追加并唤醒现存活桌面实例。按完整地址复验归档、云端、受保护目录、工作区漂移，检查上一轮状态和已有排队。 |
| `tools/picker.py` | 命令行显示候选与卡片预览。程序的 Codex 提交流程经统一入口复验。 |
| `tools/antigravity_adapter.py` | 预演和真投均查绑定、身份及工作区，检查信封收件地址；摘要列表漏项（如刚建的 0 步新窗）时按单窗详情补齐再过同一套归档/保护/确认闸。可用 `ANTIGRAVITY_BINDING` 指定此前选中的窗口。 |
| `tools/reach_dsh.py` | 按身份解析并复验选定目标。Harbor 插件执行自己的目标复验。 |

Codex 的 `--confirmed` 表示用户确认了收件窗口。运行 `--dry-run` 会检查目标并显示正文预览。发送、接收日志和机器回执都可用测试夹具单独验证。

## 验收

```bash
python run_tests.py
python tests/test_delivery_entry.py
```

真实 Codex 预演先运行 `python tools/reach_gpt.py --list` 找到目标。用户明确选中后执行以下命令。

```bash
python tools/send_codex.py --thread "<会话号>" --confirmed --text "预演正文" --dry-run
```

要让用户在网页或桌面卡片上选，在另一个终端运行 `python tools/card_service.py`，随后运行 `python tools/send_codex.py --ask --text "预演正文" --dry-run`。

有来件回程地址时，将其整个传给 `--reply-to "codex|local|<会话号>"`。发件地址可以由宿主会话环境提供，也可以用 `--from-addr` 或 `KIT_FROM_ADDR` 指定。

## 回执

- `refused` 有明确拒绝证据。
- `queued` 已有受理证据，仍未核对到正文进入会话。
- `consumed` 已在目标会话里核对到本次正文，回复可能仍在生成。
- `unknown` 超时或缺少证据。机器结果写 `status: null` 和 `resultKnown: false`。

可用 `DELIVERY_HISTORY` 指定记录路径。Codex 的 `--result-file` 还会输出本次机器结果。遇到 `queued` 或 `unknown` 时，先核对原窗口记录再决定是否重试。

## 三端插入式对话语义边界

不同宿主平台对“向正在运行或空闲的会话插话”的原生能力不同，本协作包按平台真实语义如实适配：

- **DSH（Harbor）**：`tools/reach_dsh.py` 默认 `--mode steer`，港湾插件 `plugins/dsh-plugin-harbor/lib/index.js` 原样透传 `steer` 给 `sessionController.prompt()`，且冷唤醒（`resolveAgent`）仅在 `!checked.live` 时触发。
- **Codex**：无运行中直接中途插话接口，`tools/reach_gpt.py` 默认 `--mode queue`（非阻塞队列追加＋`codex://threads/<id>` 唤醒现存活桌面端）作为插入等价方案；需要同步阻塞续跑时显式传 `--mode sync`。
- **Antigravity**：原生直连默认可向 `RUNNING` / 刚有输入的忙窗插入投递（服务端本身支持并发；`allow_running`/`force_busy` 默认放行、不阻断）。若观察窗内尚未落出 `USER_INPUT` 步，回执记 `queued`（`accepted=True, landed=False`），**勿自动重投/双发**，请只读查本地轨迹 `get_steps_tail` 确认。显式传 `allow_running=False`/`force_busy=False` 仍按旧严格模式拒收（退出码 `7`）。

## Antigravity 退出码与已知边界

- **`8`（`EXIT_MODEL_RESOLVE_FAIL`）**：空窗（`stepCount=0`）未显式指定 `model` 且向 Antigravity `GetCascadeModelConfigData` 解析默认模型失败；消息**未投出**（`0` 次 `post_message`），回执置 `status="refused"`、`verified=False`，严禁静默降级为不传 `model` 重投。
- **`9`（`EXIT_AGENT_ERROR`）**：消息进入目标会话后，本轮新增步（`abs_idx >= pre_step`）出现 `CORTEX_STEP_TYPE_ERROR_MESSAGE`；回执强制置 `verified=False`、`status="refused"` 并带出 `error_step_index` 与 `shortError` 原文，防止只见 `USER_INPUT` 就判绿。
- **发现源**：同时扫描 `daemon/hub_*.json`（Antigravity v2.39 起）与 `ls_*.json`（旧版），按 `pid` 取最新注册去重，坏 JSON 跳过；避免新版被判 `degraded`/`antigravity_unhealthy`。
- **已知边界**：
  1. **非法自定义模型名**：若调用方显式传入不存在的模型名，宿主可能静默接受而不产生 `ERROR_MESSAGE`；本机制解决的是「空窗缺模型报错」与「后台显式报错步防假绿」，不负责校验任意自定义模型名是否合法。
  2. **`tail=24` 步窗假设**：`_inspect_delivery_steps` 默认扫描末尾 `24` 步；若极端单轮工具调用超多导致错误步被顶出尾部，需按需调大 `tail`。
