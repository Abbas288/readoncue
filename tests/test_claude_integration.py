import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import claude_integration
from claude_integration import configure


class PackagedHook(unittest.TestCase):
    def test_only_installer_switches_can_edit_settings(self):
        import hook_entry

        with patch.object(hook_entry, "configure") as edit, patch.object(hook_entry.reader_hook, "main") as stop:
            for args in ([], ["--preview"], ["--connect", "extra"]):
                with patch.object(hook_entry.sys, "argv", ["ReaderHook.exe", *args]):
                    self.assertEqual(hook_entry.run(), 0)
            self.assertEqual(stop.call_count, 3)
            edit.assert_not_called()
            for flag, enable in (("--connect", True), ("--disconnect", False)):
                with patch.object(hook_entry.sys, "argv", ["ReaderHook.exe", flag]):
                    self.assertEqual(hook_entry.run(), 0)
                    edit.assert_called_with(Path.home() / ".claude" / "settings.json",
                                            Path(hook_entry.sys.executable), enable)

    def test_configuration_errors_are_visible_but_stop_always_returns_success(self):
        import hook_entry

        with patch.object(hook_entry, "configure", side_effect=ValueError()), patch.object(
                hook_entry.sys, "argv", ["ReaderHook.exe", "--connect"]):
            self.assertEqual(hook_entry.run(), 1)
        with patch.object(hook_entry.reader_hook, "main", side_effect=OSError()), patch.object(
                hook_entry.reader_hook, "log") as report, patch.object(hook_entry.sys, "argv", ["ReaderHook.exe"]):
            self.assertEqual(hook_entry.run(), 0)
            report.assert_called_once()


