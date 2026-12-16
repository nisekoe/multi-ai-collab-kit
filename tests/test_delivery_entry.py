"""Exercise the shipping CodexHost & Card v6 delivery entry points against fake local state."""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import _testenv  # makes the tools directory available
import card_service
import host_create
import host_members
import reach_gpt
import receipt_tri
import send_codex

FIRST = "aaaaaaaa-0000-4000-8000-000000000001"
SECOND = "bbbbbbbb-0000-4000-8000-000000000002"
THIRD = "cccccccc-0000-4000-8000-000000000003"
SENDER = "harbor|local|fixture-sender"
SENTINEL = Path(__file__).resolve().parents[1] / "templates" / ".archive-root.json"


class CardHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(value).encode("utf-8"))

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.groups = data.get("groups") or []
        self.server.ids = [row["id"] for g in self.server.groups for row in g.get("options", [])]
        self.reply({"id": "fixture-card"})

    def do_GET(self):
        if self.path.startswith("/api/health"):
            return self.reply({
                "service": "card_service",
                "version": 6,
                "codex_route": "host-only",
                "ok": True,
                "desktop_ok": True,
                "tk_ready": True,
            })
        choice = getattr(self.server, "answer_choice", 1)
        self.reply({"status": "answered", "choice": choice})


class DeliveryEntryTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.root = root
        self.home = root / "codex"
        (self.home / "sessions").mkdir(parents=True)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.hub = root / "hub"
        self.hub.mkdir()
        (self.hub / ".archive-root.json").write_bytes(SENTINEL.read_bytes())
        stack.enter_context(mock.patch.dict(os.environ, {
            "ARCHIVE_ROOT": str(self.hub),
            "ARCHIVE_ID_EXPECTED": "user-multiagent-hub",
            "LOCALAPPDATA": str(root / "profile"),
            "CODEX_HOST_DATA": str(root / "host_data"),
        }))
        self.history = root / "receipts.jsonl"
        self.result = root / "machine.json"
        stack.enter_context(mock.patch.object(receipt_tri, "HISTORY", self.history))
        stack.enter_context(mock.patch.object(reach_gpt, "CODEX_HOME", str(self.home)))
        stack.enter_context(mock.patch.object(reach_gpt, "REG", str(root / "absent-registry.json")))
        self._orig_read_exclusions = host_members.read_exclusions
        stack.enter_context(mock.patch("host_members.read_exclusions", return_value={}))
        self.fake_workspace = {
            "projects": [],
            "pinnedProjects": [],
            "assignments": {},
            "projectless": [FIRST, SECOND],
        }
        fake_host = mock.MagicMock()
        fake_host.rpc.return_value = self.fake_workspace
        stack.enter_context(mock.patch("channel.Host", return_value=fake_host))

        self.state_db = self.home / "state_5.sqlite"
        with contextlib.closing(sqlite3.connect(self.state_db)) as db, db:
            db.execute("""CREATE TABLE threads (
                id, name, title, cwd, source, archived, updated_at, rollout_path
            )""")
        self.make_thread(FIRST, "Alpha")
        self.make_thread(SECOND, "Beta")

    def make_thread(self, identity, title):
        path = self.home / "sessions" / f"rollout-fixture-{identity}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {"id": identity}}) + "\n", encoding="utf-8")
        os.utime(path, (time.time() - 180, time.time() - 180))
        with contextlib.closing(sqlite3.connect(self.state_db)) as db, db:
            db.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, 'vscode', 0, ?, ?)",
                (identity, title, title, str(self.workspace), time.time() - 180, str(path)),
            )
        return path

    def invoke(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = send_codex.main([
                *args,
                "--text", "synthetic report",
                "--from-addr", SENDER,
                "--result-file", str(self.result),
            ])
        return code, stream.getvalue()

    def last_receipt(self):
        return json.loads(self.history.read_text(encoding="utf-8").splitlines()[-1])

    def test_card_choice_reaches_host_transport_and_can_be_reused(self):
        calls = []

        def fake_deliver(a, text, *, create_new=False, title=""):
            calls.append((a.thread, a.mode, create_new, a.no_reply))
            return {
                "state": "consumed",
                "thread_id": a.thread,
                "message_id": a.message_id,
                "mode": a.mode,
                "route": "turn/start",
                "reason": "ok",
            }

        with mock.patch.object(send_codex.host, "deliver", side_effect=fake_deliver):
            with ThreadingHTTPServer(("127.0.0.1", 0), CardHandler) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    with mock.patch.dict(os.environ, {"CARD_PORT": str(server.server_port)}):
                        code, output = self.invoke(
                            "--ask", "--new-cwd", str(self.workspace),
                            "--task", "fixture", "--mode", "auto", "--card-timeout", "3",
                        )
                    self.assertEqual(
                        server.ids,
                        [FIRST, SECOND, f"{send_codex.NEW_OPTION_PREFIX}{self.workspace}"],
                    )
                finally:
                    server.shutdown()
                    worker.join(timeout=3)
            self.assertEqual(code, 0, output)
            self.assertEqual(calls[0], (SECOND, "auto", False, False))
            self.assertEqual(self.last_receipt()["state"], "consumed")

            # Subsequent send on same --task reuses saved choice without popping card
            code2, output2 = self.invoke("--task", "fixture")
            self.assertEqual(code2, 0, output2)
            self.assertEqual(calls[1][0], SECOND)

    def test_slash_reply_to_defaults_no_reply_and_request_reply_overrides(self):
        seen = []

        def fake_deliver(a, text, *, create_new=False, title=""):
            seen.append((a.thread, a.no_reply, a.mode))
            return {
                "state": "consumed",
                "thread_id": a.thread,
                "message_id": a.message_id,
                "mode": a.mode,
                "reason": "ok",
            }

        with mock.patch.object(send_codex.host, "deliver", side_effect=fake_deliver):
            code, out = self.invoke("--reply-to", f"codex/local/{FIRST}")
            self.assertEqual(code, 0, out)
            code2, out2 = self.invoke("--reply-to", f"codex/local/{FIRST}", "--request-reply")
            self.assertEqual(code2, 0, out2)
        self.assertEqual(seen[0], (FIRST, True, "auto"))
        self.assertEqual(seen[1], (FIRST, False, "auto"))

    def test_window_title_routing_and_wrong_leg_rejected(self):
        seen = []

        def fake_deliver(a, text, *, create_new=False, title=""):
            seen.append(a.thread)
            return {
                "state": "consumed",
                "thread_id": a.thread,
                "message_id": a.message_id,
                "mode": a.mode,
                "reason": "ok",
            }

        with mock.patch.object(send_codex.host, "deliver", side_effect=fake_deliver):
            code, out = self.invoke("--window-title", "Alpha", "--confirmed")
            self.assertEqual(code, 0, out)
            self.assertEqual(seen, [FIRST])

            code_bad, _ = self.invoke("--reply-to", f"harbor/local/{FIRST}")
            self.assertEqual(code_bad, 2)

            code_miss, _ = self.invoke("--window-title", "NoSuchWindow", "--confirmed")
            self.assertEqual(code_miss, 4)

    def test_host_create_contract(self):
        fake_h = mock.MagicMock()
        fake_h.rpc.side_effect = [
            {"thread": {"id": THIRD, "cwd": str(self.workspace), "ephemeral": False, "archived": False}, "cwd": str(self.workspace)},
            {},
            {"thread": {"id": THIRD, "cwd": str(self.workspace), "name": "Demo Title", "ephemeral": False, "archived": False}},
        ]
        res = host_create.create(fake_h, str(self.workspace), "Demo Title")
        self.assertEqual(res, {"state": "created", "thread_id": THIRD})

        bad_title = host_create.create(fake_h, str(self.workspace), "line1\nline2")
        self.assertEqual(bad_title["state"], "refused")

    def test_host_members_filters_subagent_delegations_and_group_seats(self):
        self.assertEqual(host_members.non_primary_reason({"ephemeral": True}), "ephemeral_thread")
        self.assertEqual(host_members.non_primary_reason({"parentThreadId": FIRST}), "attached_child_thread")
        self.assertEqual(
            host_members.non_primary_reason({"source": '{"subagent":{"depth":1}}'}),
            "subagent_thread",
        )
        self.assertIsNone(host_members.non_primary_reason({"source": "vscode", "ephemeral": False}))

        store = self.root / "host_data" / "mapping-store"
        (store / "delegations").mkdir(parents=True)
        (store / "groups").mkdir(parents=True)
        (store / "delegations" / "d1.json").write_text(
            json.dumps({"parentHostThreadId": FIRST, "childHostThreadId": SECOND}),
            encoding="utf-8",
        )
        (store / "groups" / "g1.json").write_text(
            json.dumps({"members": [{"threadId": THIRD, "hostId": "local", "status": "active"}]}),
            encoding="utf-8",
        )
        ex = self._orig_read_exclusions()
        self.assertEqual(ex[SECOND], "host_delegated_child")
        self.assertEqual(ex[THIRD], "host_group_member")

    def test_card_port_three_tier_priority_and_v6_shortcuts(self):
        import paths
        with mock.patch.dict(os.environ, {"CARD_PORT": "9911"}):
            self.assertEqual(paths.card_port(8790), 9911)
        shortcuts = card_service._new_shortcuts([
            {"title": "项目 A", "q": "w", "options": [{"label": "窗口1"}, {"label": "＋ 新建", "action": "new_window", "cwd": "C:/a"}]},
        ])
        self.assertEqual(len(shortcuts), 1)
        self.assertEqual(shortcuts[0][0], 1)


if __name__ == "__main__":
    unittest.main()
