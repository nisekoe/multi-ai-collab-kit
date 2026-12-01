#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline isolated security & determinism tests for tools/context_pack.py."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import context_pack as cp  # noqa: E402


class TestContextPack(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.src = self.base / "sources"
        self.out = self.base / "AI-Brain"
        self.src.mkdir(parents=True, exist_ok=True)
        self._write_clean_sources()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _w(self, rel: str, content: str | dict | list) -> Path:
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            p.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            p.write_text(content, encoding="utf-8")
        return p

    def _write_clean_sources(self) -> None:
        self._w("readme.md", "Read-only navigation for planner_bot and remote_agent.\n")
        self._w("framework.md", "Architecture overview: local hub + storage mirror + one-way doorbell.\n")
        self._w("skills.md", "Read active brief, write plain-text result to outbox, request extra context on demand.\n")
        self._w("projects.json", [
            {"id": "p-alpha", "name": "Remote Bridge", "stage": "verified", "priority": 1, "updated_date": "2026-12-01", "next_step": "Run daily checks"},
            {"id": "p-alpha", "name": "Duplicate Ignored", "stage": "draft", "priority": 2, "updated_date": "2026-11-30", "next_step": "Skip"},
        ])
        self._w("milestones.json", [
            {"id": "M01", "date": "2026-06-01", "priority": 1, "title": "Hub Restructure", "conclusion": "Unified six-zone workspace"},
            {"id": "M02", "date": "2026-12-01", "priority": 2, "title": "Async Bridge Closed", "conclusion": "Two-way storage+doorbell verified"},
        ])
        # Exact 90-day boundary around 2026-12-01: 2026-09-03 is day 90 (included), 2026-09-02 is day 91 (excluded)
        self._w("events.json", [
            {"id": "E01", "date": "2026-12-01", "priority": 1, "title": "Bridge Verified", "conclusion": "All offline checks green"},
            {"id": "E02", "date": "2026-09-03", "priority": 2, "title": "Boundary In", "conclusion": "Exactly 90th day included"},
            {"id": "E03", "date": "2026-09-02", "priority": 2, "title": "Boundary Out", "conclusion": "91st day excluded"},
        ])
        # Exact 14-day boundary around 2026-12-01: 2026-11-18 is day 14 (included), 2026-11-17 is day 15 (excluded)
        self._w("recent.json", [
            {"id": "R01", "date": "2026-12-01", "priority": 1, "status": "verified", "summary": "Published bridge v1"},
            {"id": "R02", "date": "2026-11-18", "priority": 2, "status": "verified", "summary": "Day 14 included"},
            {"id": "R03", "date": "2026-11-17", "priority": 2, "status": "verified", "summary": "Day 15 excluded"},
        ])

    def _spec(self, **overrides) -> cp.ContextPackSpec:
        kwargs = dict(
            source_root=self.src,
            output_root=self.out,
            as_of="2026-12-01",
            policy_version="1.0",
            sources={
                "readme": "readme.md",
                "framework": "framework.md",
                "skills": "skills.md",
                "projects": "projects.json",
                "milestones": "milestones.json",
                "events": "events.json",
                "recent": "recent.json",
            },
        )
        kwargs.update(overrides)
        return cp.ContextPackSpec(**kwargs)

    def test_source_admission_rejects_dirs_globs_traversal_secrets_and_binaries(self) -> None:
        (self.src / "subdir").mkdir()
        self._w("00-config/settings.json", {"a": 1})
        self._w("nested/.env", "KEY=12345")
        self._w("my_secret_notes.md", "hello")
        (self.src / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01")

        bad_paths = [
            "subdir",
            "*.md",
            "../outside.md",
            "C:\\Windows\\win.ini",
            "\\\\server\\share\\a.md",
            "00-config/settings.json",
            "nested/.env",
            "my_secret_notes.md",
            "img.png",
        ]
        for bp in bad_paths:
            with self.assertRaises(cp.SourceAdmissionError, msg=f"Should reject {bp}") as ctx:
                cp.validate_source_path(self.src, bp)
            # Diagnostics must NOT echo rejected absolute/secret paths verbatim!
            self.assertNotIn("win.ini", str(ctx.exception))
            self.assertNotIn("my_secret_notes.md", str(ctx.exception))

        # Passing a forbidden directory name directly as source_root must also be rejected!
        bad_root = self.base / "_state"
        bad_root.mkdir(parents=True, exist_ok=True)
        (bad_root / "notes.md").write_text("hello", encoding="utf-8")
        with self.assertRaises(cp.SourceAdmissionError):
            cp.validate_source_path(bad_root, "notes.md")

    def test_dual_view_blocks_obfuscated_secrets_phones_ids_without_leaking_values(self) -> None:
        # 1. Obfuscated fullwidth + zero-width OpenAI-like key in event title
        secret_tok = "sk-AbCdEfGhIjKlMnOpQrStUvWx"
        obf_tok = "ｓｋ－" + "AbCd\u200bEfGhIjKlMnOpQrStUvWx"
        self._w("events.json", [
            {"id": "E99", "date": "2026-12-01", "title": f"Leak {obf_tok}", "conclusion": "bad"},
        ])
        with self.assertRaises(cp.PolicyBlockError) as ctx:
            cp.build_pack(self._spec(), dry_run=True)
        self.assertTrue(any("OBFUSCATED" in f["rule_id"] for f in ctx.exception.findings))
        self.assertNotIn("AbCdEfGh", str(ctx.exception))
        self.assertNotIn(secret_tok, str(ctx.exception))

        # 2. Percent + HTML entity encoded credential KV
        self._write_clean_sources()
        self._w("framework.md", "Config: api%5Fkey&#61;superSecretValue999\n")
        with self.assertRaises(cp.PolicyBlockError) as ctx2:
            cp.build_pack(self._spec(), dry_run=True)
        self.assertNotIn("superSecretValue999", str(ctx2.exception))

        # 3. Credentialed URL query parameter
        self._write_clean_sources()
        self._w("framework.md", "Link: https://example.com/hook?token=abc123456789\n")
        with self.assertRaises(cp.PolicyBlockError):
            cp.build_pack(self._spec(), dry_run=True)

        # 4. Phone number hard block
        self._write_clean_sources()
        self._w("skills.md", "Call 138 0013 8000 for help.\n")
        with self.assertRaises(cp.PolicyBlockError) as ctx4:
            cp.build_pack(self._spec(), dry_run=True)
        self.assertNotIn("138", str(ctx4.exception))

        # 5. Valid checksum 18-digit resident ID hard block vs invalid checksum ignored
        # Compute valid checksum for 11010519900101123?
        prefix17 = "11010519900101123"
        weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
        chk = "10X98765432"[sum(int(prefix17[i]) * weights[i] for i in range(17)) % 11]
        valid_id = prefix17 + chk
        wrong_chk = "0" if chk != "0" else "1"
        invalid_id = prefix17 + wrong_chk
        self.assertTrue(cp.is_valid_cn_resident_id(valid_id))
        self.assertFalse(cp.is_valid_cn_resident_id(invalid_id))

        self._write_clean_sources()
        self._w("skills.md", f"Ref code {invalid_id} is just a serial.\n")
        ok = cp.build_pack(self._spec(), dry_run=True)
        self.assertTrue(ok["ok"])

        self._w("skills.md", f"Resident {valid_id} leaked.\n")
        with self.assertRaises(cp.PolicyBlockError) as ctx5:
            cp.build_pack(self._spec(), dry_run=True)
        self.assertNotIn(valid_id, str(ctx5.exception))

        # 6. Sensitive semantic JSON field blocked WITHOUT leaking raw key name in diagnostics
        self._write_clean_sources()
        secret_key = "api_key=leak_me_1234"
        self._w("projects.json", [
            {"id": "p1", "name": "Demo", "stage": "ok", "next_step": "ok", secret_key: "v", "medical": "private record"},
        ])
        with self.assertRaises(cp.PolicyBlockError) as ctx6:
            cp.build_pack(self._spec(), dry_run=True)
        self.assertNotIn("leak_me_1234", str(ctx6.exception))
        self.assertNotIn("medical", str(ctx6.exception))

        # 7. Obfuscated technical email (HTML entity) caught in normalized residual scan!
        self._write_clean_sources()
        self._w("framework.md", "Contact user&#64;example.org for details.\n")
        with self.assertRaises(cp.PolicyBlockError) as ctx7:
            cp.build_pack(self._spec(), dry_run=True)
        self.assertTrue(any("TECH_EMAIL_RESIDUAL_OBFUSCATED" in f["rule_id"] for f in ctx7.exception.findings))

    def test_technical_redaction_and_window_boundaries_and_determinism(self) -> None:
        self._w(
            "framework.md",
            r"Notify bot@example.org at 127.0.0.1:8790 or localhost:3170; path D:\work\demo\a.py and ~/local/b.md.",
        )
        # Dry-run writes ZERO files to output_root
        dr = cp.build_pack(self._spec(), dry_run=True)
        self.assertTrue(dr["ok"])
        self.assertFalse(self.out.exists())
        self.assertGreaterEqual(dr["redaction_hits"], 4)

        # Build twice with identical inputs -> byte-for-byte identical pack_id & digests
        b1 = cp.build_pack(self._spec(), dry_run=False)
        b2 = cp.build_pack(self._spec(), dry_run=False)
        self.assertEqual(b1["pack_id"], b2["pack_id"])
        self.assertEqual(b1["total_bytes"], b2["total_bytes"])
        self.assertLessEqual(b1["total_bytes"], cp.DEFAULT_TOTAL_BUDGET)

        vdir = Path(b1["version_dir"])
        fw = (vdir / "framework.md").read_text(encoding="utf-8")
        self.assertIn("[邮箱]", fw)
        self.assertIn("[本机地址]", fw)
        self.assertIn("[本机路径]", fw)
        self.assertNotIn("bot@example.org", fw)
        self.assertNotIn("127.0.0.1", fw)
        self.assertNotIn(r"D:\work", fw)

        # Exact 90-day & 14-day boundary checks
        tl = (vdir / "timeline.md").read_text(encoding="utf-8")
        self.assertIn("E01", tl)
        self.assertIn("E02", tl)
        self.assertNotIn("E03", tl)

        rc = (vdir / "recent.md").read_text(encoding="utf-8")
        self.assertIn("R01", rc)
        self.assertIn("R02", rc)
        self.assertNotIn("R03", rc)

        # Validate succeeds on clean published pack
        val = cp.validate_pack(self.out)
        self.assertTrue(val["ok"])
        self.assertEqual(val["pack_id"], b1["pack_id"])

    def test_failed_rebuild_preserves_previous_verified_manifest_and_validate_catches_tamper(self) -> None:
        first = cp.build_pack(self._spec(), dry_run=False)
        first_manifest_bytes = (self.out / "manifest.json").read_bytes()

        # Inject a high-risk secret into source and attempt rebuild
        self._w("framework.md", "PRIVATE: -----BEGIN RSA PRIVATE KEY-----\n")
        with self.assertRaises(cp.PolicyBlockError):
            cp.build_pack(self._spec(), dry_run=False)

        # Previous verified root manifest MUST remain byte-for-byte untouched!
        self.assertEqual((self.out / "manifest.json").read_bytes(), first_manifest_bytes)
        self.assertTrue(cp.validate_pack(self.out)["ok"])

        # Tampering with a published file is caught by validate_pack
        tamper_target = Path(first["version_dir"]) / "README.md"
        tamper_target.write_text("tampered!", encoding="utf-8")
        with self.assertRaises(cp.ContextPackError):
            cp.validate_pack(self.out)

    def test_validate_rejects_mismatched_pack_id_and_version_dir_and_extra_keys(self) -> None:
        v1 = cp.build_pack(self._spec(as_of="2026-12-01"), dry_run=False)
        v2 = cp.build_pack(self._spec(as_of="2026-12-02"), dry_run=False)
        self.assertNotEqual(v1["pack_id"], v2["pack_id"])

        # Cross-wire v2 manifest pack_id with v1 version_dir -> MUST be rejected!
        mpath = self.out / "manifest.json"
        mdata = json.loads(mpath.read_text(encoding="utf-8"))
        mdata["version_dir"] = f"versions/{v1['pack_id']}"
        mpath.write_text(json.dumps(mdata, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.assertRaises(cp.ContextPackError):
            cp.validate_pack(self.out)

        # Restore version_dir, add unexpected extra key -> MUST be rejected!
        mdata["version_dir"] = f"versions/{v2['pack_id']}"
        mdata["extra_untrusted"] = "13800138000"
        mpath.write_text(json.dumps(mdata, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.assertRaises(cp.ContextPackError):
            cp.validate_pack(self.out)

    def _make_dir_link(self, link_path: Path, target_path: Path) -> bool:
        import os as _os
        import subprocess as _sp
        if sys.platform == "win32":
            rc = _sp.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
                capture_output=True,
                text=True,
            ).returncode
            return rc == 0
        try:
            _os.symlink(target_path, link_path, target_is_directory=True)
            return True
        except OSError:
            return False

    def test_validate_and_cli_config_reject_directory_links(self) -> None:
        # 1. validate_pack must reject `versions` directory link pointing to another pack
        other_out = self.base / "Other-Brain"
        built = cp.build_pack(self._spec(output_root=other_out), dry_run=False)
        linked_out = self.base / "Linked-Brain"
        linked_out.mkdir(parents=True, exist_ok=True)
        (linked_out / "manifest.json").write_bytes((other_out / "manifest.json").read_bytes())
        if self._make_dir_link(linked_out / "versions", other_out / "versions"):
            with self.assertRaises(cp.ContextPackError):
                cp.validate_pack(linked_out)

        # 2. CLI config with relative source_root pointing to a directory link must be rejected!
        link_src = self.base / "src_link"
        if self._make_dir_link(link_src, self.src):
            cfg_path = self.base / "linked_cfg.json"
            cfg_path.write_text(
                json.dumps({
                    "source_root": "./src_link",
                    "output_root": str(self.base / "Out-Never-Created"),
                    "as_of": "2026-12-01",
                    "sources": {
                        "readme": "readme.md",
                        "framework": "framework.md",
                        "skills": "skills.md",
                        "projects": "projects.json",
                        "milestones": "milestones.json",
                        "events": "events.json",
                        "recent": "recent.json",
                    },
                }),
                encoding="utf-8",
            )
            spec = cp.ContextPackSpec.from_file(cfg_path)
            with self.assertRaises(cp.SourceAdmissionError):
                cp.build_pack(spec, dry_run=True)

    def test_milestone_cap_and_total_byte_budget_enforced(self) -> None:
        # 20 milestones -> capped at 15
        many_ms = [
            {"id": f"M{i:02d}", "date": "2026-01-01", "priority": i, "title": f"Milestone {i}", "conclusion": "Done"}
            for i in range(1, 21)
        ]
        self._w("milestones.json", many_ms)
        res = cp.build_pack(self._spec(), dry_run=False)
        tl = (Path(res["version_dir"]) / "timeline.md").read_text(encoding="utf-8")
        self.assertIn("M15", tl)
        self.assertNotIn("M16", tl)

        # Oversize README exceeding single-file 3,000 byte budget -> BudgetExceededError
        self._w("readme.md", "A" * 3100)
        with self.assertRaises(cp.BudgetExceededError):
            cp.build_pack(self._spec(), dry_run=True)

    def test_cli_dry_run_build_and_validate(self) -> None:
        cfg_path = self.base / "ctx.json"
        cfg_path.write_text(
            json.dumps({
                "source_root": str(self.src),
                "output_root": str(self.out),
                "as_of": "2026-12-01",
                "sources": {
                    "readme": "readme.md",
                    "framework": "framework.md",
                    "skills": "skills.md",
                    "projects": "projects.json",
                    "milestones": "milestones.json",
                    "events": "events.json",
                    "recent": "recent.json",
                },
            }),
            encoding="utf-8",
        )
        self.assertEqual(cp.main(["dry-run", "--config", str(cfg_path)]), 0)
        self.assertFalse(self.out.exists())
        self.assertEqual(cp.main(["build", "--config", str(cfg_path)]), 0)
        self.assertEqual(cp.main(["validate", "--output-root", str(self.out)]), 0)


if __name__ == "__main__":
    unittest.main()
