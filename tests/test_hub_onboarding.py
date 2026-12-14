# -*- coding: utf-8 -*-
"""v1.0 Hub 核心区初始化、重跑保真与新平台标准接入流离线测试。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


class HubAndOnboardingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mack_hub_v1_"))
        self.env = dict(os.environ)
        self.env["LOCALAPPDATA"] = str(self.tmp / "localappdata")
        self.env.pop("ARCHIVE_ROOT", None)
        self.env["PYTHONIOENCODING"] = "utf-8"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, *args],
            cwd=str(REPO),
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def test_minimal_profile_keeps_legacy_layout(self):
        hub = self.tmp / "minimal_hub"
        r = self._run(str(REPO / "init_hub.py"), str(hub))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((hub / ".archive-root.json").is_file())
        self.assertTrue((hub / "AGENTS.md").is_file())
        self.assertTrue((hub / "_state" / "通道.json").is_file())
        self.assertFalse((hub / "AI-BOOTSTRAP.md").exists())
        self.assertFalse((hub / "mar").exists())

    def test_full_profile_rerun_preserves_user_edits(self):
        hub = self.tmp / "full_hub"
        r1 = self._run(str(REPO / "init_hub.py"), str(hub), "--profile", "full", "--owner", "测试负责人")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue((hub / "AI-BOOTSTRAP.md").is_file())
        self.assertTrue((hub / "mar" / "core" / "CORE.md").is_file())
        self.assertTrue((hub / "mar" / "local" / "hosts.json").is_file())
        self.assertTrue((hub / "ledger" / "工作台结果.md").is_file())

        core_file = hub / "mar" / "core" / "CORE.md"
        custom_marker = "\n<!-- USER_CUSTOM_RULE -->\n"
        core_file.write_text(core_file.read_text(encoding="utf-8") + custom_marker, encoding="utf-8")

        # 重跑 --profile full 必须只补缺，绝不覆盖用户已改的 CORE.md
        r2 = self._run(str(REPO / "init_hub.py"), str(hub), "--profile", "full")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("USER_CUSTOM_RULE", core_file.read_text(encoding="utf-8"))

        # mar status 与 mar sync --write 均应通过
        st = self._run(str(REPO / "tools" / "mar.py"), "--root", str(hub / "mar"), "status")
        self.assertEqual(st.returncode, 0, st.stderr)
        sy = self._run(str(REPO / "tools" / "mar.py"), "--root", str(hub / "mar"), "sync", "--write")
        self.assertEqual(sy.returncode, 0, sy.stderr)

    def test_bootstrap_renders_absolute_kit_paths_and_runs_from_hub_cwd(self):
        hub = self.tmp / "fresh_user_hub"
        r = self._run(str(REPO / "init_hub.py"), str(hub), "--profile", "full", "--owner", "新手用户")
        self.assertEqual(r.returncode, 0, r.stderr)

        bootstrap = (hub / "AI-BOOTSTRAP.md").read_text(encoding="utf-8")
        self.assertNotIn("{{KIT_ROOT}}", bootstrap)
        self.assertNotIn("{{HUB_ROOT}}", bootstrap)
        self.assertNotIn("{{KIT_DISTRIBUTION_NOTE}}", bootstrap)
        self.assertIn(str(REPO), bootstrap)
        self.assertIn(str(hub.resolve()), bootstrap)
        self.assertIn("winget install", bootstrap)
        self.assertIn("Codex 桌面端", bootstrap)
        self.assertIn("互发第一条真实测试消息", bootstrap)
        self.assertIn("--bridge-token", bootstrap)
        self.assertNotIn("CLI 端", bootstrap)

        # 验证引导文档中的 CLI 开关与实际脚本入口 100% 一致（不出现未知参数退出 2）
        h_bbs = self._run(str(REPO / "tools" / "browser_bridge_server.py"), "--help")
        self.assertEqual(h_bbs.returncode, 0, h_bbs.stderr)
        self.assertIn("--token", h_bbs.stdout)
        h_ag = self._run(str(REPO / "tools" / "antigravity_direct.py"), "--help")
        self.assertEqual(h_ag.returncode, 0, h_ag.stderr)
        self.assertIn("--health", h_ag.stdout)
        self.assertIn("--list", h_ag.stdout)

        hosts = json.loads((hub / "mar" / "local" / "hosts.json").read_text(encoding="utf-8"))
        self.assertEqual(hosts["vars"]["KIT_ROOT"], str(REPO))

        # 关键回归：在 hub 工作目录（不含 tools/）下用 AI-BOOTSTRAP.md 写入的绝对路径调用 mar.py，应零路径断层
        st = subprocess.run(
            [sys.executable, str(REPO / "tools" / "mar.py"), "--root", str(hub / "mar"), "status"],
            cwd=str(hub),
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(st.returncode, 0, st.stderr)

    def test_make_release_rejects_runtime_hand_artifacts(self):
        sys.path.insert(0, str(REPO / "tools"))
        import make_release as MR
        with self.assertRaises(SystemExit) as ctx:
            MR.validate_release_files([REPO / "tools" / "local_mcp_bridge" / ".hand" / "audit" / "2026-12-11.jsonl"])
        self.assertIn("运行态目录", str(ctx.exception))
        with self.assertRaises(SystemExit) as ctx2:
            MR.validate_release_files([REPO / "tools" / "local_mcp_bridge" / "config.json"])
        self.assertIn("实机 MCP 配置", str(ctx2.exception))
        with self.assertRaises(SystemExit) as ctx_wr:
            MR.validate_release_files([REPO / "tools" / "local_mcp_bridge" / "cf_worker" / "wrangler.toml"])
        self.assertIn("实机 Worker 配置", str(ctx_wr.exception))
        for pid_json in ("fixture.pid.json", "UPPER.PID.JSON", "sub/service.Pid.Json", "session_id.txt", "sessions.json", "local_mcp_bridge.secrets.json", "local_mcp_bridge.tokens.json"):
            with self.assertRaises(SystemExit) as ctx3:
                MR.validate_release_files([REPO / pid_json])
            self.assertIn("运行态文件", str(ctx3.exception))

    def test_make_release_content_privacy_scan(self):
        sys.path.insert(0, str(REPO / "tools"))
        import make_release as MR
        sample_root = self.tmp / "scan_repo"
        sample_root.mkdir(parents=True)
        clean_file = sample_root / "clean.md"
        clean_file.write_text(
            "示例路径 C:\\Users\\<you>\\hub ，邮箱 user@example.com ，占位 token = \"your-placeholder-token\"\n",
            encoding="utf-8",
        )
        self.assertEqual(MR.scan_release_contents([clean_file], repo_root=sample_root), [])

        dirty_file = sample_root / "dirty.md"
        dirty_file.write_text(
            "泄露密钥 sk-abcdefghijklmnopqrstuvwxyz1234\n真实路径 C:\\Users\\real_person\\secret\n私密代号 secret_nickname_xyz\n",
            encoding="utf-8",
        )
        issues = MR.scan_release_contents([dirty_file], deny_terms=["secret_nickname_xyz"], repo_root=sample_root)
        joined = "\n".join(issues)
        self.assertIn("凭据格式", joined)
        self.assertIn("个人目录路径", joined)
        self.assertIn("命中库外敏感词清单", joined)

    def test_mcp_mar_exec_rejects_readonly_check_inbox_and_targets(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        hub_dir = self.tmp / "mcp_hub"
        mar_dir = hub_dir / "mar"
        ro_dir = self.tmp / "mcp_ro"
        (mar_dir / "local").mkdir(parents=True)
        ro_dir.mkdir(parents=True)
        rw_target = hub_dir / "AGENTS.md"
        rw_target.write_text("agent target\n", encoding="utf-8")
        ro_inbox = ro_dir / "bot_inbox.md"
        ro_inbox.write_text("readonly inbox\n", encoding="utf-8")
        ro_locked = ro_dir / "locked.md"
        ro_locked.write_text("locked\n", encoding="utf-8")
        hosts = {
            "vars": {"RO_DIR": str(ro_dir)},
            "state_dir": "local/state",
            "catalog_dir": "local/catalog",
            "agents": {
                "bot": {
                    "targets": [str(rw_target)],
                    "inbox": str(ro_inbox),
                }
            },
            "patchable": [str(ro_locked)],
        }
        (mar_dir / "local" / "hosts.json").write_text(
            json.dumps(hosts, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (mar_dir / "index" / "releases" / "v1").mkdir(parents=True, exist_ok=True)
        (mar_dir / "index" / "releases" / "v1" / "slices.json").write_text("{}", encoding="utf-8")
        (mar_dir / "index" / "index.json").write_text(
            json.dumps({"version": 1, "catalogs": [{"id": "rules", "root": "rules"}]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (mar_dir / "local" / "catalog").mkdir(parents=True, exist_ok=True)
        (mar_dir / "local" / "catalog" / "stale.json").write_text("[]", encoding="utf-8")
        (mar_dir / "local" / "catalog" / "_report.json").write_text(
            json.dumps({"generated_files": ["stale.json"]}, ensure_ascii=False), encoding="utf-8"
        )
        script = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { TOOLS, executeTool } from "./tools/local_mcp_bridge/tools.mjs";
import { createServer } from "./tools/local_mcp_bridge/server.mjs";
import { issueClientToken, loadMergedConfig } from "./tools/local_mcp_bridge/secrets_loader.mjs";

const hubDir = process.env.TEST_HUB;
const marDir = process.env.TEST_MAR;
const roDir = process.env.TEST_RO;
const cfg = {
  hubRoot: hubDir,
  marRoot: marDir,
  allowShellExec: false,
  roots: [
    { path: hubDir, mode: "rw" },
    { path: roDir, mode: "ro" },
  ],
};

// 1. 普通 check：注入目标可写但 inbox 只读，必须在启动子进程前被拒
const rCheck = await executeTool("mar_exec", { args: ["check", "--agent", "bot", "--seen", "1"] }, cfg);
assert.equal(rCheck.ok, false, "check with readonly inbox must be rejected");
assert.equal(rCheck.result, undefined, "check must fail before spawning mar subprocess");

// 2. check --no-fix：即使带 --no-fix，旧版握手仍写 inbox，必须在启动子进程前被拒
const rCheckNoFix = await executeTool("mar_exec", { args: ["check", "--agent", "bot", "--seen", "1", "--no-fix"] }, cfg);
assert.equal(rCheckNoFix.ok, false, "check --no-fix with readonly inbox must be rejected");
assert.equal(rCheckNoFix.result, undefined, "check --no-fix must fail before spawning mar subprocess");

// 3. 相对与变量展开的 patch --target 落在 roDir，必须在启动子进程前被拒
const relToRo = path.relative(marDir, path.join(roDir, "locked.md"));
const rPatchRel = await executeTool("mar_exec", {
  args: ["patch", "--author", "bot", "--target", relToRo, "--text", "x", "--reason", "t"],
}, cfg);
assert.equal(rPatchRel.ok, false);
assert.equal(rPatchRel.result, undefined);

const rPatchVar = await executeTool("mar_exec", {
  args: ["patch", "--author", "bot", "--target", "{{RO_DIR}}/locked.md", "--text", "x", "--reason", "t"],
}, cfg);
assert.equal(rPatchVar.ok, false);
assert.equal(rPatchVar.result, undefined);

// 4. bump（含 --no-push）：当 index/、index.json、changelog.json 或 releases/ 任一落在只读子区时必须在启动子进程前被拒
const indexDir = path.join(marDir, "index");
for (const roSub of [
  indexDir,
  path.join(indexDir, "index.json"),
  path.join(indexDir, "changelog.json"),
  path.join(indexDir, "releases"),
  path.join(indexDir, "releases", "v2"),
]) {
  const bumpCfg = {
    hubRoot: hubDir,
    marRoot: marDir,
    allowShellExec: false,
    roots: [
      { path: hubDir, mode: "rw" },
      { path: roSub, mode: "ro" },
    ],
  };
  const rBump = await executeTool("mar_exec", {
    args: ["bump", "--author", "bot", "--note", "test", "--no-push"],
  }, bumpCfg);
  assert.equal(rBump.ok, false, `bump --no-push must fail when ${roSub} is ro`);
  assert.equal(rBump.result, undefined, `bump --no-push must not spawn subprocess when ${roSub} is ro`);
}

// 4b. 首次快照缺失时（v1/slices.json 不存在），MAR 写 v1 而非 v2：若 v1 只读必须在启动前被拒
fs.unlinkSync(path.join(indexDir, "releases", "v1", "slices.json"));
const rBumpCurRo = await executeTool("mar_exec", {
  args: ["bump", "--author", "bot", "--note", "init", "--no-push"],
}, {
  hubRoot: hubDir,
  marRoot: marDir,
  allowShellExec: false,
  roots: [
    { path: hubDir, mode: "rw" },
    { path: path.join(indexDir, "releases", "v1"), mode: "ro" },
  ],
});
assert.equal(rBumpCurRo.ok, false, "bump with missing cur snapshot must reject readonly cur release dir");
assert.equal(rBumpCurRo.result, undefined);

// 4c. scan 清理 _report.json 声明的旧缓存 stale.json 时，若该旧缓存只读必须在启动前被拒（不可被 catch 吞掉）
const staleCache = path.join(marDir, "local", "catalog", "stale.json");
const rScanStaleRo = await executeTool("mar_exec", { args: ["scan"] }, {
  hubRoot: hubDir,
  marRoot: marDir,
  allowShellExec: false,
  roots: [
    { path: hubDir, mode: "rw" },
    { path: staleCache, mode: "ro" },
  ],
});
assert.equal(rScanStaleRo.ok, false, "scan with readonly stale cache must be rejected before subprocess");
assert.equal(rScanStaleRo.result, undefined);

// 4d. 异常结构双端统一拒绝：快照为 JSON null 时 bump 被拒；generated_files 为对象时 scan 被拒
fs.writeFileSync(path.join(indexDir, "releases", "v1", "slices.json"), "null\n", "utf8");
const rBumpNullSnap = await executeTool("mar_exec", {
  args: ["bump", "--author", "bot", "--note", "null-snap", "--no-push"],
}, {
  hubRoot: hubDir,
  marRoot: marDir,
  allowShellExec: false,
  roots: [{ path: hubDir, mode: "rw" }],
});
assert.equal(rBumpNullSnap.ok, false, "bump with JSON null snapshot must be rejected");
assert.equal(rBumpNullSnap.result, undefined);

fs.writeFileSync(
  path.join(marDir, "local", "catalog", "_report.json"),
  JSON.stringify({ generated_files: { "stale.json": true } }),
  "utf8"
);
const rScanObjGen = await executeTool("mar_exec", { args: ["scan"] }, {
  hubRoot: hubDir,
  marRoot: marDir,
  allowShellExec: false,
  roots: [{ path: hubDir, mode: "rw" }],
});
assert.equal(rScanObjGen.ok, false, "scan with object generated_files must be rejected");
assert.equal(rScanObjGen.result, undefined);

// 5. 全部 16 个 MCP 工具必须按 MCP 2025-11-25 实际副作用诚实声明 4 项 annotations
assert.equal(TOOLS.length, 16);
const expectedAnnotations = {
  hub_boot: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  batch_read: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  fs_list: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  fs_image: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  fast_search: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  quick_outline: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  git_inspect: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  fs_write: { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: false },
  batch_edit: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
  fs_delete: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: false },
  run_shell: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
  run_checks: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
  bg_job: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
  mar_exec: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
  collab_send: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
  hub_archive: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: false },
};
for (const t of TOOLS) {
  assert.deepEqual(t.annotations, expectedAnnotations[t.name], `${t.name} annotations mismatch`);
}

// 6. MCP 2025-11-25 完整 HTTP 多会话生命周期（独立客户端隔离、未签发 404、DELETE 204 真实失效、空 sessions.json 自愈）
const extHand = process.env.LOCAL_MCP_HAND_DIR;
const cfgLoaded = loadMergedConfig(process.env.LOCAL_MCP_CONFIG);
const tokA = issueClientToken(cfgLoaded, { clientId: "client-a", scope: "mcp" }).accessToken;
const tokB = issueClientToken(cfgLoaded, { clientId: "client-b", scope: "mcp" }).accessToken;
const srv = createServer();
await new Promise((resolve) => srv.listen(0, "127.0.0.1", resolve));
const port = srv.address().port;
const baseUrl = `http://127.0.0.1:${port}/mcp`;
try {
  const postMcp = (token, body, sid = null) =>
    fetch(baseUrl, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        authorization: `Bearer ${token}`,
        ...(sid ? { "mcp-session-id": sid } : {}),
      },
      body: JSON.stringify(body),
    });

  // 6a. 空 sessions.json 异常恢复：先预写 0 字节文件，仍可正常初始化并持久化
  fs.mkdirSync(extHand, { recursive: true });
  fs.writeFileSync(path.join(extHand, "sessions.json"), "", "utf8");

  const initA = await postMcp(tokA, { jsonrpc: "2.0", id: 1, method: "initialize", params: {} });
  assert.equal(initA.status, 200);
  const sidA = initA.headers.get("mcp-session-id");
  assert.ok(sidA && sidA.startsWith("mcp-"), "sidA issued");

  const initB = await postMcp(tokB, { jsonrpc: "2.0", id: 1, method: "initialize", params: {} });
  assert.equal(initB.status, 200);
  const sidB = initB.headers.get("mcp-session-id");
  assert.ok(sidB && sidB.startsWith("mcp-"), "sidB issued");
  assert.notEqual(sidA, sidB, "independent OAuth clients must receive distinct session IDs");

  // 6b. 缺头 400、未签发 ID 404、跨客户端冒用 404、合法主体+会话 200
  const noSid = await postMcp(tokA, { jsonrpc: "2.0", id: 2, method: "tools/list" });
  assert.equal(noSid.status, 400);
  const fakeSid = await postMcp(tokA, { jsonrpc: "2.0", id: 2, method: "tools/list" }, "mcp-never-issued-123456");
  assert.equal(fakeSid.status, 404);
  const crossClient = await postMcp(tokB, { jsonrpc: "2.0", id: 2, method: "tools/list" }, sidA);
  assert.equal(crossClient.status, 404);
  const okListA = await postMcp(tokA, { jsonrpc: "2.0", id: 2, method: "tools/list" }, sidA);
  assert.equal(okListA.status, 200);
  assert.equal(okListA.headers.get("mcp-session-id"), sidA);

  // 6c. DELETE 鉴权校验 + 真实终止会话（204 后旧 ID 变 404，不影响 sidB）
  const unauthDel = await fetch(baseUrl, { method: "DELETE", headers: { "mcp-session-id": sidA } });
  assert.equal(unauthDel.status, 401);
  const delA = await fetch(baseUrl, {
    method: "DELETE",
    headers: { authorization: `Bearer ${tokA}`, "mcp-session-id": sidA },
  });
  assert.equal(delA.status, 204);
  const afterDelA = await postMcp(tokA, { jsonrpc: "2.0", id: 3, method: "tools/list" }, sidA);
  assert.equal(afterDelA.status, 404, "terminated session must return 404");
  const stillOkB = await postMcp(tokB, { jsonrpc: "2.0", id: 3, method: "tools/list" }, sidB);
  assert.equal(stillOkB.status, 200, "other client session must remain active");

  // 6d. /health 绝不暴露 session_id
  const healthRes = await fetch(`http://127.0.0.1:${port}/health`);
  assert.equal(healthRes.status, 200);
  assert.equal(healthRes.headers.get("mcp-session-id"), null);
  const healthJson = await healthRes.json();
  assert.equal("session_id" in healthJson, false);

  // 6e. 128 条上限按活跃时间（lastSeenAt）淘汰：合法请求刷新老会话后，新会话挤出未再访问的次老会话
  const sessionsFile = path.join(extHand, "sessions.json");
  const curSessions = JSON.parse(fs.readFileSync(sessionsFile, "utf8"));
  const hashB = curSessions[sidB].principalHash;
  const seeded = {};
  seeded[sidB] = { principalHash: hashB, createdAt: "2020-01-01T00:00:00.000Z", lastSeenAt: "2020-01-01T00:00:00.000Z" };
  seeded["mcp-stale-victim-0001"] = { principalHash: hashB, createdAt: "2020-01-01T00:00:01.000Z", lastSeenAt: "2020-01-01T00:00:01.000Z" };
  for (let i = 2; i < 128; i++) {
    const ts = new Date(Date.UTC(2020, 0, 1, 0, 0, i)).toISOString();
    seeded[`mcp-filler-${String(i).padStart(4, "0")}`] = { principalHash: hashB, createdAt: ts, lastSeenAt: ts };
  }
  fs.writeFileSync(sessionsFile, JSON.stringify(seeded, null, 2) + "\n", "utf8");
  const touchOldB = await postMcp(tokB, { jsonrpc: "2.0", id: 4, method: "tools/list" }, sidB);
  assert.equal(touchOldB.status, 200);
  const init129 = await postMcp(tokA, { jsonrpc: "2.0", id: 5, method: "initialize", params: {} });
  assert.equal(init129.status, 200);
  const afterEvict = JSON.parse(fs.readFileSync(sessionsFile, "utf8"));
  assert.equal(Object.keys(afterEvict).length, 128);
  assert.ok(afterEvict[sidB], "recently active old session must be preserved");
  assert.equal(Boolean(afterEvict["mcp-stale-victim-0001"]), false, "least recently active session must be evicted");

  // 6e2. 并发多次 POST /mcp 不会因 Windows sessions.json 读写竞争报错或清空会话表
  const burst = await Promise.all(
    Array.from({ length: 10 }, (_, idx) => postMcp(tokB, { jsonrpc: "2.0", id: 100 + idx, method: "tools/list" }, sidB))
  );
  for (const r of burst) assert.equal(r.status, 200, "concurrent MCP requests must all succeed");
  const afterBurst = JSON.parse(fs.readFileSync(sessionsFile, "utf8"));
  assert.ok(afterBurst[sidB], "sessions.json must retain active session after concurrent burst");
} finally {
  await new Promise((resolve) => srv.close(resolve));
}

// 6f. hub_boot 严格只读（绝不创建/更新 agents.json）；fs_write 重复同内容幂等（不新增快照）
const bootRes = await executeTool("hub_boot", {}, {
  hubRoot: hubDir,
  marRoot: marDir,
  agentName: "bot",
  allowShellExec: false,
  roots: [{ path: hubDir, mode: "rw" }],
});
assert.equal(bootRes.ok, true);
assert.equal(bootRes.result.mar_check.mode, "readonly_status");
assert.equal(fs.existsSync(path.join(marDir, "local", "state", "agents.json")), false, "hub_boot must not create agents.json");

const idempFile = path.join(hubDir, "idempotent_note.md");
fs.writeFileSync(idempFile, "before\n", "utf8");
const snapDir = path.join(extHand, "snapshots");
const w1 = await executeTool("fs_write", { path: idempFile, content: "same-body\n" }, {
  hubRoot: hubDir,
  allowShellExec: false,
  roots: [{ path: hubDir, mode: "rw" }],
});
assert.equal(w1.ok, true);
assert.equal(w1.result.unchanged, false);
const snapCount1 = fs.existsSync(snapDir) ? fs.readdirSync(snapDir).length : 0;
assert.equal(snapCount1, 1);

const w2 = await executeTool("fs_write", { path: idempFile, content: "same-body\n" }, {
  hubRoot: hubDir,
  allowShellExec: false,
  roots: [{ path: hubDir, mode: "rw" }],
});
assert.equal(w2.ok, true);
assert.equal(w2.result.unchanged, true);
assert.equal(w2.result.snapshot, null);
const snapCount2 = fs.existsSync(snapDir) ? fs.readdirSync(snapDir).length : 0;
assert.equal(snapCount2, 1, "identical repeated fs_write must not create duplicate snapshot");

// 6g. fast_search & quick_outline 通过 cfg.fastCliPath 正确传参（不依赖环境变量）
const fakeFastCli = path.join(hubDir, "fake_fast_cli.mjs");
fs.writeFileSync(
  fakeFastCli,
  'process.stdout.write(JSON.stringify({ argv: process.argv.slice(2) }));\n',
  "utf8"
);
const oldFastEnv = process.env.LOCAL_MCP_FAST_CLI;
delete process.env.LOCAL_MCP_FAST_CLI;
try {
  const fastCfg = { hubRoot: hubDir, fastCliPath: fakeFastCli, roots: [{ path: hubDir, mode: "rw" }] };
  const sRes = await executeTool("fast_search", { cwd: hubDir, queries: [{ type: "text", pattern: "hello" }] }, fastCfg);
  assert.equal(sRes.ok, true, `fast_search with cfg.fastCliPath failed: ${JSON.stringify(sRes)}`);
  assert.ok(String(sRes.result).includes('"search"'));
  const oRes = await executeTool("quick_outline", { cwd: hubDir, paths: [idempFile] }, fastCfg);
  assert.equal(oRes.ok, true, `quick_outline with cfg.fastCliPath failed: ${JSON.stringify(oRes)}`);
  assert.ok(String(oRes.result).includes('"outline"'));
} finally {
  if (oldFastEnv !== undefined) process.env.LOCAL_MCP_FAST_CLI = oldFastEnv;
}

// 6h. cf_worker/worker.mjs：GET /mcp 透传 mcp-session-id；webSocketClose 立即退回 pending 请求
const { default: workerDefault, HubMcpBridge } = await import("./tools/local_mcp_bridge/cf_worker/worker.mjs");
let capturedAuthReq = null;
const fakeEnv = {
  AGENT_SECRET: "unit-secret",
  BRIDGE: {
    idFromName: (n) => n,
    get: () => ({
      fetch: async (req) => {
        capturedAuthReq = req;
        return new Response(JSON.stringify({ jsonrpc: "2.0", id: 0, result: {} }), { status: 200 });
      },
    }),
  },
};
const ac = new AbortController();
const getRes = await workerDefault.fetch(
  new Request("https://example.workers.dev/mcp", {
    method: "GET",
    headers: { authorization: "Bearer tok", "mcp-session-id": "mcp-test-sid-001" },
    signal: ac.signal,
  }),
  fakeEnv
);
assert.equal(getRes.status, 200);
assert.equal(capturedAuthReq.headers.get("mcp-session-id"), "mcp-test-sid-001");
assert.equal(getRes.headers.get("mcp-session-id"), "mcp-test-sid-001");
ac.abort();

const bridgeObj = new HubMcpBridge({ getWebSockets: () => [] }, fakeEnv);
let pendingReply = null;
bridgeObj.pending.set(42, (val) => { pendingReply = val; });
await bridgeObj.webSocketClose();
assert.ok(pendingReply, "webSocketClose must fail pending requests immediately");
assert.equal(pendingReply.status, 503);
assert.equal(bridgeObj.pending.size, 0);

// 7. 绝不在仓库内创建 .hand
assert.equal(fs.existsSync(path.resolve("tools/local_mcp_bridge/.hand")), false);
"""
        mcp_cfg_path = self.tmp / "mcp_test_config.json"
        mcp_cfg_path.write_text(
            json.dumps({
                "port": 0,
                "hubRoot": str(hub_dir),
                "marRoot": str(mar_dir),
                "allowShellExec": False,
                "allowAllLocalDrives": False,
                "allowLegacyMasterToken": False,
                "secretsFile": str(self.tmp / "mcp_secrets.json"),
                "tokensFile": str(self.tmp / "mcp_tokens.json"),
                "roots": [{"path": str(hub_dir), "mode": "rw"}],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        env = dict(self.env)
        env["LOCAL_MCP_CONFIG"] = str(mcp_cfg_path)
        env["LOCAL_MCP_HAND_DIR"] = str(self.tmp / "ext_hand")
        env["TEST_HUB"] = str(hub_dir)
        env["TEST_MAR"] = str(mar_dir)
        env["TEST_RO"] = str(ro_dir)
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", script],
            cwd=str(REPO),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

        # 同时核验 Python MAR 底层对同一两类异常结构（null 快照 / 对象 generated_files）亦直接拒绝
        (mar_dir / "core").mkdir(parents=True, exist_ok=True)
        (mar_dir / "core" / "CORE.md").write_text("# Core\n", encoding="utf-8")
        py_bump = self._run(
            str(REPO / "tools" / "mar.py"),
            "--root", str(mar_dir),
            "bump", "--author", "bot", "--note", "null-snap", "--no-push",
        )
        self.assertNotEqual(py_bump.returncode, 0)
        self.assertIn("发布快照格式损坏", py_bump.stderr)

        py_scan = self._run(str(REPO / "tools" / "mar.py"), "--root", str(mar_dir), "scan")
        self.assertNotEqual(py_scan.returncode, 0)
        self.assertIn("generated_files 格式损坏", py_scan.stderr)
        self.assertTrue((mar_dir / "local" / "catalog" / "stale.json").exists())

    def test_mar_write_guard_blocks_toctou_version_and_report_drift(self):
        """回归：MCP 预检通过后、MAR 取锁前状态发生漂移（版本变更/旧报告变更/细粒度只读），MAR 底层写前强制拒绝且零副作用。"""
        hub = self.tmp / "toctou_hub"
        r = self._run(str(REPO / "init_hub.py"), str(hub), "--profile", "full", "--owner", "TOCTOU测试")
        self.assertEqual(r.returncode, 0, r.stderr)
        mar_dir = hub / "mar"
        state_dir = mar_dir / "local" / "state"
        cat_dir = mar_dir / "local" / "catalog"
        index_dir = mar_dir / "index"

        # 1. bump TOCTOU：预检时仅批准了 v3（因模板当前为 v2），但执行前状态已并发推进到 v3 导致 MAR 企图写 v4（且 v4 为细粒度只读）
        idx = json.loads((index_dir / "index.json").read_text(encoding="utf-8"))
        cur_v = int(idx["version"])
        approved_v = cur_v + 1
        drifted_v = cur_v + 2
        v_drifted_dir = index_dir / "releases" / f"v{drifted_v}"
        guard_bump = {
            "roots": [
                {"real": str(hub.resolve()), "mode": "rw"},
                {"real": str(v_drifted_dir.resolve()), "mode": "ro"},
            ],
            "allow_all_local_drives": False,
            "approved_files": [
                str((state_dir / ".mar.lock").resolve()),
                str((state_dir / "journal.jsonl").resolve()),
                str((state_dir / "agents.json").resolve()),
                str((index_dir / "index.json").resolve()),
                str((index_dir / "changelog.json").resolve()),
                str((index_dir / "releases" / f"v{approved_v}" / "slices.json").resolve()),
            ],
            "approved_dirs": [str((state_dir / "snapshots").resolve())],
        }
        # 模拟预检后并发升版：index.json 变成 approved_v 且 v<approved_v>/slices.json 已存在，core 内容变更促使 MAR 选定 drifted_v
        (index_dir / "releases" / f"v{approved_v}").mkdir(parents=True, exist_ok=True)
        (index_dir / "releases" / f"v{approved_v}" / "slices.json").write_text("{}\n", encoding="utf-8")
        idx["version"] = approved_v
        (index_dir / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (mar_dir / "core" / "CORE.md").write_text("# Core\n\n【变更】并发漂移测试\n", encoding="utf-8")

        env_bump = dict(self.env)
        env_bump["MAR_WRITE_GUARD_JSON"] = json.dumps(guard_bump, ensure_ascii=False)
        pb = subprocess.run(
            [sys.executable, str(REPO / "tools" / "mar.py"), "--root", str(mar_dir), "bump", "--author", "bot", "--note", "drift", "--no-push"],
            cwd=str(REPO),
            env=env_bump,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertNotEqual(pb.returncode, 0)
        self.assertIn("MCP 写权限护栏拒绝", pb.stderr)
        self.assertFalse((v_drifted_dir / "slices.json").exists())
        self.assertEqual(json.loads((index_dir / "index.json").read_text(encoding="utf-8"))["version"], approved_v)

        # 2. scan TOCTOU：预检时仅批准清理 old_ok.json，但执行前 _report.json 被并发改为包含细粒度只读的 sneaky_ro.json
        cat_dir.mkdir(parents=True, exist_ok=True)
        sneaky_ro = cat_dir / "sneaky_ro.json"
        sneaky_ro.write_text("[]\n", encoding="utf-8")
        (cat_dir / "_report.json").write_text(
            json.dumps({"generated_files": ["sneaky_ro.json"]}, ensure_ascii=False), encoding="utf-8"
        )
        guard_scan = {
            "roots": [
                {"real": str(hub.resolve()), "mode": "rw"},
                {"real": str(sneaky_ro.resolve()), "mode": "ro"},
            ],
            "allow_all_local_drives": False,
            "approved_files": [
                str((state_dir / ".mar.lock").resolve()),
                str((cat_dir / "_report.json").resolve()),
                str((cat_dir / "old_ok.json").resolve()),
                str((cat_dir / "rules.json").resolve()),
                str((cat_dir / "tools.json").resolve()),
                str((cat_dir / "frameworks.json").resolve()),
                str((cat_dir / "onepagers.json").resolve()),
                str((cat_dir / "adr.json").resolve()),
                str((cat_dir / "events.json").resolve()),
            ],
            "approved_dirs": [str((state_dir / "snapshots").resolve())],
        }
        env_scan = dict(self.env)
        env_scan["MAR_WRITE_GUARD_JSON"] = json.dumps(guard_scan, ensure_ascii=False)
        ps = subprocess.run(
            [sys.executable, str(REPO / "tools" / "mar.py"), "--root", str(mar_dir), "scan"],
            cwd=str(REPO),
            env=env_scan,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertNotEqual(ps.returncode, 0)
        self.assertIn("MCP 写权限护栏拒绝删除只读受控路径", ps.stderr)
        self.assertTrue(sneaky_ro.exists())

        # 3. 快照目录授权范围收紧：approved_dirs 仅允许快照写入（is_snapshot=True），删除与普通写入均拒绝
        sys.path.insert(0, str(REPO / "tools"))
        import mar_core as MC
        snap_dir = (state_dir / "snapshots").resolve()
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_file = snap_dir / "abc123"
        old_guard = os.environ.get("MAR_WRITE_GUARD_JSON")
        try:
            os.environ["MAR_WRITE_GUARD_JSON"] = json.dumps({
                "roots": [{"real": str(hub.resolve()), "mode": "rw"}],
                "allow_all_local_drives": False,
                "approved_files": [],
                "approved_dirs": [str(snap_dir)],
            }, ensure_ascii=False)
            with self.assertRaises(MC.MarError):
                MC._assert_write_authorized(snap_file, is_delete=True)
            with self.assertRaises(MC.MarError):
                MC._assert_write_authorized(snap_file, is_delete=False, is_snapshot=False)
            verified_snap = MC._assert_write_authorized(snap_file, is_delete=False, is_snapshot=True)
            self.assertEqual(verified_snap, snap_file)

            # 3b. Windows 真实目录联接（NTFS Junction / 重解析点）必须被拒绝
            if os.name == "nt":
                real_dir = hub / "real_target_dir"
                real_dir.mkdir(parents=True, exist_ok=True)
                real_file = (real_dir / "data.md").resolve()
                real_file.write_text("original\n", encoding="utf-8")
                junc_dir = hub / "junc_link_dir"
                mk = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junc_dir), str(real_dir)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                self.assertEqual(mk.returncode, 0, mk.stderr + mk.stdout)
                try:
                    os.environ["MAR_WRITE_GUARD_JSON"] = json.dumps({
                        "roots": [{"real": str(hub.resolve()), "mode": "rw"}],
                        "allow_all_local_drives": False,
                        "approved_files": [str(real_file)],
                        "approved_dirs": [],
                    }, ensure_ascii=False)
                    with self.assertRaises(MC.MarError) as jctx:
                        MC._assert_write_authorized(junc_dir / "data.md")
                    self.assertIn("重解析点", str(jctx.exception))
                    self.assertEqual(real_file.read_text(encoding="utf-8"), "original\n")
                finally:
                    subprocess.run(["cmd", "/c", "rmdir", str(junc_dir)], capture_output=True)
        finally:
            if old_guard is None:
                os.environ.pop("MAR_WRITE_GUARD_JSON", None)
            else:
                os.environ["MAR_WRITE_GUARD_JSON"] = old_guard

        # 4. 正向核验 permission_scope 通用描述（不含任何私有角色标识）
        tools_mjs_txt = (REPO / "tools" / "local_mcp_bridge" / "tools.mjs").read_text(encoding="utf-8")
        self.assertIn('permission_scope: cfg.allowAllLocalDrives ? "full_pc_rw (OS core write-protected)" : "roots_only"', tools_mjs_txt)

    def test_mar_refuses_mutating_repo_template(self):
        tpl = REPO / "templates" / "hub_mar"
        for subcmd in (
            ["sync", "--write"],
            ["check", "--agent", "planner", "--seen", "1"],
            ["run", "--agent", "planner", "--seen", "1", "demo_echo"],
        ):
            r = self._run(str(REPO / "tools" / "mar.py"), "--root", str(tpl), *subcmd)
            self.assertNotEqual(r.returncode, 0, f"{subcmd} should refuse template root")
            self.assertIn("templates/hub_mar", r.stderr)

    def test_onboard_rejects_bare_dir_without_sentinel(self):
        bare = self.tmp / "bare_dir"
        bare.mkdir()
        bad = self._run(
            str(REPO / "tools" / "onboard_platform.py"),
            "--root", str(bare),
            "--agent", "web_reviewer",
            "--platform", "web-ai",
            "--dry-run",
        )
        self.assertEqual(bad.returncode, 2)
        self.assertIn("哨兵缺失", bad.stderr)

    def test_onboard_platform_full_flow_and_guards(self):
        hub = self.tmp / "team_hub"
        self.assertEqual(self._run(str(REPO / "init_hub.py"), str(hub), "--profile", "full").returncode, 0)

        # 1. dry-run 不应落盘
        dr = self._run(
            str(REPO / "tools" / "onboard_platform.py"),
            "--root", str(hub),
            "--agent", "web_reviewer",
            "--platform", "web-ai",
            "--display-name", "云端审校员",
            "--dry-run", "--json",
        )
        self.assertEqual(dr.returncode, 0, dr.stderr)
        self.assertFalse((hub / "roles" / "web_reviewer").exists())

        # 2. 外部目标未显式授权必须拒收
        outside = self.tmp / "outside.md"
        bad = self._run(
            str(REPO / "tools" / "onboard_platform.py"),
            "--root", str(hub),
            "--agent", "web_reviewer",
            "--platform", "web-ai",
            "--target", str(outside),
        )
        self.assertEqual(bad.returncode, 2)
        self.assertIn("allow-external-target", bad.stderr)

        # 3. 正式接入 web-ai 成员并跑 mar sync --write
        ok = self._run(
            str(REPO / "tools" / "onboard_platform.py"),
            "--root", str(hub),
            "--agent", "web_reviewer",
            "--platform", "web-ai",
            "--display-name", "云端审校员",
            "--json",
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        role_dir = hub / "roles" / "web_reviewer"
        self.assertTrue((role_dir / "workspace" / "notes").is_dir())
        self.assertTrue((role_dir / "workspace" / "review").is_dir())
        self.assertTrue((role_dir / "profile.md").is_file())
        self.assertTrue((role_dir / "MAR_PROMPT.md").is_file())
        self.assertTrue((role_dir / "HANDSHAKE_CHECKLIST.md").is_file())

        profile_txt = (role_dir / "profile.md").read_text(encoding="utf-8")
        self.assertIn("<!-- PROTECTED:BEGIN -->", profile_txt)
        self.assertIn("<!-- PROTECTED:END -->", profile_txt)

        hosts = json.loads((hub / "mar" / "local" / "hosts.json").read_text(encoding="utf-8"))
        self.assertIn("web_reviewer", hosts["agents"])
        self.assertIn(str(role_dir / "MAR_PROMPT.md"), hosts["agents"]["web_reviewer"]["targets"])

        sy = self._run(
            str(REPO / "tools" / "mar.py"),
            "--root", str(hub / "mar"),
            "sync", "--write", "--agent", "web_reviewer",
        )
        self.assertEqual(sy.returncode, 0, sy.stderr)
        prompt_txt = (role_dir / "MAR_PROMPT.md").read_text(encoding="utf-8")
        self.assertIn("MAR-CORE:BEGIN", prompt_txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
