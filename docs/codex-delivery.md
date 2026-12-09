# Codex 投递方式

`tools/send_codex.py` 选择目标并把它交给 `tools/reach_gpt.py` 复验。先运行 `python tools/reach_gpt.py --list` 查看本机候选，或者按 [卡片说明](setup-card-service.md) 启动本机选窗服务。

- `--ask` 由用户在卡片上选。`--thread <会话号> --confirmed` 用于用户已点名的窗口。
- 有来件回程地址时用 `--reply-to "codex|local|<会话号>"` 原址回复。
- `--mode queue` 交给 Codex 队列消费。上一轮中断时会拒绝继续入队。已有待处理项时先等对方处理。
- `--mode sync` 通过 Codex CLI 同步续跑。窗口忙时先等待。遇到已有写者冲突，保留原回执供核对。
- `--dry-run` 复验并预览正文。`--file <文件>` 可读取 UTF-8 长文。

真实投递需要支持相应命令的 Codex CLI。工具优先读取 `KIT_CODEX_BIN`，其次从 PATH 或 Windows 桌面安装定位。只有本机可核实的窗口能用此桥接方式。具体的目标检查与回执见 [投递闸覆盖范围](gate-coverage.md)。

## Windows 不同 UAC 环境下的三条投递路径

本协作包默认保留当前通用的活窗桥接主路，同时针对 Windows 两种不同的 UAC（用户账户控制）环境说明两条备选路径：

1. **当前默认主路（本包内置）**：通过 `send_codex.py` / `reach_gpt.py` / `codex_draft.py` 走统一选窗、队列/同步模式与投后证据核验，开箱即用。
2. **备选路径 A（Windows 开启 UAC 的标准环境）**：在默认开启 UAC 的常规桌面权限（Medium 完整性）下，系统原生支持直接通过 `codex://` 协议唤醒并接管对应窗口，无需额外降权处理。
3. **备选路径 B（Windows 关闭 UAC / 默认管理员环境）**：部分用户习惯关闭系统 UAC（`EnableLUA=0`），此时普通脚本启动 `codex://` 协议可能以高完整性（High）拉起进程，导致与 MSIX 桌面端实例权限错配或窗口异常。此类特殊环境可采用“受限令牌降权（补齐当前用户默认 DACL + 显式 Medium 完整性 `S-1-16-8192`）直连启动 MSIX 包内桌面端可执行文件”的备选方案；该方案仅面向关闭 UAC 的特殊本机环境，不作为正常开启 UAC 用户的主推路径。
