# 只读知识包生成器（`tools/context_pack.py`）

> 为云端/网页端 AI 构建受控、脱敏、确定性的只读共享上下文库（`AI-Brain`），让远端 AI 随时了解角色分工、当前技术框架、关键里程碑与近期变更，同时绝不把原始聊天流水、个人档案或凭据搬上云盘。

---

## 一、定位与目录结构

- **`AI-Brain/` 永远只读**（由本地单向静默同步，不发门铃、不消耗远端调用额度），与动态流转区 `AI-Handoff/` 物理隔离。
- 固定产出 **5 份精简 Markdown ＋ 1 份版本化根 `manifest.json`**，总大小默认硬控 **≤ 35,000 UTF-8 字节**（含标题、LF 换行与清单）：

| 文件 | 默认上限（字节） | 用途 |
| :--- | ---: | :--- |
| `README.md` | 3,000 | 导航、新鲜度 `as_of` 与 48 小时过期提醒、角色摘要 |
| `framework.md` | 6,000 | 当前技术框架与活跃项目一览 |
| `skills.md` | 5,000 | 能力索引、常用流程、按需索取本地上下文协议 |
| `timeline.md` | 15,000 | 永久关键里程碑（≤ 15 条、≤ 3,000 字节）＋ 近 90 天事件索引（≤ 12,000 字节） |
| `recent.md` | 4,000 | 近 14 天重要变更 |
| `manifest.json` | 2,000 | `schema_version`、`pack_id`、`policy_version`、`as_of`、版本目录指针与逐文件 `bytes/sha256` |

---

## 二、三层安全与确定性防线

1. **默认拒绝的源路径准入闸**：
   - 只接受配置中显式列出的具体相对文件（`.md` / `.json`，严格 UTF-8 无 NUL 字节）；
   - 严禁整目录、通配符、绝对路径、`..`、UNC/设备路径、符号链接/联接点、出根路径，以及 `.git` / `00-config` / `_state` / `_local` / `secrets` / `.env` / 密钥与备份文件。
2. **双视图脱敏扫描（原文 ＋ 规范化视图）**：
   - 规范化视图执行 `NFKC` ＋ 剔除零宽格式字符（Unicode `Cf`）＋ 有界 HTML 实体解码 ＋ 有界 URL 百分号解码，覆盖完整选中记录、提取字段、渲染终稿与 `manifest.json`。
   - **硬阻断（整批拒发，保留上一代已验证包，且告警严禁打印命中原值）**：凭据键值、Authorization/Cookie/私钥头、已知密钥前缀与 JWT、带凭据 URL、手机号、18 位含日期与校验位验证的身份证号、敏感隐私语义字段。
   - **安全占位替换**：普通技术邮箱 → `[邮箱]`，本机 IP/localhost → `[本机地址]`，本地盘符/UNC/`file://`/`~/` 路径 → `[本机路径]`。
3. **同步目录外构建 ＋ 版本化原子切换**：
   - 始终在临时目录构建与终扫，通过后写入 `versions/<pack_id>/` 并逐文件复核 `sha256`，最后才原子切换根 `manifest.json`；任何环节失败绝不污染上一代可用包。
   - 每次从批准源头按显式 `as_of` 确定性重算窗口（90 天含基准日及前 89 天，14 天含基准日及前 13 天），相同输入产出逐字节相同的 UTF-8/LF 文件。

---

## 三、CLI 用法

```bash
# 零写入预演校验
python tools/context_pack.py dry-run --config templates/context-pack.example.json --as-of 2026-12-01

# 构建并版本化发布
python tools/context_pack.py build --config templates/context-pack.example.json --as-of 2026-12-01

# 校验已发布的知识包目录
python tools/context_pack.py validate --output-root ./cloud_mirror/AI-Brain
```
