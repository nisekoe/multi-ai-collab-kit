"""选窗卡片服务的本机客户端。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import msg_envelope  # noqa: E402
import paths  # noqa: E402
import service_ensure  # noqa: E402

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def normalize_workspace_uri(raw_path: str, default_uri: str = "") -> str:
    """将本地目录或 file:// URI 统一规整为 Antigravity 接受的标准 file:/// URI（含相对路径解析与 URI 百分号编码）。"""
    s = (raw_path or "").strip()
    if not s:
        return default_uri or _default_new_workspace()
    if s.lower().startswith("file://"):
        return s
    p = Path(s).expanduser()
    if not p.is_absolute():
        p = p.resolve()
    uri = p.as_uri()
    if len(uri) >= 10 and uri.startswith("file:///") and uri[9] == ":":
        uri = "file:///" + uri[8].lower() + uri[9:]
    return uri


def resolve_direct_antigravity_target(adapter, want: str):
    """按 UUID / 别名 / 精确标题 / 唯一关键词直解析目标 Antigravity 窗口（0 命中或多窗重名拒猜）。"""
    import antigravity_adapter

    if _UUID_RE.match(want):
        res = adapter.resolve(explicit_id=want)
        return res.ok, res.candidate, res.matched_by, res.code, res.detail, res.candidates

    res = adapter.resolve(alias_or_name=want)
    if res.ok and res.candidate is not None:
        return True, res.candidate, res.matched_by, res.code, res.detail, res.candidates

    if res.matched_by == "truncated_block" and len(res.candidates) == 1:
        cand = res.candidates[0]
        if antigravity_adapter.normalize_text(cand.display_title) == antigravity_adapter.normalize_text(want):
            vr = adapter.verify_target(cand.id, require_whitelist=False)
            if vr.ok and vr.candidate is not None:
                return True, vr.candidate, "exact_title_confirmed", 0, "ok", [vr.candidate]
            return False, vr.candidate, vr.reason, vr.code, vr.detail, [cand]

    if res.code != antigravity_adapter.EXIT_AMBIGUOUS:
        kw_res = adapter.resolve(keyword=want)
        if kw_res.ok and kw_res.candidate is not None:
            return True, kw_res.candidate, kw_res.matched_by, kw_res.code, kw_res.detail, kw_res.candidates
        # 列表截断（>100 会话）时禁止绕过 truncated_block 自动放行模糊关键词匹配，避免错投旧窗
        res = kw_res

    return False, res.candidate, res.matched_by, res.code, res.detail, res.candidates


