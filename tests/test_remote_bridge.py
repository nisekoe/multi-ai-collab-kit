#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline isolated unit tests for tools/remote_bridge.py and tools/smtp_bell.py."""
from __future__ import annotations

import json
import os
import socket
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
        mid = message_id or f"<fake-{len(self.sent) + 1}@bridge.invalid>"
        self.sent.append({"subject": subject, "body": body, "message_id": mid})
        if self.mode == "queued":
            self.inbox_mids.add(mid)
            return sb.SmtpAttemptResult("queued", True, mid, "smtp_accepted", "accepted", port=587)
        if self.mode == "unknown":
            return sb.SmtpAttemptResult("unknown", False, mid, "post_data_ambiguous:TimeoutError", "data", port=587, ambiguous=True)
        return sb.SmtpAttemptResult("refused", False, mid, "smtp_auth_refused:535", "pre_data", port=587)

    def verify_message_id(self, message_id: str, mailbox: str = "INBOX") -> dict:
        norm = sb.normalize_message_id(message_id)
        found = any(sb.normalize_message_id(m) == norm for m in self.inbox_mids)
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

        big = self._make_sample_file("big.bin", b"\x00" * 2048)
        with self.assertRaises(rb.ValidationError):
            rb.validate_inputs([big], max_doc_bytes=1024)

        bins = [self._make_sample_file(f"img_{i}.png", b"\x89PNG\r\n\x1a\n" + bytes([i])) for i in range(10)]
        with self.assertRaises(rb.ValidationError):
            rb.validate_inputs(bins, max_files=10)

    def test_bundle_redacts_paths_splits_hashes_and_persists_wal_message_id(self) -> None:
        f1 = self._make_sample_file(
            "notes.md",
            r"See D:\private\secret_dir\report.md and \\nas01\share\data.txt and file:///C:/Users/alice/doc.pdf",
        )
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
        self.assertEqual(len(manifest["input_sha256"]), 64)
        self.assertEqual(len(manifest["content_sha256"]), 64)
        self.assertNotEqual(manifest["input_sha256"], manifest["content_sha256"])
        self.assertEqual(manifest["sync_check"]["mode"], "wait_hint")
        self.assertFalse(manifest["sync_check"]["verified_remote"])

        # Context must NOT leak local absolute paths or drive letters
        ctx = (bdir / "context.txt").read_text(encoding="utf-8")
        self.assertNotIn(str(self.base), ctx)
        self.assertNotIn(r"D:\private", ctx)
        self.assertNotIn(r"\\nas01", ctx)
        self.assertNotIn("file:///C:/Users/alice", ctx)
        self.assertIn("<LOCAL_PATH>/report.md", ctx)
        self.assertIn("===== FILE: notes.md =====", ctx)

        # ORIGIN header must be line 1 in BOTH brief.md and bell body
        brief_first = (bdir / "brief.md").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(brief_first, origin_envelope.origin_line("planner_bot"))
        bell_first = self.bell.sent[0]["body"].splitlines()[0]
        self.assertEqual(bell_first, origin_envelope.origin_line("planner_bot"))

        # WAL intent persisted BEFORE bell with the EXACT planned Message-ID (no local hostname!)
        intents = rb.read_jsonl(self.bridge.intents_log)
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0]["task_id"], res["task_id"])
        self.assertEqual(intents[0]["message_id"], res["message_id"])
        self.assertIn("@bridge.invalid>", res["message_id"])
        self.assertNotIn(socket.gethostname().lower(), res["message_id"].lower())

        idx_text = self.bridge.storage.index_file().read_text(encoding="utf-8")
        self.assertIn(res["task_id"], idx_text)

    def test_no_send_staged_resumes_and_cross_channel_fork_blocked(self) -> None:
        f1 = self._make_sample_file("staged.md", "stage then send")
        s1 = self.bridge.handoff(
            task_id="20261201-0640-review-stage",
            owner="planner_bot",
            objective="Stage first",
            files=[f1],
            no_send=True,
        )
        self.assertEqual(s1["state"], "staged")
        self.assertEqual(len(self.bell.sent), 0)

        # Cannot fork an already-staged drive task onto manual channel
        with self.assertRaises(rb.BridgeError):
            self.bridge.handoff(
                task_id="20261201-0640-review-stage",
                owner="planner_bot",
                objective="Stage first",
                files=[f1],
                channel="manual",
            )

        # Re-invoking on drive WITHOUT --no-send resumes sync + bell on r1 (NOT silent skip!)
        s2 = self.bridge.handoff(
            task_id="20261201-0640-review-stage",
            owner="planner_bot",
            objective="Stage first",
            files=[f1],
            wait_override=0,
        )
        self.assertTrue(s2["ok"])
        self.assertEqual(s2["rev"], "r1")
        self.assertEqual(s2["state"], "belled")
        self.assertEqual(len(self.bell.sent), 1)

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

        dup = self.bridge.handoff(
            task_id="20261201-0630-review-demo",
            owner="planner_bot",
            objective="Check v1",
            files=[f1],
            wait_override=0,
        )
        self.assertTrue(dup["idempotent_skip"])
        self.assertEqual(len(self.bell.sent), 1)

        f1.write_text("version two", encoding="utf-8")
        with self.assertRaises(rb.RevisionConflictError):
            self.bridge.handoff(
                task_id="20261201-0630-review-demo",
                owner="planner_bot",
                objective="Check v2",
                files=[f1],
                wait_override=0,
            )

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
        self.assertTrue(any(s >= 59.0 for s in self.clock.sleeps))

    def test_quota_budget_and_exempt_kind_isolation(self) -> None:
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

    def test_sync_verifier_detects_tampered_sha256_and_remote_failure(self) -> None:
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

        # WaitHintVerifier must catch sha256 mismatch on staged file
        bdir = Path(res["bundle_dir"])
        manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
        (bdir / "brief.md").write_text("tampered content!", encoding="utf-8")
        check = rb.WaitHintVerifier(sleep_fn=self.clock.sleep).verify(bdir, manifest, wait_override=0)
        self.assertFalse(check["ok"])
        self.assertIn("mismatch", check["reason"])

    def test_post_data_unknown_and_verify_rejects_unrelated_message_id(self) -> None:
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

        # Attempting another handoff on same task_id (even manual or --rev!) is blocked until verified
        with self.assertRaises(rb.BridgeError):
            self.bridge.handoff(
                task_id="20261201-0635-review-ambig",
                objective="Retry on manual",
                files=[f],
                channel="manual",
                new_revision=True,
            )

        # Unrelated Message-ID that happens to be in inbox MUST BE REJECTED for this task_id!
        unrelated_mid = "<unrelated-other-task@bridge.invalid>"
        self.bell.inbox_mids.add(unrelated_mid)
        with self.assertRaises(rb.ValidationError):
            self.bridge.verify(message_id=unrelated_mid, task_id=res["task_id"])
        self.assertEqual(self.bridge.latest_tasks()[res["task_id"]]["state"], "send_unknown")

        # Verify fails when task's actual message_id not in inbox
        v1 = self.bridge.verify(message_id=res["message_id"], task_id=res["task_id"])
        self.assertFalse(v1["found"])
        self.assertEqual(self.bridge.latest_tasks()[res["task_id"]]["state"], "send_unknown")

        # Once task's exact recorded message_id appears in inbox, verify promotes task to belled
        self.bell.inbox_mids.add(res["message_id"])
        v2 = self.bridge.verify(message_id=res["message_id"], task_id=res["task_id"])
        self.assertTrue(v2["found"])
        self.assertEqual(self.bridge.latest_tasks()[res["task_id"]]["state"], "belled")
        self.assertEqual(self.bridge.unresolved_intents(res["task_id"]), [])

    def test_verify_cannot_use_r1_message_id_to_promote_unknown_r2(self) -> None:
        tid = "20261201-0658-review-revs"
        f = self._make_sample_file("rev.md", "revision 1")
        r1 = self.bridge.handoff(task_id=tid, objective="Rev 1", files=[f], wait_override=0)
        self.assertEqual(r1["rev"], "r1")
        self.assertEqual(r1["state"], "belled")
        r1_mid = r1["message_id"]

        # Now r2 hits post-DATA unknown
        f.write_text("revision 2", encoding="utf-8")
        self.bell.mode = "unknown"
        r2 = self.bridge.handoff(task_id=tid, objective="Rev 2", files=[f], new_revision=True, wait_override=0)
        self.assertEqual(r2["rev"], "r2")
        self.assertEqual(r2["state"], "send_unknown")
        r2_mid = r2["message_id"]
        self.assertNotEqual(r1_mid, r2_mid)

        # Trying to verify r2 using r1's already-in-inbox Message-ID MUST BE REJECTED!
        with self.assertRaises(rb.ValidationError):
            self.bridge.verify(message_id=r1_mid, task_id=tid)
        self.assertEqual(self.bridge.latest_tasks()[tid]["state"], "send_unknown")
        self.assertEqual(self.bridge.latest_tasks()[tid]["message_id"], r2_mid)
        self.assertEqual(len(self.bridge.unresolved_intents(tid)), 1)

        # Only r2's actual Message-ID reconciles r2 and clears unresolved_intents!
        self.bell.inbox_mids.add(r2_mid)
        ok = self.bridge.verify(message_id=r2_mid, task_id=tid)
        self.assertTrue(ok["found"])
        self.assertEqual(self.bridge.latest_tasks()[tid]["state"], "belled")
        self.assertEqual(self.bridge.latest_tasks()[tid]["message_id"], r2_mid)
        self.assertEqual(self.bridge.unresolved_intents(tid), [])

    def test_pending_crash_intent_blocks_resend_until_verified(self) -> None:
        # Simulate crash after writing WAL intent (no send_log entry written yet)
        tid = "20261201-0645-review-crash"
        mid = "<rb-crash-intent-001@bridge.invalid>"
        rb.append_jsonl(
            self.bridge.intents_log,
            {
                "ts": rb.local_now_text(self.clock()),
                "ts_unix": self.clock(),
                "task_id": tid,
                "rev": "r1",
                "trace_id": "handoff-crash-1",
                "attempt_id": "att-crash-1",
                "message_id": mid,
                "status": "pending",
            },
            self.cfg.state_dir,
        )
        f = self._make_sample_file("crash.md", "body")
        with self.assertRaises(rb.BridgeError):
            self.bridge.handoff(task_id=tid, objective="After crash", files=[f], wait_override=0)

    def test_ack_collect_scoping_and_collision_safe_destination(self) -> None:
        f = self._make_sample_file("spec.md", "spec body")
        res = self.bridge.handoff(task_name="spec", objective="Review spec", files=[f], wait_override=0)
        tid = res["task_id"]
        trace_id = res["trace_id"]

        ack = self.bridge.ack(trace_id=trace_id, by="user", evidence="Replied in fixed thread")
        self.assertEqual(ack["state"], "acked")
        self.assertEqual(ack["receipt"]["status"], "consumed")

        # Unrelated flat file in manual_outbox_root must NOT be swept!
        unrelated = self.cfg.manual_outbox_root / "other_task_file.md"
        unrelated.write_text("do not touch", encoding="utf-8")

        task_outbox = self.cfg.manual_outbox_root / tid
        task_outbox.mkdir(parents=True, exist_ok=True)
        out_file = task_outbox / "review_output.md"
        out_file.write_text(f"trace_id: {trace_id}\nLooks good.\n", encoding="utf-8")

        # Pre-populate BOTH review_output.md AND review_output_<tid>.md in deliver_to to test loop collision avoidance!
        deliver_dir = self.base / "project_docs"
        deliver_dir.mkdir(parents=True, exist_ok=True)
        (deliver_dir / "review_output.md").write_text("existing v1", encoding="utf-8")
        (deliver_dir / f"review_output_{tid}.md").write_text("existing v2", encoding="utf-8")

        col = self.bridge.collect(task_id=tid, deliver_to=deliver_dir)
        self.assertTrue(col["ok"])
        self.assertEqual(len(col["moved_files"]), 1)
        expected_target = deliver_dir / f"review_output_{tid}_2.md"
        self.assertTrue(expected_target.is_file())
        # Original existing files untouched!
        self.assertEqual((deliver_dir / "review_output.md").read_text(encoding="utf-8"), "existing v1")
        self.assertEqual((deliver_dir / f"review_output_{tid}.md").read_text(encoding="utf-8"), "existing v2")
        # Unrelated flat file untouched!
        self.assertTrue(unrelated.is_file())
        self.assertFalse(out_file.exists())
        self.assertFalse(self.bridge.storage.task_active_root(tid).exists())
        self.assertTrue(Path(col["archived_bundle"]).is_dir())

        # Re-importing the exact same deliverable file is skipped as duplicate
        dup_out = task_outbox / "review_output.md"
        dup_out.write_text(f"trace_id: {trace_id}\nLooks good.\n", encoding="utf-8")
        col2 = self.bridge.collect(task_id=tid, deliver_to=deliver_dir)
        self.assertEqual(col2["moved_files"], [])
        self.assertEqual(col2["skipped_duplicates"], ["review_output.md"])

    def test_collect_skips_gdoc_pointers_and_scans_cloud_rev_subdir(self) -> None:
        f = self._make_sample_file("write_test.md", "please write result")
        res = self.bridge.handoff(task_name="write-test", objective="Write to cloud outbox", files=[f], wait_override=0)
        tid = res["task_id"]
        trace_id = res["trace_id"]

        cloud_r1 = self.bridge.storage.outbox_dir() / tid / "r1"
        cloud_r1.mkdir(parents=True, exist_ok=True)
        # Simulated Google Docs pointer converted by Drive alongside actual plain-text result
        (cloud_r1 / "result.gdoc").write_text('{"url":"https://docs.google.com/fake"}', encoding="utf-8")
        (cloud_r1 / "result-2.md").write_text(f"trace_id: {trace_id}\nWrite OK\n", encoding="utf-8")

        deliver_dir = self.base / "cloud_collected"
        col = self.bridge.collect(task_id=tid, deliver_to=deliver_dir)
        self.assertTrue(col["ok"])
        self.assertEqual(col["skipped_pointers"], ["result.gdoc"])
        self.assertEqual(len(col["moved_files"]), 1)
        self.assertTrue((deliver_dir / "result-2.md").is_file())
        self.assertFalse((deliver_dir / "result.gdoc").exists())
        self.assertTrue((cloud_r1 / "result.gdoc").is_file())

    def test_archive_aged_acked_and_warn_stale_without_deleting(self) -> None:
        f1 = self._make_sample_file("a.md", "task a")
        f2 = self._make_sample_file("b.md", "task b")
        r1 = self.bridge.handoff(task_name="done-task", objective="Done", files=[f1], wait_override=0)
        r2 = self.bridge.handoff(task_name="stale-task", objective="Stale", files=[f2], wait_override=0)
        self.bridge.ack(trace_id=r1["trace_id"], by="user", evidence="confirmed")

        self.clock.now += 8 * 86400
        ar = self.bridge.archive(acked_hours=24.0, stale_days=7.0)
        self.assertIn(r1["task_id"], ar["archived"])
        self.assertFalse(self.bridge.storage.task_active_root(r1["task_id"]).exists())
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

    def test_file_lock_never_steals_live_pid_and_reclaims_dead_pid(self) -> None:
        # Even if clock jumps far past stale_after, lock held by a live PID must NOT be stolen!
        with rb.file_lock(
            "live-holder",
            self.cfg.state_dir,
            timeout=1.0,
            stale_after=10.0,
            now_fn=self.clock,
            sleep_fn=self.clock.sleep,
            pid_alive_fn=lambda pid: True,
        ):
            self.clock.now += 500.0
            with self.assertRaises(rb.LockTimeoutError):
                with rb.file_lock(
                    "live-holder",
                    self.cfg.state_dir,
                    timeout=0.1,
                    stale_after=10.0,
                    now_fn=self.clock,
                    sleep_fn=self.clock.sleep,
                    pid_alive_fn=lambda pid: True,
                ):
                    pass

        # Dead PID + expired age IS cleanly reclaimed
        lock_path = self.cfg.state_dir / "locks" / "dead-holder.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(f"999999 {self.clock.now - 300:.3f}\n", encoding="ascii")
        with rb.file_lock(
            "dead-holder",
            self.cfg.state_dir,
            timeout=0.5,
            stale_after=60.0,
            now_fn=self.clock,
            sleep_fn=self.clock.sleep,
            pid_alive_fn=lambda pid: False,
        ):
            pass

    def test_cli_fails_fast_without_bell_and_supports_verify_command(self) -> None:
        cfg_file = self.base / "bridge.json"
        cfg_file.write_text(
            json.dumps({
                "state_dir": str(self.cfg.state_dir),
                "storage_root": str(self.cfg.storage_root),
                "manual_inbox_root": str(self.cfg.manual_inbox_root),
                "manual_outbox_root": str(self.cfg.manual_outbox_root),
            }),
            encoding="utf-8",
        )
        f = self._make_sample_file("cli.md", "cli test")

        # Without BellProvider, handoff on drive must fail BEFORE staging anything on disk!
        bridge_no_bell = rb.RemoteBridge(self.cfg, bell=None, now_fn=self.clock, sleep_fn=self.clock.sleep)
        with self.assertRaises(rb.BridgeError):
            bridge_no_bell.handoff(task_id="20261201-0650-cli-fail", objective="Should fail fast", files=[f])
        self.assertFalse(bridge_no_bell.storage.task_active_root("20261201-0650-cli-fail").exists())

        # CLI handoff + verify work end-to-end when bell is wired
        rc1 = rb.main(
            [
                "--config", str(cfg_file),
                "handoff",
                "--task-id", "20261201-0651-cli-ok",
                "--objective", "CLI test",
                "--files", str(f),
                "--wait", "0",
            ],
            bell=self.bell,
        )
        self.assertEqual(rc1, 0)
        mid = self.bell.sent[-1]["message_id"]
        rc2 = rb.main(
            [
                "--config", str(cfg_file),
                "verify",
                "--message-id", mid,
                "--task-id", "20261201-0651-cli-ok",
            ],
            bell=self.bell,
        )
        self.assertEqual(rc2, 0)

    def test_origin_addr_locks_first_nonempty_and_never_leaks_to_bell(self) -> None:
        src = self._make_sample_file("note.md", "hello")
        res = self.bridge.handoff(
            task_name="origin-test",
            objective="Verify origin_addr privacy",
            files=[src],
            no_send=True,
            origin_addr="antigravity|antigravity|conv-secret-1",
        )
        self.assertTrue(res["ok"])
        res2 = self.bridge.handoff(
            task_id=res["task_id"],
            objective="Verify origin_addr privacy",
            files=[src],
            no_send=False,
            origin_addr="antigravity|antigravity|conv-other-2",
        )
        self.assertTrue(res2["ok"])
        rows = rb.read_jsonl(self.bridge.handoffs_log)
        self.assertEqual(rows[-1]["origin_addr"], "antigravity|antigravity|conv-secret-1")
        self.assertTrue(rows[-1]["auto_wake"])
        self.assertNotIn("conv-secret-1", self.bell.sent[-1]["body"])
        self.assertNotIn("antigravity|antigravity", self.bell.sent[-1]["body"])


