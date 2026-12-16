#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多平台统一投递门面（Thin Unified Dispatch Facade）。

架构原则：「薄统一门面 + 独立平台适配器」
- 对上层（人类与各 AI 角色）：提供统一的参数口径、幂等 ORIGIN 名牌、--dry-run 预览与平台路由发现；
- 对底层（DSH / Codex / Antigravity / Browser Bridge / Remote Async）：直接委托各自成熟的平台适配器，
  不吞并底层退出码与证据回执，也不强迫用户安装未使用的平台组件。

用法示例：
    python tools/collab_send.py --list-platforms
    python tools/collab_send.py --to codex --new --cwd ./my-project --from-agent planner --file msg.md --dry-run
    python tools/collab_send.py --to dsh --target-id <session_id> --from-agent planner --file msg.md
    python tools/collab_send.py --to antigravity --from-agent planner --file msg.md --dry-run
    python tools/collab_send.py --to browser --new --task-id T1 --from-agent planner --file msg.md --wait 25
    python tools/collab_send.py --to remote --task-id T1 --from-agent planner --file msg.md --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import origin_envelope as OE  # noqa: E402
import msg_envelope as ME  # noqa: E402

PLATFORM_META = {
    "dsh": {
        "adapter": "tools/reach_dsh.py",
        "summary": "桌面端 DSH（Harbor HTTP，默认 steer 插入 / 可选 queue，支持选窗卡片与新建会话）",
        "fallback": "Harbor 不可达时降级 dsh://open 前台唤起",
    },
    "codex": {
        "adapter": "tools/send_codex.py",
        "summary": "本机 Codex Host（默认 auto，也可用 steer 或 queue）",
        "fallback": "Host 不可用时停止，结果未知时按消息号核对",
    },
    "antigravity": {
        "adapter": "tools/antigravity_adapter.py / tools/ask_card.py",
        "summary": "IDE Antigravity（纯 Python 本机 LS 直连；忙态默认放行不阻断，按插入式投递，投后核验、无回复查本地轨迹）",
        "fallback": "未指定会话时走 ask_card.py 桌面小卡片点选或新建窗口",
    },
    "browser": {
        "adapter": "tools/browser_bridge_cli.py",
        "summary": "云端网页 AI 实时通道（127.0.0.1 队列 + 第二桌面 MV3 扩展，支持新窗硬自检与 task_id 绑定）",
        "fallback": "浏览器离线或 DOM 大改版时切回 remote（云盘+邮件门铃）或 context_pack 只读包",
    },
    "remote": {
        "adapter": "tools/remote_bridge.py",
        "summary": "异步远端 AI 桥接（云盘 Task Bundle + SMTP/IMAP 极短门铃，零本机端口依赖）",
        "fallback": "纯手工投递 context_pack.py 确定性只读知识包",
    },
}

PLATFORM_ALIASES = {
    "dsh": "dsh",
    "desktop": "dsh",
    "harbor": "dsh",
    "codex": "codex",
    "gpt": "codex",
    "antigravity": "antigravity",
    "ide": "antigravity",
    "browser": "browser",
    "web": "browser",
    "web-ai": "browser",
    "gemini": "browser",
    "remote": "remote",
    "async": "remote",
    "doorbell": "remote",
}


LOCAL_HOST_ALIASES = {
    "dsh": {"local", "localhost", "desktop", "harbor"},
    "codex": {"local"},
    "antigravity": {"local", "localhost", "antigravity"},
    "browser": {"local", "localhost", "browser", "cloud"},
    "remote": {"local", "localhost", "remote", "cloud"},
}


