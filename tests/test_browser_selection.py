import base64
import hashlib
import json
import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from test_support import gui, stage
h=gui["reader_hook"]


class LocalVoice(unittest.IsolatedAsyncioTestCase):
    async def test_private_text_never_reaches_edge(self):
        with patch.object(h.PiperSession,"write_clip",new=AsyncMock(side_effect=RuntimeError())),patch.object(h,"edge_speech",new_callable=AsyncMock) as edge:
            async with h.voice_session() as session:
                session.allow_edge=False
                with self.assertRaises(RuntimeError):
                    await h.synthesize("Private sample.",Path("sample.mp3"))
            edge.assert_not_awaited()


class Selection(unittest.TestCase):
    def test_manual_upgrade_reuses_the_unpacked_extension(self):
        # Exercise only the path resolver. Never install a host or touch HKCU.
        with tempfile.TemporaryDirectory() as d:
            local = Path(d)
            current = local / "Read on Cue/browser/extension"
            previous = local / "Claude Reader/browser/extension"
            legacy = local / "Claude-uppläsning/webb/tillagg"

            def resolved():
                result = subprocess.run(
                    ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
                     "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                     "& ./browser/extension-path.ps1 -Local $env:LOCALAPPDATA"],
                    cwd=stage, env={**os.environ, "LOCALAPPDATA": str(local)},
                    creationflags=subprocess.CREATE_NO_WINDOW, check=True,
                    capture_output=True, encoding="utf-8", timeout=15)
                return Path(result.stdout.strip())

            self.assertEqual(resolved(), current)
            previous.parents[1].mkdir(parents=True)
            self.assertEqual(resolved(), previous)
            legacy.parents[1].mkdir()
            previous.parent.mkdir()
            self.assertEqual(resolved(), previous)
            current.mkdir(parents=True)
            (current / "manifest.json").touch()
            self.assertEqual(resolved(), current)
            previous.mkdir(parents=True)
            (previous / "manifest.json").touch()
            self.assertEqual(resolved(), previous)
            legacy.mkdir(parents=True)
            self.assertEqual(resolved(), previous)
            (legacy / "manifest.json").touch()
            self.assertEqual(resolved(), legacy)

    def test_setup_registers_only_the_bundled_extension(self):
        browser = stage / "browser"
        host = json.loads((browser / "native-host.json").read_text("utf-8"))
        manifest = json.loads((browser / "extension/manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["name"], "Read on Cue")
        self.assertIn("Read on Cue", host["description"])
        self.assertEqual(host["name"], "se.upplasning.markering")
        digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
        extension_id = "".join(chr(ord("a") + int(n, 16)) for n in digest)
        self.assertEqual(host["allowed_origins"], [f"chrome-extension://{extension_id}/"])
        self.assertEqual(host["path"], "ReadSelection.exe")
        self.assertIn(host["name"], (browser / "extension/background.js").read_text("utf-8"))

    def test_native_message_to_source_menu_and_back(self):
        self.check_selection("title", "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/", "--parent-window=0")

    def test_existing_extension_can_still_send_selections(self):
        for folder in ("Claude Reader", "Claude-uppläsning"):
            with self.subTest(folder=folder):
                self.check_selection("titel", folder=folder)

    def test_host_delivers_to_installed_player_despite_stale_directories(self):
        for folder, exe in (("Read on Cue", "ReadOnCue.exe"), ("Claude Reader", "ReadOnCue.exe"),
                            ("Claude Reader", "Claude-reader.exe")):
            with self.subTest(folder=folder, exe=exe):
                self.check_selection("title", folder=folder, installed=exe)

    def check_selection(self, title_field, *launch_args, folder="Read on Cue", installed=None):
        # Hold the mutex to isolate this test even when the widget is closed.
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL("kernel32",use_last_error=True)
        kernel.CreateMutexW.restype=wintypes.HANDLE
        mutex=kernel.CreateMutexW(None,False,"ClaudeLasUppGui")
        self.addCleanup(kernel.CloseHandle,wintypes.HANDLE(mutex))
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            if installed:
                for candidate in ("Claude-uppläsning", "Claude Reader", "Read on Cue"):
                    (root / candidate / "app").mkdir(parents=True)
                (root / folder / "app" / installed).touch()
                if folder == "Read on Cue":
                    (root / "Claude Reader" / "app" / "Claude-reader.exe").touch()
            elif folder != "Read on Cue":
                (root/"Claude Reader").mkdir()
                (root/folder).mkdir(exist_ok=True)
            msg={"text":"A sample selection.",title_field:"A short title","sofie":False}
            body=json.dumps(msg).encode()
            host = stage / "build/bin/ReadSelection.exe"
            p = subprocess.run([str(host), *launch_args], input=struct.pack("<I", len(body))+body,
                               capture_output=True, env={**os.environ, "LOCALAPPDATA": d},
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
            self.assertEqual(p.returncode, 0)
            self.assertEqual(p.stdout[:4], struct.pack("<I", len(p.stdout)-4))
            self.assertTrue(json.loads(p.stdout[4:])["ok"])
            inbox=root/folder/"browser-queue"
            self.assertEqual(len(list(inbox.glob("*.json"))), 1)
            k=gui["Controller"].__new__(gui["Controller"])
            k._claude_player=k.player=gui["Player"]()
            k.desktop_reader=Mock()
            k._claude_player._state,k._claude_player._source="playing","claude"
            k._web_sources={}
            k._web_requests={}
            k._web_player=None
            k.selected="claude"
            k.sources={"claude":gui["Source"]("Terminal",root/"sample",1)}
            k.refresh_sources=lambda:k.sources.update(k._web_sources)
            k.play_request=Mock()
            k.reset_autoplay=k.update_automation=k.save=k.redraw=Mock()
            with patch.dict(gui,WEB_QUEUE=inbox):
                k.receive_selection()
            self.assertFalse(list(inbox.glob("*.json")))
            self.assertTrue(k.selected.startswith("web-local:"))
            self.assertEqual(k.sources[k.selected].name,msg[title_field])
            self.assertEqual(k.play_request.call_args.args[0].text,msg["text"])
            self.assertEqual(k._claude_player.status(),("paused","claude"))
            k.switch_source("claude")
            self.assertIs(k.player,k._claude_player)
            self.assertEqual(k.player.status(),("paused","claude"))
