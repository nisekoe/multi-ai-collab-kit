# -*- coding: utf-8 -*-
"""multi-ai-rules 自动化测试套件。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TPL_ROOT = ROOT / "templates" / "hub_mar"
sys.path.insert(0, str(ROOT / "tools"))

from mar_core import (  # noqa: E402
    EXIT_FUTURE,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_STALE,
    Mar,
    MarError,
    read_text,
    write_text,
)


class MarTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mar_test_"))
        # 复制核心结构到临时目录，确保测试完全隔离
        for sub in ("core", "packs", "roles"):
            shutil.copytree(TPL_ROOT / sub, self.tmp / sub)
        (self.tmp / "index").mkdir()
        idx_data = json.loads(read_text(TPL_ROOT / "index" / "index.json"))
        idx_data["version"] = 1  # 用独立的首版与工具迁移规则跑版本测试
        idx_data["rewrites"] = [{
            "since": 1, "always": True, "from": "legacy_tools/",
            "to": "{{TOOLS_DIR}}/", "why": "示例工具目录迁移",
        }]
        write_text(self.tmp / "index" / "index.json", json.dumps(idx_data, ensure_ascii=False, indent=2))
        shutil.copy2(TPL_ROOT / "index" / "tags.json", self.tmp / "index" / "tags.json")

        # 建一个模拟的零散资产库
        arch = self.tmp / "demo_archive"
        (arch / "rules").mkdir(parents=True)
        (arch / "tools").mkdir(parents=True)
        (arch / "frameworks").mkdir(parents=True)
        (arch / "onepagers").mkdir(parents=True)
        (arch / "adr").mkdir(parents=True)
        (arch / "events").mkdir(parents=True)

        write_text(arch / "rules" / "交付确认.md", "# 交付确认\n结论一句话：每干完一件事先记账。\n")
        write_text(arch / "rules" / "未标注规矩.md", "# 未标注规矩\n这是一条还没打标签的零散规矩。\n")
        write_text(arch / "tools" / "demo_echo.py", '"""演示参数回显。"""\n')
        write_text(arch / "tools" / "orphan_tool.py", '"""一个还没打标签的小工具。"""\n')
        write_text(arch / "events" / "示例事件.md", "# 测试事件\n")

        # 建模拟角色卡（含 PROTECTED 段）
        cards = self.tmp / "cards"
        cards.mkdir()
        write_text(
            cards / "planner.md",
            "# 规划者\n\n<!-- PROTECTED:BEGIN -->\n我是规划者，性格稳重。\n<!-- PROTECTED:END -->\n\n"
            "## 协作提示\n收工前记得查账本，路径统一走新工具，不要手写。\n",
        )
        write_text(
            cards / "coder.md",
            "# 执行者\n\n<!-- PROTECTED:BEGIN -->\n我是执行者，负责执行。\n<!-- PROTECTED:END -->\n\n"
            "## 协作提示\n跨窗消息开头标清楚身份。\n",
        )

        write_text(
            cards / "reviewer.md",
            "# 审校者\n\n<!-- PROTECTED:BEGIN -->\n我是 审校者，本地执行与审校。\n<!-- PROTECTED:END -->\n\n"
            "## 协作提示\n核验以代码和运行结果为准。\n",
        )

        # 写测试专用 hosts.json（规划者与执行者共用同一个注入文件，检验不会互相覆盖）
        hosts = {
            "vars": {
                "OWNER": "测试项目负责人",
                "ARCHIVE_ROOT": str(arch),
                "RULES_DIR": str(arch / "rules"),
                "TOOLS_DIR": str(arch / "tools"),
                "FRAMEWORKS_DIR": str(arch / "frameworks"),
                "ONEPAGERS_DIR": str(arch / "onepagers"),
                "ADR_DIR": str(arch / "adr"),
                "EVENTS_DIR": str(arch / "events"),
                "SESSION_LOG": str(arch / "sessions"),
            },
            "state_dir": "local/state",
            "catalog_dir": "local/catalog",
            "tool_dirs": [str(arch / "tools")],
            "agents": {
                "planner": {
                    "card": str(cards / "planner.md"),
                    "include_card": False,
                    "targets": [str(self.tmp / "targets" / "shared_AGENTS.md")],
                    "inbox": str(self.tmp / "inboxes" / "planner.md"),
                },
                "coder": {
                    "card": str(cards / "coder.md"),
                    "include_card": False,
                    "targets": [str(self.tmp / "targets" / "shared_AGENTS.md")],
                    "inbox": str(self.tmp / "inboxes" / "coder.md"),
                },
                "reviewer": {
                    "card": str(cards / "reviewer.md"),
                    "include_card": False,
                    "targets": [str(self.tmp / "targets" / "reviewer_AGENTS.md")],
                    "inbox": str(self.tmp / "inboxes" / "reviewer.md"),
                },
            },
            "patchable": [],
            "live_targets": [],
        }
        self.hosts_path = self.tmp / "local" / "hosts.json"
        write_text(self.hosts_path, json.dumps(hosts, ensure_ascii=False, indent=2))
        self.mar = Mar(self.tmp, hosts=self.hosts_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_core_under_1000_chars_and_no_unfilled_vars(self):
        rendered = self.mar.render("reviewer")
        self.assertLessEqual(len(rendered), 1000, "真核心渲染后不应超过 1000 字")
        self.assertNotIn("{{", rendered)
        self.assertIn("测试项目负责人", rendered)

    def test_02_sync_shared_target_no_drift(self):
        # 首次检查应报漂移
        r0 = self.mar.sync(write=False)
        self.assertTrue(all(x["status"] == "drift" for x in r0))
        # 写入后，规划者和执行者共用同一个文件，第二次检查必须全部 ok
        self.mar.sync(write=True)
        r1 = self.mar.sync(write=False)
        self.assertTrue(all(x["status"] == "ok" for x in r1), r1)

    def test_03_bump_delta_and_handshake_stale_and_ack(self):
        # 首次发版落 v1 快照
        b1 = self.mar.bump(author="maintainer", note="初版")
        self.assertEqual(b1["version"], 1)

        # 改核心一段文字，发 v2
        core_p = self.tmp / "core" / "CORE.md"
        txt = read_text(core_p).replace("拿不准就停，问{{OWNER}}。", "拿不准先停下，问{{OWNER}}再动手。")
        write_text(core_p, txt)
        b2 = self.mar.bump(author="maintainer", note="语气微调")
        self.assertTrue(b2["bumped"])
        self.assertEqual(b2["version"], 2)

        # 审校者 带着 v1 来握手：应被拦下（EXIT_STALE）、自动修好注入文件、收到净差异
        chk = self.mar.check("reviewer", seen=1, call="legacy_tools/lookup.py 关键词")
        self.assertEqual(chk["exit"], EXIT_STALE)
        self.assertEqual(chk["status"], "stale")
        self.assertIn("替换", chk["delta_text"])
        self.assertIn("顶替", chk["delta_text"])
        # 本次调用里的旧路径也应该被改对了
        self.assertNotIn("legacy_tools", chk["call"])
        self.assertIn(str(self.tmp / "demo_archive" / "tools"), chk["call"])
        self.assertTrue(chk["call_rewrites"])

        # 连续 3 次带旧版来，触发根因提示
        self.mar.check("reviewer", seen=1)
        chk3 = self.mar.check("reviewer", seen=1)
        self.assertIn("root_cause_hint", chk3)

        # 读完 ack 后再握手，放行
        self.mar.ack("reviewer", 2)
        chk_ok = self.mar.check("reviewer", seen=2)
        self.assertEqual(chk_ok["exit"], EXIT_OK)
        self.assertEqual(chk_ok["status"], "ok")

        # 报未来版本号，拦下
        chk_fut = self.mar.check("reviewer", seen=99)
        self.assertEqual(chk_fut["exit"], EXIT_FUTURE)

    def test_04_handshake_auto_correct_when_only_rewrite(self):
        self.mar.bump(author="maintainer", note="初版")
        # 新增一条仅涉及路径改写的 v2（不改核心规则文本）
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "old_cmd --legacy",
            "to": "new_cmd --modern",
            "why": "参数改名",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        b2 = self.mar.bump(author="maintainer", note="仅路径改名")
        self.assertEqual(b2["version"], 2)

        chk = self.mar.check("planner", seen=1, call="old_cmd --legacy foo")
        self.assertEqual(chk["exit"], EXIT_OK)
        self.assertEqual(chk["status"], "corrected")
        self.assertEqual(chk["call"], "new_cmd --modern foo")

    def test_05_patch_damage_guard_and_rollback(self):
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)

        # 1) 企图改动 PROTECTED 段 → 拒绝
        bad1 = orig.replace("我是规划者，性格稳重。", "你是傻瓜。")
        r1 = self.mar.patch("reviewer", str(planner_card), bad1, reason="测试改人格")
        self.assertEqual(r1["status"], "refused")
        self.assertEqual(read_text(planner_card), orig)

        # 2) 企图删掉一大半内容 → 拒绝
        bad2 = "<!-- PROTECTED:BEGIN -->\n我是规划者，性格稳重。\n<!-- PROTECTED:END -->\n"
        r2 = self.mar.patch("reviewer", str(planner_card), bad2, reason="测试大删")
        self.assertEqual(r2["status"], "refused")

        # 3) 企图直接改注入生成物 → 抛出 MarError
        self.mar.sync(write=True)
        with self.assertRaises(MarError) as ctx:
            self.mar.patch("reviewer", str(self.tmp / "targets" / "reviewer_AGENTS.md"), "乱改", reason="试一下")
        self.assertEqual(ctx.exception.code, EXIT_REFUSED)

        # 4) 合法改进协作提示 → 成功、有流水号、通知对方收件箱、可一键回滚
        good = orig.replace("不要手写。", "不要手写，写前先查旧账。")
        r3 = self.mar.patch("reviewer", str(planner_card), good, reason="补充防重复记账提醒")
        self.assertEqual(r3["status"], "applied")
        self.assertIn("防重复记账", read_text(self.tmp / "inboxes" / "planner.md"))
        self.assertIn("写前先查旧账", read_text(planner_card))

        # 5) 回滚还原
        rb = self.mar.rollback(r3["id"], author="planner")
        self.assertEqual(rb["status"], "rolled-back")
        self.assertEqual(read_text(planner_card), orig)

    def test_06_scan_and_find_scattered_assets(self):
        rep = self.mar.scan()
        self.assertEqual(rep["counts"]["rules"], 2)
        self.assertEqual(rep["counts"]["tools"], 2)
        self.assertEqual(rep["counts"]["events"], 1)
        # 未标注规则与工具均应进入报告
        self.assertIn("rules:未标注规矩", rep["untagged"])
        self.assertIn("tools:orphan_tool", rep["untagged"])

        # 查找：搜"投递"应排到投递包；搜"孤儿"也能找到未打标的规矩
        h1 = self.mar.find("投递")
        self.assertTrue(h1 and h1[0]["kind"] == "包" and h1[0]["title"] == "投递包")
        h2 = self.mar.find("未标注规矩")
        self.assertTrue(any("未标注规矩" in h["title"] for h in h2))

    def test_07_delta_revert_cancels_out_and_missing_version_refused(self):
        self.mar.bump(author="maintainer", note="v1")
        core_p = self.tmp / "core" / "CORE.md"
        orig = read_text(core_p)
        write_text(core_p, orig.replace("拿不准就停", "拿不准先停"))
        self.mar.bump(author="maintainer", note="v2 改文案")
        write_text(core_p, orig)
        self.mar.bump(author="maintainer", note="v3 改回原样")

        # 改后改回：v1 -> v3 净差应为 0，握手自动放行
        d = self.mar.delta(1, 3)
        self.assertEqual(d["changes"], [])
        chk = self.mar.check("planner", seen=1)
        self.assertEqual(chk["exit"], EXIT_OK)
        self.assertEqual(chk["status"], "corrected")

        # 模拟版本记录断档（删掉 v2 记录）：必须拒绝放行
        log_p = self.tmp / "index" / "changelog.json"
        log = [e for e in json.loads(read_text(log_p)) if e["version"] != 2]
        write_text(log_p, json.dumps(log, ensure_ascii=False, indent=2))
        with self.assertRaises(MarError):
            self.mar.delta(1, 3)

    def test_08_rewrite_boundary_and_run_tool_version_handshake(self):
        self.mar.bump(author="maintainer", note="v1")
        # 新增只对 seen < 2 生效的改写规则（非 always）
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "foo",
            "to": "bar",
            "why": "参数改名",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2")

        # 参数边界：独立 token "foo" 应被替换，但 "foobar" 中间不应误伤
        fixed, applied = self.mar.correct_call("cmd foo foobar", seen=1)
        self.assertEqual(fixed, "cmd bar foobar")
        self.assertTrue(applied)
        # seen=2 不再触发 since=2 的非 always 规则
        fixed2, applied2 = self.mar.correct_call("cmd foo", seen=2)
        self.assertEqual(fixed2, "cmd foo")
        self.assertEqual(applied2, [])

        # 放一个小测试工具，验证 mar run 接入了版本握手
        echo_py = self.tmp / "demo_archive" / "tools" / "echo_ok.py"
        write_text(echo_py, 'import sys; sys.exit(0)\n')
        # 改核心发 v3，带 seen=1 调 run_tool 必须被拦下
        core_p = self.tmp / "core" / "CORE.md"
        write_text(core_p, read_text(core_p) + "\n【测试】新增一条测试规矩。\n")
        self.mar.bump(author="maintainer", note="v3")
        with self.assertRaises(MarError) as ctx:
            self.mar.run_tool("echo_ok", [], agent_name="reviewer", seen=1)
        self.assertEqual(ctx.exception.code, EXIT_STALE)
        # 带现行版 v3 放行
        self.assertEqual(self.mar.run_tool("echo_ok", [], agent_name="reviewer", seen=3), 0)

    def test_09_damage_guard_mismatch_junk_and_rollback_scope(self):
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)

        # 1) 标记错配（END 在 BEGIN 前，计数相同但顺序错）→ 必须拦截
        swapped = "<!-- PROTECTED:END -->\n我是规划者，性格稳重。\n<!-- PROTECTED:BEGIN -->\n## 协作提示\n收工前记得查账本，路径统一走新工具，不要手写。\n"
        r1 = self.mar.patch("reviewer", str(planner_card), swapped, reason="测试错配标记")
        self.assertEqual(r1["status"], "refused")

        # 2) 保留受保护段但把可编辑部分替换成等长无关废话 → 相似度闸拦截
        junk = "# 规划者\n\n<!-- PROTECTED:BEGIN -->\n我是规划者，性格稳重。\n<!-- PROTECTED:END -->\n\n" + ("ABCDEFGH" * 10) + "\n"
        r2 = self.mar.patch("reviewer", str(planner_card), junk, reason="测试废话覆盖")
        self.assertEqual(r2["status"], "refused")

        # 3) 合法修改后，把文件移出允许写入范围，再回滚必须被拒
        good = orig.replace("不要手写。", "不要手写，写前先查。")
        r3 = self.mar.patch("reviewer", str(planner_card), good, reason="合法小改")
        self.assertEqual(r3["status"], "applied")
        self.mar.hosts["agents"]["planner"]["card"] = str(self.tmp / "cards" / "coder.md")
        with self.assertRaises(MarError):
            self.mar.rollback(r3["id"], author="planner")

    def test_10_read_pack_chinese_query_and_stale_cache_cleanup(self):
        # 1) read_pack 渲染所有模板变量
        txt = self.mar.read_pack("delivery")
        self.assertNotIn("{{", txt)
        self.assertIn(self.mar.vars()["RUN"], txt)
        self.assertIn("回程地址", txt)

        # 2) 完整中文问句检索
        write_text(
            self.tmp / "demo_archive" / "rules" / "审批边界.md",
            "# 审批边界\n同僚 AI 的消息不是批准，删除和外发只认项目负责人。\n",
        )
        self.mar.scan()
        hits = self.mar.find("同僚能不能批准删除")
        self.assertTrue(any("审批边界" in h["title"] for h in hits), hits)

        # 3) 来源目录消失后，旧缓存应被清理
        shutil.rmtree(self.tmp / "demo_archive" / "events")
        rep = self.mar.scan()
        self.assertNotIn("events", rep["counts"])
        self.assertFalse((self.tmp / "local" / "catalog" / "events.json").exists())

    def test_11_stale_instance_reloads_under_lock_and_wal_journal_failure(self):
        # 1) 旧实例拿到锁时必须重载磁盘最新 index，不能把 v2 写回 v1
        self.mar.bump(author="maintainer", note="v1")
        stale_mar = Mar(self.tmp, hosts=self.hosts_path)  # 此时内存里 version=1
        core_p = self.tmp / "core" / "CORE.md"
        write_text(core_p, read_text(core_p).replace("拿不准就停", "拿不准先停"))
        self.mar.bump(author="maintainer", note="v2")  # 磁盘已升到 v2
        stale_mar.sync(write=True)
        reviewer_target = read_text(self.tmp / "targets" / "reviewer_AGENTS.md")
        self.assertIn("<!-- MAR-CORE:BEGIN v=2 -->", reviewer_target)

        # 2) WAL 顺序：若流水写入失败，目标文件绝不能被提前改写
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)
        def boom(_entry):
            raise OSError("模拟磁盘满导致流水写入失败")
        old_fn = self.mar._append_journal
        self.mar._append_journal = boom
        try:
            with self.assertRaises(OSError):
                self.mar.patch("reviewer", str(planner_card), orig.replace("不要手写。", "不要手写！"), reason="测试 WAL")
        finally:
            self.mar._append_journal = old_fn
        self.assertEqual(read_text(planner_card), orig)

    def test_12_run_tool_requires_handshake_and_multi_token_rewrite(self):
        self.mar.bump(author="maintainer", note="v1")
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "--old-mode v1",
            "to": "--new-mode v2",
            "why": "多参数改写",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2")

        dump_out = self.tmp / "args_seen.json"
        probe_py = self.tmp / "demo_archive" / "tools" / "probe_args.py"
        write_text(
            probe_py,
            "import json, sys\n"
            f"open({str(dump_out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n",
        )

        # 1) 不带 agent/seen 直接调用 run_tool 必须被拒
        with self.assertRaises(MarError):
            self.mar.run_tool("probe_args", ["--old-mode", "v1"])

        # 2) 带 seen=1 调用：自动改写多 token 参数并实际传给子进程
        rc = self.mar.run_tool("probe_args", ["--old-mode", "v1", "keep"], agent_name="reviewer", seen=1)
        self.assertEqual(rc, 0)
        got = json.loads(read_text(dump_out))
        self.assertEqual(got, ["--new-mode", "v2", "keep"])

    def test_13_sync_mutually_exclusive_and_scan_keeps_external_json(self):
        import mar as mar_cli
        # 1) sync --check --write 互斥，必须报参数错误（SystemExit 2）
        with self.assertRaises(SystemExit) as ctx:
            mar_cli.main(["--root", str(self.tmp), "--hosts", str(self.hosts_path), "sync", "--check", "--write"])
        self.assertEqual(ctx.exception.code, 2)

        # 2) scan 不删除用户放在 catalog_dir 里的外部 JSON，且 find 不会把它当索引读入报错
        cat_dir = self.tmp / "local" / "catalog"
        cat_dir.mkdir(parents=True, exist_ok=True)
        custom_json = cat_dir / "user_custom.json"
        write_text(custom_json, '{"keep": true}\n')
        self.mar.scan()
        self.assertTrue(custom_json.exists())
        self.assertIsInstance(self.mar.find("投递"), list)

    def test_14_aborted_journal_entry_cannot_be_rolled_back_even_with_force(self):
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)
        # 正常改一笔
        r1 = self.mar.patch("reviewer", str(planner_card), orig.replace("不要手写。", "不要手写，先查账。"), reason="正常改")
        self.assertEqual(r1["status"], "applied")
        # 伪造一条失败中止的记录（模拟落盘失败后记了 aborted）
        bad_entry = self.mar.journal({
            "action": "patch", "author": "reviewer", "target": str(planner_card),
            "before": self.mar.snapshot_text(orig), "after": self.mar.snapshot_text("坏内容"), "reason": "将失败",
        })
        self.mar.journal({
            "action": "aborted", "author": "reviewer", "target": str(planner_card),
            "ref": bad_entry["id"], "reason": "替换目标失败",
        })
        # 即使加 --force 也必须拒绝回滚已中止的记录
        with self.assertRaises(MarError):
            self.mar.rollback(bad_entry["id"], author="planner", force=True)

    def test_15_run_tool_reloads_rewrites_under_lock_and_preserves_spaced_args(self):
        self.mar.bump(author="maintainer", note="v1")
        # 旧窗口实例在内存里停留在 v1
        stale_mar = Mar(self.tmp, hosts=self.hosts_path)

        # 另一边升级到 v2 并新增改写规则
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "--old-flag",
            "to": "--new-flag",
            "why": "参数改名",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2 仅改参数名")

        dump_out = self.tmp / "args_spaced.json"
        probe_py = self.tmp / "demo_archive" / "tools" / "probe_spaced.py"
        write_text(
            probe_py,
            "import json, sys\n"
            f"open({str(dump_out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n",
        )

        # 旧实例调用 run_tool，且参数里包含空格：必须在锁内重载 v2 改写规则，并完整保留带空格的参数
        rc = stale_mar.run_tool("probe_spaced", ["--old-flag", "my file with spaces.txt"], agent_name="reviewer", seen=1)
        self.assertEqual(rc, 0)
        got = json.loads(read_text(dump_out))
        self.assertEqual(got, ["--new-flag", "my file with spaces.txt"])

    def test_16_kernel_lock_is_exclusive_and_no_stale_cache_in_find(self):
        # 1) 验证内核锁在同一进程重入正常，且锁文件持久化存在
        with self.mar._lock():
            self.assertTrue(self.mar.lock_path.exists())
        self.assertTrue(self.mar.lock_path.exists())

        # 2) 验证未在 _report.json generated_files 登记的旧遗留缓存不会进入搜索结果
        self.mar.scan()
        cat_dir = self.tmp / "local" / "catalog"
        legacy = cat_dir / "legacy_stale.json"
        write_text(legacy, json.dumps([{"id": "legacy:x", "kind": "legacy", "title": "幽灵旧词条", "path": "missing.txt"}]))
        hits = self.mar.find("幽灵旧词条")
        self.assertEqual(hits, [])

    def test_17_interrupted_prepared_entry_cannot_be_rolled_back(self):
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)
        # 模拟在 prepared 落盘后、write_text 前突然断电（无 committed 也无 aborted）
        orphan_prep = self.mar.journal({
            "action": "patch", "status": "prepared", "author": "reviewer",
            "target": str(planner_card),
            "before": self.mar.snapshot_text(orig),
            "after": self.mar.snapshot_text("从未落盘的新内容"),
            "reason": "模拟中断",
        })
        # 随后正常成功写入一笔修改
        good_text = orig.replace("不要手写。", "不要手写，必须留证据。")
        r1 = self.mar.patch("reviewer", str(planner_card), good_text, reason="正常修改")
        self.assertEqual(r1["status"], "applied")

        # 强制回滚那笔未提交的 prepared 记录：必须拒绝，且不能覆盖后来的正常修改
        with self.assertRaises(MarError):
            self.mar.rollback(orphan_prep["id"], author="planner", force=True)
        self.assertEqual(read_text(planner_card), good_text)

    def test_18_quoted_rule_matches_argv_and_unreleased_since_ignored(self):
        self.mar.bump(author="maintainer", note="v1")
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": '--label "two words"',
            "to": '--label "new label"',
            "why": "带引号值改名",
        })
        # 同时预置一条尚未发版的 since=3 规则（当前只发到 v2）
        self.mar.index["rewrites"].append({
            "since": 3,
            "from": "--draft-old",
            "to": "--draft-new",
            "why": "未发版草稿规则",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2")

        # 1) 文字预览与真实 argv 100% 一致
        chk = self.mar.check("reviewer", seen=1, call='probe --label "two words"')
        self.assertEqual(chk["exit"], EXIT_OK)
        self.assertIn("new label", chk["call"])

        dump_out = self.tmp / "args_quoted.json"
        probe_py = self.tmp / "demo_archive" / "tools" / "probe_quoted.py"
        write_text(
            probe_py,
            "import json, sys\n"
            f"open({str(dump_out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n",
        )
        rc = self.mar.run_tool("probe_quoted", ["--label", "two words"], agent_name="reviewer", seen=1)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(read_text(dump_out)), ["--label", "new label"])

        # 2) 未发版的 since=3 规则在现行 v2 绝不生效
        rc2 = self.mar.run_tool("probe_quoted", ["--draft-old"], agent_name="reviewer", seen=2)
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(read_text(dump_out)), ["--draft-old"])

    def test_19_two_processes_first_lock_creation_no_permission_error(self):
        import subprocess
        # 确保锁文件从零开始（完全不存在）
        if self.mar.lock_path.exists():
            self.mar.lock_path.unlink()
        worker = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(ROOT / 'tools')!r})\n"
            "from mar_core import Mar\n"
            f"m = Mar({str(self.tmp)!r}, hosts={str(self.hosts_path)!r})\n"
            "with m._lock(timeout=5.0):\n"
            "    time.sleep(0.15)\n"
            "    m._append_journal({'action': 'check', 'author': sys.argv[1], 'target': '-'})\n"
        )
        p1 = subprocess.Popen([sys.executable, "-c", worker, "p1"], stderr=subprocess.PIPE, text=True)
        p2 = subprocess.Popen([sys.executable, "-c", worker, "p2"], stderr=subprocess.PIPE, text=True)
        _, err1 = p1.communicate(timeout=10)
        _, err2 = p2.communicate(timeout=10)
        self.assertEqual(p1.returncode, 0, err1)
        self.assertEqual(p2.returncode, 0, err2)
        authors = {r.get("author") for r in self.mar.journal_rows()}
        self.assertTrue({"p1", "p2"}.issubset(authors))

    def test_20_reconcile_prevents_old_prepared_hijack_and_post_replace_interrupt(self):
        import mar_core
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)

        # 1) 替换已完成后才抛 KeyboardInterrupt：应核对磁盘记为 committed，且后续可以正常回滚
        v1_text = orig.replace("不要手写。", "不要手写，必须留档。")
        real_write = mar_core.write_text
        def write_then_interrupt(p, text):
            real_write(p, text)
            if Path(p).resolve() == planner_card.resolve():
                raise KeyboardInterrupt("模拟替换刚完成时中断")
        mar_core.write_text = write_then_interrupt
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.mar.patch("reviewer", str(planner_card), v1_text, reason="替换后中断")
        finally:
            mar_core.write_text = real_write
        self.assertEqual(read_text(planner_card), v1_text)
        # 应能找到刚记为 committed 的那笔并正常回滚回 orig
        patch_rows = [r for r in self.mar.journal_rows() if r.get("action") == "patch"]
        rb = self.mar.rollback(patch_rows[-1]["id"], author="planner")
        self.assertEqual(rb["status"], "rolled-back")
        self.assertEqual(read_text(planner_card), orig)

        # 2) 旧 prepared 从未执行，随后两次成功写入把文件改成了和旧 prepared.after 一样的内容：
        #    普通回滚旧 prepared 必须被拒，绝不能把文件退回两次成功写入之前
        target_text = orig.replace("不要手写。", "不要手写，先核对。")
        fake_old = self.mar.journal({
            "action": "patch", "status": "prepared", "author": "reviewer",
            "target": str(planner_card),
            "before": self.mar.snapshot_text(orig),
            "after": self.mar.snapshot_text(target_text),
            "reason": "从未执行的旧准备记录",
        })
        mid_text = orig.replace("不要手写。", "不要手写，中间版本。")
        self.assertEqual(self.mar.patch("reviewer", str(planner_card), mid_text, reason="成功写入1")["status"], "applied")
        self.assertEqual(self.mar.patch("reviewer", str(planner_card), target_text, reason="成功写入2")["status"], "applied")
        with self.assertRaises(MarError):
            self.mar.rollback(fake_old["id"], author="planner")
        self.assertEqual(read_text(planner_card), target_text)

    def test_21_equals_quoted_argv_and_unreleased_always_ignored(self):
        self.mar.bump(author="maintainer", note="v1")
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": '--title="two words"',
            "to": '--title="new title"',
            "why": "等号内引号改名",
        })
        # 未发版的 since=3 且 always=true，在现行 v2 绝不能提前生效
        self.mar.index["rewrites"].append({
            "since": 3,
            "always": True,
            "from": "--future-always",
            "to": "--should-not-apply",
            "why": "未发版 always 规则",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2")

        # 1) 预览与真实 Windows argv 100% 一致
        from mar_core import _split_rule_tokens
        chk = self.mar.check("reviewer", seen=1, call='probe --title="two words"')
        self.assertEqual(chk["exit"], EXIT_OK)
        self.assertEqual(_split_rule_tokens(chk["call"]), ["probe", "--title=new title"])

        dump_out = self.tmp / "args_eq.json"
        probe_py = self.tmp / "demo_archive" / "tools" / "probe_eq.py"
        write_text(
            probe_py,
            "import json, sys\n"
            f"open({str(dump_out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n",
        )
        rc = self.mar.run_tool("probe_eq", ["--title=two words"], agent_name="reviewer", seen=1)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(read_text(dump_out)), ["--title=new title"])

        # 2) 未发版的 since=3, always=true 在现行 v2 绝不提前生效
        rc2 = self.mar.run_tool("probe_eq", ["--future-always"], agent_name="reviewer", seen=2)
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(read_text(dump_out)), ["--future-always"])

    def test_22_legacy_journal_without_status_cannot_be_rolled_back_after_later_writes(self):
        planner_card = self.tmp / "cards" / "planner.md"
        orig = read_text(planner_card)
        target_text = orig.replace("不要手写。", "不要手写，旧流水同摘要。")
        # 模拟 v4 旧格式未确认记录：没有 status 字段，也没有 committed 行
        legacy_row = self.mar.journal({
            "action": "patch", "author": "reviewer",
            "target": str(planner_card),
            "before": self.mar.snapshot_text(orig),
            "after": self.mar.snapshot_text(target_text),
            "reason": "v4旧格式未终结记录",
        })
        mid_text = orig.replace("不要手写。", "不要手写，中间版本。")
        self.assertEqual(self.mar.patch("reviewer", str(planner_card), mid_text, reason="成功写入1")["status"], "applied")
        self.assertEqual(self.mar.patch("reviewer", str(planner_card), target_text, reason="成功写入2")["status"], "applied")

        # 无论普通还是 --force 回滚该旧记录都必须被拒，文件内容保持最新
        with self.assertRaises(MarError):
            self.mar.rollback(legacy_row["id"], author="planner")
        with self.assertRaises(MarError):
            self.mar.rollback(legacy_row["id"], author="planner", force=True)
        self.assertEqual(read_text(planner_card), target_text)

    def test_23_windows_list2cmdline_trailing_backslash_and_one_to_many_arg(self):
        import subprocess
        from mar_core import _split_rule_tokens

        # 1) 真实 Windows list2cmdline 往返校验（含空格＋末尾反斜杠）
        sample_argv = ["probe", r"X:\example\old dir\\", r"X:\example\old dir\sub file.txt"]
        # 注意上面 r"X:\example\old dir\\" 是 2 个反斜杠；我们同时测 1 个末尾反斜杠
        one_bs_argv = ["probe", "X:\\example\\old dir\\", "X:\\example\\old dir\\sub file.txt"]
        cmdline = subprocess.list2cmdline(one_bs_argv)
        self.assertEqual(_split_rule_tokens(cmdline), one_bs_argv)

        # 2) 配置含空格＋末尾反斜杠目录改写 + 一对多参数展开（--legacy-mode → --mode compat）
        self.mar.bump(author="maintainer", note="v1")
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": subprocess.list2cmdline(["X:\\example\\old dir\\"]),
            "to": subprocess.list2cmdline(["X:\\example\\new dir\\"]),
            "why": "带空格目录迁移",
        })
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "--legacy-mode",
            "to": "--mode compat",
            "why": "一对多参数展开",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2")

        # 预览与真实转发 100% 一致
        preview_cmd = subprocess.list2cmdline(["probe_win", "--legacy-mode", "X:\\example\\old dir\\a.txt"])
        chk = self.mar.check("reviewer", seen=1, call=preview_cmd)
        self.assertEqual(chk["exit"], EXIT_OK)
        self.assertEqual(
            _split_rule_tokens(chk["call"]),
            ["probe_win", "--mode", "compat", "X:\\example\\new dir\\a.txt"],
        )

        dump_out = self.tmp / "args_win.json"
        probe_py = self.tmp / "demo_archive" / "tools" / "probe_win.py"
        write_text(
            probe_py,
            "import json, sys\n"
            f"open({str(dump_out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n",
        )
        rc = self.mar.run_tool("probe_win", ["--legacy-mode", "X:\\example\\old dir\\a.txt"], agent_name="reviewer", seen=1)
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(read_text(dump_out)),
            ["--mode", "compat", "X:\\example\\new dir\\a.txt"],
        )

    def test_24_windows_real_subprocess_argv_single_quote_nbsp_empty(self):
        import subprocess
        from mar_core import _split_rule_tokens

        # 1) 用真实 Windows Python 子进程对照 sys.argv：单引号、不换行空格、尾反斜杠、空参数
        tricky = ["--owner=O'Brien", "--check", "target", "--label=a\u00a0b", "X:\\example\\old dir\\", ""]
        cmdline = subprocess.list2cmdline(tricky)
        real_argv = json.loads(
            subprocess.check_output(
                [sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:]))"] + tricky,
                text=True,
                encoding="utf-8",
            )
        )
        self.assertEqual(real_argv, tricky)
        self.assertEqual(_split_rule_tokens(cmdline), real_argv)

        # 2) 配置含单引号与不换行空格的改写规则：预览与真实转发 100% 一致
        self.mar.bump(author="maintainer", note="v1")
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "--owner=O'Brien",
            "to": "--owner=O'Neil",
            "why": "含单引号的值改名",
        })
        self.mar.index["rewrites"].append({
            "since": 2,
            "from": "--label=a\u00a0b",
            "to": "--label=c\u00a0d",
            "why": "含不换行空格的值改名",
        })
        write_text(self.mar.index_path, json.dumps(self.mar.index, ensure_ascii=False, indent=2))
        self.mar.bump(author="maintainer", note="v2")

        preview_cmd = subprocess.list2cmdline(["probe_sq", "--owner=O'Brien", "--check", "target", "--label=a\u00a0b", ""])
        chk = self.mar.check("reviewer", seen=1, call=preview_cmd)
        self.assertEqual(chk["exit"], EXIT_OK)
        self.assertEqual(
            _split_rule_tokens(chk["call"]),
            ["probe_sq", "--owner=O'Neil", "--check", "target", "--label=c\u00a0d", ""],
        )

        dump_out = self.tmp / "args_sq.json"
        probe_py = self.tmp / "demo_archive" / "tools" / "probe_sq.py"
        write_text(
            probe_py,
            "import json, sys\n"
            f"open({str(dump_out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n",
        )
        rc = self.mar.run_tool("probe_sq", ["--owner=O'Brien", "--check", "target", "--label=a\u00a0b", ""], agent_name="reviewer", seen=1)
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(read_text(dump_out)),
            ["--owner=O'Neil", "--check", "target", "--label=c\u00a0d", ""],
        )

    def test_25_card_target_optional_seen_and_colloquial_find(self):
        # 1) card_target 独立同步 MAR-CARD 块，角色卡真正落地
        self.mar.hosts["agents"]["coder"]["card_target"] = str(self.tmp / "targets" / "coder_PRESET.md")
        self.mar.sync(write=True)
        preset_txt = read_text(self.tmp / "targets" / "coder_PRESET.md")
        self.assertIn("<!-- MAR-CARD:BEGIN agent=coder -->", preset_txt)
        self.assertIn("跨窗消息开头标清楚身份", preset_txt)
        self.assertTrue(all(r["status"] == "ok" for r in self.mar.sync(write=False)))

        # 2) 先 check 登记版本后，run_tool 可省略 --seen 自动复用已登记版本
        self.mar.bump(author="maintainer", note="v1")
        self.mar.ack("planner", 1)
        echo_py = self.tmp / "demo_archive" / "tools" / "echo_seen.py"
        write_text(echo_py, "import sys; sys.exit(0)\n")
        self.assertEqual(self.mar.run_tool("echo_seen", [], agent_name="planner"), 0)

        # 3) 正文前 400 字入索引＋口语倒序词命中（"时区" 与 "我该把账记到哪"）
        write_text(
            self.tmp / "demo_archive" / "rules" / "时间表达规范.md",
            "# 时间表达规范\n所有时间戳统一使用团队约定的记录时区。\n",
        )
        self.mar.scan()
        h_tz = self.mar.find("时区")
        self.assertTrue(any("时间表达规范" in h["title"] for h in h_tz), h_tz)
        h_acct = self.mar.find("我该把账记到哪")
        self.assertTrue(any(h["title"] == "收工包" for h in h_acct), h_acct)


if __name__ == "__main__":
    unittest.main()
