# -*- coding: utf-8 -*-
"""test_antigravity_direct.py — Antigravity 纯标准库直连客户端与直连适配器离线单元测试。"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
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
import antigravity_adapter as PA  # noqa: E402


class _MockLSState:
    def __init__(self, csrf: str) -> None:
        self.csrf = csrf
        self.sent_payloads: list[dict[str, Any]] = []
        self.create_official_payloads: list[dict[str, Any]] = []
        self.start_cascade_payloads: list[dict[str, Any]] = []
        self.extra_legacy_summaries: dict[str, dict[str, Any]] = {}
        self.single_legacy_details: dict[str, dict[str, Any]] = {}
        self.single_official_convs: dict[str, dict[str, Any]] = {}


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
                if self.path.endswith("/GetConversation"):
                    cid = str(body.get("conversationId") or "")
                    if cid in state.single_official_convs:
                        self._send(200, state.single_official_convs[cid])
                    else:
                        self._send(404, {"error": "not_found"})
                    return
                if self.path.endswith("/CreateConversation"):
                    state.create_official_payloads.append(body)
                    self._send(
                        200,
                        {
                            "conversation": {
                                "id": "conv-official-created-1",
                                "metadata": {
                                    "projectId": body.get("projectId", ""),
                                    "createTime": "2026-12-10T09:15:00Z",
                                },
                                "annotations": {},
                                "state": {"runState": "RUN_STATE_IDLE"},
                            }
                        },
                    )
                    return

            if self.path.startswith(f"/{AD.LEGACY_SVC}/"):
                if self.headers.get("x-codeium-csrf-token") != state.csrf:
                    self._send(401, {"code": "unauthenticated"})
                    return
                if self.path.endswith("/GetAllCascadeTrajectories"):
                    merged_summaries: Dict[str, Any] = {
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
                    merged_summaries.update(state.extra_legacy_summaries)
                    self._send(200, {"trajectorySummaries": merged_summaries})
                    return
                if self.path.endswith("/GetCascadeTrajectory"):
                    cid = str(body.get("cascadeId") or "")
                    if cid in state.single_legacy_details:
                        self._send(200, state.single_legacy_details[cid])
                    else:
                        self._send(404, {"error": "not_found"})
                    return
                if self.path.endswith("/StartCascade"):
                    state.start_cascade_payloads.append(body)
                    self._send(200, {"cascadeId": "conv-legacy-created-1"})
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

    def test_discover_hub_json_compat_dedupe_and_bad_json(self) -> None:
        """v2.39 hub_*.json 兼容：单文件发现 / 同 pid 去重取最新 / 坏 JSON 跳过。"""
        csrf = "test-csrf-hub-compat"
        srv, _state = _start_mock_ls(csrf)
        try:
            port = srv.server_address[1]
            with TemporaryDirectory() as td:
                hub = Path(td) / f"hub_{port}.json"
                hub.write_text(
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
                # 同 pid 的旧 ls 文件：csrf 错误且 mtime 更旧，应被按 pid 去重丢弃
                stale = Path(td) / f"ls_{port}.json"
                stale.write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "httpPort": port,
                            "httpsPort": 0,
                            "lsVersion": "2.36.0",
                            "csrfToken": "stale-wrong-csrf",
                        }
                    ),
                    encoding="utf-8",
                )
                old = time.time() - 120
                os.utime(stale, (old, old))
                # 坏 JSON 应被跳过，而不是整批崩掉
                (Path(td) / "hub_999999.json").write_text("{not-json", encoding="utf-8")

                daemon_dirs = (("antigravity", td),)
                found = AD.discover_ls(daemon_dirs=daemon_dirs)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].http_port, port)
                self.assertEqual(found[0].ls_version, "2.39.0")  # 取较新的 hub 注册
        finally:
            srv.shutdown()
            srv.server_close()

    def test_build_transport_client_modes(self) -> None:
        from unittest import mock

        with mock.patch.dict(os.environ, {"ANTIGRAVITY_TRANSPORT": "direct"}):
            self.assertIsInstance(PA.build_transport_client(), AD.AntigravityDirectClient)
            self.assertIsInstance(PA.build_transport_client(backend="direct-only"), AD.AntigravityDirectClient)
            with self.assertRaises(ValueError):
                PA.build_transport_client(backend="unsupported")
        self.assertIs(PA.AntigravityHttpError, AD.AntigravityHttpError)

    def test_direct_error_propagates_without_retry(self) -> None:
        from unittest import mock

        client = AD.AntigravityDirectClient()
        instance = AD.LSInstance(1234, 60000, 0, "fixture-token", "antigravity")
        with mock.patch.object(client, "_get_instances", return_value=[instance]), \
                mock.patch.object(AD, "_rpc_post", side_effect=AD.AntigravityHttpError("HTTP 500", status=500)) as rpc:
            with self.assertRaises(AD.AntigravityHttpError) as raised:
                client.post_message("conv-1", "hi", "cid-1")
        self.assertEqual(raised.exception.status, 500)
        self.assertEqual(rpc.call_count, 1)

    def test_zero_step_new_conversation_not_truncated_and_create_binds_project_id(self) -> None:
        csrf = "test-csrf-new-conv"
        srv, state = _start_mock_ls(csrf)
        try:
            # 模拟 105 条有 lastModifiedTime 的老会话 + 1 条刚建的 0 步新窗（无 lastModifiedTime，仅 createdTime）
            for idx in range(105):
                state.extra_legacy_summaries[f"old-{idx:03d}"] = {
                    "summary": f"Old {idx}",
                    "status": PA.STATUS_IDLE,
                    "stepCount": 4,
                    "lastModifiedTime": f"2026-12-08T10:{idx // 60:02d}:{idx % 60:02d}Z",
                }
            state.extra_legacy_summaries["brand-new-zero-step"] = {
                "trajectoryId": "traj-new-0",
                "status": PA.STATUS_IDLE,
                "createdTime": "2026-12-10T09:12:00Z",
                "workspaces": [{"workspaceFolderAbsoluteUri": "file:///x:/demo-hub"}],
                "trajectoryMetadata": {
                    "workspaceUris": ["file:///x:/demo-hub"],
                    "createdAt": "2026-12-10T09:12:00Z",
                },
            }
            state.single_legacy_details["detail-only-new"] = {
                "status": PA.STATUS_IDLE,
                "numTotalSteps": 0,
                "trajectory": {
                    "trajectoryId": "traj-detail-1",
                    "cascadeId": "detail-only-new",
                    "metadata": {
                        "workspaces": [{"workspaceFolderAbsoluteUri": "file:///x:/demo-hub"}],
                        "workspaceUris": ["file:///x:/demo-hub"],
                        "createdAt": "2026-12-10T09:15:00Z",
                    },
                },
            }
            state.single_official_convs["detail-only-new"] = {
                "id": "detail-only-new",
                "metadata": {"projectId": "proj-hub-1", "createTime": "2026-12-10T09:15:00Z"},
                "annotations": {"archived": False},
                "state": {"runState": "RUN_STATE_IDLE"},
            }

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
                proj_dir = Path(td) / "projects"
                proj_dir.mkdir()
                (proj_dir / "proj-hub-1.json").write_text(
                    json.dumps(
                        {
                            "id": "proj-hub-1",
                            "name": "hub",
                            "projectResources": {
                                "resources": [
                                    {"gitFolder": {"folderUri": "file:///x%3A/demo-hub", "defaultBranch": "master"}}
                                ]
                            },
                        }
                    ),
                    encoding="utf-8",
                )

                client = AD.AntigravityDirectClient(daemon_dirs=(("antigravity", td),))
                summaries = client.get_conversations()["trajectorySummaries"]
                self.assertEqual(len(summaries), 100)
                self.assertIn("brand-new-zero-step", summaries)
                # 不伪造 lastModifiedTime，保持 F3 空窗口径
                self.assertNotIn("lastModifiedTime", summaries["brand-new-zero-step"])

                detail_summary = client.get_conversation("detail-only-new")
                self.assertIsNotNone(detail_summary)
                assert detail_summary is not None
                self.assertEqual(detail_summary["trajectoryMetadata"]["projectId"], "proj-hub-1")
                self.assertEqual(detail_summary["status"], PA.STATUS_IDLE)
                self.assertEqual(detail_summary["stepCount"], 0)

                # 命中项目配置 -> 走官方 CreateConversation 并绑定 projectId
                created = client.create_conversation("file:///x:/demo-hub", projects_dir=proj_dir)
                self.assertEqual(created["cascadeId"], "conv-official-created-1")
                self.assertEqual(created["projectId"], "proj-hub-1")
                self.assertEqual(created["transport"], "direct_official")
                self.assertEqual(state.create_official_payloads, [{"projectId": "proj-hub-1"}])

                # 未注册为项目的工作区 -> 回退 StartCascade
                created_adhoc = client.create_conversation("file:///x:/adhoc", projects_dir=proj_dir)
                self.assertEqual(created_adhoc["cascadeId"], "conv-legacy-created-1")
                self.assertEqual(created_adhoc["transport"], "direct_legacy")
                self.assertEqual(state.start_cascade_payloads[0]["workspaceFolderAbsoluteUri"], "file:///x:/adhoc")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
