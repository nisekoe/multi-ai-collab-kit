"""Offline unit tests for codex_direct dispatch ledger, attempt_mismatch, and reach_gpt defaults."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
import _testenv  # noqa: E402, F401
import codex_direct  # noqa: E402
import reach_gpt  # noqa: E402


class CodexDirectOfflineTests(unittest.TestCase):
    def test_claim_replay_and_digest_mismatch(self) -> None:
        conn = codex_direct.open_journal(":memory:")
        try:
            e1, fresh1 = codex_direct.claim(conn, "msg-001", "digestA")
            self.assertTrue(fresh1)
            self.assertEqual(e1["state"], "unknown")
            self.assertEqual(e1["phase"], "reserved")

            e2, fresh2 = codex_direct.claim(conn, "msg-001", "digestA")
            self.assertFalse(fresh2)
            self.assertEqual(e1, e2)

            with self.assertRaises(ValueError):
                codex_direct.claim(conn, "msg-001", "digestB")

            codex_direct.update(conn, e1, state="consumed", threadId="tid-1", turnSubmissions=1)
            e3, fresh3 = codex_direct.claim(conn, "msg-001", "digestA")
            self.assertFalse(fresh3)
            self.assertEqual(e3["state"], "consumed")
            self.assertEqual(e3["threadId"], "tid-1")
        finally:
            conn.close()

    def test_attempt_mismatch_invalidates_ledger_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            journal = root / "dispatch.sqlite3"
            work = root / "work"
            work.mkdir()
            mid = "msg-mismatch-1"
            body = "hello direct"
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()

            def fake_relaunch(_argv, _wait_s):
                # Simulate another attempt mutating the ledger row with a different attemptId + consumed state
                conn = codex_direct.open_journal(journal)
                try:
                    row = codex_direct.read_receipt(conn, mid, digest)
                    assert row is not None
                    codex_direct.update(conn, row, attemptId="other-att", state="consumed",
                                        phase="verified", threadId="tid-stale", backendExit=0)
                finally:
                    conn.close()
                return 0

            with (
                mock.patch.object(codex_direct.os, "name", "nt"),
                mock.patch.object(codex_direct, "JOURNAL", journal),
                mock.patch.object(codex_direct.paths, "resolve", side_effect=lambda rel, **kw: root / rel),
                mock.patch.object(codex_direct, "_current_token_state", return_value=(codex_direct.HIGH_RID, 1)),
                mock.patch.object(codex_direct, "_relaunch_inner", side_effect=fake_relaunch),
                mock.patch.object(codex_direct, "_open_desktop") as open_mock,
                mock.patch.object(codex_direct, "_report_receipt"),
            ):
                code, entry = codex_direct.send_once(mid, body, str(work), digest=digest)

            self.assertEqual(code, 5)
            self.assertEqual(entry["state"], "unknown")
            self.assertEqual(entry["phase"], "attempt_mismatch")
            self.assertNotIn("threadId", entry)
            open_mock.assert_not_called()

            # Verify the persisted ledger row is also invalidated (state=unknown, threadId stripped)
            conn = codex_direct.open_journal(journal)
            try:
                stored = codex_direct.read_receipt(conn, mid, digest)
                assert stored is not None
                self.assertEqual(stored["state"], "unknown")
                self.assertEqual(stored["phase"], "attempt_mismatch")
                self.assertNotIn("threadId", stored)
                self.assertEqual(stored["mismatchAttemptId"], "other-att")
            finally:
                conn.close()

    def test_send_once_guards_dry_run_empty_and_protected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            protected = root / "protected-workspace"
            protected.mkdir()
            with mock.patch.object(codex_direct.os, "name", "nt"):
                code, info = codex_direct.send_once("m-dry", "hi", str(work), dry_run=True)
                self.assertEqual(code, 0)
                self.assertTrue(info["dryRun"])

                code, info = codex_direct.send_once("m-empty", "   ", str(work))
                self.assertEqual(code, 6)
                self.assertEqual(info["phase"], "empty_body")

                code, info = codex_direct.send_once("m-prot", "hi", str(protected))
                self.assertEqual(code, 6)
                self.assertEqual(info["phase"], "protected_cwd")

    def test_verify_rollout_requires_exact_user_and_nonempty_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            sessions = profile / "sessions"
            sessions.mkdir()
            rollout = sessions / "rollout-1.jsonl"
            body = "hello rollout"
            rows = [
                {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"text": body}]}},
                {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"text": "reply ok"}]}},
            ]
            rollout.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            with mock.patch.object(codex_direct, "PROFILE", profile.resolve()):
                path, count, head = codex_direct.verify_rollout({"id": "tid-1", "path": str(rollout)}, "tid-1", body)
                self.assertEqual(Path(path), rollout.resolve())
                self.assertEqual(count, 1)
                self.assertEqual(head, "reply ok")

                with self.assertRaises(ValueError):
                    codex_direct.verify_rollout({"id": "tid-wrong", "path": str(rollout)}, "tid-1", body)

    def test_reach_gpt_wake_thread_honors_no_wake(self) -> None:
        with (
            mock.patch.object(reach_gpt.os, "name", "nt"),
            mock.patch.object(reach_gpt.codex_draft, "activate_codex_uri") as act_mock,
        ):
            reach_gpt._wake_thread("tid-abc", no_wake=True)
            act_mock.assert_not_called()
            reach_gpt._wake_thread("tid-abc", no_wake=False)
            act_mock.assert_called_once_with("codex://threads/tid-abc")


if __name__ == "__main__":
    unittest.main()
