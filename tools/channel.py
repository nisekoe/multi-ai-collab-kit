"""CodexHost local client (default v0.46.0) for the current local user only."""
from __future__ import annotations

import http.client
import json
import os
import re
from pathlib import Path

ROOT = Path(
    os.environ.get("CODEX_HOST_ROOT")
    or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CodexHost")
)
HOST_VERSION = os.environ.get("CODEX_HOST_VERSION", "0.46.0")
DATA = Path(
    os.environ.get("CODEX_HOST_DATA")
    or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CodexCollab" / "Host-046")
)


class Reject(Exception):
    def __init__(self, message: str, code: int = 0):
        self.code = code
        self.message = message
        super().__init__(message)


class Uncertain(Exception):
    pass


def same_dir(a, b) -> bool:
    def norm(v):
        return os.path.normcase(str(Path(v).resolve()).removeprefix("\\\\?\\"))

    return norm(a) == norm(b)


class Host:
    def __init__(self):
        try:
            import psutil
        except ImportError as exc:
            raise Reject("需要安装 psutil 才能校验本机 CodexHost 进程") from exc

        active = []
        if not same_dir(os.environ.get("CODEX_HOME") or Path.home() / ".codex", Path.home() / ".codex"):
            raise Reject("本客户端只接管默认的本机 Codex 目录")

        explicit_root = bool(os.environ.get("CODEX_HOST_ROOT", "").strip())
        expected_entry = ROOT / HOST_VERSION / "app" / "host-runtime.mjs"

        for f in (DATA / "client-hosts").glob("host-*.json"):
            try:
                if f.is_symlink() or f.stat().st_size > 16384:
                    continue
                d = json.loads(f.read_bytes())
                if d["version"] != 1 or d.get("owner") != "service":
                    continue
                if not re.fullmatch("[0-9a-f]{64}", d["token"]):
                    continue
                p = psutil.Process(d["pid"])
                if p.name().casefold() not in ("node.exe", "node") or p.username() != psutil.Process().username():
                    continue
                cmdline = p.cmdline()
                has_runtime = any(
                    s.replace("/", "\\").lower().endswith("\\app\\host-runtime.mjs")
                    and (not explicit_root or same_dir(s, expected_entry))
                    for s in cmdline
                )
                if not has_runtime:
                    continue
                if d.get("nativeCodexHome") and not same_dir(d["nativeCodexHome"], Path.home() / ".codex"):
                    continue
                if any(
                    c.status == "LISTEN" and c.laddr.ip == "127.0.0.1" and c.laddr.port == d["port"]
                    for c in p.net_connections(kind="tcp")
                ):
                    active.append((p, d))
            except (psutil.Error, OSError, ValueError, KeyError, TypeError):
                continue

        if len(active) != 1:
            raise Reject("未确认唯一的本机 CodexHost 服务")
        self.p, self._d = active[0]
        self.epoch = self._d["epoch"]

    def post(self, path: str, data: dict, timeout: int = 40):
        if not self.p.is_running():
            raise Reject("后台实例已变更")
        con = http.client.HTTPConnection("127.0.0.1", self._d["port"], timeout=timeout)
        try:
            con.request(
                "POST",
                "/v1/" + path,
                json.dumps(data, ensure_ascii=False).encode(),
                {"Content-Type": "application/json", "Authorization": "Bearer " + self._d["token"]},
            )
            resp = con.getresponse()
            value = json.loads(resp.read(32 * 1024 * 1024))
            if not isinstance(value, dict):
                raise Uncertain("返回格式不明")
            if "error" in value:
                err = value["error"]
                code = err.get("code", 0)
                if code in (-32090, -32093, -32094, -32095, -32603):
                    raise Uncertain("需先核实结果 " + str(code))
                raise Reject("后台接口拒绝", code)
            if resp.status != 200 or "result" not in value:
                raise Uncertain("缺少结果")
            return value["result"]
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Uncertain(type(e).__name__) from None
        finally:
            con.close()

    def rpc(self, method: str, **kwargs):
        return self.post("rpc", {"method": method, "params": kwargs})

    def snapshot(self, tid: str):
        s = self.post("snapshot", {"threadId": tid, "truncateToolOutput": True})
        if s["cursor"]["epoch"] != self.epoch or s["thread"]["id"] != tid:
            raise Reject("当前会话或进程已变化")
        return s
