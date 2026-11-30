#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline isolated unit tests for tools/remote_bridge.py and tools/smtp_bell.py."""
from __future__ import annotations

import json
import os
import smtplib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import origin_envelope  # noqa: E402
import receipt_tri  # noqa: E402
import remote_bridge as rb  # noqa: E402
import smtp_bell as sb  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.sleeps.append(sec)
        self.now += sec


class FakeBell:
    def __init__(self, mode: str = "queued") -> None:
        self.mode = mode
        self.sent: list[dict] = []
        self.inbox_mids: set[str] = set()

    def send(self, *, subject: str, body: str, message_id: str | None = None) -> sb.SmtpAttemptResult:
        mid = message_id or f"<fake-{len(self.sent) + 1}@example.test>"
        self.sent.append({"subject": subject, "body": body, "message_id": mid})
        if self.mode == "queued":
            self.inbox_mids.add(mid)
            return sb.SmtpAttemptResult("queued", True, mid, "smtp_accepted", "accepted", port=587)
        if self.mode == "unknown":
            return sb.SmtpAttemptResult("unknown", False, mid, "post_data_ambiguous:TimeoutError", "data", port=587, ambiguous=True)
        return sb.SmtpAttemptResult("refused", False, mid, "smtp_auth_refused:535", "pre_data", port=587)

    def verify_message_id(self, message_id: str, mailbox: str = "INBOX") -> dict:
        found = message_id in self.inbox_mids
        return {"ok": True, "found": found, "match_count": 1 if found else 0, "message_id": message_id, "mailbox": mailbox}


class FailingVerifier:
    def verify(self, bundle_dir: Path, manifest: dict, wait_override: float | None = None) -> dict:
        return {"ok": False, "mode": "remote_api", "verified_remote": False, "wait_sec": 0, "reason": "remote_missing_file"}


class TestRemoteBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._old_history = receipt_tri.HISTORY
        receipt_tri.HISTORY = self.base / "receipt_history.jsonl"

        self.clock = FakeClock()
        self.bell = FakeBell("queued")
        self.cfg = rb.BridgeConfig(
            state_dir=self.base / "state",
            storage_root=self.base / "cloud_mirror",
            manual_inbox_root=self.base / "manual" / "inbox",
            manual_outbox_root=self.base / "manual" / "outbox",
            min_gap_sec=60.0,
            budget_5h=2,
            budget_daily=4,
            dedupe_hours=24.0,
        )
        self.cfg.storage_root.mkdir(parents=True, exist_ok=True)
        self.cfg.manual_inbox_root.mkdir(parents=True, exist_ok=True)
        self.cfg.manual_outbox_root.mkdir(parents=True, exist_ok=True)
        self.bridge = rb.RemoteBridge(
            self.cfg,
            bell=self.bell,
            now_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

    def tearDown(self) -> None:
        receipt_tri.HISTORY = self._old_history
        self._tmp.cleanup()

    def _make_sample_file(self, name: str, content: str | bytes = "hello world\n") -> Path:
        p = self.base / "src" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
        return p

    def test_clean_standalone_import_without_host_env(self) -> None:
        clean_home = self.base / "clean_home"
        clean_home.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "USERPROFILE": str(clean_home),
            "HOME": str(clean_home),
        }
        code = (
            f"import sys; sys.path.insert(0, {str(TOOLS)!r}); "
            "import remote_bridge, smtp_bell; "
            "assert remote_bridge.SCHEMA_VERSION == 1"
        )
        res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_validation_rejects_missing_sensitive_and_oversize(self) -> None:
        with self.assertRaises(rb.ValidationError):
            rb.validate_inputs([self.base / "does-not-exist.md"])

        secret = self._make_sample_file("bridge_secret.env", "TOKEN=abc")
        with self.assertRaises(rb.ValidationError):
            rb.validate_inputs([secret])

        # Oversize file (> max_doc_bytes)
        big = self._make_sample_file("big.bin", b"\x00" * 2048)
        with self.assertRaises(rb.ValidationError):
            rb.validate_inputs([big], max_doc_bytes=1024)

        # Too many binary attachments (> max_files)
        bins = [self._make_sample_file(f"img_{i}.png", b"\x89PNG\r\n\x1a\n" + bytes([i])) for i in range(10)]
        with self.assertRaises(rb.ValidationError):
            rb.validate_inputs(bins, max_files=10)

    def test_bundle_strips_absolute_paths_and_sets_origin_and_manifest_last(self) -> None:
        f1 = self._make_sample_file("notes.md", "alpha")
        f2 = self._make_sample_file("code.py", "print(1)")
        att = self._make_sample_file("diagram.png", b"\x89PNG\r\n\x1a\n\x00\x01")

        res = self.bridge.handoff(
            task_name="arch-review",
            owner="planner_bot",
            project="demo-project",
            objective="Review architecture notes",
            files=[f1, f2, att],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["state"], "belled")
        self.assertEqual(res["receipt"]["status"], "queued")
        self.assertTrue(res["receipt"]["resultKnown"])

        bdir = Path(res["bundle_dir"])
        manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["rev"], "r1")
        self.assertEqual(manifest["sync_check"]["mode"], "wait_hint")
        self.assertFalse(manifest["sync_check"]["verified_remote"])

        # Context must NOT leak local absolute paths
        ctx = (bdir / "context.txt").read_text(encoding="utf-8")
        self.assertNotIn(str(self.base), ctx)
        self.assertIn("===== FILE: notes.md =====", ctx)
        self.assertIn("===== FILE: code.py =====", ctx)

        # ORIGIN header must be line 1 in BOTH brief.md and bell body
        brief_first = (bdir / "brief.md").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(brief_first, origin_envelope.origin_line("planner_bot"))
        bell_first = self.bell.sent[0]["body"].splitlines()[0]
        self.assertEqual(bell_first, origin_envelope.origin_line("planner_bot"))

        # WAL intent persisted before bell
        intents = rb.read_jsonl(self.bridge.intents_log)
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0]["task_id"], res["task_id"])

        # _index.md generated on transition
        idx_text = self.bridge.storage.index_file().read_text(encoding="utf-8")
        self.assertIn(res["task_id"], idx_text)

    def test_idempotent_same_digest_and_immutable_revision_conflict(self) -> None:
        f1 = self._make_sample_file("doc.md", "version one")
        r1 = self.bridge.handoff(
            task_id="20261201-0630-review-demo",
            owner="planner_bot",
            objective="Check v1",
            files=[f1],
            wait_override=0,
        )
        self.assertEqual(r1["rev"], "r1")
        self.assertEqual(len(self.bell.sent), 1)

        # Same task_id + same content => idempotent skip, NO second bell
        dup = self.bridge.handoff(
            task_id="20261201-0630-review-demo",
            owner="planner_bot",
            objective="Check v1",
            files=[f1],
            wait_override=0,
        )
        self.assertTrue(dup["idempotent_skip"])
        self.assertEqual(len(self.bell.sent), 1)

        # Same task_id + different content without new_revision => conflict error
        f1.write_text("version two", encoding="utf-8")
        with self.assertRaises(rb.RevisionConflictError):
            self.bridge.handoff(
                task_id="20261201-0630-review-demo",
                owner="planner_bot",
                objective="Check v2",
                files=[f1],
                wait_override=0,
            )

        # Explicit new_revision=True => creates r2, r1 untouched!
        r2 = self.bridge.handoff(
            task_id="20261201-0630-review-demo",
            owner="planner_bot",
            objective="Check v2",
            files=[f1],
            new_revision=True,
            wait_override=0,
        )
        self.assertEqual(r2["rev"], "r2")
        self.assertTrue((Path(r1["bundle_dir"]) / "manifest.json").is_file())
        self.assertTrue((Path(r2["bundle_dir"]) / "manifest.json").is_file())
        self.assertEqual(len(self.bell.sent), 2)
        # Second send waited 60s throttle gap
        self.assertTrue(any(s >= 59.0 for s in self.clock.sleeps))

    def test_quota_budget_and_exempt_kind_isolation(self) -> None:
        # Exempt kind ("daily") neither blocked nor consuming ordinary 5h budget (budget_5h=2)
        for i in range(3):
            f = self._make_sample_file(f"daily_{i}.md", f"daily content {i}")
            out = self.bridge.handoff(
                task_name=f"digest-{i}",
                task_type="daily",
                objective=f"Digest {i}",
                files=[f],
                wait_override=0,
            )
            self.assertTrue(out["ok"])
        self.assertEqual(self.bridge.quota_usage()["five_hour"], 0)

        # Two ordinary handoffs fill budget_5h=2
        for i in range(2):
            f = self._make_sample_file(f"ord_{i}.md", f"ordinary content {i}")
            out = self.bridge.handoff(
                task_name=f"ord-{i}",
                task_type="handoff_review",
                objective=f"Ordinary {i}",
                files=[f],
                wait_override=0,
            )
            self.assertTrue(out["ok"])

        # Third ordinary handoff blocked unless force=True
        f3 = self._make_sample_file("ord_2.md", "ordinary content 2")
        with self.assertRaises(rb.QuotaExceededError):
            self.bridge.handoff(
                task_name="ord-2",
                task_type="handoff_review",
                objective="Ordinary 2",
                files=[f3],
                wait_override=0,
            )
        forced = self.bridge.handoff(
            task_name="ord-2",
            task_type="handoff_review",
            objective="Ordinary 2",
            files=[f3],
            wait_override=0,
            force=True,
        )
        self.assertTrue(forced["ok"])

    def test_24h_cross_task_dedup(self) -> None:
        f = self._make_sample_file("same.md", "identical payload")
        r1 = self.bridge.handoff(task_name="t-a", objective="Same goal", files=[f], wait_override=0)
        self.assertTrue(r1["ok"])
        with self.assertRaises(rb.DuplicateHandoffError):
            self.bridge.handoff(task_name="t-b", objective="Same goal", files=[f], wait_override=0)

    def test_sync_verifier_failure_marks_sync_failed_and_refused(self) -> None:
        bridge = rb.RemoteBridge(
            self.cfg,
            bell=self.bell,
            verifier=FailingVerifier(),
            now_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        f = self._make_sample_file("partial.md", "hello")
        res = bridge.handoff(task_name="partial", objective="Sync test", files=[f])
        self.assertFalse(res["ok"])
        self.assertEqual(res["state"], "sync_failed")
        self.assertEqual(res["receipt"]["status"], "refused")
        self.assertEqual(len(self.bell.sent), 0)

    def test_post_data_unknown_stops_resending_and_verifies_by_exact_message_id(self) -> None:
        self.bell.mode = "unknown"
        f = self._make_sample_file("ambig.md", "ambiguous send")
        res = self.bridge.handoff(
            task_id="20261201-0635-review-ambig",
            objective="Ambiguous test",
            files=[f],
            wait_override=0,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["state"], "send_unknown")
        self.assertIsNone(res["receipt"]["status"])
        self.assertFalse(res["receipt"]["resultKnown"])

        # Attempting another handoff on same task_id (even manual!) is blocked until verified
        with self.assertRaises(rb.BridgeError):
            self.bridge.handoff(
                task_id="20261201-0635-review-ambig",
                objective="Retry on manual",
                files=[f],
                channel="manual",
                new_revision=True,
            )

        # Verify fails when exact message_id not in inbox
        v1 = self.bridge.verify(message_id=res["message_id"], task_id=res["task_id"])
        self.assertFalse(v1["found"])
        self.assertEqual(self.bridge.latest_tasks()[res["task_id"]]["state"], "send_unknown")

        # Once exact message_id appears in inbox, verify promotes task to belled
        self.bell.inbox_mids.add(res["message_id"])
        v2 = self.bridge.verify(message_id=res["message_id"], task_id=res["task_id"])
        self.assertTrue(v2["found"])
        self.assertEqual(self.bridge.latest_tasks()[res["task_id"]]["state"], "belled")

    def test_ack_collect_dedup_and_archive_lifecycle(self) -> None:
        f = self._make_sample_file("spec.md", "spec body")
        res = self.bridge.handoff(task_name="spec", objective="Review spec", files=[f], wait_override=0)
        tid = res["task_id"]
        trace_id = res["trace_id"]

        # Ack advances to consumed
        ack = self.bridge.ack(trace_id=trace_id, by="user", evidence="Replied in fixed thread")
        self.assertEqual(ack["state"], "acked")
        self.assertEqual(ack["receipt"]["status"], "consumed")

        # Collect deliverable from manual outbox, archive active bundle atomically
        out_file = self.cfg.manual_outbox_root / "review_output.md"
        out_file.write_text(f"trace_id: {trace_id}\nLooks good.\n", encoding="utf-8")
        deliver_dir = self.base / "project_docs"

        col = self.bridge.collect(task_id=tid, deliver_to=deliver_dir)
        self.assertTrue(col["ok"])
        self.assertEqual(len(col["moved_files"]), 1)
        self.assertTrue((deliver_dir / "review_output.md").is_file())
        self.assertFalse(out_file.exists())
        self.assertFalse(self.bridge.storage.task_active_root(tid).exists())
        self.assertTrue(Path(col["archived_bundle"]).is_dir())

        # Re-importing the exact same deliverable file is skipped as duplicate
        dup_out = self.cfg.manual_outbox_root / "review_output.md"
        dup_out.write_text(f"trace_id: {trace_id}\nLooks good.\n", encoding="utf-8")
        col2 = self.bridge.collect(task_id=tid, deliver_to=deliver_dir)
        self.assertEqual(col2["moved_files"], [])
        self.assertEqual(col2["skipped_duplicates"], ["review_output.md"])

    def test_archive_aged_acked_and_warn_stale_without_deleting(self) -> None:
        f1 = self._make_sample_file("a.md", "task a")
        f2 = self._make_sample_file("b.md", "task b")
        r1 = self.bridge.handoff(task_name="done-task", objective="Done", files=[f1], wait_override=0)
        r2 = self.bridge.handoff(task_name="stale-task", objective="Stale", files=[f2], wait_override=0)
        self.bridge.ack(trace_id=r1["trace_id"], by="user", evidence="confirmed")

        # Advance clock by 8 days
        self.clock.now += 8 * 86400
        ar = self.bridge.archive(acked_hours=24.0, stale_days=7.0)
        self.assertIn(r1["task_id"], ar["archived"])
        self.assertFalse(self.bridge.storage.task_active_root(r1["task_id"]).exists())
        # Stale unacked task is warned ONLY, NEVER deleted
        stale_ids = [w["task_id"] for w in ar["stale_warnings"]]
        self.assertIn(r2["task_id"], stale_ids)
        self.assertTrue(self.bridge.storage.task_active_root(r2["task_id"]).exists())

    def test_auto_routes_video_to_manual_channel(self) -> None:
        vid = self._make_sample_file("clip.mp4", b"\x00\x00\x00\x18ftypmp42")
        res = self.bridge.handoff(task_name="video-task", objective="Watch clip", files=[vid])
        self.assertTrue(res["ok"])
        self.assertEqual(res["channel"], "manual")
        self.assertEqual(res["state"], "staged")
        self.assertEqual(len(self.bell.sent), 0)

    def test_file_lock_contention_and_stale_reclaim(self) -> None:
        with rb.file_lock("shared", self.cfg.state_dir, timeout=1.0, now_fn=self.clock, sleep_fn=self.clock.sleep):
            with self.assertRaises(rb.LockTimeoutError):
                with rb.file_lock("shared", self.cfg.state_dir, timeout=0.1, now_fn=self.clock, sleep_fn=self.clock.sleep):
                    pass

        lock_path = self.cfg.state_dir / "locks" / "stale-test.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("99999", encoding="utf-8")
        old = self.clock.now - 300
        os.utime(lock_path, (old, old))
        with rb.file_lock("stale-test", self.cfg.state_dir, timeout=0.5, stale_after=60.0, now_fn=self.clock, sleep_fn=self.clock.sleep):
            pass


class TestSmtpImapBell(unittest.TestCase):
    def test_pre_data_failure_falls_back_to_second_port(self) -> None:
        attempts: list[int] = []

        class GoodSMTP:
            def docmd(self, cmd: str, arg: str = ""):
                return (334, b"ok") if cmd == "AUTH" else (235, b"ok")
            def mail(self, addr: str):
                return (250, b"ok")
            def rcpt(self, addr: str):
                return (250, b"ok")
            def data(self, raw: bytes):
                return (250, b"ok")
            def quit(self):
                pass
            def close(self):
                pass

        def opener(host: str, port: int, proxy, timeout: float):
            attempts.append(port)
            if port == 587:
                raise ConnectionRefusedError("port 587 down")
            return GoodSMTP()

        bell = sb.SmtpImapBell(
            address="sender@example.com",
            password="app-password-demo",
            smtp_host="smtp.example.com",
            ports=(587, 465),
            smtp_opener=opener,
        )
        res = bell.send(subject="[BRIDGE-TEST] hello", body="trace_id: t-1")
        self.assertEqual(attempts, [587, 465])
        self.assertEqual(res.status, "queued")
        self.assertTrue(res.ok)
        self.assertEqual(res.port, 465)

    def test_post_data_timeout_does_NOT_retry_fallback_port(self) -> None:
        attempts: list[int] = []

        class DropAfterDataSMTP:
            def docmd(self, cmd: str, arg: str = ""):
                return (334, b"ok") if cmd == "AUTH" else (235, b"ok")
            def mail(self, addr: str):
                return (250, b"ok")
            def rcpt(self, addr: str):
                return (250, b"ok")
            def data(self, raw: bytes):
                raise TimeoutError("timed out waiting for DATA reply")
            def close(self):
                pass

        def opener(host: str, port: int, proxy, timeout: float):
            attempts.append(port)
            return DropAfterDataSMTP()

        bell = sb.SmtpImapBell(
            address="sender@example.com",
            password="app-password-demo",
            smtp_host="smtp.example.com",
            ports=(587, 465),
            smtp_opener=opener,
        )
        res = bell.send(subject="[BRIDGE-TEST] drop", body="trace_id: t-2")
        # MUST NOT attempt port 465 after DATA was transmitted!
        self.assertEqual(attempts, [587])
        self.assertEqual(res.status, "unknown")
        self.assertFalse(res.ok)
        self.assertTrue(res.ambiguous)
        self.assertTrue(res.message_id.startswith("<"))

    def test_imap_verify_matches_exact_message_id_only(self) -> None:
        queries: list[tuple] = []

        class FakeIMAP:
            def __init__(self, mids: set[str]) -> None:
                self._mids = mids
            def login(self, user: str, pw: str):
                return ("OK", [b"logged in"])
            def select(self, mailbox: str, readonly: bool = True):
                return ("OK", [b"1"])
            def search(self, charset, *criteria):
                queries.append(criteria)
                if len(criteria) == 3 and criteria[0] == "HEADER" and criteria[1] == "Message-ID":
                    needle = criteria[2].strip('"')
                    return ("OK", [b"42" if needle in self._mids else b""])
                return ("OK", [b""])
            def logout(self):
                return ("BYE", [b""])

        stored = {"<old-same-subject@example.com>"}
        bell = sb.SmtpImapBell(
            address="sender@example.com",
            password="app-password-demo",
            imap_host="imap.example.com",
            imap_opener=lambda h, p, prx, t: FakeIMAP(stored),
        )
        miss = bell.verify_message_id("<new-missing@example.com>")
        self.assertTrue(miss["ok"])
        self.assertFalse(miss["found"])

        hit = bell.verify_message_id("<old-same-subject@example.com>")
        self.assertTrue(hit["ok"])
        self.assertTrue(hit["found"])
        self.assertEqual(queries[0][:2], ("HEADER", "Message-ID"))


if __name__ == "__main__":
    unittest.main()