def parse_target_spec(raw_to: str) -> tuple[str, str, str]:
    """解析 --to：支持纯平台名（如 'codex'）或三段地址（如 'codex|local|<thread_id>'）。
    返回 (platform, host_id, session_id)；绝不静默丢弃不同 host 段。
    """
    spec = str(raw_to or "").strip()
    if not spec:
        raise ValueError("--to 不能为空")
    if spec.lower().startswith(("codex/", "codex:", "gpt/", "gpt:")):
        spec = ME.normalize_addr(spec) or spec
    if "|" in spec:
        parts = spec.split("|")
        if len(parts) != 3 or any((not p.strip()) or any(c.isspace() for c in p) for p in parts):
            raise ValueError(f"三段地址格式不合法：{spec!r}（应为 平台|host|会话ID）")
        raw_plat, host_id, sess_id = parts[0].strip().lower(), parts[1].strip(), parts[2].strip()
        plat = PLATFORM_ALIASES.get(raw_plat, "")
        if not plat:
            raise ValueError(f"无法识别的目标平台前缀：{parts[0]!r}")
        allowed_hosts = LOCAL_HOST_ALIASES.get(plat, {"local"})
        if host_id.lower() not in allowed_hosts:
            raise ValueError(f"不支持或跨主机目标 host={host_id!r}（{plat} 允许本机 host：{sorted(allowed_hosts)}）")
        return plat, host_id, sess_id
    plat = PLATFORM_ALIASES.get(spec.lower(), "")
    if not plat:
        raise ValueError(f"不支持的目标平台：{spec!r}（可选：{', '.join(PLATFORM_META)}）")
    return plat, "", ""


def _load_body(text: str, file_path: str) -> str:
    if file_path:
        return Path(file_path).read_text(encoding="utf-8").strip()
    return str(text or "").strip()


