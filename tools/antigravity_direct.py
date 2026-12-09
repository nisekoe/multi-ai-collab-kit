# -*- coding: utf-8 -*-
"""antigravity_direct.py — Antigravity Language Server 纯 Python 标准库直连客户端。

定位：
    替代常驻第三方 Node 代理（Porta），零第三方依赖、零常驻进程，直接与本机
    Antigravity Language Server 通信，实现与 tools/porta_adapter.py::PortaHttpClient
    完全同构的 5 个接口：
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
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

try:
    from porta_adapter import PortaHttpError  # type: ignore
except Exception:
    class PortaHttpError(RuntimeError):  # type: ignore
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
        raise PortaHttpError(f"HTTP {exc.code} {service}/{method}: {err_body}", status=exc.code) from exc
    except Exception as exc:
        raise PortaHttpError(
            f"直连 LS 失败 {scheme}://127.0.0.1:{port}/{service}/{method}: {exc}",
            status=0,
        ) from exc


def discover_ls(
    target_app: str = "",
    probe_timeout: float = 0.45,
    daemon_dirs: Optional[Sequence[Tuple[str, str]]] = None,
) -> List[LSInstance]:
    """扫描 daemon/ls_*.json，批量查活并并发限时探活（HTTP 优先、HTTPS 兜底）。"""
    dirs = daemon_dirs if daemon_dirs is not None else DEFAULT_DAEMON_DIRS
    candidates: Dict[int, Tuple[float, LSInstance]] = {}
    for app_dir, rel_dir in dirs:
        if target_app and app_dir != target_app:
            continue
        full_dir = os.path.expanduser(rel_dir)
        if not os.path.isdir(full_dir):
            continue
        for path in glob.glob(os.path.join(full_dir, "ls_*.json")):
            try:
                mtime = os.path.getmtime(path)
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            pid = int(data.get("pid") or 0)
            http_port = int(data.get("httpPort") or 0)
            https_port = int(data.get("httpsPort") or 0)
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
            except PortaHttpError as exc:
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
                except PortaHttpError:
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
    """与 PortaHttpClient 完全同构的纯标准库直连客户端。"""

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
            raise PortaHttpError("未发现存活的 Antigravity Language Server（daemon/ls_*.json）", status=0)
        target = targets[0]
        schemes = (
            [("http", target.http_port), ("https", target.https_port)]
            if target.scheme == "http"
            else [("https", target.https_port), ("http", target.http_port)]
        )
        last_err: Optional[PortaHttpError] = None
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
            except PortaHttpError as exc:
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
            raise PortaHttpError("未发现存活的 Antigravity Language Server", status=0)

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
            except PortaHttpError:
                pass

        for cid, conv in official_map.items():
            entry = merged.get(cid)
            if entry is None:
                continue
            ann = conv.get("annotations")
            if isinstance(ann, dict):
                base_ann = dict(entry.get("annotations") or {}) if isinstance(entry.get("annotations"), dict) else {}
                for k, v in ann.items():
                    if v is not None:
                        base_ann[k] = v
                entry["annotations"] = base_ann
            state = conv.get("state")
            if isinstance(state, dict):
                rs = state.get("runState")
                if rs in _RUN_STATE_TO_CASCADE:
                    entry["status"] = _RUN_STATE_TO_CASCADE[rs]

        ordered_items = sorted(
            merged.items(),
            key=lambda kv: str(kv[1].get("lastModifiedTime") or ""),
            reverse=True,
        )[:100]
        return {"trajectorySummaries": dict(ordered_items)}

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


def main() -> int:
    parser = argparse.ArgumentParser(description="Antigravity LS 直连只读自检")
    parser.add_argument("--target-app", default="", help="过滤指定 appDataDir（默认全部）")
    args = parser.parse_args()
    t0 = time.perf_counter()
    instances = discover_ls(target_app=args.target_app)
    ms = (time.perf_counter() - t0) * 1000
    print(f"discover_ls: {len(instances)} alive in {ms:.1f} ms")
    for inst in instances:
        print(f"  pid={inst.pid} scheme={inst.scheme} http={inst.http_port} https={inst.https_port} app={inst.app_data_dir}")
    if not instances:
        return 2
    client = AntigravityDirectClient(target_app=args.target_app)
    convs = client.get_conversations().get("trajectorySummaries") or {}
    print(f"conversations: {len(convs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
