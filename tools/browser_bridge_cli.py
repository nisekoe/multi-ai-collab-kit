#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web AI 浏览器桥接命令行客户端（配合 tools/browser_bridge_server.py 与 extensions/web-ai-bridge/）。

支持：
- --new 新建对话（自动跳新窗、可选模式/模型/MCP 芯片硬自检、自动回传 task_id <-> 永久网址）
- --task-id 按已绑定任务号精准续聊
- --url 按精确对话网址续聊
- --file UTF-8 长正文投递（推荐，避免 Windows 命令行转义）
- --origin 自动幂等加 [ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]
- --dry-run 不联网预览完整载荷与防盲投自检
- --inspect / --reload-ext / --list-sessions / --health
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import browser_bridge_server as BBS  # noqa: E402
import origin_envelope as OE  # noqa: E402

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _base_url(cli_base: str | None, cfg: dict) -> str:
    if cli_base:
        return cli_base.rstrip("/")
    env = os.environ.get("BROWSER_BRIDGE_URL", "").strip()
    if env:
        return env.rstrip("/")
    host = str(cfg.get("host") or BBS.DEFAULT_HOST)
    port = int(cfg.get("port") or BBS.DEFAULT_PORT)
    return f"http://{host}:{port}"


def _get_json(base: str, path: str, timeout: float = 5.0, token: str = "") -> dict:
    headers = {"X-Bridge-Token": token} if token else {}
    req = urllib.request.Request(base + path, headers=headers, method="GET")
    with NO_PROXY.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_json(base: str, path: str, payload: dict, timeout: float = 5.0, token: str = "") -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Bridge-Token"] = token
    req = urllib.request.Request(
        base + path, data=data, headers=headers, method="POST"
    )
    try:
        with NO_PROXY.open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"ok": False, "error": raw}


def _wait_terminal(base: str, msg_id: str, wait_sec: float, interval: float = 1.0, token: str = "") -> tuple[int, dict]:
    deadline = time.time() + wait_sec
    last: dict = {"msg_id": msg_id}
    while time.time() < deadline:
        time.sleep(interval)
        st = _get_json(base, "/status?msg_id=" + urllib.parse.quote(msg_id), token=token)
        msg = st.get("message") or {}
        status = msg.get("status")
        if status in ("done", "failed", "unknown"):
            return (0 if status == "done" else 1), msg
        last = msg
    return 1, {"ok": False, "error": "wait_timeout", "last": last}


def _compress_body_preserving_envelope(text: str) -> str:
    """仅将消息正文压成单行，保留首部 ORIGIN 信任名牌与 〔...〕 信封行，保证收件端可完整解析。"""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    lines = raw.split("\n")
    idx = 0
    headers: list[str] = []
    if idx < len(lines) and OE.ORIGIN_PAT.match(lines[idx].strip()):
        headers.append(lines[idx].strip())
        idx += 1
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
    if idx < len(lines) and OE.HEADER_PAT.match(lines[idx].strip()):
        headers.append(lines[idx].strip())
        idx += 1
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
    body_flat = " ".join("\n".join(lines[idx:]).split())
    if not headers:
        return body_flat
    head_block = "\n".join(headers)
    return f"{head_block}\n\n{body_flat}" if body_flat else head_block


