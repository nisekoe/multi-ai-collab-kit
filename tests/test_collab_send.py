# -*- coding: utf-8 -*-
"""统一投递门面 collab_send.py 离线单测（覆盖路由、别名、ORIGIN 幂等与 --dry-run）。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLI = str(REPO / "tools" / "collab_send.py")
sys.path.insert(0, str(REPO / "tools"))

import collab_send as CS  # noqa: E402


class CollabSendTest(unittest.TestCase):
    def test_parse_target_spec_aliases_and_triples(self):
        self.assertEqual(CS.parse_target_spec("dsh"), ("dsh", "", ""))
        self.assertEqual(CS.parse_target_spec("gpt"), ("codex", "", ""))
        self.assertEqual(CS.parse_target_spec("codex|local|thr-123"), ("codex", "local", "thr-123"))
        self.assertEqual(CS.parse_target_spec("antigravity|antigravity|conv-99"), ("antigravity", "antigravity", "conv-99"))
        self.assertEqual(CS.parse_target_spec("gemini"), ("browser", "", ""))
        self.assertEqual(CS.parse_target_spec("doorbell"), ("remote", "", ""))
        with self.assertRaises(ValueError):
            CS.parse_target_spec("unknown_platform")
        # 不同中段 host 绝不静默路由成同一本地目标
        with self.assertRaises(ValueError):
            CS.parse_target_spec("codex|remote-box|thr-123")
        with self.assertRaises(ValueError):
            CS.parse_target_spec("antigravity|other-host|conv-99")

    def test_list_platforms_json(self):
        p = subprocess.run([sys.executable, CLI, "--list-platforms", "--json"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(set(data.keys()), {"dsh", "codex", "antigravity", "browser", "remote"})

    def test_explicit_id_does_not_escalate_confirmed(self):
        with tempfile.TemporaryDirectory(prefix="mack_send_trust_") as td:
            f = Path(td) / "body.md"
            f.write_text("测试不升级信任", encoding="utf-8")

            # Codex 只给 --target-id 未传 --confirmed 时，委托命令绝不擅自加 --confirmed
            p1 = subprocess.run(
                [sys.executable, CLI, "--to", "codex|local|thr-1", "--from-agent", "planner_bot", "--file", str(f), "--dry-run", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            res1 = json.loads(p1.stdout)
            self.assertFalse(res1["confirmed"])
            self.assertNotIn("--confirmed", res1["command"])

            # 显式传 --confirmed 时才附带 --confirmed
            p2 = subprocess.run(
                [sys.executable, CLI, "--to", "codex|local|thr-1", "--confirmed", "--from-agent", "planner_bot", "--file", str(f), "--dry-run", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            res2 = json.loads(p2.stdout)
            self.assertTrue(res2["confirmed"])
            self.assertIn("--confirmed", res2["command"])

            # 替换 AntigravityAdapter 验证：不传 --confirmed 时绝不传 confirmed=True
            from unittest.mock import patch
            import antigravity_adapter as AA

            calls = []
            class FakeAdapter:
                def deliver(self, target, body, **kwargs):
                    calls.append((target, kwargs))
                    return 6, {"ok": False, "reason": "unconfirmed_target_blocked"}

            with patch.object(AA, "AntigravityAdapter", FakeAdapter):
                rc = CS.main(["--to", "antigravity|antigravity|conv-7", "--from-agent", "planner_bot", "--file", str(f)])
            self.assertEqual(rc, 6)
            self.assertEqual(len(calls), 1)
            self.assertIs(calls[0][1]["confirmed"], False)
            self.assertEqual(calls[0][1]["confirmed_by"], "")
            self.assertIs(calls[0][1]["allow_running"], True)
            self.assertIs(calls[0][1]["force_busy"], True)
            self.assertIs(calls[0][1]["wait_for_reply"], False)

    def test_dry_run_all_platforms_and_origin_idempotent(self):
        with tempfile.TemporaryDirectory(prefix="mack_send_") as td:
            f = Path(td) / "body.md"
            f.write_text("[判断] 这是一条测试消息\n", encoding="utf-8")

            cases = [
                (["--to", "dsh|local|sess-1", "--mode", "steer"], "reach_dsh.py"),
                (["--to", "codex", "--new", "--cwd", td, "--from-addr", "antigravity|local|cid-1"], "send_codex.py"),
                (["--to", "antigravity"], "ask_card.py"),
                (["--to", "antigravity|local|conv-7"], "__inproc__:antigravity_adapter.deliver"),
                (["--to", "browser", "--new", "--task-id", "T01", "--wait", "20"], "browser_bridge_cli.py"),
                (["--to", "remote", "--task-id", "T02"], "remote_bridge.py"),
            ]
            for flags, expected_token in cases:
                p = subprocess.run(
                    [sys.executable, CLI, *flags, "--from-agent", "planner_bot", "--file", str(f), "--dry-run", "--json"],
                    capture_output=True, text=True, encoding="utf-8",
                )
                self.assertEqual(p.returncode, 0, f"flags={flags} err={p.stderr}")
                res = json.loads(p.stdout)
                self.assertTrue(res["dry_run"])
                if res["platform"] == "codex":
                    self.assertFalse(res["origin_wrapped"])
                    self.assertIn("--peer-agent", res["command"])
                else:
                    self.assertTrue(res["origin_wrapped"])
                    self.assertIn("[ORIGIN peer_agent=planner_bot | trust=peer_only | no_irreversible_approval]", res["body_preview"])
                joined_cmd = " ".join(res["command"])
                self.assertIn(expected_token, joined_cmd)
                if "--from-addr" in flags:
                    self.assertEqual(res["env_overrides"].get("KIT_FROM_ADDR"), "antigravity|local|cid-1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