def build_delegate_command(
    platform: str,
    *,
    body_file: Path,
    target_id: str = "",
    host_id: str = "",
    reply_to: str = "",
    confirmed: bool = False,
    from_agent: str = "",
    from_addr: str = "",
    task_id: str = "",
    cwd: str = "",
    project: str = "",
    mode: str = "",
    nonce: str = "",
    result_file: str = "",
    new_chat: bool = False,
    ask: bool = False,
    wait_sec: float = 0.0,
    browser_url: str = "",
    browser_mode: str = "",
    browser_model: str = "",
    browser_title: str = "",
    allow_new: bool = False,
    no_reply: bool = False,
    dry_run: bool = False,
) -> tuple[list[str], dict[str, str]]:
    """构造底层适配器的确定性命令与环境变量（不执行，且绝不自动提升 confirmed 确认等级）。"""
    py = sys.executable
    env_extra: dict[str, str] = {}
    if from_addr:
        # Windows .cmd 下含 | 管道符时优先用环境变量传递，避免被外壳截断
        env_extra["KIT_FROM_ADDR"] = from_addr

    if platform == "dsh":
        cmd = [py, str(HERE / "reach_dsh.py"), "--file", str(body_file)]
        if mode in ("steer", "queue"):
            cmd += ["--mode", mode]
        if project:
            cmd += ["--project", project]
        if new_chat:
            cmd += ["--new", "--no-ask"]
            if cwd:
                cmd += ["--cwd", cwd]
        elif target_id:
            cmd += ["--session-id", target_id, "--no-ask"]
        elif browser_title:
            cmd += ["--title", browser_title, "--no-ask"]
        elif ask:
            cmd.append("--ask")
        else:
            cmd.append("--no-ask")
        if task_id:
            cmd += ["--task-id", task_id]
        if from_agent:
            cmd += ["--origin", from_agent]
        if no_reply:
            cmd.append("--no-reply")
        if dry_run:
            cmd.append("--dry-run")
        return cmd, env_extra

    if platform == "codex":
        cmd = [py, str(HERE / "send_codex.py"), "--file", str(body_file)]
        if host_id and host_id != "local":
            raise ValueError("Codex Host 仅支持本机地址")
        if mode not in ("", "auto", "steer", "queue"):
            raise ValueError("Codex Host 模式仅支持 auto、steer 或 queue")
        if sum(map(bool, (new_chat, reply_to, target_id, browser_title, ask))) > 1:
            raise ValueError("Codex 目标互斥，请只选一种定位方式")
        if project and target_id:
            raise ValueError("不能同时指定项目和精确会话")
        if reply_to and (confirmed or project):
            raise ValueError("回信按原地址投递，不能同时指定项目或确认新目标")
        if browser_title and not confirmed:
            raise ValueError("按标题投递需要当轮明确点名 --confirmed")
        cmd += ["--mode", mode or "auto"]
        if from_agent:
            cmd += ["--peer-agent", from_agent]
        if nonce:
            cmd += ["--nonce", nonce]
        if result_file:
            cmd += ["--result-file", result_file]
        if project:
            cmd += ["--project", project]
        if new_chat:
            cmd.append("--new")
            if cwd:
                cmd += ["--new-cwd", cwd]
        elif reply_to:
            route = ME.split_addr(reply_to)
            if route.get("leg") != "codex" or route.get("hostId") != "local":
                raise ValueError("回信必须指定 codex/local/<会话号>")
            cmd += ["--reply-to", ME.cli_safe_addr(reply_to)]
        elif confirmed and target_id:
            cmd += ["--thread", target_id, "--confirmed"]
        elif confirmed and browser_title:
            cmd += ["--window-title", browser_title, "--confirmed"]
        elif confirmed and project and not target_id:
            cmd.append("--confirmed")
        elif target_id:
            cmd += ["--thread", target_id]
        elif ask or not task_id:
            cmd.append("--ask")
        if task_id:
            cmd += ["--task", task_id]
        if "--ask" in cmd and cwd:
            cmd += ["--new-cwd", cwd]
        elif cwd and not new_chat:
            cmd += ["--expected-cwd", cwd]
        if from_addr:
            cmd += ["--from-addr", from_addr]
        if no_reply:
            cmd.append("--no-reply")
        if dry_run:
            cmd.append("--dry-run")
        return cmd, env_extra

    if platform == "antigravity":
        if new_chat:
            cmd = [py, str(HERE / "ask_card.py"), "--from-antigravity", "--new", "--send-file", str(body_file), "--no-wait"]
            if project:
                cmd += ["--project", project]
            if cwd:
                cmd += ["--new-workspace", cwd]
            if from_agent:
                cmd += ["--peer-agent", from_agent]
            if from_addr:
                cmd += ["--from-addr", from_addr]
            if no_reply:
                cmd.append("--no-reply")
            if dry_run:
                cmd.append("--dry-run")
            return cmd, env_extra
        if target_id:
            # 直接在进程内委托 AntigravityAdapter.deliver，显式传递 confirmed（绝不隐式升级为 True）
            return ["__inproc__:antigravity_adapter.deliver", target_id], env_extra
        if confirmed and browser_title:
            cmd = [py, str(HERE / "ask_card.py"), "--from-antigravity", "--target", browser_title, "--send-file", str(body_file), "--no-wait"]
            if project:
                cmd += ["--project", project]
            if from_agent:
                cmd += ["--peer-agent", from_agent]
            if from_addr:
                cmd += ["--from-addr", from_addr]
            if no_reply:
                cmd.append("--no-reply")
            if dry_run:
                cmd.append("--dry-run")
            return cmd, env_extra
        cmd = [py, str(HERE / "ask_card.py"), "--from-antigravity", "--send-file", str(body_file)]
        if project:
            cmd += ["--project", project]
        if cwd:
            cmd += ["--new-workspace", cwd]
        if from_agent:
            cmd += ["--peer-agent", from_agent]
        if from_addr:
            cmd += ["--from-addr", from_addr]
        if no_reply:
            cmd.append("--no-reply")
        if dry_run:
            cmd.append("--dry-run")
        return cmd, env_extra

    if platform == "browser":
        cmd = [py, str(HERE / "browser_bridge_cli.py"), "--file", str(body_file)]
        if new_chat:
            cmd.append("--new")
            if allow_new or confirmed:
                cmd.append("--allow-new")
        if target_id and not browser_url:
            if target_id.startswith("http://") or target_id.startswith("https://"):
                browser_url = target_id
            elif not task_id:
                task_id = target_id
        if browser_url:
            cmd += ["--url", browser_url]
        if browser_title:
            cmd += ["--title", browser_title]
        if task_id:
            cmd += ["--task-id", task_id]
        if ask and not (new_chat or browser_url):
            cmd.append("--ask")
        if from_agent:
            cmd += ["--origin", from_agent, "--sender", from_agent]
        if browser_mode:
            cmd += ["--mode", browser_mode]
        if browser_model:
            cmd += ["--model", browser_model]
        if no_reply:
            cmd.append("--no-reply")
        if wait_sec > 0:
            cmd += ["--wait", str(wait_sec)]
        if dry_run:
            cmd.append("--dry-run")
        return cmd, env_extra

    if platform == "remote":
        cmd = [py, str(HERE / "remote_bridge.py"), "send", "--brief-file", str(body_file)]
        if task_id:
            cmd += ["--task-id", task_id]
        if from_addr:
            cmd += ["--origin-addr", from_addr]
        if dry_run:
            cmd.append("--dry-run")
        return cmd, env_extra

    raise ValueError(f"未实现的平台路由：{platform}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="多平台跨窗统一投递门面（薄路由层，底层委托各平台适配器）")
    ap.add_argument("--list-platforms", action="store_true", help="列出所有支持的平台、底层适配器与备选方案")
    ap.add_argument("--to", default="", help="目标平台或地址（dsh / codex / antigravity / browser / remote，或 plat|host|id）")
    ap.add_argument("--target-id", default="", help="显式目标会话 ID / 窗口标识（覆盖 --to 里的第三段）")
    ap.add_argument("--reply-to", default="", help="Codex 回程地址（如 codex|local|<thread_id>）")
    ap.add_argument("--confirmed", action="store_true", help="显式声明人类当轮已点名确认该目标窗口（不传则走原绑定闸核验）")
    ap.add_argument("--nonce", default="", help="Codex Host 消息号")
    ap.add_argument("--result-file", default="", help="Codex Host 结构化回执文件")
    ap.add_argument("--from-agent", "--peer-agent", default="", help="发件同僚角色名（自动幂等封装首行 ORIGIN 信任名牌）")
    ap.add_argument("--from-addr", default="", help="完整回程地址（如 antigravity|local|<id>；内部自动同步到 KIT_FROM_ADDR）")
    ap.add_argument("--task-id", default="", help="任务号（用于绑定/复用会话或远端任务包）")
    ap.add_argument("--cwd", default="", help="新建对话的工作目录（主要供 codex / antigravity / dsh --new 使用）")
    ap.add_argument("--project", default="", help="按项目/工作区名或 ID 定位目标（codex / antigravity / dsh 通用，配 --new 直建或配 --confirmed 直投）")
    ap.add_argument("--mode", default="", help="投递模式（dsh: steer/queue；codex: auto/steer/queue）")
    ap.add_argument("--new", "--new-window", dest="new", action="store_true", help="新建对话并投递首条（dsh / codex / antigravity / browser）")
    ap.add_argument("--allow-new", action="store_true", help="配合 browser --new 显式确认允许新建对话")
    ap.add_argument("--no-reply", action="store_true", help="显式声明无需跨窗回信（回信卡标「无需回信」且不附回传命令；默认完成后回传原窗）")
    ap.add_argument("--ask", action="store_true", help="目标未指定时弹桌面选窗卡片（codex / antigravity / dsh / browser 四端通用）")
    ap.add_argument("--url", default="", help="browser 平台精确对话 URL")
    ap.add_argument("--title", default="", help="按窗口/对话标题匹配唯一目标（codex / antigravity / dsh / browser 四端通用）")
    ap.add_argument("--browser-mode", default="", help="browser 新建对话要求的页面模式")
    ap.add_argument("--browser-model", default="", help="browser 新建对话要求的模型名")
    ap.add_argument("--wait", type=float, default=0.0, help="browser 平台等待回执秒数")
    ap.add_argument("--text", default="", help="消息正文")
    ap.add_argument("--file", default="", help="从 UTF-8 文件读取正文（推荐，避免长文本和特殊字符转义）")
    ap.add_argument("--dry-run", action="store_true", help="只预览路由计划与委托命令，不执行真实投递")
    ap.add_argument("--json", action="store_true", help="以 JSON 格式输出路由信息与结果")
    args = ap.parse_args(argv)

    if args.list_platforms:
        if args.json:
            print(json.dumps(PLATFORM_META, ensure_ascii=False, indent=2))
        else:
            print("支持的多平台互联通道（薄统一门面 -> 独立平台适配器）：\n")
            for k, v in PLATFORM_META.items():
                print(f"  - {k:<12} [{v['adapter']}]")
                print(f"      主路：{v['summary']}")
                print(f"      备选：{v['fallback']}")
        return 0

    try:
        platform, host_id, inline_id = parse_target_spec(args.to)
    except ValueError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2

    if platform == "codex" and inline_id and args.target_id.strip() not in ("", inline_id):
        print("参数错误：两个 Codex 目标不一致", file=sys.stderr)
        return 2
    target_id = args.target_id.strip() or inline_id
    body = _load_body(args.text, args.file)
    if not body:
        print("参数错误：必须提供 --text 或 --file，且正文不能为空", file=sys.stderr)
        return 2

    if platform == "codex" and args.reply_to and (args.new or args.ask):
        print("参数错误：回信不能同时选窗或新建", file=sys.stderr)
        return 2
    if args.from_agent and platform != "codex":
        body = OE.wrap(body, OE.new_envelope(peer_agent=args.from_agent))

    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix="collab_send_", suffix=".md")
        os.close(fd)
        tmp_path = Path(tmp_name)
        tmp_path.write_text(body + "\n", encoding="utf-8", newline="\n")

        cmd, env_extra = build_delegate_command(
            platform,
            body_file=tmp_path,
            target_id=target_id,
            host_id=host_id,
            reply_to=args.reply_to.strip(),
            confirmed=bool(args.confirmed),
            from_agent=args.from_agent.strip(),
            from_addr=args.from_addr.strip(),
            task_id=args.task_id.strip(),
            cwd=args.cwd.strip(),
            project=args.project.strip(),
            mode=args.mode.strip().lower(),
            nonce=args.nonce.strip(),
            result_file=args.result_file,
            new_chat=bool(args.new),
            ask=bool(args.ask),
            wait_sec=args.wait,
            browser_url=args.url.strip(),
            browser_mode=args.browser_mode.strip(),
            browser_model=args.browser_model.strip(),
            browser_title=args.title.strip(),
            allow_new=bool(args.allow_new),
            no_reply=bool(args.no_reply),
            dry_run=bool(args.dry_run),
        )

        if args.dry_run:
            preview_id = target_id
            if platform == "codex" and args.reply_to:
                preview_id = ME.split_addr(args.reply_to.strip())["sessionId"]
            plan = {
                "ok": True,
                "dry_run": True,
                "platform": platform,
                "adapter": PLATFORM_META[platform]["adapter"],
                "host_id": host_id,
                "target_id": preview_id,
                "confirmed": bool(args.confirmed),
                "from_agent": args.from_agent.strip(),
                "origin_wrapped": bool(args.from_agent) and platform != "codex",
                "command": cmd,
                "env_overrides": env_extra,
                "body_preview": body[:240],
            }
            if args.json:
                print(json.dumps(plan, ensure_ascii=False, indent=2))
            else:
                print(f"[试跑预览] 目标平台：{platform}（底层适配器：{plan['adapter']}）")
                print(f"  目标会话：{preview_id or '(未指定 / 按新建或选窗)'}")
                print(f"  委托命令：{' '.join(cmd)}")
                print(f"  正文首行：{body.splitlines()[0]}")
            return 0

        if cmd and cmd[0] == "__inproc__:antigravity_adapter.deliver":
            import antigravity_adapter as AA  # noqa: E402
            adapter = AA.AntigravityAdapter()
            is_confirmed = bool(args.confirmed)
            code, receipt = adapter.deliver(
                target_id,
                body,
                peer_agent=args.from_agent.strip() or "peer",
                from_addr=args.from_addr.strip() or None,
                confirmed=is_confirmed,
                confirmed_by=("collab_send_human_confirmed" if is_confirmed else ""),
                # 默认插入式投递、忙态不硬拦；发完即验落盘，不阻塞等待完整回复。
                allow_running=True,
                force_busy=True,
                wait_for_reply=False,
                reply_mode="none" if args.no_reply else "required",
            )
            if args.json:
                print(json.dumps({
                    "ok": code == 0,
                    "platform": platform,
                    "adapter": PLATFORM_META[platform]["adapter"],
                    "returncode": code,
                    "receipt": receipt,
                }, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return int(code)

        run_env = dict(os.environ)
        run_env.update(env_extra)
        proc = subprocess.run(cmd, env=run_env, capture_output=args.json, text=True, encoding="utf-8", errors="replace")
        if args.json:
            print(json.dumps({
                "ok": proc.returncode == 0,
                "platform": platform,
                "adapter": PLATFORM_META[platform]["adapter"],
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }, ensure_ascii=False, indent=2))
        return proc.returncode
    except ValueError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
