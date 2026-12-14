# -*- coding: utf-8 -*-
"""antigravity_direct.py — Antigravity Language Server 纯 Python 标准库直连客户端。

定位：
    零第三方依赖、零常驻进程，直接与本机 Antigravity Language Server 通信，
    为适配器提供以下接口：
      - get_health()
      - get_conversations()
      - get_models(timeout=30.0)
      - get_steps_tail(conv_id, tail=12)
      - post_message(conv_id, text, client_message_id, model=None)

技术路线（双轨协议＋零常驻）：
    1. discover_ls(): 扫描 ~/.gemini/antigravity*/daemon/ls_*.json，Windows 下用
       kernel32.OpenProcess 微秒级批量查活（POSIX 用 os.kill(pid, 0)），再限时探活
       （HTTP 优先、HTTPS 兜底）。
    2. 双轨调用（同一本机端口、同一 csrfToken）：
       - 官方公开接口 product.v1.ConversationService（ListConversations）：
         提供权威 annotations（title/archived）与 runState（IDLE/RUNNING）。
       - 内部接口 exa.language_server_pb.LanguageServerService：
         提供完整工作区元数据（GetAllCascadeTrajectories）、模型列表
         （GetCascadeModelConfigData）、步骤拉取（GetCascadeTrajectorySteps）与
         续发消息（SendUserCascadeMessage）。未来官方补齐续发接口时仅需切换此路径。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import glob
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

class AntigravityHttpError(RuntimeError):
    """Language Server HTTP / discovery failure shared with the adapter."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


OFFICIAL_SVC = "product.v1.ConversationService"
LEGACY_SVC = "exa.language_server_pb.LanguageServerService"

_RUN_STATE_TO_CASCADE = {
    "RUN_STATE_IDLE": "CASCADE_RUN_STATUS_IDLE",
    "RUN_STATE_RUNNING": "CASCADE_RUN_STATUS_RUNNING",
    "RUN_STATE_CANCELLING": "CASCADE_RUN_STATUS_RUNNING",
}

DEFAULT_DAEMON_DIRS: Tuple[Tuple[str, str], ...] = (
    ("antigravity", os.path.join("~", ".gemini", "antigravity", "daemon")),
    ("antigravity-ide", os.path.join("~", ".gemini", "antigravity-ide", "daemon")),
    ("antigravity-cli", os.path.join("~", ".gemini", "antigravity-cli", "daemon")),
)


@dataclass
class LSInstance:
    pid: int
    http_port: int
    https_port: int
    csrf_token: str
    app_data_dir: str
    ls_version: str = ""
    source: str = "daemon"
    scheme: str = "http"

    @property
    def active_port(self) -> int:
        return self.http_port if self.scheme == "http" and self.http_port else self.https_port

    def to_health_dict(self) -> Dict[str, Any]:
        return {
            "pid": self.pid,
            "httpPort": self.http_port,
            "httpsPort": self.https_port,
            "appDataDir": self.app_data_dir,
            "lsVersion": self.ls_version,
            "source": self.source,
            "scheme": self.scheme,
        }


