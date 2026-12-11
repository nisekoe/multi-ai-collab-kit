#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新平台 / 新 AI 角色标准纳入脚手架。

一条命令完成新成员入队的四件标准动作：
1. 创建独立平行工作区 roles/<agent>/workspace/{notes,review,draft,outbox_msgs}/；
2. 生成带 PROTECTED 身份保护段与 MAR 规则注入槽的角色卡 roles/<agent>/profile.md；
3. 生成首次握手验收清单 roles/<agent>/HANDSHAKE_CHECKLIST.md；
4. 若工作根已初始化 mar/local/hosts.json，自动登记该角色的 card / targets / inbox 与 patchable（不覆盖已有自定义项）。

用法：
    python tools/onboard_platform.py --root ./my-hub --agent web_reviewer --platform web-ai
    python tools/onboard_platform.py --root ./my-hub --agent cli_coder --platform codex --display-name "CLI 编码助手" --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import mar_core  # noqa: E402
import paths  # noqa: E402
import safe_write  # noqa: E402

VALID_AGENT_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
PLATFORMS = ("dsh", "codex", "antigravity", "web-ai", "custom")
WORKSPACE_SUBDIRS = ("notes", "review", "draft", "outbox_msgs")

PLATFORM_HINTS = {
    "dsh": {
        "channel": "DSH Harbor HTTP（reach_dsh.py / collab_send.py --to dsh）",
        "fallback": "Harbor 不可达时降级 dsh://open 前台唤起",
        "rule_slot": "profile.md 或 DSH 工作区 AGENTS.md",
    },
    "codex": {
        "channel": "Codex 新建直投（codex_direct.py）＋ 续聊队列（reach_gpt.py --mode queue）",
        "fallback": "创建前环境失败回退 codex_draft.py 前台草稿；桌面端未开时可用 --mode sync",
        "rule_slot": "项目根 AGENTS.md ＋ profile.md",
    },
    "antigravity": {
        "channel": "纯 Python 本机 LS 直连（antigravity_adapter.py / collab_send.py --to antigravity）",
        "fallback": "选窗歧义或新建窗时走 ask_card.py 桌面小卡片确认",
        "rule_slot": "全局规则目录或工作区 AGENTS.md ＋ profile.md",
    },
    "web-ai": {
        "channel": "本地 Super-MCP（读/写/查）＋ 浏览器桥接扩展（实时投递与新窗绑定）",
        "fallback": "异步云盘＋邮件门铃（remote_bridge.py / remote_doorbell.py）或只读知识包（context_pack.py）",
        "rule_slot": "roles/<agent>/MAR_PROMPT.md（供 MCP 启动时实时读取）＋ profile.md",
    },
    "custom": {
        "channel": "通过 collab_send.py 或自定义适配器接入，统一遵守 ORIGIN 信任头与证据回执",
        "fallback": "手工/只读知识包 context_pack.py 保底交接",
        "rule_slot": "profile.md ＋ 自定义注入目标文件",
    },
}


def _resolve_hub_root(cli_root: str | None) -> Path:
    if cli_root:
        candidate = Path(cli_root).expanduser().resolve()
        root, _, _ = paths.resolve_root(cli_root=str(candidate), for_write=True)
        return root
    root, _, _ = paths.resolve_root(for_write=True)
    return root


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _update_hosts_locked(hosts_path: Path, agent_id: str, profile_path: Path, inbox_path: Path, targets: list[str]) -> None:
    lock_path = hosts_path.parent / ".hosts.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    locked = False
    deadline = time.monotonic() + 10.0
    try:
        while True:
            try:
                if mar_core._acquire_file_lock(fd):
                    locked = True
                    break
            except PermissionError:
                pass
            if time.monotonic() >= deadline:
                raise OSError(f"等待 hosts.json 写锁超时：{lock_path}")
            time.sleep(0.05)

        hosts_data = json.loads(hosts_path.read_text(encoding="utf-8"))
        agents_map = hosts_data.setdefault("agents", {})
        entry = agents_map.get(agent_id)
        if not isinstance(entry, dict):
            entry = {
                "card": str(profile_path),
                "include_card": False,
                "targets": list(targets),
                "inbox": str(inbox_path),
            }
            agents_map[agent_id] = entry
        else:
            existing_targets = list(entry.get("targets") or [])
            for t in targets:
                if t not in existing_targets:
                    existing_targets.append(t)
            entry["targets"] = existing_targets
            entry.setdefault("card", str(profile_path))
            entry.setdefault("inbox", str(inbox_path))

        patchable = list(hosts_data.get("patchable") or [])
        if str(profile_path) not in patchable:
            patchable.append(str(profile_path))
        hosts_data["patchable"] = patchable

        live_targets = list(hosts_data.get("live_targets") or [])
        for t in targets:
            if t not in live_targets:
                live_targets.append(t)
        hosts_data["live_targets"] = live_targets

        safe_write.write_text(
            str(hosts_path),
            json.dumps(hosts_data, ensure_ascii=False, indent=2) + "\n",
        )
    finally:
        if locked:
            mar_core._release_file_lock(fd)
        try:
            os.close(fd)
        except OSError:
            pass


