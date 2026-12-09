# -*- coding: utf-8 -*-
"""test_antigravity_direct.py — Antigravity 纯标准库直连客户端与双后端回退离线单元测试。"""
from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import antigravity_direct as AD  # noqa: E402
import porta_adapter as PA  # noqa: E402


class _MockLSState:
    def __init__(self, csrf: str) -> None:
        self.csrf = csrf
        self.sent_payloads: list[dict[str, Any]] = []


def _start_mock_ls(csrf: str) -> Tuple[HTTPServer, _MockLSState]:
    state = _MockLSState(csrf)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else "{}"
            body = json.loads(raw) if raw.strip() else {}

            if self.path.startswith(f"/{AD.OFFICIAL_SVC}/"):
                if self.headers.get("x-antigravity-csrf-token") != state.csrf:
                    self._send(401, {"code": "unauthenticated"})
                    return
                if self.path.endswith("/ListConversations"):
                    self._send(
                        200,
                        {
                            "conversations": [
                                {
                                    "id": "conv-1",
                                    "annotations": {"title": "Official Title", "archived": False},
                                    "state": {"runState": "RUN_STATE_IDLE"},
                                },
                                {
                                    "id": "conv-2",
                                    "annotations": {"title": "Busy Window", "archived": False},
                                    "state": {"runState": "RUN_STATE_RUNNING"},
                                },
                            ]
                        },
                    )
                    return

            if self.path.startswith(f"/{AD.LEGACY_SVC}/"):
                if self.headers.get("x-codeium-csrf-token") != state.csrf:
                    self._send(401, {"code": "unauthenticated"})
                    return
                if self.path.endswith("/GetAllCascadeTrajectories"):
                    self._send(
                        200,
                        {
                            "trajectorySummaries": {
                                "conv-1": {
                                    "summary": "Legacy Summary",
                                    "status": PA.STATUS_RUNNING,
                                    "stepCount": 5,
                                    "lastModifiedTime": "2026-12-09T15:00:00Z",
                                    "workspaces": [
                                        {"workspaceFolderAbsoluteUri": "file:///X:/demo/repo"}
                                    ],
                                },
                                "conv-2": {
                                    "summary": "Busy Summary",
                                    "status": PA.STATUS_IDLE,
                                    "stepCount": 2,
                                    "lastModifiedTime": "2026-12-09T14:00:00Z",
                                },
                            }
                        },
                    )
                    return
                if self.path.endswith("/GetCascadeModelConfigData"):
                    self._send(200, {"clientModelConfigs": [{"label": "model-a"}, {"label": "model-b"}]})
                    return
                if self.path.endswith("/GetCascadeTrajectorySteps"):
                    offset = int(body.get("stepOffset") or 0)
                    all_steps = [{"idx": i, "type": "CORTEX_STEP_TYPE_USER_INPUT"} for i in range(5)]
                    self._send(200, {"steps": all_steps[offset:]})
                    return
                if self.path.endswith("/SendUserCascadeMessage"):
                    state.sent_payloads.append(body)
                    self._send(200, {"ok": True})
                    return

            self._send(404, {"error": "not_found"})

        def _send(self, status: int, payload: Dict[str, Any]) -> None:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


class _FakeClient:
    def __init__(
        self,
        *,
        health: Any = None,
        health_err: Exception | None = None,
        post_result: Tuple[int, Dict[str, Any]] = (200, {"ok": True}),
        post_err: Exception | None = None,
    ) -> None:
        self.health = health or {
            "status": "ok",
            "languageServers": [{"pid": 1234, "appDataDir": "antigravity"}],
        }
        self.health_err = health_err
        self.post_result = post_result
        self.post_err = post_err
        self.calls: list[str] = []

    def get_health(self) -> Dict[str, Any]:
        self.calls.append("get_health")
        if self.health_err:
            raise self.health_err
        return self.health

    def get_conversations(self) -> Dict[str, Any]:
        self.calls.append("get_conversations")
        return {
            "trajectorySummaries": {
                "conv-1": {
                    "summary": "demo",
                    "status": PA.STATUS_IDLE,
                    "stepCount": 3,
                    "lastModifiedTime": "2026-12-09T15:00:00Z",
                }
            }
        }

    def get_models(self, timeout: float = 30.0) -> Dict[str, Any]:
        self.calls.append("get_models")
        return {"clientModelConfigs": [{"label": "m1"}]}

    def get_steps_tail(self, conv_id: str, tail: int = 12) -> Dict[str, Any]:
        self.calls.append("get_steps_tail")
        return {"offset": 0, "stepCount": 3, "steps": []}

    def post_message(
        self, conv_id: str, text: str, client_message_id: str, model: str | None = None
    ) -> Tuple[int, Dict[str, Any]]:
        self.calls.append("post_message")
        if self.post_err:
            raise self.post_err
        return self.post_result


