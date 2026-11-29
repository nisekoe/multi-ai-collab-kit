"""Create a new DeepSeek Harness (DSH) session via Harbor /api/harbor/new-session, with dsh://open fallback."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

DSH_OPEN_URL = "dsh://open"
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def open_link() -> str:
    return DSH_OPEN_URL


def request_open() -> None:
    if os.name != "nt":
        raise OSError("唤起 DSH 桌面端需要 Windows 桌面宿主")
    os.startfile(open_link())


def _try_open() -> bool:
    try:
        request_open()
        return True
    except OSError:
        return False


def request_new_session(
    base_url: str,
    token: str,
    *,
    cwd: str = "",
    workspace_id: str = "",
    agent_preset: str = "",
    timeout: float = 10.0,
) -> dict:
    """Call POST /api/harbor/new-session (bypassing system proxy); fall back to dsh://open if unavailable."""
    payload: dict = {}
    if workspace_id:
        payload["workspaceId"] = workspace_id
    elif cwd:
        payload["cwd"] = cwd
    if agent_preset:
        payload["agentPreset"] = agent_preset
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = base_url.rstrip("/") + "/api/harbor/new-session"
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "X-Harbor-Token": token},
        method="POST",
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
        if isinstance(body, dict) and body.get("ok") and body.get("sessionId"):
            opened = _try_open()
            return {
                "ok": True,
                "created": True,
                "sessionId": str(body["sessionId"]),
                "agentPreset": body.get("agentPreset"),
                "opened": opened,
            }
        err = (body or {}).get("error") if isinstance(body, dict) else "invalid_response"
        opened = _try_open()
        return {"ok": False, "created": False, "opened": opened, "error": str(err or "failed")}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        opened = _try_open()
        return {"ok": False, "created": False, "opened": opened, "error": f"{type(exc).__name__}: {exc}"}


