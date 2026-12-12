# Multi-AI Web Bridge（MV3 浏览器扩展）

配套本仓库 `tools/browser_bridge_server.py` 与 `tools/browser_bridge_cli.py`，用于把本机 AI 队列消息实时投递到浏览器中的云端网页 AI（当前默认适配 Gemini 网页端）。**单桌面后台已实测跑通**（单独开一个不最小化的独立 Chrome/Edge 窗口放在后台或 `Win+Tab` 虚拟桌面，加防遮挡启动参数与永不休眠白名单即可）；Windows 第二交互桌面仅作为进阶可选的隔离方案。

## 安装与使用

1. 启动本机队列服务（仅监听 `127.0.0.1`，强令牌默认强制校验）：
   ```bash
   python tools/browser_bridge_server.py --host 127.0.0.1 --port 8796 --token <你的随机高熵口令>
   ```
2. 在独立浏览器窗口（Chrome / Edge，推荐单独用户配置文件，**勿最小化到任务栏**；建议给快捷方式加上 `--disable-backgrounding-occluded-windows --disable-renderer-backgrounding` 启动参数，并将 `gemini.google.com` 加入浏览器「永不休眠 / 始终保持活动状态」白名单，可放后台被遮挡或放入 `Win+Tab` 第二虚拟桌面）打开 `chrome://extensions`（或 `edge://extensions`）→ 开启「开发人员模式」→ 点击「加载解压缩的扩展」→ 选择本目录 `extensions/web-ai-bridge/`，并在扩展弹窗填入相同的端口与令牌。
3. 在浏览器中登录目标云端网页 AI，并保持至少一个标签页打开。
4. 验证连通性与扩展在线状态（携带 `--bridge-token`）：
   ```bash
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --health
   ```
5. **查找现有对话 / 查询永久链接库 / 按标题续聊（推荐，防误建新对话）**：
   ```bash
   # 只读列出当前已开 Gemini 标签页 + 侧边栏云端最近对话，并自动汇总进本地永久链接库 catalog.json
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --tabs

   # 查询本地永久对话链接库（含已留档 / 未留档状态）
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --catalog

   # 按标题模糊定位唯一对话（不带正文则只查不发；0 命中或 >=2 命中均非零退出，绝不猜、绝不新建）
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --title "架构讨论"
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --title "架构讨论" --text "补充一条问题" --wait 25
   ```
6. **显式确认新建对话并自动绑定 `task_id`**（必须同时带 `--new --allow-new`，防止回信场景误开新对话）：
   ```bash
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --new --allow-new --task-id DEMO-01 --text "你好，请回复 OK" --wait 25
   ```
   若需在新建对话时自动切换模式、指定模型并挂载自定义 MCP 芯片，可在 `_state/browser-bridge.json`（参考 `templates/browser-bridge.example.json`）或 CLI 参数中配置 `--mode`、`--model`、`--mention-prefix`、`--mention-query`、`--mention-match`。
7. **只读拉取对话尾部 & 后台非打扰按需/批量 1:1 留档**：
   ```bash
   # 只读抓取指定对话最后几轮（停在 /app 首页且未指定 URL 时明确报 no_target_conversation）
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --read --title "架构讨论" --turns 4

   # 单条按需后台留档（如未打开则在后台非激活标签页打开、温和上滚补齐早轮、1:1 落盘 .md 后自动关闭，不抢焦点）
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --archive --title "架构讨论"

   # 安全批量补档（先刷链接库，检测流式输出/授权卡自动避让，默认每次最多补 5 条、间隔 3.5 秒）
   python tools/browser_bridge_cli.py --bridge-token <你的随机高熵口令> --archive-missing --limit 5
   ```

> **实测避坑提醒**：
> - **窗口遮挡可通、最小化不可通**：窗口被其他软件遮挡（未最小化＋启用防遮挡参数）或放在 `Win+Tab` 虚拟桌面时，后台发消息与后台开新对话均可正常跑通；**最小化到任务栏**会导致 Chromium 停止页面渲染与提交。
> - **长正文建议落盘传路径**：Gemini 网页端输入框基于单行富文本容器（Quill），带多行换行的超长正文容易在粘贴/插入时只保留首行；建议短指令按单行投递，长正文先写到本地文件，再把文件路径发给云端 AI 通过 Super-MCP 读取。

## 核心防误发设计

- **拒绝盲投与防误建新对话双层护栏**：既没传 `--url`/`--title`、又没命中已绑定的 `--task-id`、也没显式确认 `--new --allow-new` 时，CLI 与服务端双层拦截（返回 `target_required` 或 `new_chat_confirmation_required`）；`--new` 与 `--url`、`--title` 或已绑定过网址的 `--task-id` 互斥（直接报 `conflicting_target` / `task_already_bound`），杜绝回信时误开新对话。
- **永久对话链接库与跨标签/侧边栏双源发现**：Gemini 的 `/app/<conv_id>` 与对话永久绑定；扩展自动静默抓取当前标签页与左侧边栏云端最近对话列表，经强制鉴权端点 `POST /catalog` 增量持久化至 `catalog.json`（保留改名历史 `title_history`、过滤账号头像等噪声标题，并与 1:1 留档状态实时联动）。哪怕对话最初是在其他浏览器/设备新建的，只要登录同一账号，本机 `--tabs` / `--title` 均可无网址精准找回。
- **向上语义作用域**：所有按钮均从输入框 `.ql-editor` 向上回溯至 `input-area-v2` / `main` 查找，不依赖脆性像素坐标过滤。
- **不达标即中止**：若要求了模式、模型或 MCP 芯片挂载，任一环节未在 DOM 中确认为激活态即刻清空并中止，绝不静默降级发送。
- **1:1 实时对话留档与只读排障遥测**：扩展打开 Gemini 会话即自动监听并防抖同步到本机 `POST /transcript`（强制校验 `X-Bridge-Token`，不受旧版免令牌参数豁免），生成独占会话文件名的可读 `.md`、追加式 `raw/<conv_id>.jsonl` 与全局实时排障面板 `live_state.json`（含当前模型、生成状态、待处理授权卡只读状态、错误提示条与输入框草稿）；支持虚拟滚动防丢老轮与向上滚动反向补录，可用 `browser_bridge_cli.py --live-state` / `--list-transcripts` 一行查询。
- **工具授权保持人工确认**：公开版扩展不替人类自动点击任何网页 MCP 授权确认按钮；如页面弹出授权卡，会在 `live_state.json` 与 `.md` 中只读标记，便于同僚排查与人工确认。关于「网页端 MCP 偶发重复弹授权卡」的协议层根治方案与个人私有环境下的受控排坑思路，详见 [云端网页 AI 实时打通全案 · 第四节](../../docs/cloud-ai-realtime-bridge.md#四踩坑复盘与进阶思路网页端-mcp-反复弹要允许使用工具吗怎么破)。
- **远程热重载**：改完扩展代码后可执行 `python tools/browser_bridge_cli.py --reload-ext` 远程重载，无需手动切去刷新。