def _request_card(payload: dict, flat_options: list[dict], timeout: float) -> dict | None:
    port = paths.card_port()
    if not 1 <= port <= 65535 or timeout <= 0:
        raise ValueError("CARD_PORT 或选窗等待时间无效")
    if not flat_options:
        raise ValueError("卡片选项不能为空")
    ok, detail = service_ensure.ensure("card_service")
    if not ok:
        raise OSError(f"选窗卡片服务未生效，尝试自动拉起失败：{detail}")
    base = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))

    def request(path, body=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = Request(base + path, data=data, headers={"Content-Type": "application/json"})
        with opener.open(req, timeout=5) as response:
            result = json.load(response)
        if not isinstance(result, dict):
            raise ValueError("卡片服务返回了无法识别的结果")
        return result

    card = request("/api/request", payload)
    if not isinstance(card.get("id"), str) or not card["id"]:
        raise ValueError("卡片服务没有返回请求编号")
    print("卡片已交给宿主服务，等待你选择。", file=sys.stderr, flush=True)
    path = "/api/result?" + urlencode({"id": card["id"]})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = request(path)
        if result.get("status") == "answered":
            choice = result.get("choice")
            if type(choice) is not int or not 0 <= choice < len(flat_options):
                raise ValueError("卡片回答不对应请求里的选项")
            picked = flat_options[choice]
            if picked.get("action") == "new_window":
                extra = {"desktop_draft_requested": result.get("desktop_draft_requested") is True}
                if isinstance(result.get("created_session_id"), str) and result["created_session_id"]:
                    extra["created_session_id"] = result["created_session_id"]
                return {**picked, **extra}
            return picked
        if result.get("status") != "pending":
            return None
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    return None


def choose_from_groups(
    groups: list[dict],
    timeout: float = 300.0,
    *,
    title: str = "选择接收消息的 Codex 窗口",
    subtitle: str = "",
    asker: str = "",
    codex_draft_prompt: str = "",
) -> dict | None:
    """发分组单选卡片并返回用户所选的完整选项字典。"""
    normalized: list[dict] = []
    flat: list[dict] = []
    for group in groups:
        opts = [opt for opt in (group.get("options") or []) if isinstance(opt, dict)]
        if not opts:
            continue
        normalized.append({
            "title": group.get("title") or "",
            "kind": group.get("kind") or "",
            "q": group.get("q") or "",
            "options": opts,
        })
        flat.extend(opts)
    payload: dict = {"title": title, "groups": normalized}
    if subtitle:
        payload["subtitle"] = subtitle
    if asker:
        payload["asker"] = asker
    if codex_draft_prompt:
        payload["codex_draft_prompt"] = codex_draft_prompt
    return _request_card(payload, flat, timeout)


def choose(options: list[dict], timeout: float = 300.0) -> str | None:
    """发单选卡片并返回用户所选的窗口标识（兼容旧调用）。"""
    selected = choose_from_groups(
        [{"title": "可投窗口", "options": options}],
        timeout=timeout,
    )
    return selected["id"] if selected is not None else None


NEW_ID = "__new__"


def _default_new_workspace() -> str:
    env_ws = (os.environ.get("ANTIGRAVITY_NEW_WORKSPACE") or "").strip()
    if env_ws:
        return env_ws
    try:
        root, _, _ = paths.resolve_root(for_write=False)
        return root.resolve().as_uri()
    except (paths.RootError, OSError):
        return Path.cwd().resolve().as_uri()


def new_window_option(
    workspace_uri: str,
    *,
    project_id: str = "",
    project_name: str = "",
) -> dict:
    folder = workspace_uri.rstrip("/").split("/")[-1] or workspace_uri
    if project_id:
        label = f"＋ 在「{project_name}」新建窗口" if project_name else "＋ 在本项目新建窗口"
        return {
            "id": f"__new__:{project_id}",
            "action": "new_window",
            "app": "antigravity",
            "project_id": project_id,
            "project": project_name,
            "workspace_uri": workspace_uri,
            "label": label,
            "description": f"在此项目新建对话并保留项目归属（{folder}）",
            "tags": ["新建"],
        }
    return {
        "id": NEW_ID,
        "action": "new_window",
        "app": "antigravity",
        "workspace_uri": workspace_uri,
        "label": "＋ 新建一个窗口",
        "description": f"在 {folder} 工作区新建（{workspace_uri}）",
        "tags": ["新建"],
    }


def create_conversation(workspace_uri: str, *, project_id: str = "", title: str = "") -> str:
    """按工作区新建会话，并保留对应项目归属。"""
    import antigravity_adapter

    client = antigravity_adapter.build_transport_client()
    data = client.create_conversation(workspace_uri, project_id=project_id, title=title)
    conv_id = str((data or {}).get("cascadeId") or "").strip()
    if not conv_id:
        raise ValueError("Antigravity 没有返回 cascadeId")
    return conv_id


def _load_projects(projects_dir: Path | None = None) -> list[dict]:
    """读取本机 Antigravity 全部用户项目（排除 sidecar 内部插件项目），含工作区 URI。"""
    base = projects_dir if projects_dir is not None else (Path.home() / ".gemini" / "config" / "projects")
    if not base.is_dir():
        return []
    items: list[dict] = []
    for path in sorted(base.glob("*.json")):
        try:
            project = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(project, dict):
            continue
        if project.get("sidecar"):
            continue
        pid = str(project.get("id") or "").strip()
        name = str(project.get("name") or "").strip()
        if not pid or not name:
            continue
        uris: list[str] = []
        resources = (project.get("projectResources") or {}).get("resources")
        if isinstance(resources, list):
            for res in resources:
                if not isinstance(res, dict):
                    continue
                cand = res.get("folderUri")
                if isinstance(cand, str) and cand.strip() and cand.strip() not in uris:
                    uris.append(cand.strip())
                git_folder = res.get("gitFolder")
                if isinstance(git_folder, dict):
                    gcand = git_folder.get("folderUri")
                    if isinstance(gcand, str) and gcand.strip() and gcand.strip() not in uris:
                        uris.append(gcand.strip())
        items.append({
            "id": pid,
            "name": name,
            "workspace_uris": uris,
            "workspace_uri": uris[0] if uris else "",
        })
    return items


def _project_titles(projects_dir: Path | None = None) -> dict:
    titles: dict[str, str] = {}
    for proj in _load_projects(projects_dir):
        titles.setdefault(proj["id"], proj["name"])
    return titles


def _norm_project_key(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())


def resolve_antigravity_project(
    query: str,
    *,
    projects_dir: Path | None = None,
) -> tuple[dict | None, list[dict]]:
    """按项目 ID / 精确项目名 / 唯一子串解析 Antigravity 项目，0 命中或重名均拒猜。"""
    raw = str(query or "").strip()
    if not raw:
        return None, []
    projects = _load_projects(projects_dir)
    for proj in projects:
        if proj["id"] == raw:
            return proj, [proj]
    q_key = _norm_project_key(raw)
    exact = [p for p in projects if _norm_project_key(p["name"]) == q_key]
    if len(exact) == 1:
        return exact[0], exact
    if len(exact) > 1:
        return None, exact
    sub = [p for p in projects if q_key in _norm_project_key(p["name"])]
    if len(sub) == 1:
        return sub[0], sub
    return None, sub


def antigravity_groups(
    limit_each: int = 6,
    *,
    binding: str = "",
    include_new: bool = True,
    default_workspace: str = "",
    priority_project_id: str = "",
    projects_dir: Path | None = None,
) -> list[dict]:
    import antigravity_adapter

    client = antigravity_adapter.build_transport_client()
    summaries = (client.get_conversations() or {}).get("trajectorySummaries")
    if not isinstance(summaries, dict):
        raise ValueError("Antigravity 没有返回对话清单")
    projects_list = _load_projects(projects_dir)
    proj_by_id = {p["id"]: p for p in projects_list}
    titles = {p["id"]: p["name"] for p in projects_list}
    eff_ws = default_workspace or _default_new_workspace()
    outside = "outside-of-project"
    newest = datetime.now(timezone.utc)
    fresh = []
    buckets: dict[str, list[dict]] = {p["id"]: [] for p in projects_list}
    for target, summary in summaries.items():
        if not isinstance(summary, dict):
            continue
        annotations = summary.get("annotations") or {}
        metadata = summary.get("trajectoryMetadata") or {}
        if not isinstance(annotations, dict) or annotations.get("archived"):
            continue
        project = str(metadata.get("projectId") or outside) if isinstance(metadata, dict) else outside
        state = str(summary.get("status") or "").removeprefix("CASCADE_RUN_STATUS_")
        created = str(summary.get("createdTime") or "")
        age = None
        try:
            age = newest - datetime.fromisoformat(created.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            pass
        is_fresh = age is not None and timedelta(0) <= age <= timedelta(minutes=30)
        tags = ["跑着" if state and state != "IDLE" else "空闲"]
        if is_fresh:
            tags.insert(0, "新窗口")
        if binding and target == binding:
            tags.append("当前绑定")
        row = {
            "id": target,
            "label": str(annotations.get("title") or summary.get("summary") or target[:8])[:40],
            "description": ("刚开的 · " if is_fresh else "") + "建 " + created[:16],
            "tags": tags,
            "_last": str(summary.get("lastModifiedTime") or created),
        }
        if is_fresh:
            fresh.append(row)
        buckets.setdefault(project, []).append(row)

    def by_activity(rows):
        return sorted(rows, key=lambda item: item["_last"], reverse=True)

    def options(rows):
        return [{key: value for key, value in row.items() if key != "_last"} for row in rows[:limit_each]]

    fresh = by_activity(fresh)[:limit_each]
    picked_ids = {row["id"] for row in fresh}
    groups = []
    if fresh:
        groups.append({"title": "刚开的窗口（30 分钟内）", "kind": "session", "options": options(fresh)})

    active_projects = [
        pid for pid in buckets
        if pid != outside and buckets[pid]
    ]
    empty_projects = [
        pid for pid in buckets
        if pid != outside and not buckets[pid]
    ]
    active_projects.sort(key=lambda pid: max(row["_last"] for row in buckets[pid]), reverse=True)
    empty_projects.sort(key=lambda pid: titles.get(pid, pid).casefold())
    ordered_projects = active_projects + empty_projects
    if priority_project_id and priority_project_id in ordered_projects:
        ordered_projects.remove(priority_project_id)
        ordered_projects.insert(0, priority_project_id)
    if outside in buckets:
        ordered_projects.append(outside)

    for project in ordered_projects:
        rows = by_activity(row for row in buckets[project] if row["id"] not in picked_ids)
        if rows:
            rows[0]["tags"].insert(0, "最近活跃")
        opts = options(rows)
        if include_new:
            if project == outside:
                opts.append(new_window_option(eff_ws))
            else:
                proj_info = proj_by_id.get(project) or {}
                proj_name = titles.get(project, "未命名项目")
                proj_ws = proj_info.get("workspace_uri") or eff_ws
                opts.append(new_window_option(proj_ws, project_id=project, project_name=proj_name))
        if not opts:
            continue
        title = "会话区（不属于项目）" if project == outside else titles.get(project, "未命名项目")
        groups.append({"title": title, "kind": "session" if project == outside else "project", "options": opts})
    return groups


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Antigravity 选窗与直投/奉命直建新窗入口")
    parser.add_argument("--from-antigravity", required=True, action="store_true")
    parser.add_argument("--binding", default="")
    parser.add_argument("--title", default="选择对话窗口")
    parser.add_argument("--asker", default="assistant")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--send-file", default="", help="把该文件内容投递到目标窗口（带人点名确认）")
    parser.add_argument("--send-text", default="", help="把该文本投递到目标窗口（带人点名确认）")
    parser.add_argument("--peer-agent", default="desktop_bot", help="发件同僚名（配合 --send-file/--send-text）")
    parser.add_argument("--from-addr", default="", help="回程地址（默认自动推导）")
    parser.add_argument("--no-reply", action="store_true",
                        help="显式声明无需跨窗回信（回信卡标「无需回信」且不附回传命令；默认要求完成后回传原窗）")
    parser.add_argument("--no-wait", action="store_true", help="投递后不等待对方回复")
    parser.add_argument("--new", "--new-window", dest="new_window", action="store_true",
                        help="奉命跳过选窗卡，直接按 --new-workspace 新建 Antigravity 窗口（提供 --send-text/--send-file 时顺带投递，省略则仅建空窗）")
    parser.add_argument("--target", default="",
                        help="跳过选窗卡，直接按会话 UUID / 别名 / 精确标题 / 唯一关键词投递")
    parser.add_argument("--reply-to", default="",
                        help="跳过选窗卡，按来件回程地址 antigravity/antigravity/<convId>（也兼容 |/:）回信直投")
    parser.add_argument("--confirmed-by", default="",
                        help="人工点名或授权新建确认人（直投/直建默认 user）")
    parser.add_argument("--basis", default="direct_instruction",
                        help="人工点名或授权新建依据（写入回执审计字段）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只演练目标解析与校验，不弹卡、不建窗、不真发")
    parser.add_argument("--new-workspace", default="",
                        help="新建窗口用的工作区路径或 file:/// URI（默认取 ANTIGRAVITY_NEW_WORKSPACE / 已配置工作根 / 当前目录）")
    parser.add_argument("--project", default="",
                        help="按 Antigravity 项目名/ID 定位目标项目（配 --new 精准归属项目新建；配弹卡置顶该项目）")
    parser.add_argument("--no-new", action="store_true",
                        help="卡片里不给「新建窗口」选项（默认提供，三端统一）")
    args = parser.parse_args(argv)

    target_arg = (args.target or "").strip()
    reply_to_arg = (args.reply_to or "").strip()
    project_arg = (args.project or "").strip()
    if args.new_window and (target_arg or reply_to_arg):
        print("参数冲突：--new/--new-window 不能与 --target 或 --reply-to 同时使用。", file=sys.stderr)
        return 2
    if target_arg and reply_to_arg:
        print("参数冲突：--target 与 --reply-to 不能同时使用。", file=sys.stderr)
        return 2

    resolved_project = None
    if project_arg:
        resolved_project, proj_matches = resolve_antigravity_project(project_arg)
        if resolved_project is None:
            if not proj_matches:
                avail = "、".join(p["name"] for p in _load_projects()[:12]) or "无"
                print(f"未找到名为「{project_arg}」的 Antigravity 项目。当前项目：{avail}", file=sys.stderr)
                return 2
            avail = "；".join(f"{p['name']}({p['id'][:8]})" for p in proj_matches[:8])
            print(f"项目「{project_arg}」命中 {len(proj_matches)} 个项目，请指定更精确名称或 ID：{avail}", file=sys.stderr)
            return 2

    body = args.send_text or ""
    if args.send_file:
        try:
            body = Path(args.send_file).read_text(encoding="utf-8-sig")
        except OSError as exc:
            print(f"读不到正文文件：{exc}", file=sys.stderr)
            return 2

    eff_from_addr = msg_envelope.infer_from_addr(args.from_addr) or None
    reply_mode = "none" if args.no_reply else "required"
    proj_default_ws = (resolved_project or {}).get("workspace_uri") or ""
    new_workspace = normalize_workspace_uri(args.new_workspace, proj_default_ws or _default_new_workspace())

    if args.new_window:
        target_pid = (resolved_project or {}).get("id") or ""
        if args.dry_run:
            out = {
                "ok": True,
                "mode": "create_new",
                "dry_run": True,
                "workspace": new_workspace,
                "project_id": target_pid,
                "project_name": (resolved_project or {}).get("name") or "",
                "from_addr": eff_from_addr or "",
                "has_body": bool(body.strip()),
                "note": "dry-run 演练通过（正式发送将直接新建 Antigravity 窗口并投递，不弹卡片）",
            }
            print(json.dumps(out, ensure_ascii=False))
            return 0
        try:
            if target_pid:
                target = create_conversation(new_workspace, project_id=target_pid)
            else:
                target = create_conversation(new_workspace)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"新建窗口失败：{exc}", file=sys.stderr)
            return 5
        out: dict = {"mode": "create_new", "workspace": new_workspace, "target": target, "created": target}
        if target_pid:
            out["project_id"] = target_pid
            out["project_name"] = (resolved_project or {}).get("name") or ""
        if body.strip():
            import antigravity_adapter
            adapter = antigravity_adapter.AntigravityAdapter()
            code, info = adapter.deliver(
                target,
                body,
                peer_agent=args.peer_agent,
                binding=target,
                from_addr=eff_from_addr,
                confirmed=True,
                confirmed_by=(args.confirmed_by or "user").strip(),
                confirmed_basis=f"direct_new:{args.basis}",
                wait_for_reply=not args.no_wait,
                dry_run=False,
                reply_mode=reply_mode,
            )
            out["delivery"] = info
            print(json.dumps(out, ensure_ascii=False))
            return code
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if reply_to_arg or target_arg:
        want = target_arg
        mode_tag = "direct_target"
        if reply_to_arg:
            route = msg_envelope.split_addr(reply_to_arg)
            if route.get("leg") != "antigravity" or not route.get("sessionId"):
                print(f"--reply-to 必须指向 antigravity 会话地址（如 antigravity/antigravity/<convId>）：{reply_to_arg}", file=sys.stderr)
                return 2
            want = route["sessionId"]
            mode_tag = "reply_to"
        import antigravity_adapter
        adapter = antigravity_adapter.AntigravityAdapter()
        ok, cand, matched_by, code, detail, candidates = resolve_direct_antigravity_target(adapter, want)
        if not ok or cand is None:
            cands = [
                {"id": c.id[:8], "title": c.display_title, "status": c.status, "cwd": c.cwd}
                for c in (candidates or [])[:12]
            ]
            print(json.dumps({
                "ok": False,
                "mode": mode_tag,
                "query": want,
                "code": code,
                "matched_by": matched_by,
                "detail": detail,
                "candidates": cands,
            }, ensure_ascii=False))
            return int(code or 2)
        out = {
            "mode": mode_tag,
            "query": want,
            "matched_title": cand.display_title,
            "matched_by": matched_by,
            "target": cand.id,
            "dry_run": bool(args.dry_run),
        }
        if body.strip():
            d_code, info = adapter.deliver(
                cand.id,
                body,
                peer_agent=args.peer_agent,
                binding=args.binding or cand.id,
                from_addr=eff_from_addr,
                confirmed=True,
                confirmed_by=(args.confirmed_by or ("reply_to" if reply_to_arg else "user")).strip(),
                confirmed_basis=f"{mode_tag}:{args.basis}",
                wait_for_reply=not args.no_wait,
                dry_run=bool(args.dry_run),
                reply_mode=reply_mode,
            )
            out["delivery"] = info
            print(json.dumps(out, ensure_ascii=False))
            return d_code
        print(json.dumps(out, ensure_ascii=False))
        return 0

    try:
        try:
            groups = antigravity_groups(
                binding=args.binding,
                include_new=not args.no_new,
                default_workspace=new_workspace,
                priority_project_id=(resolved_project or {}).get("id") or "",
            )
        except TypeError:
            groups = antigravity_groups(binding=args.binding)
        if args.no_new:
            cleaned_groups = []
            for grp in groups:
                opts = [
                    o for o in (grp.get("options") or [])
                    if o.get("action") != "new_window"
                    and o.get("id") != NEW_ID
                    and not str(o.get("id") or "").startswith("__new__:")
                ]
                if opts:
                    cleaned_groups.append({**grp, "options": opts})
            groups = cleaned_groups
        else:
            groups = [{"title": "新建窗口", "kind": "action",
                       "options": [new_window_option(new_workspace)]}] + groups
        if not groups:
            print("没有候选，不出卡。", file=sys.stderr)
            return 3
        if args.dry_run:
            print(json.dumps({"ok": True, "mode": "card_dry_run", "groups": len(groups)}, ensure_ascii=False))
            return 0
        selected = choose_from_groups(groups, args.timeout, title=args.title, asker=args.asker)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"无法完成选窗：{exc}", file=sys.stderr)
        return 5
    if selected is None:
        return 5
    target = selected["id"]
    is_new_pick = (
        target == NEW_ID
        or selected.get("action") == "new_window"
        or str(target).startswith("__new__:")
    )
    if is_new_pick:
        pick_pid = str(selected.get("project_id") or "").strip()
        pick_ws = str(selected.get("workspace_uri") or "").strip() or new_workspace
        try:
            if pick_pid:
                target = create_conversation(pick_ws, project_id=pick_pid)
            else:
                target = create_conversation(pick_ws)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"新建窗口失败：{exc}", file=sys.stderr)
            return 5
    flat = [item for group in groups for item in group["options"]]
    selected_id = selected.get("id")
    choice_idx = next((i for i, item in enumerate(flat) if item.get("id") == selected_id), -1)
    out = {"choice": choice_idx, "option": selected["label"], "target": target}
    if target != selected["id"]:
        out["created"] = target
    if body.strip():
        import antigravity_adapter
        adapter = antigravity_adapter.AntigravityAdapter()
        code, info = adapter.deliver(
            target,
            body,
            peer_agent=args.peer_agent,
            binding=args.binding or target,
            from_addr=eff_from_addr,
            confirmed=True,
            confirmed_by="card_pick",
            confirmed_basis=f"card_pick:{args.asker}:{selected['id'][:8]}",
            wait_for_reply=not args.no_wait,
            reply_mode=reply_mode,
        )
        out["delivery"] = info
        print(json.dumps(out, ensure_ascii=False))
        return code
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
