"""选窗卡片服务的本机客户端。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import paths  # noqa: E402
import service_ensure  # noqa: E402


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


def _porta_get(path: str, timeout: float) -> dict:
    opener = build_opener(ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:3170{path}", timeout=timeout) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise ValueError("Porta 返回了无法识别的结果")
    return result


NEW_ID = "__new__"


def _default_new_workspace() -> str:
    env_ws = (os.environ.get("PORTA_NEW_WORKSPACE") or "").strip()
    if env_ws:
        return env_ws
    try:
        root, _, _ = paths.resolve_root(for_write=False)
        return root.resolve().as_uri()
    except (paths.RootError, OSError):
        return Path.cwd().resolve().as_uri()


def _porta_post(path: str, obj: dict, timeout: float = 30.0) -> dict:
    opener = build_opener(ProxyHandler({}))
    req = Request(
        f"http://127.0.0.1:3170{path}",
        data=json.dumps(obj).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=timeout) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise ValueError("Porta 创建窗口返回了无法识别的结果")
    return result


def new_window_option(workspace_uri: str) -> dict:
    folder = workspace_uri.rstrip("/").split("/")[-1] or workspace_uri
    return {
        "id": NEW_ID,
        "label": "＋ 新建一个窗口",
        "description": f"在 {folder} 工作区新建（{workspace_uri}）",
        "tags": ["新建"],
    }


def create_conversation(workspace_uri: str, *, project_id: str = "", title: str = "") -> str:
    """按工作区新建 Antigravity 会话：优先走直连官方 CreateConversation 绑定 projectId，回退 Porta。"""
    try:
        import porta_adapter  # noqa: WPS433

        client = porta_adapter.build_transport_client()
        if hasattr(client, "create_conversation"):
            data = client.create_conversation(workspace_uri, project_id=project_id, title=title)
            conv_id = str((data or {}).get("cascadeId") or "").strip()
            if conv_id:
                return conv_id
    except Exception:
        pass
    payload: dict = {"workspaceFolderAbsoluteUri": workspace_uri}
    if project_id:
        payload["projectId"] = project_id
    if title:
        payload["title"] = title
    data = _porta_post("/api/conversations", payload)
    conv_id = str(data.get("cascadeId") or "")
    if not conv_id:
        raise ValueError("Porta 没有返回 cascadeId")
    return conv_id


def _project_titles() -> dict:
    try:
        projects = _porta_get("/api/projects", timeout=10)
    except (OSError, ValueError):
        projects = {}
    titles: dict[str, str] = {}
    for project in (projects.get("projects") or projects.get("items") or []):
        if isinstance(project, dict):
            key = project.get("id") or project.get("projectId")
            name = project.get("name") or project.get("title")
            if key and name:
                titles[str(key)] = str(name)
    for path in (Path.home() / ".gemini" / "config" / "projects").glob("*.json"):
        try:
            project = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(project, dict) and project.get("id") and project.get("name"):
            titles.setdefault(str(project["id"]), str(project["name"]))
    return titles


def porta_groups(limit_each: int = 6, *, binding: str = "") -> list[dict]:
    summaries = None
    try:
        import porta_adapter  # noqa: WPS433

        client = porta_adapter.build_transport_client()
        summaries = (client.get_conversations() or {}).get("trajectorySummaries")
    except Exception:
        summaries = None
    if not isinstance(summaries, dict):
        summaries = _porta_get("/api/conversations", timeout=30).get("trajectorySummaries")
    if not isinstance(summaries, dict):
        raise ValueError("Porta 没有返回对话清单")
    titles = _project_titles()
    outside = "outside-of-project"
    newest = datetime.now(timezone.utc)
    fresh = []
    buckets: dict[str, list[dict]] = {}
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
    by_project = sorted(buckets, key=lambda project: max(row["_last"] for row in buckets[project]), reverse=True)
    for project in sorted(by_project, key=lambda project: project == outside):
        rows = by_activity(row for row in buckets[project] if row["id"] not in picked_ids)
        if not rows:
            continue
        rows[0]["tags"].insert(0, "最近活跃")
        title = "会话区（不属于项目）" if project == outside else titles.get(project, "未命名项目")
        groups.append({"title": title, "kind": "session" if project == outside else "project", "options": options(rows)})
    return groups


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="向宿主卡片服务请求 Porta 选窗（可选一步直投）")
    parser.add_argument("--from-porta", required=True, action="store_true")
    parser.add_argument("--binding", default="")
    parser.add_argument("--title", default="选择对话窗口")
    parser.add_argument("--asker", default="assistant")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--send-file", default="", help="选完后直接把该文件内容投递到所选窗口（带人点名确认）")
    parser.add_argument("--send-text", default="", help="选完后直接把该文本投递到所选窗口（带人点名确认）")
    parser.add_argument("--peer-agent", default="desktop_bot", help="发件同僚名（配合 --send-file/--send-text）")
    parser.add_argument("--from-addr", default="", help="回程地址（配合 --send-file/--send-text）")
    parser.add_argument("--no-wait", action="store_true", help="投递后不等待对方回复")
    parser.add_argument("--new-workspace", default="",
                        help="卡片里「新建窗口」用的工作区 URI（默认取 PORTA_NEW_WORKSPACE / 已配置工作根 / 当前目录）")
    parser.add_argument("--no-new", action="store_true",
                        help="卡片里不给「新建窗口」选项（默认提供，三端统一）")
    args = parser.parse_args(argv)
    new_workspace = args.new_workspace.strip() or _default_new_workspace()
    try:
        groups = porta_groups(binding=args.binding)
        if not args.no_new:
            groups = [{"title": "新建窗口", "kind": "action",
                       "options": [new_window_option(new_workspace)]}] + groups
        if not groups:
            print("没有候选，不出卡。", file=sys.stderr)
            return 3
        selected = choose_from_groups(groups, args.timeout, title=args.title, asker=args.asker)
    except (OSError, ValueError) as exc:
        print(f"无法完成选窗：{exc}", file=sys.stderr)
        return 5
    if selected is None:
        return 5
    target = selected["id"]
    if target == NEW_ID:
        try:
            target = create_conversation(new_workspace)
        except (OSError, ValueError) as exc:
            print(f"新建窗口失败：{exc}", file=sys.stderr)
            return 5
    flat = [item for group in groups for item in group["options"]]
    out = {"choice": flat.index(selected), "option": selected["label"], "target": target}
    if target != selected["id"]:
        out["created"] = target
    body = args.send_text or ""
    if args.send_file:
        body = Path(args.send_file).read_text(encoding="utf-8-sig")
    if body.strip():
        import porta_adapter
        adapter = porta_adapter.PortaAdapter()
        code, info = adapter.deliver(
            target,
            body,
            peer_agent=args.peer_agent,
            binding=args.binding or target,
            from_addr=args.from_addr or None,
            confirmed=True,
            confirmed_by="card_pick",
            confirmed_basis=f"card_pick:{args.asker}:{selected['id'][:8]}",
            wait_for_reply=not args.no_wait,
        )
        out["delivery"] = info
        print(json.dumps(out, ensure_ascii=False))
        return code
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