class TestAntigravityDirect(unittest.TestCase):
    def test_discover_and_dual_track_calls_offline(self) -> None:
        csrf = "test-csrf-token-123"
        srv, state = _start_mock_ls(csrf)
        try:
            port = srv.server_address[1]
            with TemporaryDirectory() as td:
                ls_file = Path(td) / f"ls_{port}.json"
                ls_file.write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "httpPort": port,
                            "httpsPort": 0,
                            "lsVersion": "2.39.0",
                            "csrfToken": csrf,
                        }
                    ),
                    encoding="utf-8",
                )
                daemon_dirs = (("antigravity", td),)
                found = AD.discover_ls(daemon_dirs=daemon_dirs)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].scheme, "http")
                self.assertEqual(found[0].http_port, port)

                client = AD.AntigravityDirectClient(daemon_dirs=daemon_dirs)
                health = client.get_health()
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["transport"], "direct")

                convs = client.get_conversations()["trajectorySummaries"]
                self.assertEqual(set(convs.keys()), {"conv-1", "conv-2"})
                # 官方 ConversationService 权威标题和 runState 应覆盖/对齐 legacy 字段
                self.assertEqual(convs["conv-1"]["annotations"]["title"], "Official Title")
                self.assertEqual(convs["conv-1"]["status"], PA.STATUS_IDLE)
                self.assertEqual(convs["conv-2"]["status"], PA.STATUS_RUNNING)

                models = client.get_models()["clientModelConfigs"]
                self.assertEqual(len(models), 2)

                tail = client.get_steps_tail("conv-1", tail=2)
                self.assertEqual(tail["offset"], 3)
                self.assertEqual(tail["stepCount"], 5)
                self.assertEqual(len(tail["steps"]), 2)

                code, resp = client.post_message("conv-1", "hello", "cid-1", model="model-a")
                self.assertEqual(code, 200)
                self.assertTrue(resp["ok"])
                self.assertEqual(len(state.sent_payloads), 1)
                self.assertEqual(state.sent_payloads[0]["cascadeId"], "conv-1")
                self.assertEqual(state.sent_payloads[0]["items"], [{"text": "hello"}])
                self.assertEqual(
                    state.sent_payloads[0]["metadata"],
                    {
                        "ideName": "antigravity",
                        "ideVersion": "2.39.0",
                        "extensionVersion": "2.39.0",
                    },
                )
        finally:
            srv.shutdown()
            srv.server_close()

    def test_build_transport_client_modes(self) -> None:
        old_p = os.environ.pop("PORTA_TRANSPORT", None)
        old_a = os.environ.pop("ANTIGRAVITY_TRANSPORT", None)
        try:
            c_default = PA.build_transport_client()
            self.assertIsInstance(c_default, PA.FallbackAntigravityClient)
            self.assertIsInstance(c_default.primary, AD.AntigravityDirectClient)
            self.assertIsInstance(c_default.fallback, PA.PortaHttpClient)

            self.assertIsInstance(PA.build_transport_client(backend="porta"), PA.PortaHttpClient)
            self.assertIsInstance(PA.build_transport_client(backend="direct-only"), AD.AntigravityDirectClient)
            self.assertIsInstance(
                PA.build_transport_client(backend="direct", fallback_to_porta=False),
                AD.AntigravityDirectClient,
            )

            os.environ["PORTA_TRANSPORT"] = "porta"
            self.assertIsInstance(PA.build_transport_client(), PA.PortaHttpClient)
        finally:
            if old_p is not None:
                os.environ["PORTA_TRANSPORT"] = old_p
            else:
                os.environ.pop("PORTA_TRANSPORT", None)
            if old_a is not None:
                os.environ["ANTIGRAVITY_TRANSPORT"] = old_a
            else:
                os.environ.pop("ANTIGRAVITY_TRANSPORT", None)

    def test_fallback_and_post_message_idempotency(self) -> None:
        primary = _FakeClient(health_err=PA.PortaHttpError("no LS", status=0))
        fallback = _FakeClient()
        fb_client = PA.FallbackAntigravityClient(primary=primary, fallback=fallback)

        adapter = PA.PortaAdapter(client=fb_client)
        ok, host_id, _ = adapter.check_health()
        self.assertTrue(ok)
        self.assertEqual(host_id, "antigravity")
        self.assertEqual(fb_client.active_transport, "porta")

        # post_message 连接前失败（status=0）允许回退
        p1 = _FakeClient(post_err=PA.PortaHttpError("conn refused", status=0))
        f1 = _FakeClient(post_result=(200, {"via": "porta"}))
        c1 = PA.FallbackAntigravityClient(primary=p1, fallback=f1)
        code, data = c1.post_message("conv-1", "hi", "cid-1")
        self.assertEqual(code, 200)
        self.assertEqual(data["via"], "porta")

        # post_message 服务端错误（status=500）禁止回退，防双发
        p2 = _FakeClient(post_err=PA.PortaHttpError("HTTP 500", status=500))
        f2 = _FakeClient(post_result=(200, {"via": "porta"}))
        c2 = PA.FallbackAntigravityClient(primary=p2, fallback=f2)
        with self.assertRaises(PA.PortaHttpError) as ctx:
            c2.post_message("conv-1", "hi", "cid-2")
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(f2.calls, [])


if __name__ == "__main__":
    unittest.main()