class ClaudeIntegration(unittest.TestCase):
    def setUp(self):
        # A Windows temp path can contain '~' even when the install path does not.
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="reader~")))
        self.settings = root / ".claude" / "settings.json"
        self.exe = Path("C:/Users/Åsa Smith/Read on Cue/app/hook/ReaderHook.exe")
        self.command = {"type": "command", "command": f'"{self.exe.as_posix()}"'}

    def write(self, data):
        self.settings.parent.mkdir(exist_ok=True)
        self.settings.write_bytes(data)

    def read(self):
        return json.loads(self.settings.read_bytes())

    def backups(self):
        return [file.read_bytes() for file in self.settings.parent.glob("*.bak")]

    def test_create_once_and_disable_without_creating_missing_settings(self):
        configure(self.settings, self.exe, False)
        self.assertFalse(self.settings.parent.exists())
        configure(self.settings, self.exe, True)
        self.assertEqual(self.read(), {"hooks": {"Stop": [{"hooks": [self.command]}]}})
        configure(self.settings, self.exe, True)
        self.assertEqual(self.backups(), [])
        configure(self.settings, self.exe, False)
        self.assertEqual(self.read(), {})
        configure(self.settings, self.exe, False)
        self.assertEqual(len(self.backups()), 1)

    def test_round_trip_preserves_other_hooks_and_backs_up_original_bytes(self):
        existing = {"permissions": {"allow": ["Read"]}, "hooks": {
            "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "other"}]}],
            "SessionStart": [{"hooks": [{"type": "command", "command": "start"}]}]}}
        original = json.dumps(existing, indent=4).encode("utf-8-sig")
        self.write(original)
        configure(self.settings, self.exe, True)
        installed = self.settings.read_bytes()
        self.assertEqual(self.read()["hooks"]["Stop"], [*existing["hooks"]["Stop"], {"hooks": [self.command]}])
        configure(self.settings, self.exe, False)
        self.assertEqual(self.read(), existing)
        self.assertCountEqual(self.backups(), [original, installed])

    def test_remove_only_our_command_if_user_added_a_sibling(self):
        other = {"type": "command", "command": '"C:/other/ReaderHook.exe"'}
        self.write(json.dumps({"hooks": {"Stop": [{"hooks": [other, self.command]}]}}).encode())
        configure(self.settings, self.exe, False)
        self.assertEqual(self.read(), {"hooks": {"Stop": [{"hooks": [other]}]}})

    def test_user_customized_registration_is_neither_duplicated_nor_removed(self):
        customized = {**self.command, "command": f"'{self.exe.as_posix()}'", "timeout": 12}
        original = json.dumps({"hooks": {"Stop": [{"hooks": [customized]}]}}).encode()
        self.write(original)
        for enable in (True, False):
            configure(self.settings, self.exe, enable)
            self.assertEqual(self.settings.read_bytes(), original)
            self.assertFalse(self.backups())

    def test_legacy_installations_are_not_reconfigured(self):
        for script in ("reader_hook.py", "las_upp.py"):
            hook = {"type": "command", "command": f'py -3.13 "C:/Home/Some Name/.claude/hooks/{script}"'}
            original = json.dumps({"hooks": {"Stop": [{"hooks": [hook]}]}}, indent=4).encode()
            self.write(original)
            for enable in (True, False):
                configure(self.settings, self.exe, enable)
                self.assertEqual(self.settings.read_bytes(), original)
                self.assertFalse(self.backups())

    def test_invalid_or_ambiguous_json_is_not_rewritten(self):
        for raw in (b'{', b'[]', b'{"a":{"b":1,"b":2}}', b'{"hooks":null}', b'{"hooks":{"Stop":{}}}',
                    b'{"hooks":{"Stop":[{}]}}', b'{"hooks":{"Stop":[{"hooks":[false]}]}}',
                    b'{"hooks":{"Stop":[{"hooks":[{"type":"command","command":42}]}]}}'):
            self.write(raw)
            for enable in (True, False):
                with self.subTest(raw=raw, enable=enable), self.assertRaises(ValueError):
                    configure(self.settings, self.exe, enable)
                self.assertEqual(self.settings.read_bytes(), raw)
                self.assertFalse(self.backups())

    def test_unsafe_shell_paths_are_rejected_before_writing(self):
        for unsafe in ("$(whoami)", "a&b", "%USER%", 'a"b', "a\rb", "a\vb", "\x60cmd\x60", ".."):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                configure(self.settings, self.exe.parent / unsafe / self.exe.name, True)
        with self.assertRaises(ValueError):
            configure(self.settings, Path("ReaderHook.exe"), True)
        self.assertFalse(self.settings.parent.exists())

    def test_concurrent_update_wins(self):
        self.write(b'{}')
        saved_read = Path.read_bytes
        edited = b'{"changed":true}'

        def edit_after_read(path):
            previous = saved_read(path)
            if path == self.settings:
                self.write(edited)
            return previous

        with patch.object(Path, "read_bytes", edit_after_read), self.assertRaises(OSError):
            configure(self.settings, self.exe, True)
        self.assertEqual(self.settings.read_bytes(), edited)
        self.assertEqual(list(self.settings.parent.iterdir()), [self.settings])

    def test_very_late_update_is_restored_from_the_atomic_backup(self):
        self.write(b'{}')
        replace = claude_integration._replace
        edited = b'{"changed":true}'

        def intervene(path, staged, backup):
            if staged.suffix == ".tmp":
                self.write(edited)
            replace(path, staged, backup)

        with patch.object(claude_integration, "_replace", intervene), self.assertRaises(OSError):
            configure(self.settings, self.exe, True)
        self.assertEqual(self.settings.read_bytes(), edited)

    def test_simultaneous_creation_cannot_overwrite_another_writer(self):
        rename = Path.rename
        edited = b'{"changed":true}'

        def intervene(path, target):
            self.write(edited)
            rename(path, target)

        with patch.object(Path, "rename", intervene), self.assertRaises(FileExistsError):
            configure(self.settings, self.exe, True)
        self.assertEqual(self.settings.read_bytes(), edited)
