#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""mar.py —— multi-ai-rules 命令行入口。

平时经 bin\mar.cmd 调用，不需要自己拼 Python 路径：
    mar status                       看当前版本、同步状态、各 AI 版本
    mar render <agent>               预览某个 AI 会拿到的核心块
    mar sync [--write] [--agent X]   检查或写入注入文件（写前自动快照）
    mar bump --author X --note Y     对比上版生成变化清单，版本号 +1 并推送
    mar check --agent X --seen N [--call "命令"]
                                     版本握手：旧了自动修源头＋改调用，有规则变化才拦
    mar ack --agent X --version N    读完差异后登记到新版
    mar patch --author X --target F --file 新内容.md --reason 理由 [--dry-run]
                                     AI 互相改进（过防损毁闸、存快照、记流水）
    mar rollback --id J0001 --author X [--force]
                                     按流水号撤回任意一次改动
    mar scan                         只读扫描规矩/工具/框架/事件，生成目录并报孤儿
    mar find 关键词...               按场景或关键词找包、规矩、工具、事件
    mar audit                        只读体检现行旧系统（不动旧文件）
    mar journal [--last 10]          看最近改过什么
    mar run <工具名> [参数...]        统一转发执行已登记的外部工具
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

from mar_core import (  # noqa: E402
    EXIT_ARGS,
    EXIT_OK,
    Mar,
    MarError,
    read_text,
)


