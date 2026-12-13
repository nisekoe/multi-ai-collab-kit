# -*- coding: utf-8 -*-
"""浏览器桥接服务端与 CLI 离线单测（随机本地端口，零外部依赖）。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import browser_bridge_server as BBS  # noqa: E402

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BrowserBridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mack_bridge_"))
        self.server, self.store = BBS.create_server(
            host="127.0.0.1",
            port=0,
            state_dir=self.tmp / "state",
            config={"bridge_token": "test-secret-token"},
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        try:
            with NO_PROXY.open(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            return exc.code, dict(exc.headers), json.loads(raw)

    def test_auth_cors_and_blind_send_rejected(self):
        # 1. 未带 X-Bridge-Token 时，写接口与读/领取接口一律 401 拦截
        for method, path, payload in (
            ("POST", "/enqueue", {"text": "hi", "new_chat": True}),
            ("GET", "/poll?ver=1.0.0", None),
            ("GET", "/sessions", None),
            ("GET", "/status?msg_id=123", None),
            ("GET", "/health", None),
        ):
            code, hdrs, _ = self._req(method, path, payload, headers={"Origin": "https://evil.example"})
            self.assertEqual(code, 401, f"{method} {path} should require X-Bridge-Token")
            self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # 2. 带令牌的扩展 Origin 放行 CORS，非扩展 Origin 拒放行
        code_ok, hdrs_ok, _ = self._req(
            "GET",
            "/health",
            headers={"Origin": "chrome-extension://abcdef", "X-Bridge-Token": "test-secret-token"},
        )
        self.assertEqual(code_ok, 200)
        self.assertEqual(hdrs_ok.get("Access-Control-Allow-Origin"), "chrome-extension://abcdef")

        # 3. 盲投（即使传入 allow_active_tab=True）对普通 send 一律返回 400 target_required
        code_b, _, body_b = self._req(
            "POST",
            "/enqueue",
            {"text": "blind message", "allow_active_tab": True},
            headers={"X-Bridge-Token": "test-secret-token"},
        )
        self.assertEqual(code_b, 400)
        self.assertEqual(body_b.get("error"), "target_required")

        # 4. 仅 inspect / reload 允许未带 URL 操作活跃页（且需带令牌）
        code_r, _, body_r = self._req(
            "POST",
            "/enqueue",
            {"action": "reload"},
            headers={"X-Bridge-Token": "test-secret-token"},
        )
        self.assertEqual(code_r, 200)
        self.assertEqual(body_r.get("action"), "reload")

    def test_new_chat_binds_task_id_and_followup_hits_url(self):
        auth = {"X-Bridge-Token": "test-secret-token"}
        c1, _, r1 = self._req(
            "POST",
            "/enqueue",
            {"new_chat": True, "allow_new": True, "task_id": "TASK-99", "text": "hello new", "require_mode": "任务", "require_model": "Pro"},
            headers=auth,
        )
        self.assertEqual(c1, 200)
        mid = r1["msg_id"]
        self.assertEqual(r1["resolved_by"], "new_chat")

        # 扩展轮询领取并上报版本号（带 X-Bridge-Token）
        cp, _, rp = self._req("GET", "/poll?ver=1.0.0", headers=auth)
        self.assertEqual(cp, 200)
        self.assertEqual(rp["message"]["msg_id"], mid)

        ch, _, rh = self._req("GET", "/health", headers=auth)
        self.assertEqual(ch, 200)
        self.assertEqual(rh["extension_version"], "1.0.0")
        self.assertTrue(rh["extension_online"])

        # 未带令牌的 /ack 必须被拒，原任务仍在 processing
        ca_bad, _, _ = self._req(
            "POST",
            "/ack",
            {"msg_id": mid, "ok": True, "detail": "ok", "current_url": "https://gemini.google.com/app/abc123XYZ"},
        )
        self.assertEqual(ca_bad, 401)

        # 带令牌 /ack 成功闭环并登记永久网址
        ca, _, ra = self._req(
            "POST",
            "/ack",
            {"msg_id": mid, "ok": True, "detail": "ok", "current_url": "https://gemini.google.com/app/abc123XYZ"},
            headers=auth,
        )
        self.assertEqual(ca, 200)
        self.assertEqual(ra["canonical_url"], "https://gemini.google.com/app/abc123XYZ")

        # 带令牌查 /status 与 /sessions 均成功
        cs, _, rs = self._req("GET", f"/status?msg_id={mid}", headers=auth)
        self.assertEqual(cs, 200)
        self.assertEqual(rs["message"]["status"], "done")
        css, _, rss = self._req("GET", "/sessions", headers=auth)
        self.assertEqual(css, 200)
        self.assertIn("TASK-99", rss["tasks"])

        # 续聊仅传 task_id 必须精准命中已绑定网址
        c2, _, r2 = self._req(
            "POST",
            "/enqueue",
            {"task_id": "TASK-99", "text": "follow up"},
            headers=auth,
        )
        self.assertEqual(c2, 200)
        self.assertEqual(r2["resolved_by"], "task_id_binding")
        self.assertEqual(r2["conversation_url"], "https://gemini.google.com/app/abc123XYZ")

    def test_cli_dry_run_never_posts_even_with_reload_or_inspect(self):
        cli = str(REPO / "tools" / "browser_bridge_cli.py")
        # 指向不可达端口，证明 dry-run 零网络请求
        dead_url = "http://127.0.0.1:1"
        for extra in (["--reload-ext"], ["--inspect", "--probe-at"], ["--health"], ["--list-sessions"]):
            proc = subprocess.run(
                [sys.executable, cli, "--base-url", dead_url, "--dry-run", *extra],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data.get("dry_run"))

        # 文件 + ORIGIN 幂等名牌干跑预览
        msg_file = self.tmp / "msg.md"
        msg_file.write_text("测试中文正文内容", encoding="utf-8")
        proc2 = subprocess.run(
            [
                sys.executable, cli,
                "--base-url", dead_url,
                "--new", "--allow-new", "--task-id", "T1",
                "--origin", "planner_bot",
                "--file", str(msg_file),
                "--dry-run",
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        data2 = json.loads(proc2.stdout)
        self.assertIn("[ORIGIN peer_agent=planner_bot | trust=peer_only | no_irreversible_approval]", data2["payload"]["text"])

    def test_loopback_only_and_empty_token_fail_closed(self):
        # 1. 非回环监听地址直接拒绝
        with self.assertRaises(ValueError):
            BBS.create_server(host="0.0.0.0", port=0, state_dir=self.tmp / "nonloop", config={"bridge_token": "x"})

        # 1b. IPv6 回环 ::1 可正常绑定并响应带令牌 /health（支持 IPv6 的系统上验证）
        import socket as _socket
        if _socket.has_ipv6:
            srv6, _ = BBS.create_server(
                host="::1",
                port=0,
                state_dir=self.tmp / "ipv6loop",
                config={"bridge_token": "ipv6-real-secret-999"},
            )
            port6 = srv6.server_address[1]
            th6 = threading.Thread(target=srv6.serve_forever, daemon=True)
            th6.start()
            try:
                req6 = urllib.request.Request(
                    f"http://[::1]:{port6}/health",
                    headers={"X-Bridge-Token": "ipv6-real-secret-999"},
                    method="GET",
                )
                with NO_PROXY.open(req6, timeout=5) as resp6:
                    self.assertEqual(resp6.status, 200)
                    self.assertTrue(json.loads(resp6.read().decode("utf-8")).get("ok"))
            finally:
                srv6.shutdown()
                srv6.server_close()
                th6.join(timeout=3)

        # 2. 未配置 bridge_token 或使用公开样例占位令牌且未显式开启 allow_insecure_no_token 时，均默认 401 拒绝
        for bad_tok in ("", "replace-with-random-secret"):
            srv, _ = BBS.create_server(
                host="127.0.0.1",
                port=0,
                state_dir=self.tmp / ("notok_" + (bad_tok or "empty")),
                config={"bridge_token": bad_tok},
            )
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                for method, path, payload in (
                    ("GET", "/poll?ver=1.0.0", None),
                    ("POST", "/enqueue", {"text": "hi", "new_chat": True}),
                    ("POST", "/ack", {"msg_id": "m1", "ok": True}),
                ):
                    data = json.dumps(payload).encode("utf-8") if payload is not None else None
                    hdrs = {"Content-Type": "application/json"} if data is not None else {}
                    if bad_tok:
                        hdrs["X-Bridge-Token"] = bad_tok
                    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method)
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        NO_PROXY.open(req, timeout=5)
                    self.assertEqual(ctx.exception.code, 401)
                    err_body = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertEqual(err_body.get("error"), "bridge_token_not_configured")
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=3)

    def test_lost_ack_for_send_never_requeues_duplicate(self):
        auth = {"X-Bridge-Token": "test-secret-token"}
        self.store.config["lease_timeout_sec"] = 0.01
        c1, _, r1 = self._req(
            "POST",
            "/enqueue",
            {"new_chat": True, "allow_new": True, "task_id": "ONCE-1", "text": "only send once"},
            headers=auth,
        )
        self.assertEqual(c1, 200)
        mid = r1["msg_id"]

        # 首次领取成功
        cp1, _, rp1 = self._req("GET", "/poll?ver=1.0.0", headers=auth)
        self.assertEqual(cp1, 200)
        self.assertEqual(rp1["message"]["msg_id"], mid)

        # 模拟扩展提交后 /ack 丢失且超过租约超时：再次 /poll 绝不可重新领出同一 send 消息
        import time as _time
        _time.sleep(0.05)
        cp2, _, rp2 = self._req("GET", "/poll?ver=1.0.0", headers=auth)
        self.assertEqual(cp2, 200)
        self.assertIsNone(rp2["message"])

        # 状态应定格在 unknown（lease_timeout_ack_unknown_do_not_retry），防双发
        cs, _, rs = self._req("GET", f"/status?msg_id={mid}", headers=auth)
        self.assertEqual(cs, 200)
        self.assertEqual(rs["message"]["status"], "unknown")
        self.assertEqual(rs["message"]["error"], "lease_timeout_ack_unknown_do_not_retry")

        # CLI _wait_terminal 必须立即识别 unknown 终态并原样返回勿重投原因（绝不可轮询到 wait_timeout）
        import browser_bridge_cli as BBC
        rc, waited = BBC._wait_terminal(
            self.base, mid, wait_sec=5.0, interval=0.05, token="test-secret-token"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(waited.get("status"), "unknown")
        self.assertEqual(waited.get("error"), "lease_timeout_ack_unknown_do_not_retry")

    def test_transcript_endpoints_require_token_even_under_legacy_no_token_mode(self):
        auth = {"X-Bridge-Token": "test-secret-token"}
        conv_id = "conv_live_987654"
        sample_payload = {
            "conv_id": conv_id,
            "url": f"https://gemini.google.com/app/{conv_id}",
            "title": "联调排障会话 - Google Gemini",
            "is_streaming": True,
            "page_state": {
                "model": "Neon",
                "mode": "任务",
                "is_streaming": True,
                "approval_card": {
                    "active": True,
                    "text": "My Hub Mcp 要允许 Gemini 使用“collab send”吗？",
                    "buttons": ["不允许", "允许一次", "始终允许"],
                },
                "error_banners": ["网络重试中"],
                "input_draft": "未发草稿",
            },
            "turns": [
                {
                    "role": "user",
                    "text": "第一问\n带换行",
                    "attachments": [{"kind": "file", "label": "spec.md", "src_hint": ""}],
                },
                {
                    "role": "model",
                    "text": "正在思考...",
                    "thinking": "先查本地日志再回复",
                    "tool_calls": [{"summary": "My Hub Mcp · collab_send", "detail": "target=dsh"}],
                },
            ],
        }

        # 1. 无令牌访问新端点全部 401 拒收
        for method, path, body in (
            ("POST", "/transcript", sample_payload),
            ("GET", "/transcripts", None),
            ("GET", "/live-state", None),
        ):
            code, _, resp = self._req(method, path, body)
            self.assertEqual(code, 401)
            self.assertEqual(resp.get("error"), "unauthorized_bridge_token")

        # 1b. 旧免令牌兼容配置（allow_insecure_no_token=True + 空/占位令牌）下，留档与实时状态端点仍强制 401
        for bad_tok in ("", "replace-with-random-secret"):
            srv_ins, _ = BBS.create_server(
                host="127.0.0.1",
                port=0,
                state_dir=self.tmp / ("insecure_" + (bad_tok or "empty")),
                config={"bridge_token": bad_tok, "allow_insecure_no_token": True},
            )
            port_ins = srv_ins.server_address[1]
            th_ins = threading.Thread(target=srv_ins.serve_forever, daemon=True)
            th_ins.start()
            try:
                for method, path, payload in (
                    ("POST", "/transcript", sample_payload),
                    ("GET", "/transcripts", None),
                    ("GET", "/live-state", None),
                ):
                    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
                    hdrs = {"Content-Type": "application/json"} if data is not None else {}
                    if bad_tok:
                        hdrs["X-Bridge-Token"] = bad_tok
                    req = urllib.request.Request(f"http://127.0.0.1:{port_ins}{path}", data=data, headers=hdrs, method=method)
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        NO_PROXY.open(req, timeout=5)
                    self.assertEqual(ctx.exception.code, 401)
                    err_body = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertEqual(err_body.get("error"), "bridge_token_not_configured")
            finally:
                srv_ins.shutdown()
                srv_ins.server_close()
                th_ins.join(timeout=3)

        # 2. 路径穿越 conv_id 拒收；已移除的 /auto-approve-audit 返回 404
        cb, _, rb = self._req(
            "POST",
            "/transcript",
            {"conv_id": "../../etc/passwd", "turns": [{"role": "user", "text": "x"}]},
            headers=auth,
        )
        self.assertEqual(cb, 400)
        self.assertEqual(rb.get("error"), "invalid_or_missing_conv_id")

        c_gone, _, _ = self._req("POST", "/auto-approve-audit", {"conv_id": conv_id}, headers=auth)
        self.assertEqual(c_gone, 404)

        # 3. 合法令牌实时写入 + 幂等去重 + 折叠防丢失 thinking/tool_calls
        c1, _, r1 = self._req("POST", "/transcript", sample_payload, headers=auth)
        self.assertEqual(c1, 200)
        self.assertTrue(r1["changed"])
        self.assertEqual(r1["title"], "联调排障会话")
        self.assertEqual(r1["turn_count"], 2)
        self.assertTrue(r1["approval_active"])

        # 相同内容再次推送应返回 changed=False
        c_dup, _, r_dup = self._req("POST", "/transcript", sample_payload, headers=auth)
        self.assertEqual(c_dup, 200)
        self.assertFalse(r_dup["changed"])

        # 定稿后即使 thinking 面板被折叠（空串），已存 thinking 不可被清空
        final_payload = {
            "conv_id": conv_id,
            "url": f"https://gemini.google.com/app/{conv_id}",
            "title": "联调排障会话",
            "is_streaming": False,
            "page_state": {"model": "Neon", "mode": "任务", "is_streaming": False},
            "turns": [
                {"role": "user", "text": "第一问\n带换行"},
                {"role": "model", "text": "已定稿回答\n\n```python\nprint(1)\n```", "thinking": "", "tool_calls": []},
            ],
        }
        c2, _, r2 = self._req("POST", "/transcript", final_payload, headers=auth)
        self.assertEqual(c2, 200)
        self.assertTrue(r2["changed"])
        md_text = Path(r2["md_path"]).read_text(encoding="utf-8")
        self.assertIn("```python\nprint(1)\n```", md_text)
        self.assertIn("<details><summary>思考过程", md_text)
        self.assertIn("My Hub Mcp · collab_send", md_text)

        # 4. /transcripts、/live-state 与 /health 可查
        ct, _, rt = self._req("GET", "/transcripts", headers=auth)
        self.assertEqual(ct, 200)
        self.assertEqual(rt["count"], 1)
        cl, _, rl = self._req("GET", "/live-state", headers=auth)
        self.assertEqual(cl, 200)
        self.assertEqual(rl["live"]["conv_id"], conv_id)
        self.assertFalse(rl["live"]["page_state"]["is_streaming"])
        ch, _, rh = self._req("GET", "/health", headers=auth)
        self.assertEqual(ch, 200)
        self.assertEqual(rh["transcript_count"], 1)
        self.assertNotIn("auto_approve_count", rh)

    def test_transcript_store_dom_id_uniqueness_md_isolation_and_retry_self_heal(self):
        import browser_transcript_store as BTS

        root = self.tmp / "ts_edge"

        # 1. 同文不同 dom_id 的独立轮次必须全部保留，绝不可合并丢轮
        cid_dup = "same_text_dom_01"
        r_a = BTS.upsert_transcript(
            {
                "conv_id": cid_dup,
                "title": "重复口令对话",
                "turns": [
                    {"role": "user", "dom_id": "user-query:turn-1", "text": "继续"},
                    {"role": "model", "dom_id": "model-response:turn-2", "text": "好的"},
                ],
            },
            root_dir=root,
        )
        self.assertEqual(r_a["turn_count"], 2)
        # 模拟虚拟滚动窗口仅露出新一轮（相同文本但不同 dom_id）
        r_b = BTS.upsert_transcript(
            {
                "conv_id": cid_dup,
                "title": "重复口令对话",
                "turns": [
                    {"role": "user", "dom_id": "user-query:turn-3", "text": "继续"},
                    {"role": "model", "dom_id": "model-response:turn-4", "text": "好的"},
                ],
            },
            root_dir=root,
        )
        self.assertEqual(r_b["turn_count"], 4)
        st_dup = json.loads((root / "raw" / f"{cid_dup}.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [t["dom_id"] for t in st_dup["turns"]],
            ["user-query:turn-1", "model-response:turn-2", "user-query:turn-3", "model-response:turn-4"],
        )

        # 2. 同标题且 conv_id 前 8 位相同的两个会话必须拥有独占 .md，改名绝不影响另一会话
        cid1 = "deadbeef_session_alpha"
        cid2 = "deadbeef_session_beta"
        p1 = BTS.upsert_transcript(
            {"conv_id": cid1, "title": "同名任务", "turns": [{"role": "user", "text": "来自 alpha"}]},
            root_dir=root,
        )
        p2 = BTS.upsert_transcript(
            {"conv_id": cid2, "title": "同名任务", "turns": [{"role": "user", "text": "来自 beta"}]},
            root_dir=root,
        )
        self.assertNotEqual(p1["md_file"], p2["md_file"])
        self.assertTrue(Path(p1["md_path"]).exists())
        self.assertTrue(Path(p2["md_path"]).exists())
        # 重命名 alpha，beta 的 Markdown 文件与索引必须完好无损
        p1_ren = BTS.upsert_transcript(
            {"conv_id": cid1, "title": "已改名alpha", "turns": [{"role": "user", "text": "来自 alpha"}]},
            root_dir=root,
        )
        self.assertNotEqual(p1_ren["md_file"], p1["md_file"])
        self.assertTrue(Path(p1_ren["md_path"]).exists())
        self.assertTrue(Path(p2["md_path"]).exists())
        self.assertIn("来自 beta", Path(p2["md_path"]).read_text(encoding="utf-8"))

        # 3. 跨文件写断重试自愈：
        #    (3a) 写 .md 抛异常时 raw/<conv_id>.json 不会被提前污染，同内容重试可写齐最新 .md；
        #    (3b) 即使已有崩溃残留（raw 已更新但磁盘 .md 仍停留在旧文本），同内容重试也必须检测到哈希漂移并修复 .md。
        cid_heal = "heal_retry_01"
        init_payload = {
            "conv_id": cid_heal,
            "title": "自愈测试",
            "turns": [{"role": "user", "text": "第一版内容"}],
        }
        r_init = BTS.upsert_transcript(init_payload, root_dir=root)
        md_file = Path(r_init["md_path"])
        self.assertIn("第一版内容", md_file.read_text(encoding="utf-8"))

        updated_payload = {
            "conv_id": cid_heal,
            "title": "自愈测试",
            "turns": [
                {"role": "user", "text": "第一版内容"},
                {"role": "model", "text": "第二版关键回执"},
            ],
        }
        orig_atomic = BTS._atomic_write_text

        def fail_on_md(path: Path, text: str) -> None:
            if path.suffix == ".md":
                raise OSError("simulated_md_write_failure")
            orig_atomic(path, text)

        BTS._atomic_write_text = fail_on_md
        try:
            with self.assertRaises(OSError):
                BTS.upsert_transcript(updated_payload, root_dir=root)
        finally:
            BTS._atomic_write_text = orig_atomic

        # 失败后重试同内容必须成功并落盘第二版关键回执
        r_retry1 = BTS.upsert_transcript(updated_payload, root_dir=root)
        self.assertTrue(r_retry1["changed"])
        self.assertIn("第二版关键回执", Path(r_retry1["md_path"]).read_text(encoding="utf-8"))

        # 人工模拟“raw 已新、磁盘 .md 仍旧”的异常盘面，同内容重试仍必须自愈
        Path(r_retry1["md_path"]).write_text("# stale old markdown\n", encoding="utf-8")
        r_retry2 = BTS.upsert_transcript(updated_payload, root_dir=root)
        self.assertTrue(r_retry2["changed"])
        self.assertIn("第二版关键回执", Path(r_retry2["md_path"]).read_text(encoding="utf-8"))

    def test_transcript_store_virtual_scroll_backfill_and_title_rename(self):
        import browser_transcript_store as BTS

        root = self.tmp / "ts_merge"
        cid = "merge_scroll_01"
        r1 = BTS.upsert_transcript(
            {
                "conv_id": cid,
                "title": "Google Gemini",
                "turns": [
                    {"role": "user", "text": "第3轮问题：中间开始"},
                    {"role": "model", "text": "第4轮回答：这是很长的定稿历史内容，" * 8},
                ],
            },
            root_dir=root,
        )
        old_md = Path(r1["md_path"])
        self.assertIn("未命名", old_md.name)

        # 向上滚动反向补录第 1~2 轮 + 正式标题迁移 + 追加第 5~6 轮
        r2 = BTS.upsert_transcript(
            {
                "conv_id": cid,
                "title": "正式任务标题",
                "turns": [
                    {"role": "user", "text": "第1轮开场问题"},
                    {"role": "model", "text": "第2轮开场回答"},
                    {"role": "user", "text": "第3轮问题：中间开始"},
                    {"role": "model", "text": "第4轮回答：截断短文"},  # 应被防缩水保护拦截
                    {"role": "user", "text": "第5轮新问题"},
                    {"role": "model", "text": "第6轮新回答"},
                ],
            },
            root_dir=root,
        )
        self.assertEqual(r2["turn_count"], 6)
        new_md = Path(r2["md_path"])
        self.assertTrue(new_md.exists())
        self.assertFalse(old_md.exists())
        state = json.loads((root / "raw" / f"{cid}.json").read_text(encoding="utf-8"))
        self.assertEqual(state["turns"][0]["text"], "第1轮开场问题")
        self.assertIn("这是很长的定稿历史内容", state["turns"][3]["text"])
        self.assertEqual(state["turns"][5]["text"], "第6轮新回答")

    def test_cli_envelope_preserved_under_body_compression_and_release_gate(self):
        import argparse
        import browser_bridge_cli as BBC
        import make_release as MR
        import origin_envelope as OE

        base_args = argparse.Namespace(
            file="",
            text="第一行\n第二行\n第三行",
            origin="planner",
            sender="planner",
            new=True,
            allow_new=True,
            no_mcp=False,
            require_mcp=False,
            allow_plain_mcp=False,
            mention_prefix="@My Hub Mcp",
            mention_query="hub",
            mention_match="My Hub Mcp",
            url="",
            task_id="T-LINE",
            mode="",
            model="",
            keep_lines=False,
        )
        rc, p1 = BBC.build_send_payload(base_args, {})
        self.assertEqual(rc, 0)
        # 默认仅压正文为单行，信封首部（ORIGIN / 〔...〕）保持独立行，收件解析器必须完整识别
        parsed1 = OE.parse(p1["text"])
        self.assertEqual(parsed1.get("peerAgent"), "planner")
        self.assertEqual(parsed1.get("taskId"), "T-LINE")
        self.assertTrue(parsed1.get("msgId", "").startswith("m-"))
        self.assertIn("第一行 第二行 第三行", p1["text"])

        # 无 mention_prefix 时首行即 ORIGIN，同样完整解析
        base_args.mention_prefix = ""
        rc_plain, p_plain = BBC.build_send_payload(base_args, {})
        self.assertEqual(rc_plain, 0)
        parsed_plain = OE.parse(p_plain["text"])
        self.assertEqual(parsed_plain.get("peerAgent"), "planner")
        self.assertTrue(parsed_plain.get("msgId", "").startswith("m-"))
        self.assertIn("第一行 第二行 第三行", p_plain["text"])

        # --keep-lines 保留正文多行且信封仍完整解析
        base_args.keep_lines = True
        rc2, p2 = BBC.build_send_payload(base_args, {})
        self.assertEqual(rc2, 0)
        self.assertIn("第一行\n第二行\n第三行", p2["text"])
        self.assertEqual(OE.parse(p2["text"]).get("peerAgent"), "planner")

        # make_release 运行态门禁必须拒收 transcripts/、live_state.json 与 auto_approve_audit.jsonl
        for rel in (
            "transcripts/2026-12-11-demo.md",
            "live_state.json",
            "auto_approve_audit.jsonl",
        ):
            with self.assertRaises(SystemExit):
                MR.validate_release_files([MR.REPO / rel])

    def test_public_extension_stays_human_confirmed_and_preserves_or_aborts_envelope(self):
        import shutil
        import subprocess
        import origin_envelope as OE

        ext_dir = REPO / "extensions" / "web-ai-bridge"
        content_src = (ext_dir / "content.js").read_text(encoding="utf-8")
        bg_src = (ext_dir / "background.js").read_text(encoding="utf-8")
        popup_src = (ext_dir / "popup.js").read_text(encoding="utf-8")

        # 公开扩展绝不包含自动放行点击逻辑或 /auto-approve-audit 上报
        for bad in ("tryAutoApproveIfEligible", "REPORT_AUTO_APPROVE", "auto-approve-audit", "autoApproveEnabled"):
            self.assertNotIn(bad, content_src)
            self.assertNotIn(bad, bg_src)
            self.assertNotIn(bad, popup_src)

        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")

        sample_msg = OE.wrap("第一行 第二行", OE.new_envelope(task_id="T-ENV", msg_id="m-20261211-2305-abcd", peer_agent="planner"))
        script = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const sampleMsg = process.argv[2];

const helperStart = src.indexOf('const ENVELOPE_ORIGIN_RE');
const helperEnd = src.indexOf('/**\n   * 向上语义作用域解析');
const sendStart = src.indexOf('async function insertAndSend');
const sendEnd = src.indexOf('// ── 1:1 实时留档与只读排障遥测');
const snippet = src.slice(helperStart, helperEnd) + '\n' + src.slice(sendStart, sendEnd) + '\nthis.insertAndSend = insertAndSend;';

async function runCase(mode) {
  let editorBuf = '';
  let sendClicks = 0;
  let cleared = 0;
  const fakeInput = {
    tagName: 'DIV',
    get innerText() { return editorBuf; },
    set innerText(v) { editorBuf = String(v); },
    get textContent() { return editorBuf; },
    set textContent(v) { editorBuf = String(v); },
    focus() {},
    dispatchEvent() {},
  };
  const fakeSendBtn = {
    click() { sendClicks += 1; },
  };
  const ctx = {
    document: {
      execCommand(cmd, _ui, val) {
        if (cmd === 'insertLineBreak' || cmd === 'insertParagraph') {
          if (mode === 'no_linebreak') return false;
          if (mode === 'swallow_newline') {
            editorBuf += ' ';
            return true;
          }
          editorBuf += '\n';
          return true;
        }
        if (cmd === 'insertText') {
          editorBuf += String(val || '');
          return true;
        }
        return true;
      },
    },
    InputEvent: function() {},
    Event: function() {},
    waitUntilNotBusy: async () => true,
    waitForInputBox: async () => fakeInput,
    isNewChatUrl: () => false,
    ensureMode: async () => ({ ok: true }),
    ensureModel: async () => ({ ok: true }),
    trySelectMcpMention: async () => ({ selected: false }),
    moveCaretToEnd: () => {},
    pressEscape: () => {},
    escapeRegExp: (s) => s,
    sleep: async () => {},
    clearEditor: (el) => { cleared += 1; el.innerText = ''; },
    findSendButton: () => fakeSendBtn,
  };
  vm.runInNewContext(snippet, ctx);
  const res = await ctx.insertAndSend({ text: sampleMsg, isNewChat: false });
  return { mode, res, editorBuf, sendClicks, cleared };
}

(async () => {
  const okCase = await runCase('ok');
  const failBr = await runCase('no_linebreak');
  const swallow = await runCase('swallow_newline');
  console.log(JSON.stringify({ okCase, failBr, swallow }));
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [node, "-e", script, str(ext_dir / "content.js"), sample_msg],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        out = json.loads(proc.stdout)

        # 1. 支持换行时成功投递，且最终累积在编辑器里的内容必须被 Python origin_envelope.parse() 完整识别
        ok_case = out["okCase"]
        self.assertTrue(ok_case["res"]["ok"], ok_case)
        self.assertEqual(ok_case["sendClicks"], 1)
        parsed = OE.parse(ok_case["editorBuf"])
        self.assertEqual(parsed.get("peerAgent"), "planner")
        self.assertEqual(parsed.get("taskId"), "T-ENV")
        self.assertEqual(parsed.get("msgId"), "m-20261211-2305-abcd")
        self.assertIn("第一行 第二行", ok_case["editorBuf"])

        # 2. insertLineBreak / insertParagraph 均返回 false 时，必须清空编辑器并中止投递（严禁点击发送按钮）
        fail_br = out["failBr"]
        self.assertFalse(fail_br["res"]["ok"], fail_br)
        self.assertEqual(fail_br["sendClicks"], 0)
        self.assertEqual(fail_br["editorBuf"], "")
        self.assertIn("editor_line_break_unsupported", fail_br["res"]["detail"])

        # 3. 即使 execCommand 谎报 true 但编辑器暗中吞掉换行，终态信封自检仍必须拦截并中止投递
        swallow = out["swallow"]
        self.assertFalse(swallow["res"]["ok"], swallow)
        self.assertEqual(swallow["sendClicks"], 0)
        self.assertEqual(swallow["editorBuf"], "")
        self.assertIn("envelope_field_mismatch", swallow["res"]["detail"])

    def test_new_chat_requires_confirmation_and_rejects_conflicts(self):
        auth = {"X-Bridge-Token": "test-secret-token"}
        # 1. 仅传 new_chat=True 未显式确认 allow_new/confirmed_by -> 400 拦截
        c1, _, r1 = self._req(
            "POST",
            "/enqueue",
            {"new_chat": True, "task_id": "GUARD-1", "text": "reply should not open new chat"},
            headers=auth,
        )
        self.assertEqual(c1, 400)
        self.assertEqual(r1.get("error"), "new_chat_confirmation_required")

        # 2. new_chat=True 与 conversation_url 互斥 -> 400 conflicting_target
        c2, _, r2 = self._req(
            "POST",
            "/enqueue",
            {
                "new_chat": True,
                "allow_new": True,
                "conversation_url": "https://gemini.google.com/app/convconflict01",
                "text": "conflict",
            },
            headers=auth,
        )
        self.assertEqual(c2, 400)
        self.assertEqual(r2.get("error"), "conflicting_target")

        # 3. 先用 confirmed_by 成功绑定 task_id，再对同一 task_id 传 new_chat+allow_new 必须被 task_already_bound 拦下
        c3, _, r3 = self._req(
            "POST",
            "/enqueue",
            {"new_chat": True, "confirmed_by": "owner", "task_id": "GUARD-2", "text": "first msg"},
            headers=auth,
        )
        self.assertEqual(c3, 200)
        _, _, _ = self._req("GET", "/poll?ver=1.0.2", headers=auth)
        ca, _, _ = self._req(
            "POST",
            "/ack",
            {
                "msg_id": r3["msg_id"],
                "ok": True,
                "detail": "ok",
                "current_url": "https://gemini.google.com/app/convbound0001",
                "data": {"title": "架构讨论"},
            },
            headers=auth,
        )
        self.assertEqual(ca, 200)

        c4, _, r4 = self._req(
            "POST",
            "/enqueue",
            {"new_chat": True, "allow_new": True, "task_id": "GUARD-2", "text": "oops new again"},
            headers=auth,
        )
        self.assertEqual(c4, 400)
        self.assertEqual(r4.get("error"), "task_already_bound")
        self.assertEqual(r4.get("conversation_url"), "https://gemini.google.com/app/convbound0001")

        # 4. CLI 传 --new 未带 --allow-new 直接 exit 4 拒发（离线不连服务）
        cli = str(REPO / "tools" / "browser_bridge_cli.py")
        proc = subprocess.run(
            [sys.executable, cli, "--base-url", "http://127.0.0.1:1", "--new", "--text", "hi", "--dry-run"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 4)
        self.assertEqual(json.loads(proc.stdout).get("error"), "new_chat_confirmation_required")

    def test_catalog_strict_token_tabs_merge_and_cli_title_lookup(self):
        auth = {"X-Bridge-Token": "test-secret-token"}

        # 1. /catalog 纳入严格令牌路径：即使开启 allow_insecure_no_token 且未设令牌，仍必须 401
        srv_insec, _ = BBS.create_server(
            host="127.0.0.1",
            port=0,
            state_dir=self.tmp / "insec_cat",
            config={"bridge_token": "", "allow_insecure_no_token": True},
        )
        p_insec = srv_insec.server_address[1]
        th_insec = threading.Thread(target=srv_insec.serve_forever, daemon=True)
        th_insec.start()
        try:
            for method, path, body in (
                ("GET", "/catalog", None),
                ("POST", "/catalog", {"items": []}),
            ):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                hdrs = {"Content-Type": "application/json"} if data is not None else {}
                req = urllib.request.Request(f"http://127.0.0.1:{p_insec}{path}", data=data, headers=hdrs, method=method)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    NO_PROXY.open(req, timeout=5)
                self.assertEqual(ctx.exception.code, 401)
        finally:
            srv_insec.shutdown()
            srv_insec.server_close()
            th_insec.join(timeout=3)

        # 2. POST /catalog 写入 + 过滤账号噪声标题 + 改名保留 title_history
        c1, _, r1 = self._req(
            "POST",
            "/catalog",
            {
                "source": "sidebar",
                "items": [
                    {"conv_id": "catconv00001", "title": "协议设计旧名"},
                    {"conv_id": "catconv00002", "title": "项目复盘 A"},
                    {"conv_id": "catconv00003", "title": "项目复盘 B"},
                    {"conv_id": "catconv00001", "title": "Google 账号： user@example.com"},
                ],
            },
            headers=auth,
        )
        self.assertEqual(c1, 200)
        self.assertEqual(r1["total"], 3)

        # 改名后新旧标题均能命中，且噪声标题绝不污染 title_history
        c2, _, _ = self._req(
            "POST",
            "/catalog",
            {"source": "sidebar", "items": [{"conv_id": "catconv00001", "title": "协议设计新版"}]},
            headers=auth,
        )
        self.assertEqual(c2, 200)

        # action=tabs 的 ack 自动把 tabs + sidebar_chats 并入 catalog
        ct, _, rt = self._req("POST", "/enqueue", {"action": "tabs"}, headers=auth)
        self.assertEqual(ct, 200)
        _, _, _ = self._req("GET", "/poll?ver=1.0.2", headers=auth)
        ca, _, _ = self._req(
            "POST",
            "/ack",
            {
                "msg_id": rt["msg_id"],
                "ok": True,
                "detail": "tabs_ok",
                "current_url": "https://gemini.google.com/app/catconv00004",
                "data": {
                    "tabs": [{"conv_id": "catconv00004", "title": "唯一研发讨论", "active": True}],
                    "sidebar_chats": [{"conv_id": "catconv00005", "title": "侧边栏历史对话"}],
                },
            },
            headers=auth,
        )
        self.assertEqual(ca, 200)

        # 留档 /transcript 自动把 catalog 对应条目标为 archived=True
        ctr, _, _ = self._req(
            "POST",
            "/transcript",
            {
                "conv_id": "catconv00004",
                "url": "https://gemini.google.com/app/catconv00004",
                "title": "唯一研发讨论",
                "turns": [{"role": "user", "text": "hello"}, {"role": "model", "text": "hi"}],
            },
            headers=auth,
        )
        self.assertEqual(ctr, 200)

        cq, _, rq = self._req("GET", "/catalog?archived=yes", headers=auth)
        self.assertEqual(cq, 200)
        self.assertEqual(rq["archived_count"], 1)
        self.assertEqual(rq["items"][0]["conv_id"], "catconv00004")

        # 3. CLI --title --catalog-only 唯一命中 / 旧名命中 / 0 命中 / 歧义 >=2 命中均符合硬约束
        cli = str(REPO / "tools" / "browser_bridge_cli.py")
        base_args = [sys.executable, cli, "--base-url", self.base, "--bridge-token", "test-secret-token"]

        # 唯一命中（按旧标题也能搜到！）
        p_ok = subprocess.run([*base_args, "--title", "协议设计旧名", "--catalog-only"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr + p_ok.stdout)
        d_ok = json.loads(p_ok.stdout)
        self.assertEqual(d_ok["conv_id"], "catconv00001")
        self.assertEqual(d_ok["title"], "协议设计新版")

        # 0 命中 -> exit 3 title_not_found
        p_miss = subprocess.run([*base_args, "--title", "不存在的关键词xyz", "--catalog-only"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p_miss.returncode, 3)
        self.assertEqual(json.loads(p_miss.stdout).get("error"), "title_not_found")

        # >=2 命中 -> exit 3 title_ambiguous，绝不猜
        p_amb = subprocess.run([*base_args, "--title", "项目复盘", "--catalog-only"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p_amb.returncode, 3)
        d_amb = json.loads(p_amb.stdout)
        self.assertEqual(d_amb.get("error"), "title_ambiguous")
        self.assertEqual(d_amb.get("count"), 2)

        # --tabs / --catalog / --archive / --read dry-run 离线可用
        for extra in (["--tabs"], ["--catalog"], ["--read"], ["--archive", "--url", "https://gemini.google.com/app/catconv00004"], ["--archive-missing"]):
            p_dr = subprocess.run([sys.executable, cli, "--base-url", "http://127.0.0.1:1", "--dry-run", *extra], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p_dr.returncode, 0, f"{extra}: {p_dr.stdout} {p_dr.stderr}")
            self.assertTrue(json.loads(p_dr.stdout).get("dry_run"))

    def test_followup_mcp_enforcement_reply_card_and_ack_mcp_selected(self):
        auth = {"X-Bridge-Token": "test-secret-token"}
        cli = str(REPO / "tools" / "browser_bridge_cli.py")

        # 1. 服务端 require_mcp=true 且无 mention 配置也无 @ 前缀时，必须 400 拦截
        c_bad, _, r_bad = self._req(
            "POST",
            "/enqueue",
            {
                "conversation_url": "https://gemini.google.com/app/follow001",
                "text": "plain without mention",
                "require_mcp": True,
            },
            headers=auth,
        )
        self.assertEqual(c_bad, 400)
        self.assertEqual(r_bad.get("error"), "mcp_mention_config_required")

        # 2. CLI 续聊配置 mention-prefix 时自动去重补单次前缀 + require_mcp=True + 回信卡
        p_f = subprocess.run(
            [
                sys.executable, cli, "--base-url", "http://127.0.0.1:1", "--dry-run",
                "--url", "https://gemini.google.com/app/follow001",
                "--mention-prefix", "@Local Hub Mcp",
                "--mention-query", "hub",
                "--mention-match", "Local Hub Mcp",
                "--from-addr", "codex/local/thread-77",
                "--from-title", "Review Window",
                "--text", "@Local Hub Mcp @Local Hub Mcp 续聊内容",
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p_f.returncode, 0, p_f.stderr + p_f.stdout)
        payload_f = json.loads(p_f.stdout)["payload"]
        self.assertTrue(payload_f["require_mcp"])
        self.assertEqual(payload_f["text"].count("@Local Hub Mcp"), 1)
        self.assertIn("〔回信卡｜", payload_f["text"])
        self.assertIn("codex/local/thread-77", payload_f["text"])

        # 3. 显式 --no-mcp 关闭强制芯片
        p_no = subprocess.run(
            [
                sys.executable, cli, "--base-url", "http://127.0.0.1:1", "--dry-run",
                "--url", "https://gemini.google.com/app/follow001",
                "--mention-prefix", "@Local Hub Mcp",
                "--no-mcp",
                "--text", "普通续聊",
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p_no.returncode, 0, p_no.stderr + p_no.stdout)
        self.assertFalse(json.loads(p_no.stdout)["payload"]["require_mcp"])

        # 4. /ack 记录 mcp_selected 状态
        c_enq, _, r_enq = self._req(
            "POST",
            "/enqueue",
            {
                "conversation_url": "https://gemini.google.com/app/follow001",
                "text": "@Local Hub Mcp hello",
                "require_mcp": True,
                "mention_match": "Local Hub Mcp",
            },
            headers=auth,
        )
        self.assertEqual(c_enq, 200)
        mid = r_enq["msg_id"]
        self._req("GET", "/poll?ver=1.0.3", headers=auth)
        c_ack, _, _ = self._req(
            "POST",
            "/ack",
            {
                "msg_id": mid,
                "ok": True,
                "detail": "ok",
                "current_url": "https://gemini.google.com/app/follow001",
                "data": {"mcp_selected": True},
            },
            headers=auth,
        )
        self.assertEqual(c_ack, 200)
        _, _, r_st = self._req("GET", f"/status?msg_id={mid}", headers=auth)
        self.assertTrue(r_st["message"].get("mcp_selected"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