def _render_profile(agent_id: str, display_name: str, platform: str, workspace_dir: Path) -> str:
    tpl = REPO_ROOT / "templates" / "role-profile.example.md"
    if not tpl.is_file():
        raise FileNotFoundError(f"缺少角色卡模板：{tpl}")
    text = tpl.read_text(encoding="utf-8")
    return (
        text.replace("{{AGENT_ID}}", agent_id)
        .replace("{{DISPLAY_NAME}}", display_name)
        .replace("{{PLATFORM}}", platform)
        .replace("{{WORKSPACE_DIR}}", str(workspace_dir))
    )


def _render_checklist(agent_id: str, display_name: str, platform: str, role_dir: Path, targets: list[str]) -> str:
    hint = PLATFORM_HINTS.get(platform, PLATFORM_HINTS["custom"])
    targets_md = "\n".join(f"  - `{t}`" for t in targets) if targets else "  - （尚未指定额外注入文件）"
    return (
        f"# 新平台入队握手验收清单：{display_name}（`{agent_id}`）\n\n"
        f"- **接入平台**：`{platform}`\n"
        f"- **角色目录**：`{role_dir}`\n"
        f"- **主通道**：{hint['channel']}\n"
        f"- **备选/兜底通道**：{hint['fallback']}\n"
        f"- **规则注入目标**：\n{targets_md}\n\n"
        "## 首次上线 6 步验收（逐项勾选）\n\n"
        "- [ ] **1. 身份与受保护段确认**：人类已填写 `profile.md` 中的 `<!-- PROTECTED:BEGIN --> ... <!-- PROTECTED:END -->` 段落。\n"
        "- [ ] **2. 平行工作区可写自检**：新平台 AI 可在 `workspace/notes/` 写入测试笔记，且未越权改动他人目录。\n"
        "- [ ] **3. MAR 规则同步生效**：运行 `python tools/mar.py sync --write --agent "
        f"{agent_id}` 后，目标注入文件已包含最新核心规矩且 `mar status` 显示 `ok`。\n"
        "- [ ] **4. ORIGIN 名牌识别验证**：用 `collab_send.py --dry-run` 或测试消息确认对方识别 `[ORIGIN ... trust=peer_only]` 不越权批准不可逆操作。\n"
        "- [ ] **5. 通道互斥确认**：若同时配置了实时通道与异步兜底通道，已明确主路优先、禁止同一任务双路重复派单。\n"
        "- [ ] **6. 首条成果记账**：完成一次端到端任务后，向 `<Hub根>/ledger/工作台结果.md` 追加首条入队记录。\n"
    )


