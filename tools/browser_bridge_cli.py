#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web AI 浏览器桥接命令行客户端（配合 tools/browser_bridge_server.py 与 extensions/web-ai-bridge/）。

支持：
- --tabs 只读列出当前已开网页 AI 标签页 ＋ 侧边栏云端最近对话，并自动入本地永久对话链接库
- --catalog 查询本地永久对话链接库（含已留档/未留档状态与历史标题）
- --title <关键词> 按标题模糊定位唯一对话（0 命中或 >=2 命中均非零退出，绝不猜、绝不新建）
- --new --allow-new 显式确认新建对话（防回信误建新对话护栏；可选模式/模型/MCP 芯片硬自检）
- --task-id / --url 精准续聊与 task_id <-> 永久网址自动绑定
- --read 只读拉取目标对话最后几轮；--archive / --archive-missing 后台非打扰 1:1 按需/批量补档
- --file UTF-8 长正文投递（推荐，避免 Windows 命令行转义）
- --origin 自动幂等加 [ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]
- --dry-run 不联网预览完整载荷与防盲投/防误建自检
- --inspect / --reload-ext / --list-sessions / --list-transcripts / --live-state / --health
"""
from __future__ import annotations

import argparse
import json
import os
import re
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


def _norm_q(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _fetch_live_tabs(
    base: str,
    *,
    token: str = "",
    sender: str = "cli",
    expand_sidebar: bool = False,
    scroll_rounds: int = 0,
    wait_sec: float = 20.0,
) -> tuple[int, dict]:
    payload = {
        "action": "tabs",
        "allow_active_tab": True,
        "expand_sidebar": bool(expand_sidebar),
        "scroll_rounds": max(0, min(20, int(scroll_rounds or 0))),
        "sender": sender,
    }
    code, res = _post_json(base, "/enqueue", payload, token=token)
    if code != 200 or not res.get("ok"):
        return 1, res
    return _wait_terminal(base, res["msg_id"], wait_sec, interval=0.5, token=token)


def resolve_by_title(
    base: str,
    keyword: str,
    *,
    token: str = "",
    sender: str = "cli",
    expand_sidebar: bool = False,
    scroll_rounds: int = 0,
    skip_live_tabs: bool = False,
) -> tuple[int, dict]:
    """按标题模糊查找唯一对话（合并实时已开标签页 + 侧边栏云端列表 + 本地永久链接库）。"""
    q = _norm_q(keyword)
    if not q:
        return 2, {"ok": False, "error": "title_keyword_required"}

    by_id: dict[str, dict] = {}
    if not skip_live_tabs:
        try:
            rc_live, live_msg = _fetch_live_tabs(
                base,
                token=token,
                sender=sender,
                expand_sidebar=expand_sidebar,
                scroll_rounds=scroll_rounds,
                wait_sec=18.0,
            )
            if rc_live == 0:
                rd = live_msg.get("result_data") or {}
                for t in rd.get("tabs") or []:
                    cid = str(t.get("conv_id") or "").strip()
                    if not cid:
                        continue
                    by_id[cid] = {
                        "conv_id": cid,
                        "url": f"https://gemini.google.com/app/{cid}",
                        "title": str(t.get("title") or "").strip(),
                        "title_history": [],
                        "sources": ["open_tab"],
                        "active": bool(t.get("active")),
                        "archived": False,
                    }
                for c in rd.get("sidebar_chats") or []:
                    cid = str(c.get("conv_id") or "").strip()
                    if not cid:
                        continue
                    title = str(c.get("title") or "").strip()
                    if cid not in by_id:
                        by_id[cid] = {
                            "conv_id": cid,
                            "url": f"https://gemini.google.com/app/{cid}",
                            "title": title,
                            "title_history": [],
                            "sources": ["sidebar"],
                            "active": False,
                            "archived": False,
                        }
                    else:
                        if "sidebar" not in by_id[cid]["sources"]:
                            by_id[cid]["sources"].append("sidebar")
                        if not by_id[cid]["title"] and title:
                            by_id[cid]["title"] = title
        except Exception:
            pass

    try:
        cat = _get_json(base, "/catalog?limit=500", token=token)
        for item in cat.get("items") or []:
            cid = str(item.get("conv_id") or "").strip()
            if not cid:
                continue
            title = str(item.get("title") or "").strip()
            hist = list(item.get("title_history") or [])
            if cid not in by_id:
                by_id[cid] = {
                    "conv_id": cid,
                    "url": str(item.get("conversation_url") or f"https://gemini.google.com/app/{cid}"),
                    "title": title,
                    "title_history": hist,
                    "sources": list(item.get("sources") or ["catalog"]),
                    "active": False,
                    "archived": bool(item.get("archived")),
                    "turn_count": int(item.get("turn_count") or 0),
                    "md_file": str(item.get("md_file") or ""),
                }
            else:
                if not by_id[cid]["title"] and title:
                    by_id[cid]["title"] = title
                by_id[cid]["title_history"] = hist
                by_id[cid]["archived"] = bool(item.get("archived"))
                by_id[cid]["turn_count"] = int(item.get("turn_count") or 0)
                by_id[cid]["md_file"] = str(item.get("md_file") or "")
    except Exception:
        pass

    matches = []
    for rec in by_id.values():
        hay = " ".join([rec.get("title") or ""] + list(rec.get("title_history") or []))
        if q in _norm_q(hay):
            matches.append(rec)

    if not matches:
        sample = [
            {"conv_id": r["conv_id"], "title": r["title"], "url": r["url"], "sources": r["sources"]}
            for r in list(by_id.values())[:10]
        ]
        return 3, {
            "ok": False,
            "error": "title_not_found",
            "keyword": keyword,
            "detail": f"没找到标题包含「{keyword}」的对话（已查已开标签页、侧边栏与永久链接库）；拒绝猜目标或新建对话",
            "candidates_sample": sample,
        }
    if len(matches) > 1:
        return 3, {
            "ok": False,
            "error": "title_ambiguous",
            "keyword": keyword,
            "count": len(matches),
            "detail": f"标题包含「{keyword}」的对话命中 {len(matches)} 条，请用更精确关键词或 --url 指定，绝不猜测",
            "candidates": matches,
        }
    hit = matches[0]
    return 0, {"ok": True, "matched": hit, "url": hit["url"], "title": hit["title"], "conv_id": hit["conv_id"]}


def build_send_payload(args, cfg: dict) -> tuple[int, dict]:
    raw_text = ""
    if args.file:
        raw_text = Path(args.file).read_text(encoding="utf-8-sig")
    elif args.text:
        raw_text = args.text
    raw_text = raw_text.strip()
    if not raw_text:
        return 2, {"ok": False, "error": "text_or_file_required"}

    allow_new = bool(getattr(args, "allow_new", False)) or bool(str(getattr(args, "confirmed_by", "") or "").strip())
    if args.new and args.url:
        return 2, {
            "ok": False,
            "error": "conflicting_target",
            "detail": "--new 与 --url 互斥；续聊请去掉 --new，新建请去掉 --url",
        }
    if args.new and not allow_new:
        return 4, {
            "ok": False,
            "error": "new_chat_confirmation_required",
            "detail": "回信/续聊默认禁止新建对话；如确需新建请显式加 --allow-new（或 --confirmed-by）。查找已有对话请运行 --tabs 或 --catalog",
        }

    if args.origin:
        raw_text = OE.wrap(raw_text, OE.new_envelope(task_id=args.task_id, peer_agent=args.origin))

    from_addr = str(getattr(args, "from_addr", "") or "").strip()
    from_title = str(getattr(args, "from_title", "") or "").strip()
    reply_mode = "none" if bool(getattr(args, "no_reply", False)) else "required"
    try:
        import msg_envelope as ME  # local sibling
        from_addr = ME.infer_from_addr(from_addr)
        if from_addr or reply_mode == "none":
            raw_text = ME.append_reply_card(
                raw_text,
                from_addr=from_addr,
                to_addr="cloud|web_ai|mcp",
                sender_title=from_title,
                one_line=True,
                reply_mode=reply_mode,
            )
    except Exception:
        pass

    keep_lines = bool(getattr(args, "keep_lines", False))
    if not keep_lines:
        # 仅压缩正文多行，保留首行 ORIGIN 名牌与 〔...〕 信封结构；扩展插入 Quill 时逐行安全写入防丢行。
        raw_text = _compress_body_preserving_envelope(raw_text)

    mention_prefix = str(args.mention_prefix or cfg.get("default_mention_prefix") or "").strip()
    mention_query = str(args.mention_query or cfg.get("default_mention_query") or "").strip()
    mention_match = str(args.mention_match or cfg.get("default_mention_match") or "").strip()

    text = raw_text
    if mention_prefix:
        # 先剥除重复的开头 @前缀，防止多次包装叠加
        dup_pat = re.compile(r"^(?:\s*" + re.escape(mention_prefix) + r"[\s:：,-]*)+", re.IGNORECASE)
        stripped = dup_pat.sub("", text).lstrip()
        if (not args.no_mcp) and stripped:
            sep = "\n" if OE.parse(stripped) else " "
            text = f"{mention_prefix}{sep}{stripped}"
        elif not args.no_mcp:
            text = mention_prefix
        else:
            text = stripped or text

    has_mention_cfg = bool(mention_query or mention_match or mention_prefix)
    require_mcp = bool(args.require_mcp or ((not args.no_mcp) and has_mention_cfg and (not args.allow_plain_mcp)))

    payload: dict = {
        "action": "send",
        "conversation_url": args.url,
        "new_chat": bool(args.new),
        "allow_new": allow_new,
        "confirmed_by": str(getattr(args, "confirmed_by", "") or "").strip(),
        "text": text,
        "sender": args.sender or args.origin or "cli",
        "task_id": args.task_id,
        "title": str(getattr(args, "_resolved_title", "") or "").strip(),
        "from_addr": from_addr,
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
    ap.add_argument("--new", "--new-window", dest="new", action="store_true", help="新建对话（必须显式配合 --allow-new 或 --confirmed-by，防止回信误建）")
    ap.add_argument("--allow-new", action="store_true", help="显式确认允许新建对话（仅用户明确要求新建时使用）")
    ap.add_argument("--confirmed-by", default="", help="显式新建确认人，等价于 --allow-new")
    ap.add_argument("--no-ask", action="store_true", help="非交互模式（找不到目标立即停下，不猜不新建）")
    ap.add_argument("--ask", action="store_true", help="通过系统通用选窗卡片点选目标网页对话，或一键新建网页对话")
    ap.add_argument("--card-timeout", type=float, default=300.0, help="等待系统选窗卡片的秒数（默认 300）")
    ap.add_argument("--no-mcp", action="store_true", help="显式不自动挂载 MCP 芯片（新建与续聊均适用）")
    ap.add_argument("--require-mcp", action="store_true", help="强制要求成功选中 MCP 芯片，否则拒发")
    ap.add_argument("--allow-plain-mcp", action="store_true", help="未命中芯片下拉时允许降级纯文本发送")
    ap.add_argument("--mention-prefix", default="", help="发送时自动补的 @ 触发前缀（如 '@My Hub Mcp'，新建与续聊均生效）")
    ap.add_argument("--mention-query", default="", help="触发 @ 下拉后逐字输入的过滤关键词（如 'hub'）")
    ap.add_argument("--mention-match", default="", help="匹配下拉项与已挂芯片的关键词（如 'My Hub Mcp'）")
    ap.add_argument("--from-addr", default="", help="发件方回程地址（leg/host/session 或 leg|host|session），自动附带标准回信卡")
    ap.add_argument("--from-title", default="", help="发件窗口可读标题（写入回信卡，防回错旧窗）")
    ap.add_argument("--no-reply", action="store_true", help="显式声明无需跨窗回信（回信卡标「无需回信」且不附回传命令；默认完成后回传原窗）")
    ap.add_argument("--url", default="", help="精确目标对话 URL")
    ap.add_argument("--title", default="", help="按对话标题模糊查找唯一对话（不带正文则只查不发；唯一命中可续投或留档）")
    ap.add_argument("--text", default="", help="消息正文")
    ap.add_argument("--file", default="", help="从 UTF-8 文件读取消息正文（推荐）")
    ap.add_argument("--keep-lines", action="store_true", help="正文也保留原始换行（默认仅压正文为单行并保留首部 ORIGIN/信封行结构）")
    ap.add_argument("--origin", default="", help="发件同僚角色名；自动幂等加首行 ORIGIN 信任名牌")
    ap.add_argument("--sender", default="", help="发件人标签")
    ap.add_argument("--task-id", default="", help="任务号（自动绑定与复用永久对话网址）")
    ap.add_argument("--mode", default="", help="要求页面模式（如 '任务'）")
    ap.add_argument("--model", default="", help="要求页面模型名称")
    ap.add_argument("--allow-active-tab", action="store_true", help="兼容保留项；普通 send 严禁盲投当前页")
    ap.add_argument("--wait", type=float, default=0.0, help="等待回执的秒数（如 25）")
    ap.add_argument("--dry-run", action="store_true", help="离线预览将投递的载荷，不连服务不发送")
    ap.add_argument("--tabs", action="store_true", help="只读列出已开网页 AI 标签页 ＋ 侧边栏云端最近对话，并自动入链接库")
    ap.add_argument("--expand-sidebar", action="store_true", help="配合 --tabs / --title：若侧边栏折叠则临时展开读取再恢复")
    ap.add_argument("--scroll-sidebar", type=int, default=0, help="配合 --tabs / --title：温和向下滚侧边栏 N 次以拉取更早对话（默认 0）")
    ap.add_argument("--catalog", action="store_true", help="只读查询本地永久对话链接库（catalog.json，含已留档状态）")
    ap.add_argument("--catalog-only", action="store_true", help="配合 --title：只查本地永久链接库，不触发扩展实时轮询")
    ap.add_argument("--archived", default="all", choices=["all", "yes", "no"], help="配合 --catalog：按留档状态筛选")
    ap.add_argument("--limit", type=int, default=50, help="配合 --catalog 或 --archive-missing：返回/处理条数上限")
    ap.add_argument("--read", action="store_true", help="只读读取目标对话最后几轮内容（不发送消息）")
    ap.add_argument("--turns", type=int, default=4, help="配合 --read：读最后几轮（1-8，默认 4）")
    ap.add_argument("--archive", action="store_true", help="按需对指定对话（--url / --task-id / --title）执行后台非打扰 1:1 完整留档")
    ap.add_argument("--archive-missing", action="store_true", help="安全批量补档：刷链接库后对未留档对话逐条后台静默留档（默认每次最多 5 条）")
    ap.add_argument("--scroll-top", type=int, default=6, help="配合 --archive / --archive-missing：温和上滚补全早期轮次次数（默认 6）")
    ap.add_argument("--interval", type=float, default=3.5, help="配合 --archive-missing：每条之间的安全间隔秒数（默认 3.5）")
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

    if args.catalog:
        qs = urllib.parse.urlencode({
            "q": args.title or "",
            "archived": args.archived,
            "limit": max(1, min(500, int(args.limit or 50))),
        })
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "catalog", "url": base + "/catalog?" + qs}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(_get_json(base, "/catalog?" + qs, token=token), ensure_ascii=False, indent=2))
        return 0

    if args.tabs:
        payload = {
            "action": "tabs",
            "allow_active_tab": True,
            "expand_sidebar": bool(args.expand_sidebar),
            "scroll_rounds": max(0, min(20, int(args.scroll_sidebar or 0))),
            "sender": args.sender or "cli",
        }
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "base_url": base, "payload": payload}, ensure_ascii=False, indent=2))
            return 0
        rc, msg = _fetch_live_tabs(
            base,
            token=token,
            sender=args.sender or "cli",
            expand_sidebar=args.expand_sidebar,
            scroll_rounds=args.scroll_sidebar,
            wait_sec=args.wait if args.wait > 0 else 20.0,
        )
        if rc == 0:
            rd = msg.get("result_data") or {}
            print(json.dumps({
                "ok": True,
                "tabs": rd.get("tabs") or [],
                "sidebar_chats": rd.get("sidebar_chats") or [],
                "active_conv_id": rd.get("active_conv_id") or "",
            }, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(msg, ensure_ascii=False, indent=2))
        return rc

    if args.archive_missing:
        batch_limit = max(1, min(20, int(args.limit if args.limit != 50 else 5)))
        if args.dry_run:
            print(json.dumps({
                "ok": True,
                "dry_run": True,
                "action": "archive_missing",
                "limit": batch_limit,
                "scroll_top": max(0, min(15, int(args.scroll_top))),
                "interval": max(1.0, float(args.interval)),
            }, ensure_ascii=False, indent=2))
            return 0
        rc_tabs, msg_tabs = _fetch_live_tabs(
            base,
            token=token,
            sender=args.sender or "cli",
            expand_sidebar=args.expand_sidebar,
            scroll_rounds=args.scroll_sidebar,
            wait_sec=18.0,
        )
        if rc_tabs != 0:
            print(json.dumps({
                "ok": False,
                "error": "extension_offline_or_tabs_failed",
                "detail": "无法刷新浏览器标签页（扩展离线或未响应），已中止批量补档以避免逐条超时",
                "tabs_result": msg_tabs,
            }, ensure_ascii=False, indent=2))
            return 1
        try:
            ls = _get_json(base, "/live-state", token=token)
            if ls.get("streaming") or ls.get("approval_active"):
                print(json.dumps({
                    "ok": False,
                    "error": "agent_busy_skip_batch_archive",
                    "detail": "检测到当前有网页对话正在生成或等待授权，为免打扰已暂停批量补档",
                    "live_state": ls,
                }, ensure_ascii=False, indent=2))
                return 4
        except Exception:
            pass
        cat = _get_json(base, f"/catalog?archived=no&limit={batch_limit}", token=token)
        targets = cat.get("items") or []
        results = []
        for idx, item in enumerate(targets):
            if idx > 0 and args.interval > 0:
                time.sleep(max(1.0, float(args.interval)))
            u = item.get("conversation_url") or ""
            if not u:
                continue
            code, res = _post_json(base, "/enqueue", {
                "action": "archive",
                "conversation_url": u,
                "scroll_rounds": max(0, min(15, int(args.scroll_top))),
                "sender": args.sender or "cli",
            }, token=token)
            if code != 200 or not res.get("ok"):
                results.append({"conv_id": item.get("conv_id"), "title": item.get("title"), "ok": False, "error": res})
                continue
            rc_a, msg_a = _wait_terminal(base, res["msg_id"], args.wait if args.wait > 0 else 45.0, interval=0.8, token=token)
            rd = msg_a.get("result_data") or {}
            results.append({
                "conv_id": item.get("conv_id"),
                "url": u,
                "title": rd.get("title") or item.get("title") or "",
                "ok": rc_a == 0,
                "detail": msg_a.get("detail") or msg_a.get("error") or "",
                "turn_count": rd.get("turn_count"),
                "md_file": rd.get("md_file") or "",
            })
        print(json.dumps({
            "ok": True,
            "requested": len(targets),
            "archived_ok": sum(1 for r in results if r.get("ok")),
            "results": results,
        }, ensure_ascii=False, indent=2))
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

    args._resolved_title = ""
    if args.ask and not args.no_ask and not args.url and not args.new:
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "ask_card", "base_url": base}, ensure_ascii=False, indent=2))
            return 0
        import ask_card as _ask_card  # noqa: E402
        live_tabs: list[dict] = []
        sidebar_chats: list[dict] = []
        catalog_items: list[dict] = []
        try:
            rc_t, msg_t = _fetch_live_tabs(
                base,
                token=token,
                sender=args.sender or "cli",
                expand_sidebar=args.expand_sidebar,
                scroll_rounds=args.scroll_sidebar,
                wait_sec=12.0,
            )
            if rc_t == 0:
                rd = msg_t.get("result_data") or {}
                live_tabs = list(rd.get("tabs") or [])
                sidebar_chats = list(rd.get("sidebar_chats") or [])
        except Exception:
            pass
        try:
            cat = _get_json(base, "/catalog?limit=30", token=token)
            catalog_items = list(cat.get("items") or [])
        except Exception:
            pass

        seen_urls: set[str] = set()
        groups: list[dict] = []
        tab_opts: list[dict] = []
        for tab in live_tabs:
            u = str(tab.get("url") or "").strip()
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            title = str(tab.get("title") or "").strip() or u
            tags = ["当前页"] if tab.get("active") else ["已打开"]
            tab_opts.append({"id": u, "label": title[:48], "description": u, "tags": tags})
        if tab_opts:
            groups.append({"title": "已开网页标签页", "kind": "session", "options": tab_opts})

        recent_opts: list[dict] = []
        for item in sidebar_chats:
            u = str(item.get("url") or item.get("conversation_url") or "").strip()
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            title = str(item.get("title") or "").strip() or u
            recent_opts.append({"id": u, "label": title[:48], "description": u, "tags": ["云端"]})
        for item in catalog_items:
            u = str(item.get("conversation_url") or item.get("url") or "").strip()
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            title = str(item.get("title") or "").strip() or u
            recent_opts.append({"id": u, "label": title[:48], "description": u, "tags": ["链接库"]})

        new_web_opt = {
            "id": "__new__:browser",
            "action": "new_window",
            "app": "browser",
            "label": "＋ 新建网页对话并投递",
            "description": "在云端网页 AI 新建一个对话并发送本条消息",
            "tags": ["新建", "直投"],
        }
        recent_opts.append(new_web_opt)
        groups.append({"title": "云端网页对话", "kind": "session", "options": recent_opts})

        try:
            picked = _ask_card.choose_from_groups(
                groups,
                timeout=args.card_timeout,
                title="选择接收消息的网页 AI 对话",
                asker=args.sender or "browser_bridge_cli",
            )
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"ok": False, "error": "card_unavailable", "detail": str(exc)}, ensure_ascii=False, indent=2))
            return 5
        if picked is None:
            print(json.dumps({"ok": False, "error": "choice_incomplete", "detail": "选窗已取消或超时"}, ensure_ascii=False, indent=2))
            return 5
        if picked.get("action") == "new_window" or str(picked.get("id") or "").startswith("__new__:"):
            args.new = True
            args.allow_new = True
        else:
            args.url = str(picked.get("id") or "")
            args._resolved_title = str(picked.get("label") or "")

    if args.title:
        if args.new:
            print(json.dumps({"ok": False, "error": "conflicting_target", "detail": "--title 与 --new 互斥"}, ensure_ascii=False, indent=2))
            return 2
        if args.url:
            print(json.dumps({"ok": False, "error": "conflicting_target", "detail": "--title 与 --url 互斥"}, ensure_ascii=False, indent=2))
            return 2
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "resolve_title", "title": args.title}, ensure_ascii=False, indent=2))
            return 0
        rc_t, info_t = resolve_by_title(
            base,
            args.title,
            token=token,
            sender=args.sender or "cli",
            expand_sidebar=args.expand_sidebar,
            scroll_rounds=args.scroll_sidebar,
            skip_live_tabs=bool(args.catalog_only),
        )
        if rc_t != 0:
            print(json.dumps(info_t, ensure_ascii=False, indent=2))
            return rc_t
        args.url = info_t["url"]
        args._resolved_title = info_t.get("title") or ""
        if not args.text and not args.file and not args.read and not args.inspect and not args.archive:
            print(json.dumps(info_t, ensure_ascii=False, indent=2))
            return 0

    if args.archive:
        payload = {
            "action": "archive",
            "conversation_url": args.url,
            "task_id": args.task_id,
            "scroll_rounds": max(0, min(15, int(args.scroll_top))),
            "sender": args.sender or "cli",
        }
        if args.dry_run:
            if not args.url and not args.task_id:
                print(json.dumps({"ok": False, "dry_run": True, "error": "target_required", "payload": payload}, ensure_ascii=False, indent=2))
                return 4
            print(json.dumps({"ok": True, "dry_run": True, "base_url": base, "payload": payload}, ensure_ascii=False, indent=2))
            return 0
        if not args.url and not args.task_id:
            print(json.dumps({"ok": False, "error": "target_required", "detail": "--archive 必须指定 --url、--title 或已绑定的 --task-id"}, ensure_ascii=False, indent=2))
            return 4
        code, res = _post_json(base, "/enqueue", payload, token=token)
        if code != 200 or not res.get("ok"):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 1
        rc, msg = _wait_terminal(base, res["msg_id"], args.wait if args.wait > 0 else 45.0, interval=0.8, token=token)
        print(json.dumps(msg, ensure_ascii=False, indent=2))
        return rc

    if args.read:
        payload = {
            "action": "read",
            "conversation_url": args.url,
            "task_id": args.task_id,
            "allow_active_tab": True,
            "turns": max(1, min(8, int(args.turns or 4))),
            "sender": args.sender or "cli",
        }
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "base_url": base, "payload": payload}, ensure_ascii=False, indent=2))
            return 0
        code, res = _post_json(base, "/enqueue", payload, token=token)
        if code != 200 or not res.get("ok"):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 1
        rc, msg = _wait_terminal(base, res["msg_id"], args.wait if args.wait > 0 else 20.0, interval=0.8, token=token)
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
