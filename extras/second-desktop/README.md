# Windows 第二交互前台桌面配置指引（进阶可选｜面向用户与 AI 助手）

> **先读这条（普通用户可直接跳过）**：
> - **单桌面后台已实测跑通**：使用本仓浏览器桥接扩展（`extensions/web-ai-bridge/`）接入网页版 Gemini 时，**无需安装第二桌面**——只需在主桌面单独开一个浏览器窗口放后台（不最小化，并将 `gemini.google.com` 加入浏览器「永不休眠 / 始终保持活动状态」白名单），后台发消息与后台新建对话窗口均可正常跑通。
> - 本目录的「第二桌面」**仅作为进阶可选方案**，适合有重度环境隔离需求、希望彻底隔离私人窗口与自启软件、或后续计划探索桌面级自动化的进阶用户。

> **定位与合规声明**：
> - 本目录只包含**纯文本、透明可读的 MIT 开源辅助脚本与指引**（基于标准 Windows 本地用户、系统自带 DISM 组策略组件与标准 RDP 配置），**绝不内置或重分发任何第三方二进制文件**。
> - 若你的 Windows 桌面版需要同时开启第二个本地 RDP 会话，文末提供了上游开源仓库与官方文档导航，由你（或你的 AI 助手协助阅读上游说明后）自行评估许可条款并从上游直接获取与配置。

---

## 一、为什么要建“第二桌面”？（先让 AI 读懂全局原理）

当你使用本仓库的浏览器桥接扩展（`extensions/web-ai-bridge/`）自动驱动网页端云 AI（如 Gemini）时，如果直接开在主桌面：
- 扩展切标签页、点击按钮、输入内容会与你争抢鼠标和键盘焦点；
- 主桌面大量自启软件和私人窗口也容易互相干扰。

实测对比后不推荐 Windows 原生 Child Session（会复用主账户并拉起主桌面全套自启软件，隔离不彻底），推荐采用：
**独立纯净本地账户 ＋ 本机回环 `127.0.0.2` RDP 会话**。

> **核心底层原理（Windows `127.0.0.1` 跨会话共享）**：
> 在 Windows 上，**本机回环网络 `127.0.0.1` 在同一台机器的不同本地 RDP 用户会话之间是互通的**。
> 因此主桌面运行 `tools/browser_bridge_server.py`（强制仅监听 `127.0.0.1:8796`，零局域网/公网暴露，且默认强制校验 `X-Bridge-Token`），第二桌面里的 Edge/Chrome 浏览器扩展直接轮询 `http://127.0.0.1:8796/poll`——两个桌面画面、剪贴板与焦点完全独立，却能秒级实时收发消息。

---

## 二、标准配置流程（AI 可照单一步步带用户跑通）

### 第 1 步：只读体检（先摸底，不改系统）

以普通或管理员权限打开 PowerShell，进入 `extras/second-desktop/` 运行：

```powershell
.\setup_second_desktop.ps1 -CheckOnly
```

脚本会只读输出：
- 当前 Windows 版本（专业版 / 企业版 / 家庭版）与版本号；
- 当前系统 `termsrv.dll` 精确版本号（供后续在上游仓库核对兼容性）；
- 本地组策略编辑器 `gpedit.msc` 是否已安装（家庭版通常默认未安装）；
- 远程桌面开关（`fDenyTSConnections`）与会话策略状态。

### 第 2 步：创建独立本地账户与开启远程桌面策略（含 Windows 家庭版完整方案）

以**管理员身份**打开 PowerShell，强烈建议先加 `-DryRun` 干跑预览将要执行的每一步：

```powershell
# 1. 干跑预览（零修改）
.\setup_second_desktop.ps1 -Username "ai_desk" -ConfigurePolicies -GenerateRdp ".\second_desktop.rdp" -DryRun

# 2. 正式执行（交互输入新账户密码，不会明文写进脚本）
#    - Windows 专业版 / 企业版：
.\setup_second_desktop.ps1 -Username "ai_desk" -ConfigurePolicies -SaveCredential -GenerateRdp ".\second_desktop.rdp"

#    - Windows 家庭版（额外加上 -InstallHomeGpedit，调用系统自带 DISM 包启用本地组策略）：
.\setup_second_desktop.ps1 -Username "ai_desk" -InstallHomeGpedit -ConfigurePolicies -SaveCredential -GenerateRdp ".\second_desktop.rdp"
```