def onboard(
    hub_root: Path,
    agent_id: str,
    platform: str,
    *,
    display_name: str = "",
    extra_targets: list[str] | None = None,
    allow_external_target: bool = False,
    dry_run: bool = False,
) -> dict:
    if not VALID_AGENT_RE.fullmatch(agent_id):
        raise ValueError(f"角色 ID 不合法：{agent_id!r}（仅允许字母/数字/下划线/短横线，且以字母或数字开头）")
    if platform not in PLATFORMS:
        raise ValueError(f"不支持的平台类型：{platform!r}（可选：{', '.join(PLATFORMS)}）")

    label = display_name.strip() or agent_id
    role_dir = hub_root / "roles" / agent_id
    workspace_dir = role_dir / "workspace"
    profile_path = role_dir / "profile.md"
    checklist_path = role_dir / "HANDSHAKE_CHECKLIST.md"

    targets: list[str] = [str(profile_path)]
    if platform == "web-ai":
        targets.append(str(role_dir / "MAR_PROMPT.md"))
    for raw in (extra_targets or []):
        item = str(raw).strip()
        if not item:
            continue
        p = Path(item).expanduser()
        resolved_path = p.resolve() if p.is_absolute() else (hub_root / p).resolve()
        if (not allow_external_target) and (not _is_within(resolved_path, hub_root)):
            raise ValueError(f"拒绝登记工作根外的注入目标：{resolved_path}（如确认授权请显式加 --allow-external-target）")
        resolved = str(resolved_path)
        if resolved not in targets:
            targets.append(resolved)

    hosts_path = hub_root / "mar" / "local" / "hosts.json"
    inbox_path = hub_root / "mar" / "local" / "inboxes" / f"{agent_id}.md"

    plan = {
        "hub_root": str(hub_root),
        "agent_id": agent_id,
        "display_name": label,
        "platform": platform,
        "dry_run": dry_run,
        "dirs": [str(workspace_dir / sub) for sub in WORKSPACE_SUBDIRS],
        "files_created": [],
        "files_skipped": [],
        "hosts_updated": False,
        "hosts_path": str(hosts_path),
        "targets": targets,
    }

    if dry_run:
        for fpath in [profile_path, checklist_path] + (
            [role_dir / "MAR_PROMPT.md"] if platform == "web-ai" else []
        ):
            (plan["files_skipped"] if fpath.exists() else plan["files_created"]).append(str(fpath))
        plan["hosts_updated"] = hosts_path.is_file()
        return plan

    for sub in WORKSPACE_SUBDIRS:
        (workspace_dir / sub).mkdir(parents=True, exist_ok=True)

    if not profile_path.exists():
        safe_write.write_text(str(profile_path), _render_profile(agent_id, label, platform, workspace_dir))
        plan["files_created"].append(str(profile_path))
    else:
        plan["files_skipped"].append(str(profile_path))

    if platform == "web-ai":
        prompt_file = role_dir / "MAR_PROMPT.md"
        if not prompt_file.exists():
            safe_write.write_text(
                str(prompt_file),
                f"# {label} 实时同步提示词（供本地 MCP / 云端启动读取）\n\n"
                "<!-- MAR:BEGIN -->\n<!-- MAR:END -->\n",
            )
            plan["files_created"].append(str(prompt_file))
        else:
            plan["files_skipped"].append(str(prompt_file))

    if not checklist_path.exists():
        safe_write.write_text(
            str(checklist_path),
            _render_checklist(agent_id, label, platform, role_dir, targets),
        )
        plan["files_created"].append(str(checklist_path))
    else:
        plan["files_skipped"].append(str(checklist_path))

    if hosts_path.is_file():
        _update_hosts_locked(hosts_path, agent_id, profile_path, inbox_path, targets)
        plan["hosts_updated"] = True

    return plan


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="为新 AI 平台一键建平行工作区、受保护角色卡与 MAR 同步登记")
    ap.add_argument("--root", default=None, help="Hub 工作根路径（默认取已绑定工作根）")
    ap.add_argument("--agent", required=True, help="新成员角色 ID（英文/数字/下划线/短横线，如 web_reviewer）")
    ap.add_argument("--platform", choices=PLATFORMS, default="custom", help="承载平台类型")
    ap.add_argument("--display-name", default="", help="人类可读显示名（可选）")
    ap.add_argument("--target", action="append", default=[], help="额外需要 MAR 同步的注入文件路径（可重复传）")
    ap.add_argument("--allow-external-target", action="store_true", help="显式允许登记工作根之外的注入文件路径")
    ap.add_argument("--dry-run", action="store_true", help="只预览将创建/登记的内容，不写磁盘")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args(argv)

    try:
        hub_root = _resolve_hub_root(args.root)
        result = onboard(
            hub_root,
            args.agent,
            args.platform,
            display_name=args.display_name,
            extra_targets=args.target,
            allow_external_target=bool(args.allow_external_target),
            dry_run=args.dry_run,
        )
    except (OSError, ValueError, paths.RootError) as exc:
        print(f"接入失败：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        prefix = "[试跑预览] " if result["dry_run"] else ""
        print(f"{prefix}新平台成员已准备就绪：{result['display_name']}（{result['agent_id']} / {result['platform']}）")
        print(f"  工作根：{result['hub_root']}")
        print(f"  平行工作区：{Path(result['hub_root']) / 'roles' / result['agent_id'] / 'workspace'}")
        if result["files_created"]:
            print("  新建文件：")
            for f in result["files_created"]:
                print(f"    + {f}")
        if result["files_skipped"]:
            print("  保留已有文件（未覆盖）：")
            for f in result["files_skipped"]:
                print(f"    = {f}")
        if result["hosts_updated"]:
            print(f"  MAR 登记：{'将更新' if result['dry_run'] else '已更新'} {result['hosts_path']}")
            print(f"  下一步同步规矩：python tools/mar.py --root \"{Path(result['hub_root']) / 'mar'}\" sync --write --agent {result['agent_id']}")
        else:
            print("  提示：未检测到 mar/local/hosts.json；如需 MAR 规则同步，可用 python init_hub.py <root> --profile full 初始化完整 Hub 核心区。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