def build_send_payload(args, cfg: dict) -> tuple[int, dict]:
    raw_text = ""
    if args.file:
        raw_text = Path(args.file).read_text(encoding="utf-8")
    elif args.text:
        raw_text = args.text
    raw_text = raw_text.strip()
    if not raw_text:
        return 2, {"ok": False, "error": "text_or_file_required"}

    if args.origin:
        raw_text = OE.wrap(raw_text, OE.new_envelope(task_id=args.task_id, peer_agent=args.origin))

    keep_lines = bool(getattr(args, "keep_lines", False))
    if not keep_lines:
        # 仅压缩正文多行，保留首行 ORIGIN 名牌与 〔...〕 信封结构；扩展插入 Quill 时逐行安全写入防丢行。
        raw_text = _compress_body_preserving_envelope(raw_text)

    mention_prefix = str(args.mention_prefix or cfg.get("default_mention_prefix") or "").strip()
    mention_query = str(args.mention_query or cfg.get("default_mention_query") or "").strip()
    mention_match = str(args.mention_match or cfg.get("default_mention_match") or "").strip()

    text = raw_text
    if args.new and (not args.no_mcp) and mention_prefix:
        if not text.lower().startswith(mention_prefix.lower()):
            sep = "\n" if OE.parse(text) else " "
            text = f"{mention_prefix}{sep}{text}"

    has_mention_cfg = bool(mention_query or mention_match or mention_prefix)
    require_mcp = bool(args.require_mcp or (args.new and (not args.no_mcp) and has_mention_cfg and (not args.allow_plain_mcp)))

    payload: dict = {
        "action": "send",
        "conversation_url": args.url,
        "new_chat": bool(args.new),
        "text": text,
        "sender": args.sender or args.origin or "cli",
        "task_id": args.task_id,
        "require_mcp": require_mcp,
    }
    if args.mode:
        payload["require_mode"] = args.mode
    if args.model:
        payload["require_model"] = args.model
    if mention_query:
        payload["mention_query"] = mention_query
    if mention_match:
        payload["mention_match"] = mention_match
    return 0, payload


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="通过本地浏览器扩展桥接向云端网页 AI 投递消息")
    ap.add_argument("--base-url", default=None, help="桥接服务地址（默认 http://127.0.0.1:8796）")
    ap.add_argument("--config", default=None, help="browser-bridge.json 配置文件路径")
    ap.add_argument("--bridge-token", default="", help="可选本地鉴权头 X-Bridge-Token（也可通过 BROWSER_BRIDGE_TOKEN 配置）")
    ap.add_argument("--new", action="store_true", help="强制跳转新对话并可选执行模式/模型/MCP 硬自检")
    ap.add_argument("--no-mcp", action="store_true", help="配合 --new 时不自动挂载 MCP 芯片")
    ap.add_argument("--require-mcp", action="store_true", help="强制要求成功选中 MCP 芯片，否则拒发")
    ap.add_argument("--allow-plain-mcp", action="store_true", help="未命中芯片下拉时允许降级纯文本发送")
    ap.add_argument("--mention-prefix", default="", help="新建对话时自动补的 @ 触发前缀（如 '@My Hub Mcp'）")
    ap.add_argument("--mention-query", default="", help="触发 @ 下拉后逐字输入的过滤关键词（如 'hub'）")
    ap.add_argument("--mention-match", default="", help="匹配下拉项与已挂芯片的关键词（如 'My Hub Mcp'）")
    ap.add_argument("--url", default="", help="精确目标对话 URL")
    ap.add_argument("--text", default="", help="消息正文")
    ap.add_argument("--file", default="", help="从 UTF-8 文件读取消息正文（推荐）")
    ap.add_argument("--keep-lines", action="store_true", help="正文也保留原始换行（默认仅压正文为单行并保留首部 ORIGIN/信封行结构）")
    ap.add_argument("--origin", default="", help="发件同僚角色名；自动幂等加首行 ORIGIN 信任名牌")
    ap.add_argument("--sender", default="", help="发件人标签")
    ap.add_argument("--task-id", default="", help="任务号（自动绑定与复用永久对话网址）")
    ap.add_argument("--mode", default="", help="要求页面模式（如 '任务'）")
    ap.add_argument("--model", default="", help="要求页面模型名称")
    ap.add_argument("--allow-active-tab", action="store_true", help="显式允许发往当前活跃页（默认禁止盲投）")
    ap.add_argument("--wait", type=float, default=0.0, help="等待回执的秒数（如 25）")
    ap.add_argument("--dry-run", action="store_true", help="离线预览将投递的载荷，不连服务不发送")
    ap.add_argument("--list-sessions", action="store_true", help="列出 task_id <-> 永久网址绑定台账")
    ap.add_argument("--list-transcripts", action="store_true", help="列出已 1:1 实时留档的网页端对话记录")
    ap.add_argument("--live-state", action="store_true", help="查看网页端实时排障状态面板（模型/忙态/授权卡/报错）")
    ap.add_argument("--health", action="store_true", help="查看桥接服务与扩展在线状态")
    ap.add_argument("--reload-ext", action="store_true", help="远程触发浏览器扩展热重载")
    ap.add_argument("--inspect", action="store_true", help="只读探测目标页面 DOM（不发消息）")
    ap.add_argument("--probe-at", action="store_true", help="配合 --inspect 探测 @ 芯片菜单后清空")
    ap.add_argument("--probe-model-menu", action="store_true", help="配合 --inspect 探测模型下拉菜单后关闭")
    args = ap.parse_args(argv)

    cfg = BBS.load_bridge_config(Path(args.config).expanduser() if args.config else None)
    base = _base_url(args.base_url, cfg)
    token = str(args.bridge_token or cfg.get("bridge_token") or os.environ.get("BROWSER_BRIDGE_TOKEN") or "").strip()

    if args.health:
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "health", "url": base + "/health"}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(_get_json(base, "/health", token=token), ensure_ascii=False, indent=2))
        return 0

    if args.list_sessions:
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "list_sessions", "url": base + "/sessions"}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(_get_json(base, "/sessions", token=token), ensure_ascii=False, indent=2))
        return 0

    if args.list_transcripts:
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "list_transcripts", "url": base + "/transcripts"}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(_get_json(base, "/transcripts", token=token), ensure_ascii=False, indent=2))
        return 0

    if args.live_state:
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "live_state", "url": base + "/live-state"}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(_get_json(base, "/live-state", token=token), ensure_ascii=False, indent=2))
        return 0

    if args.reload_ext:
        payload = {"action": "reload", "allow_active_tab": True, "sender": args.sender or "cli"}
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "base_url": base, "payload": payload}, ensure_ascii=False, indent=2))
            return 0
        code, res = _post_json(base, "/enqueue", payload, token=token)
        if code != 200 or not res.get("ok"):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 1
        rc, msg = _wait_terminal(base, res["msg_id"], args.wait if args.wait > 0 else 15.0, interval=0.5, token=token)
        print(json.dumps(msg, ensure_ascii=False, indent=2))
        return rc

    if args.inspect:
        payload = {
            "action": "inspect",
            "conversation_url": args.url,
            "new_chat": bool(args.new),
            "task_id": args.task_id,
            "allow_active_tab": True,
            "probe_at": bool(args.probe_at),
            "probe_model_menu": bool(args.probe_model_menu),
            "require_mode": args.mode,
            "require_model": args.model,
            "mention_query": args.mention_query or str(cfg.get("default_mention_query") or ""),
            "mention_match": args.mention_match or str(cfg.get("default_mention_match") or ""),
            "sender": args.sender or "cli",
        }
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "base_url": base, "payload": payload}, ensure_ascii=False, indent=2))
            return 0
        code, res = _post_json(base, "/enqueue", payload, token=token)
        if code != 200 or not res.get("ok"):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 1
        rc, msg = _wait_terminal(base, res["msg_id"], args.wait if args.wait > 0 else 25.0, interval=0.8, token=token)
        print(json.dumps(msg, ensure_ascii=False, indent=2))
        return rc

    rc, payload = build_send_payload(args, cfg)
    if rc != 0:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return rc

    if args.dry_run:
        if not payload["new_chat"] and not payload["conversation_url"] and not payload["task_id"]:
            print(json.dumps({"ok": False, "dry_run": True, "error": "target_required", "payload": payload}, ensure_ascii=False, indent=2))
            return 4
        print(json.dumps({"ok": True, "dry_run": True, "base_url": base, "payload": payload}, ensure_ascii=False, indent=2))
        return 0

    code, res = _post_json(base, "/enqueue", payload, token=token)
    if code != 200 or not res.get("ok"):
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 1

    if args.wait <= 0:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    rc, msg = _wait_terminal(base, res["msg_id"], args.wait, interval=1.0, token=token)
    print(json.dumps(msg, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