def resolve_default_root(*, allow_template_fallback: bool = True) -> Path:
    """按优先级寻找 MAR 规则库根目录：MAR_ROOT > 当前已绑定 Hub 的 <hub>/mar > 仓库内置模板（仅只读允许）。"""
    env = os.environ.get("MAR_ROOT", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    try:
        import paths  # noqa: E402
        hub_root, _, _ = paths.resolve_root()
        candidate = hub_root / "mar"
        if (candidate / "index" / "index.json").is_file():
            return candidate
    except Exception:
        pass
    local_mar = REPO_ROOT / "mar"
    if (local_mar / "index" / "index.json").is_file():
        return local_mar
    tpl_mar = REPO_ROOT / "templates" / "hub_mar"
    if allow_template_fallback and (tpl_mar / "index" / "index.json").is_file():
        return tpl_mar
    raise MarError("未找到已初始化的 MAR 规则库目录；请先运行 init_hub.py <root> --profile full 或通过 --root / MAR_ROOT 指定目录。", EXIT_ARGS)


def out_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_status(m: Mar, a):
    sync_res = m.sync(write=False)
    st = m.agents_state()
    data = {
        "root": str(m.root),
        "hosts": str(m.hosts_path),
        "version": m.version,
        "core_chars": len(m.fill(m.core_text())),
        "packs": [pk["id"] for pk in m.index.get("packs", [])],
        "sync": sync_res,
        "agents_state": st,
    }
    if a.json:
        out_json(data)
        return EXIT_OK
    print("框架版本：v%d（核心正文 %d 字，场景包 %d 个）"
          % (data["version"], data["core_chars"], len(data["packs"])))
    print("本机配置：%s" % data["hosts"])
    if m.root.resolve() == (REPO_ROOT / "templates" / "hub_mar").resolve():
        print("提示：当前为内置只读演示模板；正式使用请先运行 mack-init-hub ./my-hub --profile full")
    print("\n同步状态：")
    for r in sync_res:
        mark = "ok  " if r["status"] == "ok" else "漂移"
        print("  [%s] %-10s %s" % (mark, r["agent"], r["target"]))
    if st:
        print("\n各 AI 已登记版本：")
        for name, rec in st.items():
            print("  %-10s seen=v%s  连旧=%s" % (name, rec.get("seen"), rec.get("stale_streak", 0)))
    return EXIT_OK


def cmd_render(m: Mar, a):
    txt = m.block(a.agent) if a.with_markers else m.render(a.agent)
    print(txt)
    return EXIT_OK


def cmd_read(m: Mar, a):
    print(m.read_pack(a.pack))
    return EXIT_OK


def cmd_sync(m: Mar, a):
    res = m.sync(write=a.write, only=a.agent)
    if a.json:
        out_json(res)
    else:
        for r in res:
            mark = {"ok": "ok  ", "fixed": "已写", "drift": "漂移"}.get(r["status"], r["status"])
            print("  [%s] %-10s %s" % (mark, r["agent"], r["target"]))
    bad = [r for r in res if r["status"] not in ("ok", "fixed")]
    return EXIT_OK if not bad else 1


def cmd_bump(m: Mar, a):
    res = m.bump(author=a.author, note=a.note, push=not a.no_push)
    if a.json:
        out_json(res)
    else:
        if not res["bumped"] and not res["changes"]:
            print("内容没有变化，维持 v%d。" % res["version"])
        else:
            print("已发布 v%d（共 %d 处切片变化）。" % (res["version"], len(res["changes"])))
            for c in res["changes"]:
                print("  [%s] %s" % (c["op"], c["key"]))
            if res.get("pushed"):
                print("已主动推送到 %d 个收件箱。" % len(res["pushed"]))
    return EXIT_OK


def cmd_check(m: Mar, a):
    res = m.check(agent_name=a.agent, seen=a.seen, call=a.call, fix_source=not a.no_fix)
    if a.json:
        out_json(res)
        return res["exit"]
    print("[%s] %s（报 v%d / 现行 v%d）" % (res["status"], a.agent, a.seen, res["current"]))
    if res.get("message"):
        print(res["message"])
    if res.get("call_rewrites"):
        print("已自动改写调用：%s" % res["call"])
    if res.get("delta_text") and res["status"] == "stale":
        print("\n" + res["delta_text"])
    if res.get("root_cause_hint"):
        print("\n[根因提示] " + res["root_cause_hint"])
    return res["exit"]


def cmd_ack(m: Mar, a):
    res = m.ack(a.agent, a.version)
    if a.json:
        out_json(res)
    else:
        print("已登记：%s → v%d" % (res["agent"], res["seen"]))
    return EXIT_OK


def cmd_patch(m: Mar, a):
    new_text = read_text(a.file) if a.file else a.text
    res = m.patch(author=a.author, target=a.target, new_text=new_text,
                  reason=a.reason, dry_run=a.dry_run)
    if a.json:
        out_json(res)
    else:
        print("[%s] %s（所属：%s）" % (res["status"], res["target"], res["owner"]))
        for p in res.get("problems", []):
            print("  拒绝理由：" + p)
        if res.get("id"):
            print("  流水号：%s（撤回用：mar rollback --id %s --author %s）"
                  % (res["id"], res["id"], a.author))
        if a.dry_run and res.get("diff"):
            print(res["diff"])
    return EXIT_OK if res["status"] in ("applied", "nochange", "dry-run") else 20


def cmd_rollback(m: Mar, a):
    res = m.rollback(jid=a.id, author=a.author, force=a.force)
    if a.json:
        out_json(res)
    else:
        print("已回滚 %s → %s（新流水号 %s）" % (res["undid"], res["target"], res["id"]))
    return EXIT_OK


def cmd_scan(m: Mar, a):
    rep = m.scan()
    if a.json:
        out_json(rep)
        return EXIT_OK
    print("扫描完成：")
    for k, v in rep["counts"].items():
        print("  %-14s %d 条" % (k, v))
    if rep["sources_missing"]:
        print("\n缺失目录：")
        for s in rep["sources_missing"]:
            print("  - %s: %s" % (s["catalog"], s["root"]))
    if rep["untagged"]:
        print("\n未打场景标签（孤儿）共 %d 条（仅列前 10 条）：" % len(rep["untagged"]))
        for eid in rep["untagged"][:10]:
            print("  - " + eid)
        print("  提示：请在 index/tags.json 为上述条目补充场景标签；若是刚新增的工具或流程，请向项目负责人草拟对应规则方案（确认后走 mar patch 写入）。")
    if rep["missing_summary"]:
        print("\n缺摘要共 %d 条（仅列前 10 条）：" % len(rep["missing_summary"]))
        for eid in rep["missing_summary"][:10]:
            print("  - " + eid)
        print("  提示：请为上述条目补充首行说明或 docstring 摘要，方便 mar find 检索。")
    return EXIT_OK


def cmd_find(m: Mar, a):
    q = " ".join(a.query)
    hits = m.find(q, limit=a.limit)
    if a.json:
        out_json(hits)
        return EXIT_OK
    if not hits:
        print("用这串字符没搜到：%s" % q)
        return EXIT_OK
    for i, h in enumerate(hits, 1):
        s = ("｜" + h["summary"]) if h.get("summary") else ""
        extra = ("  （读包：%s）" % h["read_cmd"]) if h.get("read_cmd") else ""
        print("%2d. [%s] %s%s%s\n    %s" % (i, h["kind"], h["title"], s, extra, h["path"]))
    return EXIT_OK


def cmd_audit(m: Mar, a):
    rows = m.audit()
    if a.json:
        out_json(rows)
        return EXIT_OK
    if not rows:
        print("本机配置里未登记 live_targets，跳过现行旧系统体检。")
        return EXIT_OK
    print("现行旧系统只读体检（不会改动任何文件）：")
    for r in rows:
        if not r["exists"]:
            print("  [缺失] %s  %s" % (r["name"], r["path"]))
        else:
            print("  [在用] %-12s 总 %5d 字｜旧核心块 %4d 字｜新标记=%s"
                  % (r["name"], r["chars"], r["old_core_chars"], "有" if r["has_mar_block"] else "无"))
    return EXIT_OK


def cmd_journal(m: Mar, a):
    rows = m.journal_rows()[-a.last:]
    if a.json:
        out_json(rows)
        return EXIT_OK
    if not rows:
        print("还没有任何改动记录。")
        return EXIT_OK
    for r in rows:
        print("%s  %s  %-10s  by %-8s  %s  %s"
              % (r["id"], r["ts"], r.get("action", ""), r.get("author", ""),
                 Path(r.get("target", "-")).name, r.get("reason", "")))
    return EXIT_OK


def cmd_run(m: Mar, a):
    agent = a.agent or os.environ.get("MAR_AGENT")
    seen_raw = a.seen if a.seen is not None else os.environ.get("MAR_SEEN")
    seen = int(seen_raw) if seen_raw not in (None, "") else None
    return m.run_tool(
        a.tool, a.tool_args, agent_name=agent, seen=seen,
        allow_unverified=a.unsafe_skip_handshake,
    )


def build_parser():
    p = argparse.ArgumentParser(
        prog="mar",
        description="multi-ai-rules 多平台 AI 协作规则与同步工具",
        allow_abbrev=False,
    )
    p.add_argument("--root", default=None, help="框架根目录（默认取 MAR_ROOT 或已绑定工作根的 mar/）")
    p.add_argument("--hosts", default=None, help="指定 hosts.json 路径")
    p.add_argument("--json", action="store_true", help="机器可读 JSON 输出")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("status", help="查看当前版本、同步状态、各 AI 版本", allow_abbrev=False).set_defaults(fn=cmd_status)

    sp = sub.add_parser("render", help="预览某个 AI 的渲染结果", allow_abbrev=False)
    sp.add_argument("agent")
    sp.add_argument("--with-markers", action="store_true")
    sp.set_defaults(fn=cmd_render)

    sp = sub.add_parser("read", help="读取场景包（自动替换模板变量）", allow_abbrev=False)
    sp.add_argument("pack", help="包 id 或中文名，如 delivery / 投递包")
    sp.set_defaults(fn=cmd_read)

    sp = sub.add_parser("sync", help="检查或同步注入文件", allow_abbrev=False)
    sg = sp.add_mutually_exclusive_group()
    sg.add_argument("--write", action="store_true", help="写入注入文件")
    sg.add_argument("--check", action="store_true", help="只检查不写（默认行为）")
    sp.add_argument("--agent", default=None)
    sp.set_defaults(fn=cmd_sync)

    sp = sub.add_parser("bump", help="发新版本并生成差异清单", allow_abbrev=False)
    sp.add_argument("--author", required=True)
    sp.add_argument("--note", required=True)
    sp.add_argument("--no-push", action="store_true")
    sp.set_defaults(fn=cmd_bump)

    sp = sub.add_parser("check", help="版本握手与自动修正", allow_abbrev=False)
    sp.add_argument("--agent", required=True)
    sp.add_argument("--seen", type=int, required=True)
    sp.add_argument("--call", default=None)
    sp.add_argument("--no-fix", action="store_true")
    sp.set_defaults(fn=cmd_check)

    sp = sub.add_parser("ack", help="AI 读完差异后登记到新版", allow_abbrev=False)
    sp.add_argument("--agent", required=True)
    sp.add_argument("--version", type=int, required=True)
    sp.set_defaults(fn=cmd_ack)

    sp = sub.add_parser("patch", help="AI 互相改进（防损毁、可回滚）", allow_abbrev=False)
    sp.add_argument("--author", required=True)
    sp.add_argument("--target", required=True)
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--file")
    g.add_argument("--text")
    sp.add_argument("--reason", required=True)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(fn=cmd_patch)

    sp = sub.add_parser("rollback", help="按流水号撤回改动", allow_abbrev=False)
    sp.add_argument("--id", required=True)
    sp.add_argument("--author", required=True)
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(fn=cmd_rollback)

    sub.add_parser("scan", help="只读扫描规矩/工具/框架/事件，生成目录", allow_abbrev=False).set_defaults(fn=cmd_scan)

    sp = sub.add_parser("find", help="按场景或关键词查找", allow_abbrev=False)
    sp.add_argument("query", nargs="+")
    sp.add_argument("--limit", type=int, default=10)
    sp.set_defaults(fn=cmd_find)

    sub.add_parser("audit", help="只读体检现行旧系统", allow_abbrev=False).set_defaults(fn=cmd_audit)

    sp = sub.add_parser("journal", help="查看改动流水", allow_abbrev=False)
    sp.add_argument("--last", type=int, default=15)
    sp.set_defaults(fn=cmd_journal)

    sp = sub.add_parser("run", help="转发执行已登记的外部工具（默认强制过版本握手）", allow_abbrev=False)
    sp.add_argument("--agent", default=None, help="调用者身份（也可用环境变量 MAR_AGENT）")
    sp.add_argument("--seen", type=int, default=None, help="已读版本号（也可用环境变量 MAR_SEEN）")
    sp.add_argument("--unsafe-skip-handshake", action="store_true", help="仅本机调试：跳过版本握手")
    sp.add_argument("tool")
    sp.add_argument("tool_args", nargs=argparse.REMAINDER)
    sp.set_defaults(fn=cmd_run)

    return p


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = build_parser()
    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return EXIT_ARGS
    try:
        is_mutating = (
            a.cmd in ("bump", "patch", "rollback", "ack", "scan", "check", "run")
            or (a.cmd == "sync" and bool(getattr(a, "write", False)))
        )
        root = (
            Path(a.root).expanduser().resolve()
            if a.root
            else resolve_default_root(allow_template_fallback=not is_mutating)
        )
        tpl_mar = (REPO_ROOT / "templates" / "hub_mar").resolve()
        if is_mutating and root == tpl_mar:
            raise MarError("拒绝向仓库内置模板目录 templates/hub_mar 执行写操作；请对用户工作根 <hub>/mar 操作。", EXIT_ARGS)
        m = Mar(root, hosts=a.hosts)
        return a.fn(m, a)
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except Exception:
            pass
        return EXIT_OK
    except OSError as e:
        if getattr(e, "errno", None) in (22, 32):  # EINVAL / EPIPE
            return EXIT_OK
        raise
    except MarError as e:
        print("拒绝：" + str(e), file=sys.stderr)
        return e.code


if __name__ == "__main__":
    raise SystemExit(main())
