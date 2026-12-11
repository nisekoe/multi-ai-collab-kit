# -*- coding: utf-8 -*-
"""antigravity_adapter 空窗默认模型＋本轮 ERROR_MESSAGE 检测＋ask_card 新建窗口回归测试。"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

REPO_TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(REPO_TOOLS) not in sys.path:
    sys.path.insert(0, str(REPO_TOOLS))

import ask_card  # noqa: E402
import antigravity_adapter as pa  # noqa: E402
import receipt_tri  # noqa: E402


class FakeClock:
    def __init__(self, t: float = 1796061600.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def sleep(self, sec: float) -> None:
        self.t += sec


class FakeAntigravityClient:
    def __init__(
        self,
        conversations: Dict[str, Any],
        *,
        models: Any = None,
        steps_seq: Optional[List[Dict[str, Any]]] = None,
        post_status: int = 200,
    ) -> None:
        self.conversations = conversations
        self.models = models
        self.steps_seq = list(steps_seq or [])
        self.post_status = post_status
        self.posted: List[Tuple[str, str, str, Optional[str]]] = []
        self.get_models_calls = 0
        self._step_calls = 0

    def get_health(self) -> Dict[str, Any]:
        return {
            "status": "ok",
            "languageServers": [{"pid": 1234, "httpsPort": 60000, "appDataDir": "antigravity"}],
        }

    def get_conversations(self) -> Dict[str, Any]:
        return {"trajectorySummaries": self.conversations}

    def get_models(self, timeout: float = 30.0) -> Dict[str, Any]:
        self.get_models_calls += 1
        if isinstance(self.models, Exception):
            raise self.models
        return self.models

    def get_steps_tail(self, conv_id: str, tail: int = 24) -> Dict[str, Any]:
        if not self.steps_seq:
            return {"steps": [], "offset": 0, "stepCount": 0}
        idx = min(self._step_calls, len(self.steps_seq) - 1)
        self._step_calls += 1
        return self.steps_seq[idx]

    def post_message(
        self,
        conv_id: str,
        text: str,
        client_message_id: str,
        model: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        self.posted.append((conv_id, text, client_message_id, model))
        return self.post_status, {"ok": True}


class LegacyThreeArgClient:
    """模拟旧测试中不带 model 参数与 get_models 方法的 3 参 mock 客户端。"""

    def __init__(self, conversations: Dict[str, Any], steps_seq: List[Dict[str, Any]]) -> None:
        self.conversations = conversations
        self.steps_seq = steps_seq
        self.posted: List[Tuple[str, str, str]] = []

    def get_health(self) -> Dict[str, Any]:
        return {
            "status": "ok",
            "languageServers": [{"pid": 1234, "httpsPort": 60000, "appDataDir": "antigravity"}],
        }

    def get_conversations(self) -> Dict[str, Any]:
        return {"trajectorySummaries": self.conversations}

    def get_steps_tail(self, conv_id: str, tail: int = 24) -> Dict[str, Any]:
        return self.steps_seq[0]

    def post_message(self, conv_id: str, text: str, client_message_id: str) -> Tuple[int, Dict[str, Any]]:
        self.posted.append((conv_id, text, client_message_id))
        return 200, {"ok": True}


def _make_conv(cid: str, title: str, *, steps: int) -> Dict[str, Any]:
    return {
        "summary": title,
        "stepCount": steps,
        "lastModifiedTime": "2026-12-01T01:50:00Z",
        "createdTime": "2026-12-01T01:50:00Z",
        "lastUserInputTime": "2026-12-01T01:40:00Z" if steps > 0 else "",
        "status": pa.STATUS_IDLE,
        "trajectoryId": f"traj-{cid}",
        "annotations": {"title": title, "archived": False},
        "trajectoryMetadata": {
            "rootConversationId": cid,
            "projectId": "outside-of-project",
        },
        "workspaces": [{"workspaceFolderAbsoluteUri": "file:///X:/example/workspace", "repository": {}}],
    }


def _default_models_payload(model_id: str = "MODEL_PLACEHOLDER_M532") -> Dict[str, Any]:
    return {
        "defaultOverrideModelConfig": {"modelOrAlias": {"model": model_id}},
        "clientModelConfigs": [
            {"label": "Default Model", "modelOrAlias": {"model": model_id}},
        ],
    }


class TestAntigravityAdapterModelAndErrors(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_history = receipt_tri.HISTORY
        receipt_tri.HISTORY = Path(cls._tmpdir.name) / "history.jsonl"

    @classmethod
    def tearDownClass(cls) -> None:
        receipt_tri.HISTORY = cls._orig_history
        cls._tmpdir.cleanup()

    def setUp(self) -> None:
        self.clock = FakeClock(pa.parse_iso_utc("2026-12-01T02:00:00Z") or 0.0)

    def _deliver_opts(self, cid: str, **extra: Any) -> Dict[str, Any]:
        opts: Dict[str, Any] = dict(
            peer_agent="desktop_bot",
            binding=cid,
            confirmed=True,
            confirmed_by="test",
            confirmed_basis="unit",
            poll_timeout_sec=4,
            poll_interval_sec=1,
        )
        opts.update(extra)
        return opts

    def test_01_old_window_never_forces_model(self) -> None:
        convs = {"c-old": _make_conv("c-old", "老窗口", steps=10)}
        body = "[判断] 老窗保持手选模型测试"
        steps = [{
            "offset": 10,
            "stepCount": 12,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "收到"}},
            ],
        }]
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-old", body, **self._deliver_opts("c-old"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(cli.get_models_calls, 0)
        self.assertEqual(len(cli.posted), 1)
        self.assertIsNone(cli.posted[0][3])
        self.assertIsNone(rec["model_used"])
        self.assertIsNone(rec["error_step_index"])
        self.assertEqual(rec["shortError"], "")
        self.assertEqual(rec["status"], "consumed")

    def test_direct_steps_match_envelope_message_id_without_transport_field(self) -> None:
        convs = {"c-old": _make_conv("c-old", "直连回执", steps=10)}
        client = FakeAntigravityClient(convs)

        def steps_from_post(conv_id: str, tail: int = 24) -> Dict[str, Any]:
            sent_text = client.posted[-1][1]
            return {"offset": 10, "stepCount": 12, "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": sent_text}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE,
                 "plannerResponse": {"response": "收到"}},
            ]}

        client.get_steps_tail = steps_from_post
        adapter = pa.AntigravityAdapter(client=client, now_fn=self.clock.now, sleep_fn=self.clock.sleep)
        code, receipt = adapter.deliver("c-old", "[判断] 直连信封核验", **self._deliver_opts("c-old"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(receipt["leg"], "antigravity")
        self.assertTrue(receipt["matchedClientMessageId"])
        self.assertEqual(receipt["status"], "consumed")

    def test_02_old_window_explicit_model_passed_through(self) -> None:
        convs = {"c-old": _make_conv("c-old", "老窗口", steps=10)}
        body = "[判断] 显式传模型测试"
        steps = [{
            "offset": 10,
            "stepCount": 12,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "好"}},
            ],
        }]
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-old", body, **self._deliver_opts("c-old", model="MODEL_EXPLICIT_X"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(cli.get_models_calls, 0)
        self.assertEqual(cli.posted[0][3], "MODEL_EXPLICIT_X")
        self.assertEqual(rec["model_used"], "MODEL_EXPLICIT_X")

    def test_03_empty_window_auto_resolves_default_override_model(self) -> None:
        convs = {"c-new": _make_conv("c-new", "新空窗", steps=0)}
        body = "[判断] 空窗首投自动补默认模型"
        steps = [{
            "offset": 0,
            "stepCount": 2,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "OK"}},
            ],
        }]
        cli = FakeAntigravityClient(convs, models=_default_models_payload("MODEL_PLACEHOLDER_M532"), steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-new", body, **self._deliver_opts("c-new"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(cli.get_models_calls, 1)
        self.assertEqual(cli.posted[0][3], "MODEL_PLACEHOLDER_M532")
        self.assertEqual(rec["model_used"], "MODEL_PLACEHOLDER_M532")
        self.assertIsNone(rec["error_step_index"])
        self.assertEqual(rec["shortError"], "")
        self.assertTrue(rec["verified"])

    def test_04_empty_window_falls_back_to_client_model_configs(self) -> None:
        convs = {"c-new": _make_conv("c-new", "新空窗", steps=0)}
        body = "[判断] 兜底 clientModelConfigs 首项"
        models = {
            "defaultOverrideModelConfig": {},
            "clientModelConfigs": [
                {"label": "Fallback Model", "modelOrAlias": {"model": "MODEL_FALLBACK_1"}},
            ],
        }
        steps = [{
            "offset": 0,
            "stepCount": 2,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "OK"}},
            ],
        }]
        cli = FakeAntigravityClient(convs, models=models, steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-new", body, **self._deliver_opts("c-new"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(cli.posted[0][3], "MODEL_FALLBACK_1")
        self.assertEqual(rec["model_used"], "MODEL_FALLBACK_1")

    def test_05_empty_window_model_resolve_fail_never_silently_downgrades(self) -> None:
        convs = {"c-new": _make_conv("c-new", "新空窗", steps=0)}
        body = "[判断] 取默认模型失败严禁降级"

        # 5a: /api/models 抛异常
        cli_err = FakeAntigravityClient(convs, models=pa.AntigravityHttpError("HTTP 500 GET /api/models", status=500))
        ad_err = pa.AntigravityAdapter(client=cli_err, now_fn=self.clock.now, sleep_fn=self.clock.sleep)
        code, rec = ad_err.deliver("c-new", body, **self._deliver_opts("c-new"))
        self.assertEqual(code, pa.EXIT_MODEL_RESOLVE_FAIL)
        self.assertEqual(len(cli_err.posted), 0)
        self.assertFalse(rec["ok"])
        self.assertFalse(rec.get("verified", False))
        self.assertEqual(rec["status"], "refused")
        self.assertIsNone(rec["model_used"])

        # 5b: /api/models 返回空表
        cli_empty = FakeAntigravityClient(convs, models={"clientModelConfigs": []})
        ad_empty = pa.AntigravityAdapter(client=cli_empty, now_fn=self.clock.now, sleep_fn=self.clock.sleep)
        code2, rec2 = ad_empty.deliver("c-new", body, **self._deliver_opts("c-new"))
        self.assertEqual(code2, pa.EXIT_MODEL_RESOLVE_FAIL)
        self.assertEqual(len(cli_empty.posted), 0)
        self.assertFalse(rec2["ok"])
        self.assertEqual(rec2["status"], "refused")

    def test_06_immediate_error_step_returns_exit_agent_error_not_false_green(self) -> None:
        convs = {"c-new": _make_conv("c-new", "新空窗", steps=0)}
        body = "[判断] 紧跟 USER_INPUT 的 step 1 报错"
        raw_err = "failed to construct executor: plan model not specified; you must specify a valid model"
        steps = [{
            "offset": 0,
            "stepCount": 2,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {
                    "type": pa.STEP_ERROR_MESSAGE,
                    "status": pa.STEP_STATUS_DONE,
                    "errorMessage": {"error": {"shortError": raw_err}},
                },
            ],
        }]
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-new", body, **self._deliver_opts("c-new", wait_for_reply=False))
        self.assertEqual(code, pa.EXIT_AGENT_ERROR)
        self.assertFalse(rec["ok"])
        self.assertFalse(rec["verified"])
        self.assertEqual(rec["status"], "refused")
        self.assertEqual(rec["error_step_index"], 1)
        self.assertEqual(rec["shortError"], raw_err)
        self.assertEqual(rec["model_used"], "MODEL_PLACEHOLDER_M532")

    def test_07_later_error_step_in_round_tail_is_detected(self) -> None:
        convs = {"c-old": _make_conv("c-old", "老窗口", steps=10)}
        body = "[判断] 隔几步之后才出现 ERROR_MESSAGE"
        raw_err = "upstream quota exhausted mid-turn"
        steps = [{
            "offset": 10,
            "stepCount": 14,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": "CORTEX_STEP_TYPE_SYSTEM_MESSAGE", "status": pa.STEP_STATUS_DONE},
                {"type": "CORTEX_STEP_TYPE_GENERIC", "status": pa.STEP_STATUS_DONE},
                {
                    "type": pa.STEP_ERROR_MESSAGE,
                    "status": pa.STEP_STATUS_DONE,
                    "errorMessage": {"error": {"shortError": raw_err}},
                },
            ],
        }]
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-old", body, **self._deliver_opts("c-old", wait_for_reply=True))
        self.assertEqual(code, pa.EXIT_AGENT_ERROR)
        self.assertFalse(rec["ok"])
        self.assertFalse(rec["verified"])
        self.assertEqual(rec["status"], "refused")
        self.assertEqual(rec["error_step_index"], 13)
        self.assertEqual(rec["shortError"], raw_err)

    def test_08_no_wait_settle_recheck_catches_async_step1_error(self) -> None:
        convs = {"c-new": _make_conv("c-new", "新空窗", steps=0)}
        body = "[判断] no-wait 短延迟复查拦住异步报错"
        raw_err = "executor crashed 90ms after USER_INPUT"
        steps_seq = [
            {
                "offset": 0,
                "stepCount": 1,
                "steps": [
                    {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                ],
            },
            {
                "offset": 0,
                "stepCount": 2,
                "steps": [
                    {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                    {
                        "type": pa.STEP_ERROR_MESSAGE,
                        "status": pa.STEP_STATUS_DONE,
                        "errorMessage": {"error": {"shortError": raw_err}},
                    },
                ],
            },
        ]
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=steps_seq)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-new", body, **self._deliver_opts("c-new", wait_for_reply=False))
        self.assertEqual(code, pa.EXIT_AGENT_ERROR)
        self.assertEqual(rec["error_step_index"], 1)
        self.assertEqual(rec["shortError"], raw_err)
        self.assertEqual(rec["status"], "refused")

    def test_09_historical_error_before_pre_step_ignored(self) -> None:
        convs = {"c-old": _make_conv("c-old", "历史曾报错的老窗", steps=3)}
        body = "[判断] 本轮正常但历史步有旧报错"
        steps = [{
            "offset": 0,
            "stepCount": 5,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": "旧消息"}]}},
                {"type": pa.STEP_ERROR_MESSAGE, "errorMessage": {"error": {"shortError": "old error"}}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "已恢复"}},
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "本轮正常"}},
            ],
        }]
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-old", body, **self._deliver_opts("c-old"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertTrue(rec["ok"])
        self.assertIsNone(rec["error_step_index"])
        self.assertEqual(rec["shortError"], "")

    def test_10_legacy_three_arg_client_still_works_on_old_window(self) -> None:
        convs = {"c-old": _make_conv("c-old", "老窗兼容", steps=5)}
        body = "[判断] 旧三参客户端兼容检查"
        steps = [{
            "offset": 5,
            "stepCount": 7,
            "steps": [
                {"type": pa.STEP_USER_INPUT, "userInput": {"items": [{"text": body}]}},
                {"type": pa.STEP_PLANNER_RESPONSE, "status": pa.STEP_STATUS_DONE, "plannerResponse": {"response": "兼容OK"}},
            ],
        }]
        cli = LegacyThreeArgClient(convs, steps)
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver("c-old", body, **self._deliver_opts("c-old"))
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(len(cli.posted), 1)
        self.assertIsNone(rec["model_used"])

    def test_11_running_and_busy_recent_allowed_by_default_and_strict_mode_preserved(self) -> None:
        running_conv = _make_conv("c-run", "运行中窗口", steps=4)
        running_conv["status"] = pa.STATUS_RUNNING

        recent_ts = datetime.fromtimestamp(self.clock.now() - 10, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent_conv = _make_conv("c-recent", "刚输入空闲窗", steps=4)
        recent_conv["status"] = pa.STATUS_IDLE
        recent_conv["lastUserInputTime"] = recent_ts

        convs = {"c-run": running_conv, "c-recent": recent_conv}
        cli = FakeAntigravityClient(convs, models=_default_models_payload(), steps_seq=[])
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        # 默认忙态放行
        vr_run = ad.verify_target("c-run")
        self.assertTrue(vr_run.ok)
        self.assertEqual(vr_run.candidate.status, "running")

        vr_recent = ad.verify_target("c-recent")
        self.assertTrue(vr_recent.ok)
        self.assertEqual(vr_recent.candidate.status, "busy_recent")

        code_run, rec_run = ad.deliver("c-run", "[速答] 插话演练", **self._deliver_opts("c-run", dry_run=True))
        self.assertEqual(code_run, pa.EXIT_OK)
        self.assertEqual(rec_run["preStatus"], "running")
        self.assertIn("busyNotice", rec_run)

        code_recent, rec_recent = ad.deliver("c-recent", "[速答] 刚输入演练", **self._deliver_opts("c-recent", dry_run=True))
        self.assertEqual(code_recent, pa.EXIT_OK)
        self.assertEqual(rec_recent["preStatus"], "busy_recent")
        self.assertIn("busyNotice", rec_recent)

        # 显式传 False 仍保留严格忙态拦截（EXIT_BUSY）
        vr_strict_run = ad.verify_target("c-run", allow_running=False)
        self.assertFalse(vr_strict_run.ok)
        self.assertEqual(vr_strict_run.code, pa.EXIT_BUSY)
        self.assertEqual(vr_strict_run.reason, "target_running")

        vr_strict_recent = ad.verify_target("c-recent", force_busy=False)
        self.assertFalse(vr_strict_recent.ok)
        self.assertEqual(vr_strict_recent.code, pa.EXIT_BUSY)
        self.assertEqual(vr_strict_recent.reason, "busy_recent_input")

    def test_12_running_http200_no_step_yet_returns_queued_without_verified(self) -> None:
        running_conv = _make_conv("c-run", "运行中排队窗口", steps=4)
        running_conv["status"] = pa.STATUS_RUNNING
        cli = FakeAntigravityClient(
            {"c-run": running_conv},
            models=_default_models_payload(),
            steps_seq=[{"offset": 0, "stepCount": 4, "steps": []}],
        )
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver(
            "c-run",
            "[判断] 正在跑时插入的消息",
            **self._deliver_opts("c-run", wait_for_reply=False, poll_timeout_sec=1.0, poll_interval_sec=0.5),
        )
        self.assertEqual(code, pa.EXIT_OK)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["stage"], "queued")
        self.assertEqual(rec["status"], "queued")
        self.assertTrue(rec["resultKnown"])
        self.assertIs(rec["verified"], False)
        self.assertIn("get_steps_tail", rec.get("note", ""))

    def test_13_busy_recent_idle_no_step_still_fails_post_verify(self) -> None:
        recent_ts = datetime.fromtimestamp(self.clock.now() - 10, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent_conv = _make_conv("c-recent", "刚输入但空闲窗口", steps=4)
        recent_conv["status"] = pa.STATUS_IDLE
        recent_conv["lastUserInputTime"] = recent_ts
        cli = FakeAntigravityClient(
            {"c-recent": recent_conv},
            models=_default_models_payload(),
            steps_seq=[{"offset": 0, "stepCount": 4, "steps": []}],
        )
        ad = pa.AntigravityAdapter(client=cli, now_fn=self.clock.now, sleep_fn=self.clock.sleep)

        code, rec = ad.deliver(
            "c-recent",
            "[判断] 空闲窗未落盘必须报核验失败",
            **self._deliver_opts("c-recent", wait_for_reply=False, poll_timeout_sec=1.0, poll_interval_sec=0.5),
        )
        self.assertEqual(code, pa.EXIT_DELIVER_VERIFY_FAIL)
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["stage"], "post_verify")
        self.assertEqual(rec["reason"], "step_count_unchanged")


class TestAskCardNewWindow(unittest.TestCase):
    def _existing_groups(self) -> List[Dict[str, Any]]:
        return [{
            "title": "会话区",
            "kind": "session",
            "options": [{"id": "c-existing", "label": "已有窗口", "description": "活", "tags": ["空闲"]}],
        }]

    def test_default_includes_new_window_and_creates_before_deliver(self) -> None:
        captured_groups: List[Dict[str, Any]] = []

        def fake_choose(groups: List[Dict[str, Any]], timeout: float = 300.0, **kwargs: Any) -> Dict[str, Any]:
            captured_groups.extend(groups)
            return groups[0]["options"][0]

        fake_adapter = mock.Mock()
        fake_adapter.deliver.return_value = (0, {"ok": True, "status": "consumed"})
        buf = io.StringIO()
        with mock.patch.object(ask_card, "antigravity_groups", return_value=self._existing_groups()), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=fake_choose), \
                mock.patch.object(ask_card, "create_conversation", return_value="c-created-1") as m_create, \
                mock.patch.object(pa, "AntigravityAdapter", return_value=fake_adapter), \
                contextlib.redirect_stdout(buf):
            code = ask_card.main(["--from-antigravity", "--send-text", "新建并直投", "--no-wait"])

        self.assertEqual(code, 0)
        self.assertEqual(captured_groups[0]["title"], "新建窗口")
        self.assertEqual(captured_groups[0]["options"][0]["id"], ask_card.NEW_ID)
        m_create.assert_called_once()
        self.assertEqual(fake_adapter.deliver.call_args.args[0], "c-created-1")
        out = json.loads(buf.getvalue())
        self.assertEqual(out["target"], "c-created-1")
        self.assertEqual(out["created"], "c-created-1")

    def test_no_new_omits_new_window_group(self) -> None:
        captured_groups: List[Dict[str, Any]] = []

        def fake_choose(groups: List[Dict[str, Any]], timeout: float = 300.0, **kwargs: Any) -> Dict[str, Any]:
            captured_groups.extend(groups)
            return groups[0]["options"][0]

        buf = io.StringIO()
        with mock.patch.object(ask_card, "antigravity_groups", return_value=self._existing_groups()), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=fake_choose), \
                contextlib.redirect_stdout(buf):
            code = ask_card.main(["--from-antigravity", "--no-new"])

        self.assertEqual(code, 0)
        self.assertEqual(len(captured_groups), 1)
        self.assertEqual(captured_groups[0]["options"][0]["id"], "c-existing")

    def test_custom_new_workspace_propagates(self) -> None:
        custom_ws = "file:///X:/example/custom"
        captured_groups: List[Dict[str, Any]] = []

        def fake_choose(groups: List[Dict[str, Any]], timeout: float = 300.0, **kwargs: Any) -> Dict[str, Any]:
            captured_groups.extend(groups)
            return groups[0]["options"][0]

        buf = io.StringIO()
        with mock.patch.object(ask_card, "antigravity_groups", return_value=[]), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=fake_choose), \
                mock.patch.object(ask_card, "create_conversation", return_value="c-custom-1") as m_create, \
                contextlib.redirect_stdout(buf):
            code = ask_card.main(["--from-antigravity", "--new-workspace", custom_ws])

        self.assertEqual(code, 0)
        self.assertIn(custom_ws, captured_groups[0]["options"][0]["description"])
        m_create.assert_called_once_with(custom_ws)

    def test_create_conversation_failure_returns_5_without_deliver(self) -> None:
        fake_adapter = mock.Mock()
        with mock.patch.object(ask_card, "antigravity_groups", return_value=self._existing_groups()), \
                mock.patch.object(ask_card, "choose_from_groups", side_effect=lambda groups, *a, **kw: groups[0]["options"][0]), \
                mock.patch.object(ask_card, "create_conversation", side_effect=OSError("connection refused")), \
                mock.patch.object(pa, "AntigravityAdapter", return_value=fake_adapter):
            code = ask_card.main(["--from-antigravity", "--send-text", "不应投递"])

        self.assertEqual(code, 5)
        fake_adapter.deliver.assert_not_called()


class TestNewConversationFirstMessageDelivery(unittest.TestCase):
    """离线复现：详情有新窗但 100 条摘要漏项时，确认态首条投递应过闸，归档窗与未确认仍拦截。"""

    def _make_client(self, detail_map: Dict[str, Dict[str, Any]]) -> Any:
        class _Client:
            def get_health(self) -> Dict[str, Any]:
                return {"status": "ok", "languageServers": [{"appDataDir": "antigravity"}]}

            def get_conversations(self) -> Dict[str, Any]:
                return {
                    "trajectorySummaries": {
                        "existing-active-1": {
                            "summary": "正在聊的窗口",
                            "status": pa.STATUS_IDLE,
                            "stepCount": 12,
                            "lastModifiedTime": "2026-12-10T09:00:00Z",
                            "createdTime": "2026-12-10T08:00:00Z",
                            "workspaces": [{"workspaceFolderAbsoluteUri": "file:///x:/demo-hub"}],
                            "annotations": {"title": "正在聊的窗口", "archived": False},
                            "trajectoryMetadata": {"projectId": "proj-hub-1"},
                        }
                    }
                }

            def get_conversation(self, conv_id: str) -> Any:
                return detail_map.get(conv_id)

            def get_models(self, timeout: float = 30.0) -> Dict[str, Any]:
                return {
                    "clientModelConfigs": [
                        {"label": "Gemini Default", "modelOrAlias": {"model": "MODEL_TEST_DEFAULT"}}
                    ]
                }

            def get_steps_tail(self, conv_id: str, tail: int = 12) -> Dict[str, Any]:
                return {"offset": 0, "stepCount": 0, "steps": []}

            def post_message(self, conv_id: str, text: str, client_message_id: str, model: Any = None) -> Any:
                return 200, {"ok": True}

        return _Client()

    def test_detail_only_new_window_passes_when_confirmed_and_blocks_when_archived(self) -> None:
        detail_map = {
            "new-hub-active": {
                "trajectoryId": "traj-new-1",
                "status": pa.STATUS_IDLE,
                "stepCount": 0,
                "createdTime": "2026-12-10T09:10:53Z",
                "workspaces": [{"workspaceFolderAbsoluteUri": "file:///x:/demo-hub"}],
                "annotations": {"archived": False},
                "trajectoryMetadata": {"projectId": "proj-hub-1", "workspaceUris": ["file:///x:/demo-hub"]},
            },
            "new-hub-archived": {
                "trajectoryId": "traj-new-2",
                "status": pa.STATUS_IDLE,
                "stepCount": 0,
                "createdTime": "2026-12-10T09:08:11Z",
                "workspaces": [{"workspaceFolderAbsoluteUri": "file:///x:/demo-hub"}],
                "annotations": {"archived": True},
                "trajectoryMetadata": {"projectId": "proj-hub-1", "workspaceUris": ["file:///x:/demo-hub"]},
            },
        }
        adapter = pa.AntigravityAdapter(client=self._make_client(detail_map), require_whitelist=False)

        # 1) 摘要漏项但单窗详情活跃、未归档、人已确认 -> 放行并解析默认模型
        code, info = adapter.deliver(
            "new-hub-active",
            "[速答] 首条离线复现测试",
            peer_agent="gpt",
            binding="new-hub-active",
            confirmed=True,
            confirmed_by="card_pick",
            confirmed_basis="card_pick:gpt:__new__",
            dry_run=True,
        )
        self.assertEqual(code, pa.EXIT_OK)
        self.assertEqual(info["bindingVerdict"], "human_confirmed")
        self.assertEqual(info["preStep"], 0)
        self.assertEqual(info["model_used"], "MODEL_TEST_DEFAULT")

        # 2) 单窗详情已归档 -> 即使 confirmed=True 也必须拒投
        code_arch, info_arch = adapter.deliver(
            "new-hub-archived",
            "[速答] 归档窗不许投",
            peer_agent="gpt",
            binding="new-hub-archived",
            confirmed=True,
            confirmed_by="card_pick",
            confirmed_basis="card_pick:gpt:__new__",
            dry_run=True,
        )
        self.assertEqual(code_arch, pa.EXIT_TARGET_INVALID)
        self.assertEqual(info_arch["stage"], "binding_check")
        self.assertEqual(info_arch["reason"], "target_not_active")

        # 3) 未确认（confirmed=False）投给 0 步新窗，且已有更活跃窗口 -> 保持原有限制拒投
        code_unconf, info_unconf = adapter.deliver(
            "new-hub-active",
            "[速答] 未确认不许直接投新窗",
            peer_agent="gpt",
            binding="existing-active-1",
            confirmed=False,
            dry_run=True,
        )
        self.assertEqual(code_unconf, pa.EXIT_TARGET_INVALID)
        self.assertEqual(info_unconf["stage"], "binding_check")
        self.assertEqual(info_unconf["reason"], "chosen_not_bound")

        # 4) 0 步新窗存在时，向已绑定的在用老窗投递（confirmed=False）不被空窗顶掉（F3 口径）
        code_old, info_old = adapter.deliver(
            "existing-active-1",
            "[速答] 继续老窗",
            peer_agent="gpt",
            binding="existing-active-1",
            confirmed=False,
            dry_run=True,
        )
        self.assertEqual(code_old, pa.EXIT_OK)


if __name__ == "__main__":
    unittest.main(verbosity=2)
