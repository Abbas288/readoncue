import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_support import gui, stage


class NativeSelection(unittest.TestCase):
    def test_windows_selection_with_hidden_controls(self):
        framework = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
        libraries = ("UIAutomationClient", "UIAutomationTypes", "WindowsBase",
                     "PresentationCore", "PresentationFramework")
        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / "SelectionFixture.exe"
            command = [framework / "csc.exe", "/nologo", "/codepage:65001", "/main:SelectionFixture", "/reference:System.Xaml.dll",
                       f"/out:{fixture}", *(f"/reference:{framework}/WPF/{name}.dll" for name in libraries),
                       stage / "tests/SelectionFixture.cs", stage / "src/windows/SelectionBridge.cs"]
            for args in (command, [fixture]):
                completed = subprocess.run(args, capture_output=True, timeout=20,
                                           creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertEqual(completed.stdout, "Läs bara detta. Read only this. 🦊".encode())
            self.check_hotkey_delivery(fixture)

    def check_hotkey_delivery(self, fixture):
        # Use a private Windows message queue. Never claim real shortcuts or inspect user windows.
        module = gui["desktop_selection"]
        api = Mock(wraps=gui["user32"])
        api.RegisterHotKey = Mock(return_value=True)
        api.UnregisterHotKey = Mock()
        api.SetForegroundWindow = Mock()
        controller = gui["Controller"].__new__(gui["Controller"])
        controller._closing = False
        controller._hotkey_focus = threading.Event()
        controller._hotkey_thread = None
        controller.desktop_reader = module.Reader()
        controller.read_selection = Mock()
        controller.show_tip = Mock()
        with patch.dict(gui, user32=api), patch.object(module, "BRIDGE", fixture), \
                patch.object(module, "foreground", return_value=(71, 72)):
            worker = threading.Thread(target=controller._watch_hotkeys, args=(0,), daemon=True)
            worker.start()
            try:
                deadline = time.monotonic() + 5
                while controller._hotkey_thread is None and time.monotonic() < deadline:
                    time.sleep(.005)
                self.assertIsNotNone(controller._hotkey_thread)
                self.assertTrue(api.PostThreadMessageW(controller._hotkey_thread, 0x0312, 2, 0))
                while time.monotonic() < deadline:
                    controller.receive_desktop_selection()
                    if controller.read_selection.called or controller.show_tip.called:
                        break
                    time.sleep(.01)
                controller.show_tip.assert_not_called()
                controller.read_selection.assert_called_once_with(
                    "web-local:selection", "Selection", "Läs bara detta. Read only this. 🦊")
                api.SetForegroundWindow.assert_not_called()
            finally:
                controller._closing = True
                if controller._hotkey_thread:
                    api.PostThreadMessageW(controller._hotkey_thread, 0x0012, 0, 0)
                worker.join(2)
                controller.desktop_reader.close()
            self.assertFalse(worker.is_alive())


class Capture(unittest.TestCase):
    def setUp(self):
        self.module = gui["desktop_selection"]
        self.target = (0x123456789, 0x123456790)
        self.focus = self.enterContext(patch.object(self.module, "foreground", return_value=self.target))
        self.spawn = self.enterContext(patch.object(self.module.subprocess, "Popen"))
        self.process = self.spawn.return_value
        self.process.returncode = 0
        self.reader = self.module.Reader()
        self.addCleanup(self.reader.close)

    def finish(self):
        deadline = time.monotonic() + 3
        while self.reader.busy and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(self.reader.busy)
        return self.reader.take()

    def test_only_reads_a_successful_bounded_selection_once(self):
        text = "Läs detta med åäö. Read only this. 🦊"
        self.process.communicate.return_value = text.encode(), None
        self.reader.request()
        self.assertEqual(self.finish(), ("ok", text))
        self.assertIsNone(self.reader.take())
        args, kwargs = self.spawn.call_args
        self.assertEqual(Path(args[0][0]).name, "SelectionBridge.exe")
        self.assertEqual(args[0][1:], [str(n) for n in self.target])
        self.assertLessEqual(self.process.communicate.call_args.kwargs["timeout"], 3)
        self.process.kill.assert_not_called()
        self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertFalse(kwargs.get("shell"))

    def test_unavailable_protected_and_oversize_selections_never_play(self):
        for code, data, expected in ((2, b"secret", "protected"), (1, b"old", "empty"),
                                     (3, b"long", "long"), (0, b"x"*200001, "long"),
                                     (0, b" ", "empty"), (0, bytes([255]), "unavailable")):
            with self.subTest(code=code, expected=expected):
                self.process.returncode = code
                self.process.communicate.return_value = data, None
                self.reader.request()
                self.assertEqual(self.finish(), (expected, ""))
        self.process.communicate.side_effect = [subprocess.TimeoutExpired("selection", 2), (b"", None)]
        self.reader.request()
        self.assertEqual(self.finish(), ("unavailable", ""))
        self.process.kill.assert_called_once()
        self.spawn.side_effect = FileNotFoundError()
        self.reader.request()
        self.assertEqual(self.finish(), ("unavailable", ""))

    def test_focus_change_stop_and_quit_discard_stale_results(self):
        self.process.communicate.return_value = b"old", None
        for action in ("focus", "cancel", "close"):
            self.focus.return_value = self.target
            self.reader.request()
            if action == "focus":
                self.focus.return_value = (1, 2)
            else:
                getattr(self.reader, action)()
            self.assertIsNone(self.finish())
        self.spawn.reset_mock()
        self.reader.request()
        self.assertFalse(self.reader.busy)
        self.spawn.assert_not_called()

    def test_slow_provider_is_terminated_on_repeat_stop_and_quit(self):
        for action in ("request", "cancel", "close"):
            started, release = threading.Event(), threading.Event()
            process = Mock(returncode=1)
            def blocked(timeout):
                started.set()
                release.wait(2)
                return b"", None
            process.communicate.side_effect = blocked
            process.kill.side_effect = release.set
            fresh = Mock(returncode=0)
            fresh.communicate.return_value = b"latest", None
            with patch.object(self.module.subprocess, "Popen", side_effect=[process, fresh]):
                try:
                    self.reader.request()
                    self.assertTrue(started.wait(1))
                    getattr(self.reader, action)()
                    self.assertTrue(release.wait(.25))
                    process.kill.assert_called_once()
                    self.assertEqual(self.finish(), ("ok", "latest") if action == "request" else None)
                finally:
                    release.set()

    def test_rapid_requests_keep_only_the_latest_without_blocking_hotkeys(self):
        started, release = threading.Event(), threading.Event()
        def capture(timeout):
            started.set()
            release.wait(2)
            return self.spawn.call_args.args[0][-1].encode(), None
        self.process.communicate.side_effect = capture
        self.reader.request()
        self.assertTrue(started.wait(1))
        try:
            for n in range(10, 30):
                self.focus.return_value = (1, n)
                self.reader.request()
            self.assertIsNone(self.reader.take())
            self.assertEqual(self.spawn.call_count, 1)
        finally:
            release.set()
        self.assertEqual(self.finish(), ("ok", "29"))
        self.assertEqual(self.spawn.call_count, 2)