def is_pid_alive(pid: int) -> bool:
    """Windows 用 kernel32 微秒级查活（免起 tasklist 子进程）；POSIX 用 kill(0)。"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _make_loopback_opener() -> urllib.request.OpenerDirector:
    ctx = ssl._create_unverified_context()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _normalize_uri_path_key(uri_or_path: str) -> str:
    """将 file:// URI 或本地路径归一为可比较的路径键（忽略盘符大小写、斜杠与末尾斜杠）。"""
    raw = str(uri_or_path or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("file:///"):
        raw = raw[8:]
    elif raw.lower().startswith("file://"):
        raw = raw[7:]
    decoded = urllib.parse.unquote(raw).replace("\\", "/").strip().rstrip("/")
    if len(decoded) >= 2 and decoded[1] == ":":
        decoded = decoded[0].lower() + decoded[1:]
    return decoded.lower() if os.name == "nt" else decoded


def resolve_project_id_for_workspace(
    workspace_uri: str,
    *,
    projects_dir: Optional[str | Path] = None,
) -> str:
    """根据 ~/.gemini/config/projects/*.json 把工作区 URI 映射为对应 Antigravity projectId。"""
    target_key = _normalize_uri_path_key(workspace_uri)
    if not target_key:
        return ""
    base = Path(projects_dir) if projects_dir is not None else (Path.home() / ".gemini" / "config" / "projects")
    if not base.is_dir():
        return ""
    for path in sorted(base.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        pid = str(data.get("id") or "").strip()
        if not pid:
            continue
        resources = (data.get("projectResources") or {}).get("resources")
        if not isinstance(resources, list):
            continue
        for res in resources:
            if not isinstance(res, dict):
                continue
            cand_uris = [res.get("folderUri")]
            git_folder = res.get("gitFolder")
            if isinstance(git_folder, dict):
                cand_uris.append(git_folder.get("folderUri"))
            for cand in cand_uris:
                if cand and _normalize_uri_path_key(str(cand)) == target_key:
                    return pid
    return ""


def _build_summary_from_detail(
    conv_id: str,
    legacy_detail: Optional[Dict[str, Any]],
    official_conv: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """将单窗详情（GetCascadeTrajectory + ConversationService/GetConversation）合并为摘要结构。"""
    if not isinstance(legacy_detail, dict) and not isinstance(official_conv, dict):
        return None
    traj = (legacy_detail.get("trajectory") or {}) if isinstance(legacy_detail, dict) else {}
    tmeta = dict(traj.get("metadata") or {}) if isinstance(traj.get("metadata"), dict) else {}
    ometa = (official_conv.get("metadata") or {}) if isinstance(official_conv, dict) else {}
    ostate = (official_conv.get("state") or {}) if isinstance(official_conv, dict) else {}
    oann = (official_conv.get("annotations") or {}) if isinstance(official_conv, dict) else {}

    if ometa.get("projectId") and not tmeta.get("projectId"):
        tmeta["projectId"] = str(ometa["projectId"])
    if ometa.get("rootConversationId") and not tmeta.get("rootConversationId"):
        tmeta["rootConversationId"] = str(ometa["rootConversationId"])

    created = str(tmeta.get("createdAt") or ometa.get("createTime") or "").strip()
    status = str((legacy_detail or {}).get("status") or "").strip()
    run_state = ostate.get("runState")
    if run_state in _RUN_STATE_TO_CASCADE:
        status = _RUN_STATE_TO_CASCADE[run_state]
    step_count = int((legacy_detail or {}).get("numTotalSteps") or 0)
    last_mod = str(ostate.get("updateTime") or "").strip()
    if step_count <= 0 and last_mod == created:
        last_mod = ""

    entry: Dict[str, Any] = {
        "trajectoryId": str(traj.get("trajectoryId") or ""),
        "status": status,
        "stepCount": step_count,
        "createdTime": created,
        "workspaces": tmeta.get("workspaces") if isinstance(tmeta.get("workspaces"), list) else [],
        "annotations": dict(oann) if isinstance(oann, dict) else {},
        "trajectoryMetadata": tmeta,
    }
    if last_mod:
        entry["lastModifiedTime"] = last_mod
    summary_text = str(ostate.get("summary") or "").strip()
    if summary_text:
        entry["summary"] = summary_text
    return entry


def _rpc_post(
    opener: urllib.request.OpenerDirector,
    scheme: str,
    port: int,
    service: str,
    method: str,
    csrf_token: str,
    body: Dict[str, Any],
    timeout: float,
) -> Tuple[int, Dict[str, Any]]:
    url = f"{scheme}://127.0.0.1:{port}/{service}/{method}"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if service == OFFICIAL_SVC:
        headers["Connect-Protocol-Version"] = "1"
        headers["x-antigravity-csrf-token"] = csrf_token
    else:
        headers["x-codeium-csrf-token"] = csrf_token
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {}
            return int(resp.status), parsed if isinstance(parsed, dict) else {"data": parsed}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise AntigravityHttpError(f"HTTP {exc.code} {service}/{method}: {err_body}", status=exc.code) from exc
    except Exception as exc:
        raise AntigravityHttpError(
            f"直连 LS 失败 {scheme}://127.0.0.1:{port}/{service}/{method}: {exc}",
            status=0,
        ) from exc


def discover_ls(
    target_app: str = "",
    probe_timeout: float = 0.45,
    daemon_dirs: Optional[Sequence[Tuple[str, str]]] = None,
) -> List[LSInstance]:
    """扫描 daemon/hub_*.json 与 ls_*.json，批量查活并并发限时探活（HTTP 优先、HTTPS 兜底）。

    Antigravity v2.39 起以 hub 子客户端运行，注册文件为 hub_*.json；旧版为 ls_*.json。
    两者一并扫描、按 pid 取最新 mtime 去重后探活，避免新版被判 degraded。
    """
    dirs = daemon_dirs if daemon_dirs is not None else DEFAULT_DAEMON_DIRS
    candidates: Dict[int, Tuple[float, LSInstance]] = {}
    for app_dir, rel_dir in dirs:
        if target_app and app_dir != target_app:
            continue
        full_dir = os.path.expanduser(rel_dir)
        if not os.path.isdir(full_dir):
            continue
        for path in sorted(
            glob.glob(os.path.join(full_dir, "hub_*.json"))
            + glob.glob(os.path.join(full_dir, "ls_*.json"))
        ):
            try:
                mtime = os.path.getmtime(path)
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            try:
                pid = int(data.get("pid") or 0)
                http_port = int(data.get("httpPort") or 0)
                https_port = int(data.get("httpsPort") or 0)
            except (TypeError, ValueError):
                continue
            csrf = str(data.get("csrfToken") or "").strip()
            ls_ver = str(data.get("lsVersion") or "").strip()
            if not pid or not csrf or (not http_port and not https_port):
                continue
            if not is_pid_alive(pid):
                continue
            prev = candidates.get(pid)
            if prev is None or mtime > prev[0]:
                candidates[pid] = (
                    mtime,
                    LSInstance(
                        pid=pid,
                        http_port=http_port,
                        https_port=https_port,
                        csrf_token=csrf,
                        app_data_dir=app_dir,
                        ls_version=ls_ver,
                    ),
                )

    ordered = [inst for _, inst in sorted(candidates.values(), key=lambda x: x[0], reverse=True)]
    if not ordered:
        return []

    def _probe_one(inst: LSInstance) -> Optional[LSInstance]:
        opener = _make_loopback_opener()
        for scheme, port in (("http", inst.http_port), ("https", inst.https_port)):
            if not port:
                continue
            try:
                _rpc_post(
                    opener,
                    scheme,
                    port,
                    OFFICIAL_SVC,
                    "ListConversations",
                    inst.csrf_token,
                    {"pageSize": 1},
                    timeout=probe_timeout,
                )
                inst.scheme = scheme
                return inst
            except AntigravityHttpError as exc:
                if exc.status == 0:
                    continue
                try:
                    _rpc_post(
                        opener,
                        scheme,
                        port,
                        LEGACY_SVC,
                        "GetWorkspaceInfos",
                        inst.csrf_token,
                        {},
                        timeout=probe_timeout,
                    )
                    inst.scheme = scheme
                    return inst
                except AntigravityHttpError:
                    continue
        return None

    if len(ordered) == 1:
        res = _probe_one(ordered[0])
        return [res] if res is not None else []

    alive: List[LSInstance] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(ordered), 8)) as pool:
        for res in pool.map(_probe_one, ordered):
            if res is not None:
                alive.append(res)
    return alive


class AntigravityDirectClient:
    """供 AntigravityAdapter 使用的纯标准库直连客户端。"""

    def __init__(
        self,
        target_app: str = "",
        timeout: float = 30.0,
        cache_ttl: float = 15.0,
        daemon_dirs: Optional[Sequence[Tuple[str, str]]] = None,
    ) -> None:
        self.target_app = target_app.strip()
        self.timeout = float(timeout)
        self.cache_ttl = float(cache_ttl)
        self._daemon_dirs = daemon_dirs
        self._opener = _make_loopback_opener()
        self._instances: List[LSInstance] = []
        self._discovered_at: float = 0.0
        self._step_counts: Dict[str, int] = {}

    def _get_instances(self, force: bool = False) -> List[LSInstance]:
        now = time.monotonic()
        if force or not self._instances or (now - self._discovered_at) > self.cache_ttl:
            self._instances = discover_ls(
                target_app=self.target_app,
                daemon_dirs=self._daemon_dirs,
            )
            self._discovered_at = now
        return self._instances

    def _call(
        self,
        service: str,
        method: str,
        body: Dict[str, Any],
        *,
        inst: Optional[LSInstance] = None,
        timeout: Optional[float] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        eff_timeout = self.timeout if timeout is None else float(timeout)
        targets = [inst] if inst is not None else self._get_instances()
        if not targets:
            raise AntigravityHttpError("未发现存活的 Antigravity Language Server（daemon/hub_*.json 或 ls_*.json）", status=0)
        target = targets[0]
        schemes = (
            [("http", target.http_port), ("https", target.https_port)]
            if target.scheme == "http"
            else [("https", target.https_port), ("http", target.http_port)]
        )
        last_err: Optional[AntigravityHttpError] = None
        for scheme, port in schemes:
            if not port:
                continue
            try:
                res = _rpc_post(
                    self._opener,
                    scheme,
                    port,
                    service,
                    method,
                    target.csrf_token,
                    body,
                    eff_timeout,
                )
                target.scheme = scheme
                return res
            except AntigravityHttpError as exc:
                last_err = exc
                if exc.status in (401, 403):
                    self._discovered_at = 0.0
                    raise
        assert last_err is not None
        raise last_err

    def get_health(self) -> Dict[str, Any]:
        instances = self._get_instances(force=True)
        return {
            "status": "ok" if instances else "degraded",
            "transport": "direct",
            "languageServers": [i.to_health_dict() for i in instances],
        }

    def get_conversations(self) -> Dict[str, Any]:
        """双轨合并：GetAllCascadeTrajectories 完整摘要 ＋ 官方 ConversationService 权威状态。"""
        instances = self._get_instances()
        if not instances:
            raise AntigravityHttpError("未发现存活的 Antigravity Language Server", status=0)

        merged: Dict[str, Dict[str, Any]] = {}
        official_map: Dict[str, Dict[str, Any]] = {}

        for inst in instances:
            _, legacy = self._call(LEGACY_SVC, "GetAllCascadeTrajectories", {}, inst=inst)
            summaries = legacy.get("trajectorySummaries")
            if isinstance(summaries, dict):
                for cid, entry in summaries.items():
                    if isinstance(entry, dict) and cid not in merged:
                        merged[cid] = dict(entry)
                        if isinstance(entry.get("stepCount"), int):
                            self._step_counts[cid] = int(entry["stepCount"])

            try:
                _, off = self._call(
                    OFFICIAL_SVC,
                    "ListConversations",
                    {"pageSize": 100, "includeArchived": True},
                    inst=inst,
                    timeout=min(self.timeout, 10.0),
                )
                for conv in off.get("conversations") or []:
                    if isinstance(conv, dict) and conv.get("id"):
                        official_map[str(conv["id"])] = conv
            except AntigravityHttpError:
                pass

        for cid, conv in official_map.items():
            entry = merged.get(cid)
            ometa = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
            if entry is None:
                synthesized = _build_summary_from_detail(cid, None, conv)
                if synthesized is not None:
                    merged[cid] = synthesized
                continue
            ann = conv.get("annotations")
            if isinstance(ann, dict):
                base_ann = dict(entry.get("annotations") or {}) if isinstance(entry.get("annotations"), dict) else {}
                for k, v in ann.items():
                    if v is not None:
                        base_ann[k] = v
                entry["annotations"] = base_ann
            if ometa.get("projectId"):
                tmeta = dict(entry.get("trajectoryMetadata") or {}) if isinstance(entry.get("trajectoryMetadata"), dict) else {}
                tmeta.setdefault("projectId", str(ometa["projectId"]))
                entry["trajectoryMetadata"] = tmeta
            state = conv.get("state")
            if isinstance(state, dict):
                rs = state.get("runState")
                if rs in _RUN_STATE_TO_CASCADE:
                    entry["status"] = _RUN_STATE_TO_CASCADE[rs]

        # 刚创建的 0 步新窗暂无 lastModifiedTime，排序时回退 createdTime 避免沉底被前 100 截断；
        # 保留原始 lastModifiedTime 不改写，维持上层 F3 空窗不顶替在用绑定的口径。
        ordered_items = sorted(
            merged.items(),
            key=lambda kv: str(kv[1].get("lastModifiedTime") or kv[1].get("createdTime") or ""),
            reverse=True,
        )[:100]
        return {"trajectorySummaries": dict(ordered_items)}

    def get_conversation(self, conv_id: str) -> Optional[Dict[str, Any]]:
        """按单窗 ID 读取轨迹元数据与官方状态，返回与 trajectorySummaries 同构的摘要字典。"""
        cid = (conv_id or "").strip()
        if not cid:
            return None
        instances = self._get_instances()
        if not instances:
            raise AntigravityHttpError("未发现存活的 Antigravity Language Server", status=0)
        inst = instances[0]

        legacy_detail: Optional[Dict[str, Any]] = None
        official_conv: Optional[Dict[str, Any]] = None
        last_conn_err: Optional[AntigravityHttpError] = None

        try:
            _, legacy_detail = self._call(
                LEGACY_SVC, "GetCascadeTrajectory", {"cascadeId": cid}, inst=inst
            )
        except AntigravityHttpError as exc:
            if exc.status == 0:
                last_conn_err = exc

        try:
            _, official_conv = self._call(
                OFFICIAL_SVC,
                "GetConversation",
                {"conversationId": cid},
                inst=inst,
                timeout=min(self.timeout, 10.0),
            )
        except AntigravityHttpError as exc:
            if exc.status == 0 and last_conn_err is None:
                last_conn_err = exc

        if legacy_detail is None and official_conv is None:
            if last_conn_err is not None:
                raise last_conn_err
            return None
        return _build_summary_from_detail(cid, legacy_detail, official_conv)

    def create_conversation(
        self,
        workspace_uri: str = "",
        *,
        project_id: str = "",
        title: str = "",
        projects_dir: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        """新建 Antigravity 会话：匹配到 projectId 时优先走官方 CreateConversation 保留项目归属，否则回退 StartCascade。"""
        instances = self._get_instances()
        if not instances:
            raise AntigravityHttpError("未发现存活的 Antigravity Language Server", status=0)
        inst = instances[0]
        ws = (workspace_uri or "").strip()
        eff_pid = (project_id or "").strip() or resolve_project_id_for_workspace(ws, projects_dir=projects_dir)

        if eff_pid:
            req_body: Dict[str, Any] = {"projectId": eff_pid}
            if (title or "").strip():
                req_body["title"] = title.strip()
            try:
                _, data = self._call(OFFICIAL_SVC, "CreateConversation", req_body, inst=inst)
                conv = data.get("conversation") if isinstance(data.get("conversation"), dict) else {}
                conv_id = str(conv.get("id") or data.get("id") or "").strip()
                if not conv_id:
                    raise AntigravityHttpError("CreateConversation 未返回会话 ID", status=500)
                return {
                    "cascadeId": conv_id,
                    "conversation": conv,
                    "projectId": eff_pid,
                    "transport": "direct_official",
                }
            except AntigravityHttpError as exc:
                if exc.status == 0 or exc.status in (401, 403):
                    raise
                # 旧版 LS 不支持官方 CreateConversation 时降级 StartCascade

        meta: Dict[str, Any] = {
            "ideName": (inst.app_data_dir if inst.app_data_dir else "antigravity"),
        }
        if inst.ls_version:
            meta["ideVersion"] = inst.ls_version
            meta["extensionVersion"] = inst.ls_version
        payload: Dict[str, Any] = {
            "metadata": meta,
            "source": "CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT",
        }
        if ws:
            payload["workspaceFolderAbsoluteUri"] = ws
            payload["workspaceUris"] = [ws]
        _, data = self._call(LEGACY_SVC, "StartCascade", payload, inst=inst)
        conv_id = str(data.get("cascadeId") or "").strip()
        if not conv_id:
            raise AntigravityHttpError("StartCascade 未返回 cascadeId", status=500)
        return {
            "cascadeId": conv_id,
            "projectId": eff_pid,
            "transport": "direct_legacy",
        }

    def get_models(self, timeout: float = 30.0) -> Dict[str, Any]:
        _, data = self._call(
            LEGACY_SVC,
            "GetCascadeModelConfigData",
            {},
            timeout=max(float(timeout), self.timeout),
        )
        return data

    def get_steps_tail(self, conv_id: str, tail: int = 12) -> Dict[str, Any]:
        tail = max(1, int(tail))
        total = self._step_counts.get(conv_id)
        if total is None:
            convs = self.get_conversations().get("trajectorySummaries") or {}
            entry = convs.get(conv_id) if isinstance(convs, dict) else None
            total = int(entry.get("stepCount") or 0) if isinstance(entry, dict) else 0
            self._step_counts[conv_id] = total

        offset = max(0, total - tail)
        _, data = self._call(
            LEGACY_SVC,
            "GetCascadeTrajectorySteps",
            {"cascadeId": conv_id, "stepOffset": offset},
        )
        steps = data.get("steps") if isinstance(data.get("steps"), list) else []
        actual_total = max(total, offset + len(steps))
        self._step_counts[conv_id] = actual_total
        if len(steps) > tail:
            trim = len(steps) - tail
            offset += trim
            steps = steps[trim:]
        return {"offset": offset, "stepCount": actual_total, "steps": steps}

    def post_message(
        self,
        conv_id: str,
        text: str,
        client_message_id: str,
        model: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """往已有对话续发消息（当前走 SendUserCascadeMessage；官方补齐续发接口时仅换此处）。"""
        instances = self._get_instances()
        inst = instances[0] if instances else None
        meta: Dict[str, Any] = {
            "ideName": (inst.app_data_dir if inst and inst.app_data_dir else "antigravity"),
        }
        if inst and inst.ls_version:
            meta["ideVersion"] = inst.ls_version
            meta["extensionVersion"] = inst.ls_version
        payload: Dict[str, Any] = {
            "metadata": meta,
            "cascadeId": conv_id,
            "items": [{"text": text}],
        }
        if model:
            payload["cascadeConfig"] = {
                "plannerConfig": {
                    "plannerTypeConfig": {"conversational": {}},
                    "requestedModel": {"model": model},
                }
            }
        _ = client_message_id
        return self._call(LEGACY_SVC, "SendUserCascadeMessage", payload, inst=inst)


def _extract_step_text(step: Dict[str, Any]) -> Tuple[str, str]:
    """将 Antigravity 轨迹步抽成 (role_tag, readable_text)，供 --tail 一行直读。"""
    stype = str(step.get("type") or "")
    if stype == "CORTEX_STEP_TYPE_USER_INPUT":
        ui = step.get("userInput") or {}
        items = ui.get("items") if isinstance(ui, dict) else []
        parts = [str(it.get("text") or "") for it in (items or []) if isinstance(it, dict) and it.get("text")]
        text = "".join(parts) or str(ui.get("userResponse") or "")
        return "USER", text.strip()
    if stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
        pr = step.get("plannerResponse") or {}
        text = str(pr.get("modifiedResponse") or pr.get("response") or "")
        return "PLANNER", text.strip()
    if stype == "CORTEX_STEP_TYPE_ERROR_MESSAGE":
        em = step.get("errorMessage") or {}
        err = em.get("error") if isinstance(em, dict) else {}
        text = str((err or {}).get("shortError") or (err or {}).get("userErrorMessage") or em.get("message") or "")
        return "ERROR", text.strip()
    short_type = stype.removeprefix("CORTEX_STEP_TYPE_") or "STEP"
    return short_type, ""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Antigravity LS 直连只读自检与轨迹读取", allow_abbrev=False)
    parser.add_argument("--target-app", default="", help="过滤指定 appDataDir（默认全部）")
    parser.add_argument("--health", action="store_true", help="输出本机 Antigravity 健康摘要（JSON）")
    parser.add_argument("--conv-id", default="", help="指定对话 ID（配合 --tail；默认取 ANTIGRAVITY_CONVERSATION_ID）")
    parser.add_argument("--tail", type=int, default=0, help="只读打印指定对话最后 N 步正文（如 --tail 8）")
    parser.add_argument("--max-chars", type=int, default=1200, help="配合 --tail 每步最大打印字符数（默认 1200）")
    parser.add_argument("--list", action="store_true", help="列出活跃对话摘要（ID、状态与标题）")
    parser.add_argument("--limit", type=int, default=20, help="配合 --list 时的最大展示条数（默认 20）")
    parser.add_argument("--json", action="store_true", help="配合 --tail / --list 输出 JSON")
    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    instances = discover_ls(target_app=args.target_app)
    ms = (time.perf_counter() - t0) * 1000
    client = AntigravityDirectClient(target_app=args.target_app)
    if args.health:
        payload = client.get_health()
        payload["discoverMs"] = round(ms, 1)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") == "ok" else 2
    if args.tail > 0:
        cid = (args.conv_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        if not cid:
            print("请指定 --conv-id <convId>（或设置 ANTIGRAVITY_CONVERSATION_ID）", file=sys.stderr)
            return 2
        try:
            data = client.get_steps_tail(cid, tail=args.tail)
        except AntigravityHttpError as exc:
            if args.json:
                print(json.dumps({"ok": False, "convId": cid, "error": str(exc)}, ensure_ascii=False, indent=2))
            else:
                print(f"读取对话轨迹失败：{exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({"convId": cid, **data}, ensure_ascii=False, indent=2))
            return 0
        offset = int(data.get("offset") or 0)
        total = int(data.get("stepCount") or 0)
        steps = data.get("steps") or []
        max_chars = max(80, int(args.max_chars or 1200))
        print(f"# convId={cid}  stepCount={total}  showing={offset}..{offset + max(0, len(steps) - 1)}")
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            idx = offset + i
            status = str(step.get("status") or "").removeprefix("CORTEX_STEP_STATUS_")
            role, text = _extract_step_text(step)
            if text:
                body = text if len(text) <= max_chars else (text[:max_chars] + f"…（共 {len(text)} 字）")
                print(f"\n--- #{idx} [{role}] ({status}) ---\n{body}")
            else:
                print(f"--- #{idx} [{role}] ({status}) ---")
        return 0
    json_list = bool(args.list and args.json)
    if not json_list:
        print(f"discover_ls: {len(instances)} alive in {ms:.1f} ms")
        for inst in instances:
            print(f"  pid={inst.pid} scheme={inst.scheme} http={inst.http_port} https={inst.https_port} app={inst.app_data_dir}")
    if not instances:
        if json_list:
            print("未发现存活的 Antigravity Language Server", file=sys.stderr)
        return 2
    convs = client.get_conversations().get("trajectorySummaries") or {}
    if not json_list:
        print(f"conversations: {len(convs)}")
    if args.list:
        rows = []
        shown = 0
        for cid, summary in convs.items():
            if shown >= max(1, args.limit):
                break
            ann = summary.get("annotations") if isinstance(summary.get("annotations"), dict) else {}
            title = str(ann.get("title") or summary.get("summary") or summary.get("title") or "").replace("\n", " ").strip()[:60]
            status = str(summary.get("status") or "")
            rows.append({"convId": cid, "status": status, "title": title})
            if not json_list:
                print(f"  {cid}  [{status}]  {title}")
            shown += 1
        if json_list:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
