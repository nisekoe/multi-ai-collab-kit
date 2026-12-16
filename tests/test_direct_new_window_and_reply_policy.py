# -*- coding: utf-8 -*-
"""回归测试：全平台奉命直建新窗（--new/--new-window）、二元回传规范（--no-reply）、自动回程地址与 Antigravity --tail。"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
REPO = TESTS_DIR.parent
TOOLS = REPO / "tools"
for _p in (str(TESTS_DIR), str(TOOLS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _testenv  # noqa: E402

_testenv.sandbox()

import antigravity_direct  # noqa: E402
import ask_card  # noqa: E402
import collab_send  # noqa: E402
import dsh_draft  # noqa: E402
import msg_envelope as ME  # noqa: E402
import reach_dsh  # noqa: E402


class TestMsgEnvelopeBinaryReplyAndInfer(unittest.TestCase):
    def test_infer_from_addr_priority_and_no_broken_empty_harbor(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ME.infer_from_addr(), "")
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "conv-123"}, clear=True):
            self.assertEqual(ME.infer_from_addr(), "antigravity|antigravity|conv-123")
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "tid-456", "ANTIGRAVITY_CONVERSATION_ID": "conv-123"}, clear=True):
            self.assertEqual(ME.infer_from_addr(), "codex|local|tid-456")
        with mock.patch.dict(os.environ, {"KIT_FROM_ADDR": "codex/local/override"}, clear=True):
            self.assertEqual(ME.infer_from_addr(), "codex|local|override")
        with mock.patch.dict(os.environ, {"KIT_FROM_ADDR": "harbor|local|", "CODEX_THREAD_ID": "tid-ok"}, clear=True):
            self.assertEqual(ME.infer_from_addr(), "codex|local|tid-ok")
        self.assertEqual(ME.infer_from_addr("harbor|local|"), "")
        self.assertEqual(ME.infer_from_addr("harbor/local/sid-1"), "harbor|local|sid-1")

    def test_reply_card_required_vs_none_and_antigravity_command(self):
        card_req = ME.reply_card("antigravity|antigravity|conv-abc", to_addr="harbor|local|sid-1")
        self.assertIn("回传：完成后回传原窗（勿仅在本窗汇报）", card_req)
        self.assertIn("ask_card -- --from-antigravity --reply-to antigravity/antigravity/conv-abc", card_req)

        card_none = ME.reply_card("antigravity|antigravity|conv-abc", to_addr="harbor|local|sid-1", reply_mode="none")
        self.assertIn("回传：无需回信（仅在本窗处理或落盘，勿跨窗回发）", card_none)
        self.assertNotIn("命令：", card_none)
        self.assertNotIn("工具：", card_none)

        card_none_no_from = ME.reply_card("", reply_mode="none")
        self.assertIn("回传：无需回信", card_none_no_from)
        card_none_bad_from = ME.reply_card("harbor|local|", reply_mode="none")
        self.assertNotIn("来件：", card_none_bad_from)


class TestReachDshDirectNewWindow(unittest.TestCase):
    def _fake_side(self) -> dict:
        return {
            "base": "http://127.0.0.1:18097",
            "host": "127.0.0.1",
            "port": "18097",
            "token": "tok-test",
            "session_cwd": "default-workspace",
            "raw": {"agent_preset": "standard"},
        }

    def test_new_window_creates_and_delivers_without_card(self):
        posted: list[dict] = []

        def fake_post(url, token, payload):
            posted.append(payload)
            return 200, {"ok": True, "accepted": True, "mode": "steer", "role": "desktop"}

        with mock.patch.object(reach_dsh.CP, "desktop_bot", return_value=self._fake_side()), \
                mock.patch.object(reach_dsh.CP, "my_session_id", return_value=""), \
                mock.patch.object(dsh_draft, "build_new_session_option", return_value={"workspace_id": "ws-1", "agent_preset": "standard"}), \
                mock.patch.object(dsh_draft, "request_new_session_from_channel", return_value={"ok": True, "created": True, "sessionId": "session-new-1"}) as m_req, \
                mock.patch.object(reach_dsh.CP, "refresh_identity", return_value={"ok": True}) as m_ref, \
                mock.patch.object(reach_dsh.CP, "resolve_desktop_session", return_value={"ok": True, "sessionId": "session-new-1", "role": "desktop", "basis": ["explicit"], "source": "live-header"}), \
                mock.patch.object(reach_dsh.CP, "post_json_soft", side_effect=fake_post), \
                mock.patch.object(reach_dsh, "_ask_desktop_via_card") as m_card, \
                mock.patch.object(reach_dsh, "record", return_value=True), \
                mock.patch.dict(os.environ, {
                    "ANTIGRAVITY_CONVERSATION_ID": "conv-sender-1",
                    "CODEX_THREAD_ID": "",
                    "DSH_SESSION_ID": "",
                    "KIT_FROM_ADDR": "",
                }, clear=False):
            code = reach_dsh.main(["--new", "--origin", "reviewer", "--text", "请归档本次记录"])

        self.assertEqual(code, 0)
        m_card.assert_not_called()
        m_req.assert_called_once_with(cwd="", workspace_id="ws-1", agent_preset="standard")
        m_ref.assert_called_once_with(force=True)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["sessionId"], "session-new-1")
        self.assertIn("回传：完成后回传原窗（勿仅在本窗汇报）", posted[0]["text"])
        self.assertIn("antigravity/antigravity/conv-sender-1", posted[0]["text"])

    def test_new_window_no_reply_marks_reply_card_none(self):
        posted: list[dict] = []

        def fake_post(url, token, payload):
            posted.append(payload)
            return 200, {"ok": True, "accepted": True, "mode": "steer", "role": "desktop"}

        with mock.patch.object(reach_dsh.CP, "desktop_bot", return_value=self._fake_side()), \
                mock.patch.object(reach_dsh.CP, "my_session_id", return_value=""), \
                mock.patch.object(dsh_draft, "build_new_session_option", return_value={"workspace_id": "ws-1"}), \
                mock.patch.object(dsh_draft, "request_new_session_from_channel", return_value={"ok": True, "created": True, "sessionId": "session-new-2"}), \
                mock.patch.object(reach_dsh.CP, "refresh_identity", return_value={"ok": True}), \
                mock.patch.object(reach_dsh.CP, "resolve_desktop_session", return_value={"ok": True, "sessionId": "session-new-2", "role": "desktop", "basis": ["explicit"], "source": "live-header"}), \
                mock.patch.object(reach_dsh.CP, "post_json_soft", side_effect=fake_post), \
                mock.patch.object(reach_dsh, "record", return_value=True):
            code = reach_dsh.main(["--new-window", "--no-reply", "--text", "纯知会，落盘即可"])

        self.assertEqual(code, 0)
        self.assertIn("回传：无需回信（仅在本窗处理或落盘，勿跨窗回发）", posted[0]["text"])
        self.assertNotIn("命令：", posted[0]["text"])

    def test_new_window_dry_run_never_creates_and_conflicts_rejected(self):
        with mock.patch.object(reach_dsh.CP, "desktop_bot", return_value=self._fake_side()), \
                mock.patch.object(dsh_draft, "build_new_session_option", return_value={"workspace_id": "ws-1"}), \
                mock.patch.object(dsh_draft, "request_new_session_from_channel") as m_req:
            code_dry = reach_dsh.main(["--new", "--dry-run"])
            code_conflict = reach_dsh.main(["--new", "--session-id", "sid-1", "--text", "hi"])
            code_empty = reach_dsh.main(["--new"])
        self.assertEqual(code_dry, 0)
        self.assertEqual(code_conflict, 2)
        self.assertEqual(code_empty, 2)
        m_req.assert_not_called()

    def test_new_window_harbor_failure_no_ask_returns_2_without_card(self):
        with mock.patch.object(reach_dsh.CP, "desktop_bot", return_value=self._fake_side()), \
                mock.patch.object(dsh_draft, "build_new_session_option", return_value={"workspace_id": "ws-1"}), \
                mock.patch.object(dsh_draft, "request_new_session_from_channel", return_value={"ok": False, "created": False, "opened": False, "error": "connection refused"}), \
                mock.patch.object(reach_dsh, "_ask_desktop_via_card") as m_card, \
                mock.patch.object(reach_dsh, "record", return_value=True):
            code = reach_dsh.main(["--new", "--no-ask", "--text", "hi"])
        self.assertEqual(code, 2)
        m_card.assert_not_called()


class TestAskCardDirectNewAndReply(unittest.TestCase):
    def test_new_window_skips_card_and_delivers(self):
        fake_adapter = mock.MagicMock()
        fake_adapter.deliver.return_value = (0, {"ok": True, "stage": "verified"})
        buf = io.StringIO()
        with mock.patch.object(ask_card, "choose_from_groups") as m_card, \
                mock.patch.object(ask_card, "create_conversation", return_value="c-new-99") as m_create, \
                mock.patch("antigravity_adapter.AntigravityAdapter", return_value=fake_adapter), \
                redirect_stdout(buf):
            code = ask_card.main([
                "--from-antigravity", "--new", "--new-workspace", r"X:\demo-workspace",
                "--send-text", "直建新窗测试", "--peer-agent", "desktop_bot", "--no-wait", "--no-reply",
            ])
        self.assertEqual(code, 0)
        m_card.assert_not_called()
        m_create.assert_called_once_with("file:///x:/demo-workspace")
        fake_adapter.deliver.assert_called_once()
        self.assertEqual(fake_adapter.deliver.call_args.kwargs["reply_mode"], "none")
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["created"], "c-new-99")

    def test_reply_to_skips_card_and_delivers(self):
        fake_cand = SimpleNamespace(id="11111111-2222-3333-4444-555555555555", display_title="目标窗", status="idle", cwd="X:/demo-workspace")
        fake_adapter = mock.MagicMock()
        fake_adapter.deliver.return_value = (0, {"ok": True, "stage": "verified"})
        buf = io.StringIO()
        with mock.patch.object(ask_card, "choose_from_groups") as m_card, \
                mock.patch.object(ask_card, "resolve_direct_antigravity_target", return_value=(True, fake_cand, "explicit_id", 0, "ok", [fake_cand])), \
                mock.patch("antigravity_adapter.AntigravityAdapter", return_value=fake_adapter), \
                redirect_stdout(buf):
            code = ask_card.main([
                "--from-antigravity",
                "--reply-to", "antigravity/antigravity/11111111-2222-3333-4444-555555555555",
                "--send-text", "回信直投测试", "--peer-agent", "codex", "--no-wait",
            ])
        self.assertEqual(code, 0)
        m_card.assert_not_called()
        self.assertEqual(fake_adapter.deliver.call_args.kwargs["reply_mode"], "required")

    def test_normalize_workspace_uri_handles_unicode_spaces_root_and_relative(self):
        self.assertEqual(ask_card.normalize_workspace_uri(r"X:\demo-workspace"), "file:///x:/demo-workspace")
        self.assertEqual(ask_card.normalize_workspace_uri(r"F:\\"), "file:///f:/")
        uri_cn = ask_card.normalize_workspace_uri(r"X:\中文 目录\proj")
        self.assertTrue(uri_cn.startswith("file:///x:/"))
        self.assertIn("%20", uri_cn)
        self.assertNotIn(" ", uri_cn)
        uri_rel = ask_card.normalize_workspace_uri(".")
        self.assertTrue(uri_rel.startswith("file:///"))
        self.assertNotEqual(uri_rel, "file:///.")
        self.assertEqual(ask_card.normalize_workspace_uri("file:///x:/kept"), "file:///x:/kept")

    def test_truncated_keyword_does_not_bypass_guard(self):
        import antigravity_adapter

        fake_cand = SimpleNamespace(id="11111111-2222-3333-4444-555555555555", display_title="旧测试窗口", status="idle", cwd="X:/demo")
        fake_adapter = mock.MagicMock()
        fake_adapter.resolve.side_effect = [
            SimpleNamespace(ok=False, candidate=None, matched_by="alias_not_found", code=antigravity_adapter.EXIT_NO_TARGET, detail="not found", candidates=[]),
            SimpleNamespace(ok=False, candidate=None, matched_by="truncated_block", code=antigravity_adapter.EXIT_AMBIGUOUS, detail="truncated", candidates=[fake_cand]),
        ]
        ok, cand, matched_by, code, _, _ = ask_card.resolve_direct_antigravity_target(fake_adapter, "测试")
        self.assertFalse(ok)
        self.assertIsNone(cand)
        self.assertEqual(matched_by, "truncated_block")
        self.assertEqual(code, antigravity_adapter.EXIT_AMBIGUOUS)
        fake_adapter.verify_target.assert_not_called()


class TestAntigravityDirectTail(unittest.TestCase):
    def test_tail_prints_readable_steps(self):
        fake_client = mock.MagicMock()
        fake_client.get_steps_tail.return_value = {
            "offset": 10,
            "stepCount": 12,
            "steps": [
                {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE", "userInput": {"items": [{"text": "请检查配置"}]}},
                {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": "CORTEX_STEP_STATUS_DONE", "plannerResponse": {"response": "已检查完成，无异常。"}},
            ],
        }
        buf = io.StringIO()
        with mock.patch.object(antigravity_direct, "discover_ls", return_value=[]), \
                mock.patch.object(antigravity_direct, "AntigravityDirectClient", return_value=fake_client), \
                redirect_stdout(buf):
            code = antigravity_direct.main(["--conv-id", "conv-xyz", "--tail", "2"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("#10 [USER]", out)
        self.assertIn("请检查配置", out)
        self.assertIn("#11 [PLANNER]", out)
        self.assertIn("已检查完成，无异常。", out)

    def test_list_json_outputs_pure_valid_json(self):
        fake_client = mock.MagicMock()
        fake_client.get_conversations.return_value = {
            "trajectorySummaries": {
                "conv-1": {"status": "IDLE", "annotations": {"title": "测试窗口"}},
            }
        }
        fake_inst = SimpleNamespace(pid=1234, scheme="http", http_port=9999, https_port=0, app_data_dir="antigravity")
        buf = io.StringIO()
        with mock.patch.object(antigravity_direct, "discover_ls", return_value=[fake_inst]), \
                mock.patch.object(antigravity_direct, "AntigravityDirectClient", return_value=fake_client), \
                redirect_stdout(buf):
            code = antigravity_direct.main(["--list", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(buf.getvalue())
        self.assertEqual(rows, [{"convId": "conv-1", "status": "IDLE", "title": "测试窗口"}])

    def test_tail_http_error_returns_2_without_traceback(self):
        fake_client = mock.MagicMock()
        fake_client.get_steps_tail.side_effect = antigravity_direct.AntigravityHttpError("offline", status=0)
        buf = io.StringIO()
        with mock.patch.object(antigravity_direct, "discover_ls", return_value=[]), \
                mock.patch.object(antigravity_direct, "AntigravityDirectClient", return_value=fake_client), \
                redirect_stdout(buf):
            code = antigravity_direct.main(["--conv-id", "conv-xyz", "--tail", "2", "--json"])
        self.assertEqual(code, 2)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["convId"], "conv-xyz")


class TestCollabSendNewWindowDelegation(unittest.TestCase):
    def test_dsh_and_antigravity_new_window_and_no_reply(self):
        cmd_dsh, _ = collab_send.build_delegate_command(
            "dsh", body_file=Path("msg.md"), new_chat=True, cwd="X:/demo", no_reply=True,
        )
        self.assertIn("--new", cmd_dsh)
        self.assertIn("--no-ask", cmd_dsh)
        self.assertIn("--cwd", cmd_dsh)
        self.assertIn("--no-reply", cmd_dsh)

        cmd_agy, _ = collab_send.build_delegate_command(
            "antigravity", body_file=Path("msg.md"), new_chat=True, cwd="X:/demo", from_agent="planner", no_reply=True,
        )
        self.assertIn("--from-antigravity", cmd_agy)
        self.assertIn("--new", cmd_agy)
        self.assertIn("--new-workspace", cmd_agy)
        self.assertIn("--no-reply", cmd_agy)

    def test_antigravity_inproc_forwards_from_addr(self):
        fake_adapter = mock.MagicMock()
        fake_adapter.deliver.return_value = (0, {"ok": True, "stage": "verified"})
        buf = io.StringIO()
        with mock.patch("antigravity_adapter.AntigravityAdapter", return_value=fake_adapter), redirect_stdout(buf):
            code = collab_send.main([
                "--to", "antigravity",
                "--target-id", "11111111-2222-3333-4444-555555555555",
                "--from-agent", "planner",
                "--from-addr", "codex/local/thread-9",
                "--text", "直投测试",
                "--no-reply",
                "--json",
            ])
        self.assertEqual(code, 0)
        fake_adapter.deliver.assert_called_once()
        self.assertEqual(fake_adapter.deliver.call_args.kwargs["from_addr"], "codex/local/thread-9")
        self.assertEqual(fake_adapter.deliver.call_args.kwargs["reply_mode"], "none")

    def test_mcp_collab_send_browser_create_new_passes_allow_new(self):
        with tempfile.TemporaryDirectory(prefix="mcp-browser-new-") as tmp:
            hub = Path(tmp) / "hub"
            ws = hub / "ws"
            ws.mkdir(parents=True)
            script = (
                "import { executeTool } from './tools/local_mcp_bridge/tools.mjs';\n"
                f"const cfg = {{ hubRoot: {json.dumps(str(hub))}, workspaceDir: {json.dumps(str(ws))}, "
                f"roots: [{{ path: {json.dumps(str(hub))}, mode: 'rw' }}], "
                "agentName: 'web_ai', allowShellExec: false };\n"
                "const r1 = await executeTool('collab_send', { target: 'browser', body: 'hi', create_new: true, dry_run: true }, cfg);\n"
                "const r2 = await executeTool('collab_send', { target: 'gemini', body: 'hi', create_new: true, dry_run: true }, cfg);\n"
                "console.log(JSON.stringify({ r1, r2 }));\n"
            )
            env = dict(os.environ)
            env["LOCAL_MCP_HAND_DIR"] = str(Path(tmp) / ".hand")
            proc = subprocess.run(
                ["node", "--input-type=module", "-e", script],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = json.loads(proc.stdout)
            for key in ("r1", "r2"):
                self.assertTrue(res[key]["ok"], res[key])
                stdout_text = res[key]["result"]["stdout"]
                self.assertIn("--new", stdout_text)
                self.assertIn("--allow-new", stdout_text)


if __name__ == "__main__":
    unittest.main()
