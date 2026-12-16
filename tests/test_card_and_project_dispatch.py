# -*- coding: utf-8 -*-
"""回归测试：通用选窗卡片与四方（Codex / Antigravity / DSH / Browser）项目分组、标题过滤及直投逻辑。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import _testenv  # noqa: E402,F401

_testenv.sandbox()

import ask_card  # noqa: E402
import browser_bridge_cli  # noqa: E402
import card_service  # noqa: E402
import codex_picker_adapter as codex  # noqa: E402
import collab_send  # noqa: E402
import dsh_draft  # noqa: E402
import reach_dsh  # noqa: E402
import reach_gpt  # noqa: E402
import send_codex  # noqa: E402

T_OK = "11111111-0000-4000-8000-000000000001"
T_HUB = "22222222-0000-4000-8000-000000000002"
T_MAIN = "33333333-0000-4000-8000-000000000003"
T_SUB = "44444444-0000-4000-8000-000000000004"
T_CHILD = "55555555-0000-4000-8000-000000000005"
T_FREE = "66666666-0000-4000-8000-000000000006"
SENTINEL = Path(__file__).resolve().parents[1] / "templates" / ".archive-root.json"


class TestCardServiceHelpers(unittest.TestCase):
    def test_action_and_new_window_detection(self):
        self.assertTrue(card_service._is_new_window_option({"id": "__new__", "label": "x"}))
        self.assertTrue(card_service._is_new_window_option({"id": "__new__:pid-1", "action": "new_window"}))
        self.assertTrue(card_service._is_action_option({"id": "__rescan__", "action": "rescan"}))
        self.assertTrue(card_service._is_action_option({"id": "__cancel__", "action": "cancel"}))
        self.assertFalse(card_service._is_action_option({"id": T_MAIN, "label": "主对话4"}))


class TestCodexGlobalStateFilterAndProjectDispatch(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.home = root / "codex"
        (self.home / "sessions").mkdir(parents=True)
        (self.home / "sqlite").mkdir(parents=True)
        self.shared_hub = root / "shared_hub"
        self.shared_hub.mkdir()
        self.comfy = root / "comfy"
        self.comfy.mkdir()
        self.ai_empty = root / "ai_empty"
        self.ai_empty.mkdir()
        self.archive = root / "archive"
        self.archive.mkdir()
        (self.archive / ".archive-root.json").write_bytes(SENTINEL.read_bytes())

        stack.enter_context(mock.patch.dict(os.environ, {
            "ARCHIVE_ROOT": str(self.archive),
            "ARCHIVE_ID_EXPECTED": "user-multiagent-hub",
        }))
        stack.enter_context(mock.patch.object(reach_gpt, "CODEX_HOME", str(self.home)))
        stack.enter_context(mock.patch.object(reach_gpt, "REG", str(root / "absent-reg.json")))
        stack.enter_context(mock.patch("host_members.read_exclusions", return_value={}))
        fake_workspace = {
            "projects": [
                {"id": "lp-ok", "name": "桌面包proj-beta", "rootPaths": [str(self.shared_hub)]},
                {"id": "lp-comfy", "name": "design-studio", "rootPaths": [str(self.comfy)]},
                {"id": "lp-empty", "name": "创意工坊", "rootPaths": [str(self.ai_empty)]},
                {"id": "lp-hub", "name": "hub", "rootPaths": [str(self.shared_hub)]},
            ],
            "pinnedProjects": ["lp-ok", "lp-comfy", "lp-empty", "lp-hub"],
            "assignments": {
                T_OK: "lp-ok",
                T_HUB: "lp-hub",
                T_MAIN: "lp-comfy",
            },
            "projectless": [T_FREE],
        }
        fake_host = mock.MagicMock()
        fake_host.rpc.return_value = fake_workspace
        stack.enter_context(mock.patch("channel.Host", return_value=fake_host))

        # state_5.sqlite
        self.state_db = self.home / "state_5.sqlite"
        with contextlib.closing(sqlite3.connect(self.state_db)) as db, db:
            db.execute(
                "CREATE TABLE threads (id, name, title, cwd, source, archived, updated_at, rollout_path, project_id, attached_thread_parent_id)"
            )
            db.execute("CREATE TABLE projects (id, name, metadata, position)")
            db.execute("CREATE TABLE project_roots (project_id, path, position)")
            db.execute("INSERT INTO projects VALUES ('sp-hub', 'hub', '{}', 2)")
            db.execute("INSERT INTO projects VALUES ('sp-ok', '桌面包proj-beta', '{}', 0)")
            db.execute("INSERT INTO project_roots VALUES ('sp-hub', ?, 0)", (str(self.shared_hub),))
            db.execute("INSERT INTO project_roots VALUES ('sp-ok', ?, 0)", (str(self.shared_hub),))

        # sqlite/codex.db
        self.cat_db = self.home / "sqlite" / "codex.db"
        with contextlib.closing(sqlite3.connect(self.cat_db)) as db, db:
            db.execute(
                "CREATE TABLE local_thread_catalog (host_id, thread_id, display_title, cwd, source_kind, source_updated_at, missing_candidate, project_id)"
            )

        # .codex-global-state.sqlite（真实桌面项目归属 + 顺序 + 无项目列表）
        self.gs_db = self.home / ".codex-global-state.sqlite"
        local_projects = {
            "lp-ok": {"id": "lp-ok", "name": "桌面包proj-beta", "rootPaths": [str(self.shared_hub)]},
            "lp-comfy": {"id": "lp-comfy", "name": "design-studio", "rootPaths": [str(self.comfy)]},
            "lp-empty": {"id": "lp-empty", "name": "创意工坊", "rootPaths": [str(self.ai_empty)]},
            "lp-hub": {"id": "lp-hub", "name": "hub", "rootPaths": [str(self.shared_hub)]},
        }
        order = ["lp-ok", "lp-comfy", "lp-empty", "lp-hub"]
        assignments = {
            T_OK: {"projectKind": "local", "projectId": "lp-ok"},
            T_HUB: {"projectKind": "local", "projectId": "lp-hub"},
            T_MAIN: {"projectKind": "local", "projectId": "lp-comfy"},
        }
        with contextlib.closing(sqlite3.connect(self.gs_db)) as db, db:
            db.execute("CREATE TABLE settings (scope, key, value)")
            db.execute("INSERT INTO settings VALUES ('global', 'local-projects', ?)", (json.dumps(local_projects),))
            db.execute("INSERT INTO settings VALUES ('global', 'project-order', ?)", (json.dumps(order),))
            db.execute("INSERT INTO settings VALUES ('global', 'thread-project-assignments', ?)", (json.dumps(assignments),))
            db.execute("INSERT INTO settings VALUES ('global', 'projectless-thread-ids', ?)", (json.dumps([T_FREE]),))

        now = time.time() - 300
        self._add_thread(T_OK, name="等待交接信息", title="原始第一条消息不应盖过name", cwd=self.shared_hub, updated=now + 50, cat_title="等待交接信息")
        self._add_thread(T_HUB, name="主动求援+通信规范", title="[ORIGIN peer_agent=desktop_bot] 原始首句", cwd=self.shared_hub, updated=now + 40, cat_title="主动求援+通信规范")
        self._add_thread(T_MAIN, name="主对话4", title="# Files mentioned by the user: 长首句", cwd=self.comfy, updated=now + 30, cat_title="主对话4")
        # 应被过滤的 subagent 与 attached_child
        self._add_thread(T_SUB, name=None, title="", cwd=self.comfy, source='{"subagent":{"thread_spawn":{"depth":1}}}', updated=now + 20)
        self._add_thread(T_CHILD, name="附属子分支", title="你刚才触发压缩上下文了", cwd=self.comfy, attached_parent=T_MAIN, updated=now + 10)
        # 显式无项目对话（即使 cwd 在 shared_hub 下也应归会话区）
        self._add_thread(T_FREE, name="无项目测试窗", title="无项目首句", cwd=self.shared_hub, updated=now, cat_title="无项目测试窗")

    def _add_thread(self, tid, *, name, title, cwd, source="vscode", attached_parent=None, updated=0.0, cat_title=None):
        p = self.home / "sessions" / f"rollout-test-{tid}.jsonl"
        p.write_text(json.dumps({"type": "session_meta", "payload": {"id": tid}}) + "\n", encoding="utf-8")
        os.utime(p, (updated, updated))
        with contextlib.closing(sqlite3.connect(self.state_db)) as db, db:
            db.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, 0, ?, ?, NULL, ?)",
                (tid, name, title, str(cwd), source, updated, str(p), attached_parent),
            )
        if cat_title is not None:
            with contextlib.closing(sqlite3.connect(self.cat_db)) as db, db:
                db.execute(
                    "INSERT INTO local_thread_catalog VALUES ('local', ?, ?, ?, 'vscode', ?, 0, NULL)",
                    (tid, cat_title, str(cwd), updated),
                )

    def test_groups_match_sidebar_order_titles_empty_projects_and_filter_noise(self):
        snap = reach_gpt.read_snapshot()
        groups = send_codex._candidate_groups(snap, default_new_cwd=str(self.shared_hub), include_new=True)
        self.assertEqual(
            [g["title"] for g in groups],
            ["项目 · 桌面包proj-beta", "项目 · design-studio", "项目 · 创意工坊", "项目 · hub", "会话区（无项目分类）"],
        )
        # 1. 每个分组末尾都有新建按钮
        for g in groups:
            self.assertEqual(g["options"][-1]["action"], "new_window", g["title"])
        # 2. 共享目录 hub 下的会话按 thread-project-assignments 精准拆分
        ok_real = [o for o in groups[0]["options"] if o.get("action") != "new_window"]
        self.assertEqual([(o["id"], o["label"]) for o in ok_real], [(T_OK, "等待交接信息")])
        hub_real = [o for o in groups[3]["options"] if o.get("action") != "new_window"]
        self.assertEqual([(o["id"], o["label"]) for o in hub_real], [(T_HUB, "主动求援+通信规范")])
        # 3. design-studio 仅保留主对话，subagent 和 attached_child 全过滤，且不显示原始首句
        comfy_real = [o for o in groups[1]["options"] if o.get("action") != "new_window"]
        self.assertEqual([(o["id"], o["label"]) for o in comfy_real], [(T_MAIN, "主对话4")])
        # 4. 空项目 创意工坊 保留且带自己的新建目录
        empty_real = [o for o in groups[2]["options"] if o.get("action") != "new_window"]
        self.assertEqual(empty_real, [])
        self.assertEqual(Path(groups[2]["options"][-1]["cwd"]).resolve(), self.ai_empty.resolve())
        # 5. projectless 会话归入无项目会话区
        free_real = [o for o in groups[4]["options"] if o.get("action") != "new_window"]
        self.assertEqual([(o["id"], o["label"]) for o in free_real], [(T_FREE, "无项目测试窗")])

    def test_direct_send_by_project_new_and_confirmed(self):
        # 1. --new --project 创意工坊 -> 直接定位 ai_empty 目录直投，不弹卡
        captured = {}

        def fake_deliver(a, text, *, create_new=False, title=""):
            captured["cwd"] = a.expected_cwd
            captured["thread"] = a.thread
            captured["create_new"] = create_new
            return {"state": "consumed", "thread_id": T_OK, "message_id": a.message_id, "mode": a.mode, "reason": "ok"}

        buf = io.StringIO()
        with mock.patch.object(send_codex.host, "deliver", side_effect=fake_deliver), \
                mock.patch.object(ask_card, "choose_from_groups") as m_card, \
                contextlib.redirect_stdout(buf):
            code = send_codex.main(["--new", "--project", "创意工坊", "--text", "按项目直建测试", "--from-addr", "harbor|local|s1"])
        self.assertEqual(code, 0, buf.getvalue())
        m_card.assert_not_called()
        self.assertTrue(captured["create_new"])
        self.assertEqual(Path(captured["cwd"]).resolve(), self.ai_empty.resolve())

        # 2. --project proj-beta --confirmed -> 唯一会话 T_OK 直接命中，不弹卡
        captured.clear()
        buf2 = io.StringIO()
        with mock.patch.object(send_codex.host, "deliver", side_effect=fake_deliver), \
                mock.patch.object(ask_card, "choose_from_groups") as m_card, \
                contextlib.redirect_stdout(buf2):
            code2 = send_codex.main(["--project", "proj-beta", "--confirmed", "--text", "直投唯一窗口", "--from-addr", "harbor|local|s1"])
        self.assertEqual(code2, 0, buf2.getvalue())
        m_card.assert_not_called()
        self.assertFalse(captured["create_new"])
        self.assertEqual(captured["thread"], T_OK)


class TestAntigravityProjectCardsAndDirectNew(unittest.TestCase):
    def test_groups_include_empty_projects_and_new_option_per_project(self):
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            (pdir / "a.json").write_text(json.dumps({
                "id": "pid-search", "name": "检索包",
                "projectResources": {"resources": [{"folderUri": "file:///f%3A/hub"}]},
            }), encoding="utf-8")
            (pdir / "b.json").write_text(json.dumps({
                "id": "pid-ok", "name": "ok_use",
                "projectResources": {"resources": [{"folderUri": "file:///f%3A/hub"}]},
            }), encoding="utf-8")
            (pdir / "c.json").write_text(json.dumps({
                "id": "pid-sidecar", "name": "swarm/board", "sidecar": True,
            }), encoding="utf-8")

            fake_client = mock.MagicMock()
            fake_client.get_conversations.return_value = {
                "trajectorySummaries": {
                    "conv-1": {
                        "status": "CASCADE_RUN_STATUS_IDLE",
                        "createdTime": "2026-01-01T00:00:00Z",
                        "lastModifiedTime": "2026-01-01T01:00:00Z",
                        "annotations": {"title": "旧窗口"},
                        "trajectoryMetadata": {"projectId": "pid-search"},
                    }
                }
            }
            with mock.patch("antigravity_adapter.build_transport_client", return_value=fake_client):
                groups = ask_card.antigravity_groups(
                    include_new=True, default_workspace="file:///f:/default", projects_dir=pdir
                )
            titles = [g["title"] for g in groups]
            self.assertIn("检索包", titles)
            self.assertIn("ok_use", titles)
            self.assertNotIn("swarm/board", titles)
            for g in groups:
                self.assertEqual(g["options"][-1]["action"], "new_window")
                self.assertTrue(g["options"][-1]["project_id"])

            # --new --project ok_use 精准传 project_id="pid-ok"（即使与检索包共享 file:///f:/hub）
            fake_adapter = mock.MagicMock()
            fake_adapter.deliver.return_value = (0, {"ok": True})
            buf = io.StringIO()
            with mock.patch.object(ask_card, "_load_projects", return_value=ask_card._load_projects(pdir)), \
                    mock.patch.object(ask_card, "create_conversation", return_value="c-ok-new") as m_create, \
                    mock.patch("antigravity_adapter.AntigravityAdapter", return_value=fake_adapter), \
                    contextlib.redirect_stdout(buf):
                code = ask_card.main(["--from-antigravity", "--new", "--project", "ok_use", "--send-text", "直建 ok_use", "--no-wait"])
            self.assertEqual(code, 0, buf.getvalue())
            m_create.assert_called_once_with("file:///f%3A/hub", project_id="pid-ok")


class TestDshAndBrowserCardDispatch(unittest.TestCase):
    def test_dsh_multi_workspace_card_and_title_direct(self):
        fake_ws = [
            {"id": "ws-1", "title": "桌面主区", "path": r"C:\ws1", "is_default": True},
            {"id": "ws-2", "title": "实验区", "path": r"C:\ws2", "is_default": False},
        ]
        captured_groups = []

        def fake_card(groups, *a, **kw):
            captured_groups.extend(groups)
            return None

        side = {"base": "http://127.0.0.1:18097", "token": "t", "raw": {}}
        got = {"ok": False, "error": "ambiguous", "candidates": [{"sessionId": "s-1", "title": "测试窗口", "workspaceId": "ws-1"}]}
        with mock.patch.object(dsh_draft, "list_dsh_workspaces", return_value=fake_ws), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=fake_card):
            reach_dsh._ask_desktop_via_card(side, got, timeout=5)
        self.assertEqual([g["title"] for g in captured_groups[:2]], ["工作区 · 桌面主区", "工作区 · 实验区"])
        # 每个工作区（含空工作区实验区）都有专属新建按钮
        self.assertEqual(captured_groups[0]["options"][-1]["workspace_id"], "ws-1")
        self.assertEqual(captured_groups[1]["options"][-1]["workspace_id"], "ws-2")

        # 标题直投唯一命中
        sid, rows = reach_dsh._resolve_dsh_by_title([
            {"sessionId": "s-1", "title": "角色卡瘦身"},
            {"sessionId": "s-2", "title": "Hub框架优化"},
        ], "角色卡")
        self.assertEqual(sid, "s-1")

    def test_browser_ask_card_pick_existing_and_new(self):
        fake_tabs = (0, {"result_data": {
            "tabs": [{"url": "https://gemini.google.com/app/aaa", "title": "课题六分析", "active": True}],
            "sidebar_chats": [{"url": "https://gemini.google.com/app/bbb", "title": "角色工坊"}],
        }})
        captured_payloads = []

        def fake_post(base, path, payload, token=""):
            captured_payloads.append(payload)
            return 200, {"ok": True, "msg_id": "m-1"}

        # 1. 卡片点选已有对话
        with mock.patch.object(browser_bridge_cli, "_fetch_live_tabs", return_value=fake_tabs), \
                mock.patch.object(browser_bridge_cli, "_get_json", return_value={"items": []}), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=lambda groups, **kw: groups[0]["options"][0]), \
                mock.patch.object(browser_bridge_cli, "_post_json", side_effect=fake_post), \
                contextlib.redirect_stdout(io.StringIO()):
            rc1 = browser_bridge_cli.main(["--ask", "--text", "你好网页助手"])
        self.assertEqual(rc1, 0)
        self.assertEqual(captured_payloads[-1]["conversation_url"], "https://gemini.google.com/app/aaa")
        self.assertFalse(captured_payloads[-1]["new_chat"])

        # 2. 卡片点选「＋ 新建网页对话并投递」
        with mock.patch.object(browser_bridge_cli, "_fetch_live_tabs", return_value=fake_tabs), \
                mock.patch.object(browser_bridge_cli, "_get_json", return_value={"items": []}), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=lambda groups, **kw: groups[-1]["options"][-1]), \
                mock.patch.object(browser_bridge_cli, "_post_json", side_effect=fake_post), \
                contextlib.redirect_stdout(io.StringIO()):
            rc2 = browser_bridge_cli.main(["--ask", "--text", "新建对话测试"])
        self.assertEqual(rc2, 0)
        self.assertTrue(captured_payloads[-1]["new_chat"])

    def test_collab_send_routes_project_title_and_browser_ask(self):
        body = Path(tempfile.gettempdir()) / "dummy.md"
        cmd_c, _ = collab_send.build_delegate_command("codex", body_file=body, new_chat=True, project="桌面包proj-beta")
        self.assertIn("--project", cmd_c)
        self.assertIn("桌面包proj-beta", cmd_c)
        self.assertIn("--new", cmd_c)

        cmd_a, _ = collab_send.build_delegate_command("antigravity", body_file=body, new_chat=True, project="proj-alpha")
        self.assertIn("--project", cmd_a)
        self.assertIn("proj-alpha", cmd_a)

        cmd_d, _ = collab_send.build_delegate_command("dsh", body_file=body, browser_title="角色卡", project="桌面主区")
        self.assertIn("--title", cmd_d)
        self.assertIn("--project", cmd_d)

        cmd_b, _ = collab_send.build_delegate_command("browser", body_file=body, ask=True)
        self.assertIn("--ask", cmd_b)

    def test_ask_card_pick_new_window_with_extra_field_does_not_crash(self):
        fake_groups = [{
            "title": "项目甲",
            "kind": "project",
            "options": [
                {
                    "id": "__new__:proj-1",
                    "action": "new_window",
                    "app": "antigravity",
                    "project_id": "proj-1",
                    "workspace_uri": "file:///f:/demo",
                    "label": "＋ 在「项目甲」新建窗口",
                }
            ],
        }]
        # 模拟 _request_card 返回新建选项时附加 desktop_draft_requested 字段
        picked_with_extra = {**fake_groups[0]["options"][0], "desktop_draft_requested": False}
        delivered = []

        class _FakeAdapter:
            def deliver(self, target, body, **kwargs):
                delivered.append((target, body))
                return 0, {"ok": True, "target": target}

        import antigravity_adapter

        buf = io.StringIO()
        with mock.patch.object(ask_card, "antigravity_groups", return_value=fake_groups), \
                mock.patch.object(ask_card, "choose_from_groups", return_value=picked_with_extra), \
                mock.patch.object(ask_card, "create_conversation", return_value="conv-new-888"), \
                mock.patch.object(antigravity_adapter, "AntigravityAdapter", return_value=_FakeAdapter()), \
                contextlib.redirect_stdout(buf):
            rc = ask_card.main(["--from-antigravity", "--send-text", "新窗测试正文", "--no-wait"])
        self.assertEqual(rc, 0)
        self.assertEqual(delivered, [("conv-new-888", "新窗测试正文")])
        out = json.loads(buf.getvalue())
        self.assertEqual(out["created"], "conv-new-888")
        self.assertGreaterEqual(out["choice"], 0)

    def test_reply_card_maps_harbor_to_dsh_for_cloud_ai(self):
        import msg_envelope

        card = msg_envelope.reply_card("harbor|local|session-abc-123", to_addr="web_ai|cloud|mcp")
        self.assertIn('collab_send(target="dsh", target_window="session-abc-123"', card)
        self.assertNotIn('target="harbor"', card)

    def test_card_service_web_fallback_escapes_html_and_parses_query(self):
        import card_service
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        with tempfile.TemporaryDirectory() as td:
            old_dir = card_service.CARD_DIR
            card_service.CARD_DIR = Path(td)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), card_service.Handler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                rec = {
                    "id": "c1234567890ab",
                    "title": "<script>alert(1)</script>",
                    "asker": "bot<x>",
                    "groups": [{"title": "G<1>", "options": [{"id": "o1", "label": "<b>Opt</b>", "description": "d&1"}]}],
                    "flat": [{"id": "o1", "label": "<b>Opt</b>", "description": "d&1"}],
                    "status": "pending",
                    "choice": None,
                    "created": "2026-12-14 00:00:00",
                }
                card_service._write(rec)
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as r:
                    html_body = r.read().decode("utf-8")
                self.assertNotIn("<script>alert(1)</script>", html_body)
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_body)
                with opener.open(f"http://127.0.0.1:{port}/api/result?id=c1234567890ab&ts=999", timeout=5) as r:
                    res_json = json.loads(r.read().decode("utf-8"))
                self.assertEqual(res_json["id"], "c1234567890ab")
            finally:
                srv.shutdown()
                srv.server_close()
                card_service.CARD_DIR = old_dir


if __name__ == "__main__":
    unittest.main(verbosity=2)