class TestSmtpImapBell(unittest.TestCase):
    def test_pre_data_failure_falls_back_and_uses_crlf_data_bytes(self) -> None:
        attempts: list[int] = []
        captured_raw: list[bytes] = []

        class GoodSMTP:
            def docmd(self, cmd: str, arg: str = ""):
                return (334, b"ok") if cmd == "AUTH" else (235, b"ok")
            def mail(self, addr: str):
                return (250, b"ok")
            def rcpt(self, addr: str):
                return (250, b"ok")
            def data(self, raw: bytes):
                captured_raw.append(raw)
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
        res = bell.send(subject="[BRIDGE-TEST] hello", body="line1\nline2\n")
        self.assertEqual(attempts, [587, 465])
        self.assertEqual(res.status, "queued")
        self.assertTrue(res.ok)
        self.assertEqual(res.port, 465)
        # RFC-5321 CRLF: no bare LF allowed!
        raw = captured_raw[0]
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        # Generated Message-ID uses safe domain, not local hostname
        self.assertIn("@bridge.invalid>", res.message_id)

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
        self.assertEqual(attempts, [587])
        self.assertEqual(res.status, "unknown")
        self.assertFalse(res.ok)
        self.assertTrue(res.ambiguous)
        self.assertTrue(res.message_id.startswith("<"))

    def test_imap_verify_fetches_header_and_rejects_substring_match(self) -> None:
        class SubstringSearchIMAP:
            def __init__(self, msgs: dict[bytes, str]) -> None:
                self._msgs = msgs
            def login(self, user: str, pw: str):
                return ("OK", [b"logged in"])
            def select(self, mailbox: str, readonly: bool = True):
                return ("OK", [b"2"])
            def search(self, charset, *criteria):
                # Simulate RFC-9051 substring SEARCH matching "<abc@x>" inside "<prefix-abc@x>"!
                needle = criteria[2].strip('"').strip("<>")
                hits = [seq for seq, mid in self._msgs.items() if needle in mid]
                return ("OK", [b" ".join(hits)])
            def fetch(self, seq_id, parts):
                mid = self._msgs[seq_id]
                hdr = f"Message-ID: {mid}\r\n\r\n".encode("ascii")
                return ("OK", [(b"1 (BODY[HEADER.FIELDS (MESSAGE-ID)] {30})", hdr)])
            def logout(self):
                return ("BYE", [b""])

        stored = {
            b"1": "<prefix-abc@bridge.invalid>",
            b"2": "<exact-id@bridge.invalid>",
        }
        bell = sb.SmtpImapBell(
            address="sender@example.com",
            password="app-password-demo",
            imap_host="imap.example.com",
            imap_opener=lambda h, p, prx, t: SubstringSearchIMAP(stored),
        )
        # Substring-only match MUST NOT pass exact verification!
        sub = bell.verify_message_id("<abc@bridge.invalid>")
        self.assertTrue(sub["ok"])
        self.assertFalse(sub["found"])
        self.assertEqual(sub["candidate_count"], 1)
        self.assertEqual(sub["match_count"], 0)

        # Exact match passes
        exact = bell.verify_message_id("<exact-id@bridge.invalid>")
        self.assertTrue(exact["ok"])
        self.assertTrue(exact["found"])
        self.assertEqual(exact["match_count"], 1)


if __name__ == "__main__":
    unittest.main()