def read_default_model(side: dict) -> str:
    """Best-effort read of DSH agent-default-model (provider/model) from runtime_config."""
    raw = side.get("raw") if isinstance(side.get("raw"), dict) else {}
    cfg_path = str(side.get("runtime_config") or raw.get("runtime_config") or "").strip()
    if not cfg_path or not os.path.isfile(cfg_path):
        return ""
    try:
        with open(cfg_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    match = re.search(
        r"(?ms)^-\s+id:\s*agent-default-model\b.*?\n\s+config:\s*\n(.*?)(?=^\S|\Z)",
        text,
    )
    if not match:
        return ""
    block = match.group(1)
    prov_m = re.search(r"(?m)^\s+provider:\s*([^\r\n#]+)", block)
    mod_m = re.search(r"(?m)^\s+model:\s*([^\r\n#]+)", block)
    provider = prov_m.group(1).strip().strip("'\"") if prov_m else ""
    model = mod_m.group(1).strip().strip("'\"") if mod_m else ""
    if provider and model:
        return f"{provider}/{model}"
    return model or provider


def _resolve_dsh_cwd(side: dict, cands: list[dict] | None = None) -> str:
    """Resolve the full DSH workspace directory path from channel config or live candidates."""
    scwd = str(side.get("session_cwd") or "").strip()
    if scwd and (":" in scwd or "\\" in scwd or "/" in scwd):
        return scwd
    if scwd:
        scwd_low = scwd.lower()
        for c in (cands or []):
            c_cwd = str(c.get("cwd") or "").strip()
            if c_cwd and os.path.basename(c_cwd.rstrip("\\/")).lower() == scwd_low:
                return c_cwd
        candidate_dir = os.path.join(os.path.expanduser("~"), "Documents", "deepseek-harness", scwd)
        if os.path.isdir(candidate_dir):
            return candidate_dir
    for c in (cands or []):
        c_cwd = str(c.get("cwd") or "").strip()
        if c_cwd:
            return c_cwd
    return ""


def _find_workspace_json(side: dict) -> str:
    raw = side.get("raw") if isinstance(side.get("raw"), dict) else {}
    cfg_path = str(side.get("runtime_config") or raw.get("runtime_config") or "").strip()
    candidates = []
    if cfg_path:
        # e.g. ~/.dsh/profiles/desktop/cordis.patch.yml -> ~/.dsh/storages/workspace.json
        dsh_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(cfg_path))))
        candidates.append(os.path.join(dsh_root, "storages", "workspace.json"))
    candidates.append(os.path.join(os.path.expanduser("~"), ".dsh", "storages", "workspace.json"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ""


def _resolve_dsh_workspace(side: dict, cands: list[dict] | None = None) -> tuple[str, str, str]:
    """Return (workspace_id, cwd, label) for DSH new-session creation."""
    raw = side.get("raw") if isinstance(side.get("raw"), dict) else {}
    explicit_ws_id = str(side.get("workspace_id") or raw.get("workspace_id") or "").strip()
    cwd = _resolve_dsh_cwd(side, cands)
    if explicit_ws_id:
        return explicit_ws_id, cwd, explicit_ws_id

    ws_json = _find_workspace_json(side)
    if ws_json:
        try:
            with open(ws_json, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            workspaces = (data.get("tables") or {}).get("workspaces") or {}
            if isinstance(workspaces, dict) and workspaces:
                norm_cwd = os.path.normcase(os.path.normpath(cwd)) if cwd else ""
                if norm_cwd:
                    for wid, info in workspaces.items():
                        if not isinstance(info, dict):
                            continue
                        wpath = str(info.get("path") or "").strip()
                        if wpath and os.path.normcase(os.path.normpath(wpath)) == norm_cwd:
                            title = str(info.get("title") or "").strip() or wid
                            return str(wid), cwd, title
                def_id = str((data.get("global") or {}).get("defaultWorkspaceId") or "").strip()
                if def_id and isinstance(workspaces.get(def_id), dict):
                    info = workspaces[def_id]
                    title = str(info.get("title") or "").strip() or def_id
                    return def_id, cwd, title
        except (OSError, ValueError, TypeError):
            pass

    label = str(side.get("session_cwd") or "").strip() or cwd
    return "", cwd, label


def build_new_session_option(
    side: dict,
    cands: list[dict] | None = None,
    *,
    label: str = "＋ 一键在 DSH 新建对话并投递",
    base_desc: str = "优先通过港湾直接建新会话并投递；若港湾未就绪则拉起 DSH 到前台",
) -> dict:
    """Build a __new__:dsh card option pinned to the configured workspace and showing default model."""
    raw = side.get("raw") if isinstance(side.get("raw"), dict) else {}
    workspace_id, cwd, ws_label = _resolve_dsh_workspace(side, cands)

    desc_parts = [base_desc]
    if ws_label:
        desc_parts.append(f"工作区：{ws_label}")
    default_model = read_default_model(side)
    if default_model:
        desc_parts.append(f"当前默认模型：{default_model}")

    opt: dict = {
        "id": "__new__:dsh",
        "label": label,
        "description": "｜".join(desc_parts),
        "tags": ["新建"],
        "action": "new_window",
        "app": "dsh",
    }
    if workspace_id:
        opt["workspace_id"] = workspace_id
    elif cwd:
        opt["cwd"] = cwd
    preset = str(side.get("agent_preset") or raw.get("agent_preset") or "").strip()
    if preset:
        opt["agent_preset"] = preset
    return opt


def request_new_session_from_channel(
    *,
    cwd: str = "",
    workspace_id: str = "",
    agent_preset: str = "",
    timeout: float = 10.0,
) -> dict:
    """Read Harbor endpoint & token on demand from channel_params (never persisted in card JSON)."""
    try:
        import channel_params as CP

        getter = getattr(CP, "momo", None) or getattr(CP, "desktop_bot", None)
        if getter is None:
            raise RuntimeError("channel_params has no desktop side getter")
        side = getter()
    except Exception as exc:  # noqa: BLE001
        opened = _try_open()
        return {"ok": False, "created": False, "opened": opened, "error": f"{type(exc).__name__}: {exc}"}
    return request_new_session(
        str(side.get("base") or ""),
        str(side.get("token") or ""),
        cwd=cwd,
        workspace_id=workspace_id,
        agent_preset=agent_preset,
        timeout=timeout,
    )
