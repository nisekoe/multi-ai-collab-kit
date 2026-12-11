#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""初始化协作工作根：创建最小运行目录、安装通用模板并写入本机指针。"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

if __package__:
    from .tools import paths
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
    import paths

ZONES = {
    "state": "_state",
    "local": "_local",
}
HERE = Path(__file__).resolve().parent
TEMPLATES = {
    "AGENTS.md": "AGENTS.md",
    "通道.json": "_state/通道.json",
    "services.json": "_state/services.json",
    "cordis.patch.yml": "cordis.patch.yml",
}

HUB_FULL_DIRS = (
    "archive/rules",
    "archive/tools",
    "archive/frameworks",
    "archive/onepagers",
    "archive/adr",
    "archive/events",
    "ledger",
    "roles",
)


def _copy_missing_tree(src: Path, dst: Path) -> None:
    """递归复制目录树，但绝不覆盖目标中已存在的文件（重跑仅补缺）。"""
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)


def _init_mar_hub(root: Path, owner_name: str = "项目负责人") -> Path:
    """在工作根下初始化完整 Hub 核心区（MAR 规则库、历史归档区、角色区、共享账本），重跑只补缺绝不覆盖已有文件。"""
    tpl_mar = HERE / "templates" / "hub_mar"
    bootstrap_tpl = HERE / "templates" / "AI-BOOTSTRAP.md"
    if not tpl_mar.is_dir() or not bootstrap_tpl.is_file():
        raise ValueError("发行包缺少 templates/hub_mar 或 AI-BOOTSTRAP.md 模板")
    for rel in HUB_FULL_DIRS:
        (root / rel).mkdir(parents=True, exist_ok=True)

    bootstrap_dst = root / "AI-BOOTSTRAP.md"
    if not bootstrap_dst.exists():
        has_full_source = (
            (HERE / "docs").is_dir()
            and (HERE / "plugins").is_dir()
            and (HERE / "extensions").is_dir()
        )
        dist_note = (
            "当前为完整源码包/仓库形态：`KIT_ROOT` 内已直接包含 `tools/`、`docs/`、`plugins/`、`extensions/` 与 `extras/`。"
            if has_full_source
            else (
                "当前通过 Python wheel 安装：`KIT_ROOT` 仅包含核心 Python CLI 与 Hub/MAR 模板（不含 `docs/`、`plugins/`、`extensions/`、`extras/` 及 Node.js Super-MCP）。"
                "若需接入 DSH Harbor 插件、网页版 Gemini 浏览器扩展、本地 Super-MCP 或 Windows 第二桌面脚本，请先下载完整源码包（`kit-1.0.1.zip`）或 `git clone` 仓库，并使用源码包根目录下的对应目录。"
            )
        )
        bootstrap_text = (
            bootstrap_tpl.read_text(encoding="utf-8")
            .replace("{{KIT_ROOT}}", str(HERE))
            .replace("{{HUB_ROOT}}", str(root))
            .replace("{{KIT_DISTRIBUTION_NOTE}}", dist_note)
        )
        bootstrap_dst.write_text(bootstrap_text, encoding="utf-8", newline="\n")

    ledger_file = root / "ledger" / "工作台结果.md"
    if not ledger_file.exists():
        ledger_file.write_text(
            "# 共享工作台成果账本\n\n"
            "记录各 AI 角色完成的关键交付、决策与可复核证据路径（单条追加，不覆写历史）。\n\n"
            "- `[初始化]` Hub 核心区已建立；请先让 AI 助手阅读根目录 `AI-BOOTSTRAP.md` 完成盘点与搭建/迁移。\n",
            encoding="utf-8",
            newline="\n",
        )

    mar_dir = root / "mar"
    for sub in ("core", "packs", "roles", "index", "config"):
        src = tpl_mar / sub
        dst = mar_dir / sub
        if src.is_dir():
            _copy_missing_tree(src, dst)
    (mar_dir / "local" / "state").mkdir(parents=True, exist_ok=True)
    (mar_dir / "local" / "catalog").mkdir(parents=True, exist_ok=True)
    (mar_dir / "local" / "inboxes").mkdir(parents=True, exist_ok=True)

    hosts_local = mar_dir / "local" / "hosts.json"
    if not hosts_local.exists():
        hosts_data = {
            "vars": {
                "OWNER": owner_name,
                "KIT_ROOT": str(HERE),
                "ARCHIVE_ROOT": str(root),
                "RULES_DIR": str(root / "archive" / "rules"),
                "TOOLS_DIR": str(root / "archive" / "tools"),
                "FRAMEWORKS_DIR": str(root / "archive" / "frameworks"),
                "ONEPAGERS_DIR": str(root / "archive" / "onepagers"),
                "ADR_DIR": str(root / "archive" / "adr"),
                "EVENTS_DIR": str(root / "archive" / "events"),
            },
            "state_dir": "local/state",
            "catalog_dir": "local/catalog",
            "tool_dirs": [
                str(root / "archive" / "tools"),
                str(HERE / "tools"),
            ],
            "agents": {
                "coordinator": {
                    "card": str(root / "roles" / "coordinator" / "profile.md"),
                    "include_card": False,
                    "targets": [str(root / "AGENTS.md")],
                    "inbox": str(mar_dir / "local" / "inboxes" / "coordinator.md"),
                }
            },
            "patchable": [
                str(root / "roles" / "coordinator" / "profile.md"),
            ],
            "live_targets": [str(root / "AGENTS.md")],
        }
        hosts_local.write_text(
            json.dumps(hosts_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    coord_dir = root / "roles" / "coordinator"
    for sub in ("notes", "review", "draft", "outbox_msgs"):
        (coord_dir / "workspace" / sub).mkdir(parents=True, exist_ok=True)
    coord_profile = coord_dir / "profile.md"
    if not coord_profile.exists():
        role_tpl = HERE / "templates" / "role-profile.example.md"
        if role_tpl.is_file():
            text = role_tpl.read_text(encoding="utf-8")
            text = (
                text.replace("{{AGENT_ID}}", "coordinator")
                .replace("{{DISPLAY_NAME}}", "默认总控助手")
                .replace("{{PLATFORM}}", "local-ide")
                .replace("{{WORKSPACE_DIR}}", str(coord_dir / "workspace"))
            )
            coord_profile.write_text(text, encoding="utf-8", newline="\n")

    return mar_dir


def create(
    root: Path,
    archive_id: str | None,
    force: bool = False,
    *,
    profile: str = "minimal",
    owner: str = "项目负责人",
) -> None:
    templates = HERE / "templates"
    missing = [name for name in TEMPLATES if not (templates / name).is_file()]
    if missing:
        raise ValueError("发行包缺少模板：" + "、".join(missing))

    sentinel_path = root / paths.SENTINEL
    existing = paths._read_sentinel(root) if sentinel_path.exists() else None
    if existing is not None:
        existing_id = existing.get("archive_id")
        if not isinstance(existing_id, str) or not existing_id.strip():
            raise ValueError("已有哨兵缺 archive_id")
        if archive_id is not None and archive_id != existing_id:
            raise ValueError(f"此根已使用 archive_id={existing_id}")
        if existing.get("structure_version") != "0.4.0":
            raise ValueError("已有工作根结构版本与本工具不兼容")
        archive_id = existing_id
    else:
        archive_id = archive_id or paths.DEFAULT_ARCHIVE_ID

    root.mkdir(parents=True, exist_ok=True)
    for zone in ZONES.values():
        (root / zone).mkdir(exist_ok=True)
    for name, relative in TEMPLATES.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(templates / name, target)
    codex_reg = root / "_state" / "codex_sessions.json"
    legacy_regs = (
        root / "_state" / "window_registry" / "GPT桌面端会话登记.json",
        root / "_state" / "GPT桌面端会话登记.json",
    )
    if not codex_reg.exists() and not any(p.exists() for p in legacy_regs):
        codex_reg.write_text('{"lines": []}\n', encoding="utf-8", newline="\n")

    mar_dir = None
    if profile == "full":
        mar_dir = _init_mar_hub(root, owner_name=owner)

    if existing is None:
        sentinel = {"archive_id": archive_id, "structure_version": "0.4.0", "namespaces": ZONES}
        sentinel_path.write_text(json.dumps(sentinel, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8", newline="\n")

    pointer = paths.user_pointer()
    if pointer.exists() and paths._pointer_root() != root and not force:
        print("已有其他工作根的指针，仍使用原指针。换绑时加 --force。")
    else:
        paths._write_pointer(root, archive_id)

    print(f"工作根 {root}（archive_id={archive_id}，profile={profile}）")
    print("通道配置", root / TEMPLATES["通道.json"])
    print("服务登记", root / TEMPLATES["services.json"])
    print("本机指针", pointer)
    if mar_dir is not None:
        print("AI 开机引导", root / "AI-BOOTSTRAP.md")
        print("规则库 (MAR)", mar_dir)
        print("共享账本", root / "ledger" / "工作台结果.md")
        print(f'校验规则库：python "{HERE / "tools" / "mar.py"}" --root "{mar_dir}" status')
        print(f'接入新平台：python "{HERE / "tools" / "onboard_platform.py"}" --root "{root}" --agent web_reviewer --platform web-ai')
    command = "mack-init-rules" if __package__ else f'python "{HERE / "tools" / "init_rules.py"}"'
    print(f'把基础规则写入此工作根：{command} --root "{root}"')
    print(f'检查轻量服务：python "{HERE / "tools" / "service_ensure.py"}" --list（Windows 首次可运行 --register-card-task 注册交互式卡片任务）')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="初始化多 Agent 协作工作根与 Hub 核心区")
    parser.add_argument("root")
    parser.add_argument("--id", help="新档案的 ID，已有档案保留原 ID")
    parser.add_argument("--force", action="store_true", help="切换已有本机指针")
    parser.add_argument(
        "--profile",
        choices=("minimal", "full"),
        default="minimal",
        help="minimal=最小运行根（默认兼容）；full=完整 Hub 核心区（含 MAR 规则库、历史区、角色区、共享账本）",
    )
    parser.add_argument("--owner", default="项目负责人", help="Hub 负责人称呼（写入 MAR 模板变量 OWNER）")
    args = parser.parse_args(argv)
    if args.id is not None and not args.id.strip():
        parser.error("--id 不能为空")
    root = Path(args.root).expanduser().resolve()
    try:
        create(root, args.id, args.force, profile=args.profile, owner=args.owner)
        return 0
    except (OSError, ValueError, paths.RootError) as exc:
        print(f"初始化失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