**Windows 家庭版与组策略人工核对指引（供 AI 指导家庭版用户排查）**：
> **微软官方远程桌面主机支持范围说明**：根据 [Microsoft 官方远程桌面文档](https://learn.microsoft.com/en-us/windows-server/remote/remote-desktop-services/remotepc/remote-desktop-allow-access)，**Windows 10/11 家庭版官方仅支持作为远程桌面客户端（连出），并不自带远程桌面主机（Remote Desktop Host，被连入）功能**，官方仅专业版 / 企业版 / 教育版内置远程桌面主机。因此家庭版用户即使通过下方步骤补齐了 `gpedit.msc`，仍需评估升级系统版本或结合第 3 步上游开源方案了解本地会话接入边界。

1. 家庭版用户默认缺少 `gpedit.msc`，`-InstallHomeGpedit` 会自动扫描系统自带目录 `%SystemRoot%\servicing\Packages\` 下的 `Microsoft-Windows-GroupPolicy-Client*.mum` 并通过微软官方 `dism.exe` 离线启用，**无需下载第三方不明脚本**。
2. 启用后可按 `Win + R` 运行 `gpedit.msc`，在以下路径核对三项标准远程桌面策略：
   `计算机配置 → 管理模板 → Windows 组件 → 远程桌面服务 → 远程桌面会话主机 → 连接`
   - **允许用户通过使用远程桌面服务进行远程连接**：`已启用`
   - **限制连接的数量**：`已启用`（例如 `999999`）
   - **将远程桌面服务用户限制到单独的远程桌面服务会话**：`已禁用`
3. 核对子账户权限：确保新建账户已加入本机 `Remote Desktop Users` 组（脚本已自动处理；不需要把子账户加入 `Administrators` 也能正常挂浏览器，按最小权限原则保持普通用户即可）。
4. **可选美化（仅标准文档指路）**：默认创建的账户在开机登录界面可见、不影响任何功能。若用户希望在开机欢迎界面隐藏该辅助子账户（仍可通过 `127.0.0.2` RDP 登录），可由 AI 查阅 Windows 标准管理文档中的 `Winlogon\SpecialAccounts\UserList` 注册表机制按需配置；回滚删除对应键值即可恢复显示。

### 第 3 步：多会话并发支持（上游开源来源导航）

Windows Server / 企业多会话环境原生支持多用户并发连接；普通 Windows 10/11 专业版或家庭版默认限制同一时刻只能存在 1 个交互式桌面会话（本机连 `127.0.0.2` 属于第 2 个并发会话）。

若你需要在个人实验/隔离测试环境启用本地多会话并发，请**直接前往以下上游开源仓库阅读官方说明与许可条款**，不要使用来路不明的二次打包程序；你的 AI 助手可根据第 1 步体检得到的 Windows / `termsrv.dll` 版本号，对照上游文档协助核验与排障：

| 需求 | 上游开源仓库 | 用途说明（供 AI 导航） |
| :--- | :--- | :--- |
| **多会话并发工具（中文友好）** | [anhkgg/SuperRDP](https://github.com/anhkgg/SuperRDP) | 提供多会话并发支持与中文使用说明（见仓库内 `superrdp2_help_cn.md`），含状态检查与界面卸载恢复 |
| **经典 RDP Wrapper 原版** | [stascorp/rdpwrap](https://github.com/stascorp/rdpwrap) | 社区经典多会话封装项目，文档详述并发状态诊断（如 `RDPCheck` / 监听与支持状态核对） |
| **Windows 更新后的最新社区配置表** | [sebaxakerhtc/rdpwrap.ini](https://github.com/sebaxakerhtc/rdpwrap.ini) | 当 Windows 累积更新替换 `termsrv.dll` 导致旧配置显示不支持时，可对照此社区仓库查询对应版本号（含 Win11 24H2/25H2） |
| **新版本自动分析工具** | [llccd/RDPWrapOffsetFinder](https://github.com/llccd/RDPWrapOffsetFinder) | 若最新系统补丁尚未被社区表收录，可阅读该仓库说明了解如何结合微软官方调试符号（PDB）生成对应版本条目 |

> **AI 排障速查提示**：
> - 若安全软件误报隔离上游组件，需由用户本人确认文件来源（校验上游 Release 哈希）后再自行决定是否放行；
> - 若某次 Windows 月度更新后第二桌面突然连不上，先跑 `.\setup_second_desktop.ps1 -CheckOnly` 看 `termsrv.dll` 版本号是否变化，再到上面社区仓库核对新版本支持状态；
> - 如需彻底卸载并恢复原版系统状态，统一按所用上游仓库提供的官方卸载方式执行并重启，再配合本目录 `.\cleanup_second_desktop.ps1 -Username "ai_desk"` 清理 RDP 凭据（预览后加 `-ConfirmExecute` 生效）。

---

## 三、连接第二桌面、加载扩展与高频避坑（必读）

完成上述准备后，按下面 4 步即可跑通全链路：

1. **连入第二桌面**：双击第 2 步生成的 `second_desktop.rdp`（连向 `127.0.0.2`，已开启 `smart sizing:i:1` 自适应缩放、双向剪贴板和静音）。
2. **严禁最小化 RDP 窗口（高频坑）**：
   - 把 RDP 窗口最小化后，Windows 会暂停该会话的桌面渲染，导致浏览器扩展操作 DOM 卡住。
   - **正确做法**：按 **`Win + Tab`** 建一个独立的 Windows 虚拟桌面，把 RDP 窗口全屏或常规大小放在那个虚拟桌面里（切换回主虚拟桌面后它仍在后台持续渲染），或者利用 `smart sizing` 缩成小窗压在其他窗口后方。
3. **跨账户共享主桌面代理（高频坑）**：
   - 第二账户无需再装一套代理客户端，直接在第二桌面的「设置 → 网络和 Internet → 代理」填写主桌面代理地址（例如 `127.0.0.1:<代理端口>`）。
   - **必须做好三项排除**，否则扩展访问本地队列 `http://127.0.0.1:8796` 会被代理劫持报错：
     1. 排除列表填入 **`localhost;127.*`**；
     2. 勾选 **「请勿将代理服务器用于本地（Intranet）地址」**；
     3. **关闭 PAC 自动配置脚本**。
4. **扩展目录权限与令牌配置（高频坑）**：
   - **目录权限**：把 `extensions/web-ai-bridge/` 放在公共盘目录（不要放在主账户私有的 `C:\Users\<主账户>\` 下），或用 `icacls "<扩展目录>" /grant "<子账户>:(OI)(CI)RX" /T` 授予子账户只读权限，否则第二桌面的浏览器无法加载未打包扩展。
   - **桥接令牌**：主桌面启动 `tools/browser_bridge_server.py` 时需配置非空 `bridge_token`（或环境变量 `BROWSER_BRIDGE_TOKEN`），并在第二桌面扩展弹窗（Popup）填入完全一致的 `X-Bridge-Token`；填完后点刷新看到绿灯即打通。

---

## 四、可选进阶：Sunshine ＋ Moonlight 高刷串流（120~150 FPS）

日常挂网页 AI 扩展、读写文档用原生 RDP（60 FPS 无损清晰文字、原生双向剪贴板）已经完全足够。如果后续你还想把第二桌面用于高刷预览或 3D 渲染，可叠加便携版串流：

- **上游仓库**：
  - 服务端 **Sunshine**：[LizardByte/Sunshine](https://github.com/LizardByte/Sunshine)
  - 客户端 **Moonlight**：[moonlight-stream/moonlight-qt](https://github.com/moonlight-stream/moonlight-qt)
- **本目录附带模板**：`sunshine.conf.example`、`start_sunshine.ps1`、`register_sunshine_task.ps1`。
- **实测 4 个避坑点**：
  1. **避免中文用户目录**：新建第二账户务必用纯英文名，否则 Sunshine 配置与日志路径容易乱码异常；
  2. **先启用高刷 GPU 策略**：运行 `setup_second_desktop.ps1` 时可追加 `-EnableHighRefreshGpu`（写入标准 RDP GPU 优先与 DWM 帧间隔项）；
  3. **按需配置虚拟显示器 / 显卡编码器**：无物理接显示器时结合虚拟屏驱动，并在 `sunshine.conf` 指定硬件编码器；
  4. **按子账户注册登录自启**：用 `register_sunshine_task.ps1` 仅在第二账户登录后拉起守护进程，避免抢占主桌面端口。
