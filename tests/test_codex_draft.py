"""Tests for codex_draft cold-start detection and draft retry."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import codex_draft  # noqa: E402


class CodexDraftTests(unittest.TestCase):
    def test_is_codex_desktop_exe(self) -> None:
        self.assertTrue(
            codex_draft._is_codex_desktop_exe(
                r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1111.2228.0_x64__2p2nqsd0c76g0\app\ChatGPT.exe"
            )
        )
        self.assertTrue(
            codex_draft._is_codex_desktop_exe(
                r"C:\Program Files\WindowsApps\OpenAI.Codex_1.0\app\Codex.exe"
            )
        )
        self.assertFalse(codex_draft._is_codex_desktop_exe(r"C:\Windows\System32\notepad.exe"))
        self.assertFalse(codex_draft._is_codex_desktop_exe(r"C:\Users\u\AppData\Local\OpenAI\Codex\bin\codex.exe"))

    def test_request_draft_hot_start_skips_retry(self) -> None:
        with (
            mock.patch.object(codex_draft.os, "name", "nt"),
            mock.patch.object(codex_draft, "draft_link", return_value="codex://threads/new?path=x&prompt=y"),
            mock.patch.object(codex_draft, "_has_visible_codex_window", return_value=True),
            mock.patch.object(codex_draft, "activate_codex_uri") as activate_mock,
            mock.patch.object(codex_draft, "_spawn_cold_start_retry") as spawn_mock,
        ):
            codex_draft.request_draft("C:\\work", "hello")
        activate_mock.assert_called_once_with("codex://threads/new?path=x&prompt=y")
        spawn_mock.assert_not_called()

    def test_request_draft_cold_start_spawns_retry(self) -> None:
        with (
            mock.patch.object(codex_draft.os, "name", "nt"),
            mock.patch.object(codex_draft, "draft_link", return_value="codex://threads/new?path=x&prompt=y"),
            mock.patch.object(codex_draft, "_has_visible_codex_window", return_value=False),
            mock.patch.object(codex_draft, "activate_codex_uri") as activate_mock,
            mock.patch.object(codex_draft, "_spawn_cold_start_retry") as spawn_mock,
        ):
            codex_draft.request_draft("C:\\work", "hello")
        activate_mock.assert_called_once_with("codex://threads/new?path=x&prompt=y")
        spawn_mock.assert_called_once_with("codex://threads/new?path=x&prompt=y")

    def test_retry_draft_after_cold_start_reissues_once_visible(self) -> None:
        states = iter([False, False, True])
        with (
            mock.patch.object(codex_draft, "_has_visible_codex_window", side_effect=lambda: next(states, True)),
            mock.patch.object(codex_draft, "activate_codex_uri") as activate_mock,
            mock.patch.object(codex_draft.time, "sleep") as sleep_mock,
        ):
            ok = codex_draft._retry_draft_after_cold_start(
                "codex://threads/new?path=x&prompt=y",
                timeout=5.0,
                poll_interval=0.05,
                settle=0.1,
            )
        self.assertTrue(ok)
        activate_mock.assert_called_once_with("codex://threads/new?path=x&prompt=y")
        sleep_mock.assert_any_call(0.1)

    def test_retry_draft_after_cold_start_times_out(self) -> None:
        with (
            mock.patch.object(codex_draft, "_has_visible_codex_window", return_value=False),
            mock.patch.object(codex_draft, "activate_codex_uri") as activate_mock,
            mock.patch.object(codex_draft.time, "sleep"),
        ):
            ok = codex_draft._retry_draft_after_cold_start(
                "codex://threads/new?path=x&prompt=y",
                timeout=0.0,
                poll_interval=0.05,
                settle=0.1,
            )
        self.assertFalse(ok)
        activate_mock.assert_not_called()

    def test_activate_codex_uri_medium_vs_high_integrity(self) -> None:
        fake_api = mock.Mock()
        fake_api.current_integrity.return_value = codex_draft.MEDIUM_RID
        with (
            mock.patch.object(codex_draft.os, "name", "nt"),
            mock.patch.object(codex_draft, "_windows_activation", return_value=fake_api),
            mock.patch.object(codex_draft.os, "startfile", create=True) as start_mock,
        ):
            codex_draft.activate_codex_uri("codex://threads/abc")
        start_mock.assert_called_once_with("codex://threads/abc")
        fake_api.start_medium_process.assert_not_called()

        fake_api.reset_mock()
        fake_api.current_integrity.return_value = codex_draft.HIGH_RID
        with (
            mock.patch.object(codex_draft.os, "name", "nt"),
            mock.patch.object(codex_draft, "_windows_activation", return_value=fake_api),
            mock.patch.object(codex_draft, "_installed_codex_executable", return_value=Path(r"C:\Apps\ChatGPT.exe")),
            mock.patch.object(codex_draft.os, "startfile", create=True) as start_mock,
        ):
            codex_draft.activate_codex_uri("codex://threads/abc")
        start_mock.assert_not_called()
        fake_api.start_medium_process.assert_called_once_with(
            r"C:\Apps\ChatGPT.exe", ["--single-argument", "codex://threads/abc"]
        )


if __name__ == "__main__":
    unittest.main()
