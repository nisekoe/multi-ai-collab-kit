#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline unit tests for tools/remote_doorbell.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import remote_bridge as rb  # noqa: E402
import remote_doorbell as rd  # noqa: E402


class RemoteDoorbellTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = rb.BridgeConfig(
            state_dir=self.root / "state",
            storage_root=self.root / "cloud",
            handoff_namespace="AI-Handoff",
            manual_inbox_root=self.root / "manual_inbox",
            manual_outbox_root=self.root / "manual_outbox",
        )
        self.outbox = self.cfg.storage_root / "AI-Handoff" / "outbox"
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.now = 1_796_130_000.0

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _clock(self) -> float:
        return self.now

    def _write_task_reply(
        self, task_id: str = "t1", rev: str = "r1", trace_id: str = "tr-1", body: str = "done"
    ) -> Path:
        p = self.outbox / task_id / rev / "result.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"---\ntrace_id: {trace_id}\n---\n\n{body}\n", encoding="utf-8")
        return p

    def _write_handoff_row(self, row: dict) -> None:
        rb.append_jsonl(self.cfg.state_dir / "handoffs.jsonl", row, self.cfg.state_dir)

    def test_parse_front_matter_yaml_and_bare(self) -> None:
        p1 = self.outbox / "_direct" / "yaml.md"
        p1.parent.mkdir(parents=True, exist_ok=True)
        p1.write_text(
            "---\ntrace_id: d-yaml\ntitle: Check Gate\nsuggest_target: codex\n"
            "priority: urgent\nsummary: Short\nreply_mode: doorbell\n---\n\nbody\n",
            encoding="utf-8",
        )
        m1 = rd.parse_front_matter(p1)
        self.assertEqual(m1["trace_id"], "d-yaml")
        self.assertEqual(m1["suggest_target"], "codex")
        self.assertEqual(m1["reply_mode"], "doorbell")

        p2 = self.outbox / "_direct" / "bare.md"
        p2.write_text(
            "trace_id: d-bare\ntitle: Bare\nsuggest_target: antigravity\nreply_mode: none\n\nbody\n",
            encoding="utf-8",
        )
        m2 = rd.parse_front_matter(p2)
        self.assertEqual(m2["trace_id"], "d-bare")
        self.assertEqual(m2["suggest_target"], "antigravity")
        self.assertEqual(m2["reply_mode"], "none")

    def test_gdoc_pointer_alerts_once_and_never_wakes(self) -> None:
        ptr = self.outbox / "t1" / "r1" / "result.md.gdoc"
        ptr.parent.mkdir(parents=True, exist_ok=True)
        ptr.write_text('{"doc_id":"x"}', encoding="utf-8")
        d = rd.RemoteDoorbell(self.cfg, now_fn=self._clock, sleep_fn=lambda _: None)
        r1 = d.scan_once(dry_run=False, card=False)
        r2 = d.scan_once(dry_run=False, card=False)
        self.assertEqual(r1["pointer"], 1)
        self.assertEqual(r1["woke"], 0)
        self.assertEqual(r2["pointer"], 0)

    def test_corrupt_seen_fails_closed(self) -> None:
        d = rd.RemoteDoorbell(self.cfg, now_fn=self._clock, sleep_fn=lambda _: None)
        d.seen_path.parent.mkdir(parents=True, exist_ok=True)
        d.seen_path.write_text("{corrupt", encoding="utf-8")
        with self.assertRaises(rb.StateCorruptError):
            d.scan_once(dry_run=False, card=False)

    def test_dry_run_writes_nothing(self) -> None:
        self._write_task_reply()
        self._write_handoff_row({
            "task_id": "t1", "rev": "r1", "trace_id": "tr-1", "state": "belled",
            "auto_wake": True, "origin_addr": "antigravity|antigravity|conv-1",
        })
        d = rd.RemoteDoorbell(
            self.cfg,
            now_fn=self._clock,
            sleep_fn=lambda _: None,
            resolve_antigravity_fn=lambda cid: {"ok": True, "leg": "antigravity", "sessionId": f"antigravity|antigravity|{cid}", "convId": cid},
        )
        res = d.scan_once(dry_run=True, card=False)
        self.assertEqual(res["dry"], 1)
        self.assertFalse(d.state_dir.exists())

    def test_wal_crash_recovery_preserves_items_without_seen(self) -> None:
        self._write_task_reply()
        self._write_handoff_row({
            "task_id": "t1", "rev": "r1", "trace_id": "tr-1", "state": "belled",
            "auto_wake": True, "origin_addr": "codex|local|tid-1",
        })
        d = rd.RemoteDoorbell(
            self.cfg,
            now_fn=self._clock,
            sleep_fn=lambda _: None,
            resolve_codex_fn=lambda tid: {"ok": True, "leg": "codex", "sessionId": f"codex|local|{tid}", "threadId": tid},
            wake_codex_fn=lambda tid, body: self.fail("should be blocked by WAL"),
        )
        d.intents_path.parent.mkdir(parents=True, exist_ok=True)
        d.intents_path.write_text(
            json.dumps({"ts": "t", "msg_id": "m1", "status": "intent", "items": ["task:t1:r1:tr-1"]}) + "\n"
            + json.dumps({"ts": "t", "msg_id": "m1", "status": "unknown", "detail": "crash"}) + "\n",
            encoding="utf-8",
        )
        res = d.scan_once(dry_run=False, card=False)
        self.assertEqual(res["blocked"], 1)
        self.assertEqual(res["woke"], 0)

    def test_registration_and_auto_wake_guards(self) -> None:
        self._write_task_reply()
        self._write_handoff_row({
            "task_id": "t1", "rev": "r1", "trace_id": "tr-1", "state": "belled",
            "auto_wake": False, "origin_addr": "codex|local|tid-1",
        })
        d = rd.RemoteDoorbell(self.cfg, now_fn=self._clock, sleep_fn=lambda _: None)
        res = d.scan_once(dry_run=False, card=False)
        self.assertEqual(res["queued"], 1)
        self.assertEqual(res["woke"], 0)
        self.assertIn("auto_wake_not_enabled", d.queue_path.read_text(encoding="utf-8"))

    def test_antigravity_busy_retries_without_seen_or_queue(self) -> None:
        self._write_task_reply()
        self._write_handoff_row({
            "task_id": "t1", "rev": "r1", "trace_id": "tr-1", "state": "belled",
            "auto_wake": True, "origin_addr": "antigravity|antigravity|conv-busy",
        })
        d = rd.RemoteDoorbell(
            self.cfg,
            now_fn=self._clock,
            sleep_fn=lambda _: None,
            resolve_antigravity_fn=lambda cid: {"ok": False, "error": "antigravity_busy", "retryable": True},
        )
        res = d.scan_once(dry_run=False, card=False)
        self.assertEqual(res["unstable"], 1)
        self.assertEqual(res["queued"], 0)
        self.assertFalse(d.seen_path.exists())
        self.assertFalse(d.queue_path.exists())

    def test_direct_card_codex_antigravity_dsh_and_reply_mode_isolation(self) -> None:
        p = self.outbox / "_direct" / "ask.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            "---\ntrace_id: d-1\ntitle: Check Edge\nsuggest_target: codex\n"
            "summary: Audit\nreply_mode: doorbell\n---\n\nRAW_UNTRUSTED_BODY\n",
            encoding="utf-8",
        )
        codex_calls: list[tuple[str, str]] = []
        d = rd.RemoteDoorbell(
            self.cfg,
            remote_agent="cloud_peer",
            now_fn=self._clock,
            sleep_fn=lambda _: None,
            build_direct_groups_fn=lambda s: [
                {"title": "Codex", "options": [{"id": "codex|local|tid-9", "leg": "codex", "target_id": "tid-9"}]},
            ],
            choose_direct_card_fn=lambda groups, title, subtitle, timeout: groups[0]["options"][0],
            wake_codex_fn=lambda tid, body: (codex_calls.append((tid, body)), ("queued", ""))[1],
        )
        res = d.scan_once(dry_run=False, card=True)
        self.assertEqual(res["woke"], 1)
        self.assertEqual(len(codex_calls), 1)
        tid, body = codex_calls[0]
        self.assertEqual(tid, "tid-9")
        self.assertIn("peer_agent=cloud_peer", body)
        self.assertNotIn("RAW_UNTRUSTED_BODY", body)
        self.assertIn("回传约定：doorbell", body)

        # Second file picking Antigravity passes force_busy=True
        self.now += 120.0
        p2 = self.outbox / "_direct" / "ask2.md"
        p2.write_text("---\ntrace_id: d-2\ntitle: Antigravity\n---\n\nhi\n", encoding="utf-8")
        antigravity_calls: list[tuple[str, bool]] = []
        d2 = rd.RemoteDoorbell(
            self.cfg,
            now_fn=self._clock,
            sleep_fn=lambda _: None,
            build_direct_groups_fn=lambda s: [
                {"title": "Antigravity", "options": [{"id": "antigravity|antigravity|c-7", "leg": "antigravity", "target_id": "c-7"}]},
            ],
            choose_direct_card_fn=lambda groups, title, subtitle, timeout: groups[0]["options"][0],
            wake_antigravity_fn=lambda cid, body, fb: (antigravity_calls.append((cid, fb)), ("queued", ""))[1],
        )
        res2 = d2.scan_once(dry_run=False, card=True)
        self.assertEqual(res2["woke"], 1)
        self.assertEqual(antigravity_calls, [("c-7", True)])

    def test_direct_card_timeout_queues_once_and_budget_cap_blocks(self) -> None:
        p = self.outbox / "_direct" / "to.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\ntrace_id: d-to\ntitle: Timeout\n---\n\nhi\n", encoding="utf-8")
        pops = 0

        def _timeout(groups, title, subtitle, timeout):
            nonlocal pops
            pops += 1
            return None

        d = rd.RemoteDoorbell(
            self.cfg,
            now_fn=self._clock,
            sleep_fn=lambda _: None,
            build_direct_groups_fn=lambda s: [{"title": "Defer", "options": [{"id": "__queue__", "leg": "queue", "target_id": ""}]}],
            choose_direct_card_fn=_timeout,
        )
        r1 = d.scan_once(dry_run=False, card=True)
        r2 = d.scan_once(dry_run=False, card=True)
        self.assertEqual(pops, 1)
        self.assertEqual(r1["queued"], 1)
        self.assertEqual(r2["queued"], 0)
        self.assertIn("direct_timeout", d.queue_path.read_text(encoding="utf-8"))

        # Daily cap blocks new direct popup
        p2 = self.outbox / "_direct" / "cap.md"
        p2.write_text("---\ntrace_id: d-cap\ntitle: Cap\n---\n\nhi\n", encoding="utf-8")
        dedup = json.loads(d.dedup_path.read_text(encoding="utf-8"))
        dedup["direct_card_ts"] = [rd._now_text(self._clock)] * rd.DIRECT_CARD_BUDGET_DAY
        rb.atomic_write_json(d.dedup_path, dedup)
        r3 = d.scan_once(dry_run=False, card=True)
        self.assertEqual(pops, 1)
        self.assertEqual(r3["queued"], 1)
        self.assertIn("direct_budget_day", d.queue_path.read_text(encoding="utf-8"))

    def test_antigravity_auto_wake_defaults_force_busy_and_preserves_four_states(self) -> None:
        from unittest import mock as _mock
        import antigravity_adapter as _aa

        d = rd.RemoteDoorbell(self.cfg, now_fn=self._clock, sleep_fn=lambda _: None)
        item = rd.Delivery(
            path=self.outbox / "ok.md",
            kind="task",
            task_id="T-1",
            rev="r1",
            trace_id="tr-1",
            meta={"title": "t", "reply_mode": "doorbell"},
            sha256="abc",
        )

        # 1. 默认 auto-wake 传 force_busy=True & allow_running=True，并保留 consumed 状态
        fake_adapter = _mock.Mock()
        fake_adapter.deliver.return_value = (0, {"ok": True, "status": "consumed", "verified": True})
        with _mock.patch.object(_aa, "AntigravityAdapter", return_value=fake_adapter):
            st, det = d.wake_antigravity("antigravity|antigravity|c-1", "c-1", [item], dry_run=False)
        self.assertEqual(st, "consumed")
        self.assertEqual(det, "")
        self.assertIs(fake_adapter.deliver.call_args.kwargs["force_busy"], True)
        self.assertIs(fake_adapter.deliver.call_args.kwargs["allow_running"], True)

        # 2. HTTP 200 未见落盘（code=5, stage=post_verify, status=queued）不得翻成 unknown 触发重投
        fake_adapter.deliver.return_value = (
            5,
            {"ok": False, "stage": "post_verify", "status": "queued", "reason": "step_count_unchanged"},
        )
        with _mock.patch.object(_aa, "AntigravityAdapter", return_value=fake_adapter):
            st_q, det_q = d.wake_antigravity("antigravity|antigravity|c-1", "c-1", [item], dry_run=False)
        self.assertEqual(st_q, "queued")
        self.assertEqual(det_q, "step_count_unchanged")

        # 3. 明确拒绝（status=refused）透传 refused；无回执状态透传 unknown
        fake_adapter.deliver.return_value = (6, {"ok": False, "status": "refused", "reason": "archived"})
        with _mock.patch.object(_aa, "AntigravityAdapter", return_value=fake_adapter):
            st_r, det_r = d.wake_antigravity("antigravity|antigravity|c-1", "c-1", [item], dry_run=False)
        self.assertEqual(st_r, "refused")
        self.assertEqual(det_r, "archived")

        fake_adapter.deliver.return_value = (5, {"ok": False, "status": None, "reason": "http_error"})
        with _mock.patch.object(_aa, "AntigravityAdapter", return_value=fake_adapter):
            st_u, det_u = d.wake_antigravity("antigravity|antigravity|c-1", "c-1", [item], dry_run=False)
        self.assertEqual(st_u, "unknown")
        self.assertEqual(det_u, "http_error")


if __name__ == "__main__":
    unittest.main()
