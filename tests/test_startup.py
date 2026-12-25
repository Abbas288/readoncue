import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import reader_hook as hook
import reader_paths


class SourceDiscovery(unittest.TestCase):
    def test_hook_suites_load_independently_without_the_widget(self):
        root = Path(__file__).resolve().parents[1]
        check = (
            "import sys, unittest\n"
            "loader = unittest.TestLoader()\n"
            "suite = loader.discover('tests', pattern=sys.argv[1])\n"
            "assert not loader.errors, loader.errors\n"
            "assert suite.countTestCases() and 'tkinter' not in sys.modules\n"
        )
        with tempfile.TemporaryDirectory() as home:
            for name in ("test_startup.py", "test_claude_integration.py"):
                with self.subTest(module=name):
                    result = subprocess.run(
                        [sys.executable, "-I", "-B", "-c", check, name], cwd=root,
                        env={**os.environ, "USERPROFILE": home, "LOCALAPPDATA": home},
                        capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stderr)


class ProductName(unittest.TestCase):
    def test_setup_distinguishes_test_identity_from_installed_upgrade_id(self):
        setup = (Path(__file__).resolve().parents[1] / "installer/reader.iss").read_text("utf-8")
        # Windows must still recognize older installations. Test builds have no legacy users.
        test, production = setup.split("#ifdef SmokeTest", 1)[1].split("#else", 1)
        self.assertIn("AppId=ReadOnCue.SmokeTest", test.splitlines())
        self.assertIn("AppId=Abbas288.ClaudeReader", production.split("#endif", 1)[0].splitlines())

    def test_public_files_use_only_the_current_product_name(self):
        root = Path(__file__).resolve().parents[1]
        files = [*root.glob("*.md"), *root.glob("docs/*.md"),
                 root / "installer/version.txt", root / "installer/components.txt",
                 root / "installer/signpath.xml", *root.glob(".github/workflows/*.yml"),
                 root / "browser/native-host.json", *root.glob("browser/extension/*.*")]
        for path in files:
            if path.suffix == ".png":
                continue
            with self.subTest(file=path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)claude[ _-]?reader")


class InstalledPaths(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.home / "Local" / "Read on Cue"
        self.hooks = self.home / ".claude" / "hooks"

    def test_source_build_finds_both_compiled_bridges(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(Path(reader_paths.__file__).parent, root / "src")
        for bridge, name in ((reader_paths.TERMINAL_BRIDGE, "TerminalBridge.exe"),
                             (reader_paths.SELECTION_BRIDGE, "SelectionBridge.exe")):
            self.assertEqual(bridge, root / "build/bin" / name)
            self.assertTrue(bridge.is_file(), bridge)

    def test_bundled_player_uses_embedded_selection_and_installed_terminal_bridge(self):
        with patch.object(Path, "home", return_value=self.home), patch.dict(
                os.environ, LOCALAPPDATA=str(self.data.parent)), patch.object(
                reader_paths.sys, "frozen", True, create=True):
            paths = runpy.run_path(reader_paths.__file__)
        self.assertEqual(paths["SELECTION_BRIDGE"], Path(reader_paths.__file__).with_name("SelectionBridge.exe"))
        self.assertEqual(paths["TERMINAL_BRIDGE"], self.data / "app/TerminalBridge.exe")
        self.assertEqual(paths["STATE_DIR"], self.data / "state")

    def test_checkout_keeps_old_preferences_and_manual_hooks_stay_portable(self):
        checkout = self.home / "checkout"
        src = checkout / "src"
        src.mkdir(parents=True)
        self.assertEqual(reader_paths.source_paths(self.hooks), (self.hooks, self.hooks))
        self.assertEqual(reader_paths.source_paths(src), (src, src))
        (checkout / "build.ps1").touch()
        state, binaries = reader_paths.source_paths(src)
        self.assertEqual(binaries, checkout / "build/bin")
        self.assertEqual(state, checkout / ".state")
        self.assertTrue(state.is_dir())
        (checkout / "reader_preferences.json").write_text("{}", encoding="utf-8")
        self.assertEqual(reader_paths.source_paths(src), (checkout, binaries))

    def test_player_and_hook_share_new_or_existing_user_folders(self):
        desktop = self.home / "Desktop"
        local = self.data.parent
        with patch.object(Path, "home", return_value=self.home), patch.dict(
                os.environ, LOCALAPPDATA=str(local)):
            for data, text in (("Read on Cue", "Read on Cue"),
                               ("Claude Reader", "Read on Cue"),
                               ("Claude Reader", "Claude Reader"),
                               ("Claude-uppläsning", "Uppläsning")):
                with self.subTest(data=data, text=text):
                    if data != "Read on Cue":
                        (local / data).mkdir(parents=True, exist_ok=True)
                    if text != "Read on Cue":
                        (desktop / text).mkdir(parents=True)
                    paths = runpy.run_path(reader_paths.__file__)
                    self.assertEqual(paths["DATA_DIR"], local / data)
                    self.assertEqual(paths["TEXT_DIR"], desktop / text)
                    self.assertEqual(paths["WEB_QUEUE"], local / data / "browser-queue")

    def test_installed_player_beats_stale_sibling_folders(self):
        local = self.data.parent
        folders = [local / name for name in ("Claude-uppläsning", "Claude Reader", "Read on Cue")]
        for folder in folders:
            (folder / "app").mkdir(parents=True)
        with patch.object(Path, "home", return_value=self.home), patch.dict(os.environ, LOCALAPPDATA=str(local)):
            for name, folder in (("ReadOnCue.exe", self.data), ("ReadOnCue.exe", folders[1]),
                                 ("Claude-reader.exe", folders[1])):
                with self.subTest(player=name, folder=folder.name):
                    exe = folder / "app" / name
                    exe.touch()
                    if folder == self.data:
                        (folders[1] / "app" / "Claude-reader.exe").touch()
                    tools = folder / "tools"
                    tools.mkdir(exist_ok=True)
                    (tools / "ffmpeg.exe").touch()
                    paths = runpy.run_path(reader_paths.__file__)
                    exe.unlink()
                    self.assertEqual(paths["DATA_DIR"], folder)
                    self.assertEqual(paths["WEB_QUEUE"], folder / "browser-queue")
                    self.assertEqual(paths["ffmpeg_executable"](), str(tools / "ffmpeg.exe"))

    def test_first_run_does_not_require_claude_or_write_to_a_bundle(self):
        state, bridge = reader_paths.installed_paths(self.home, self.data)
        self.assertEqual(state, self.data / "state")
        self.assertTrue(state.is_dir())
        self.assertEqual(bridge, self.data / "app" / "TerminalBridge.exe")
        self.assertFalse((self.home / ".claude").exists())

    def test_upgrade_preserves_preferences_and_uses_the_installed_bridge(self):
        self.hooks.mkdir(parents=True)
        (self.hooks / "reader_preferences.json").write_text("{}")
        old = self.hooks / "TerminalBridge.exe"
        old.touch()
        self.assertEqual(reader_paths.installed_paths(self.home, self.data), (self.hooks, old))
        new = self.data / "app" / old.name
        new.parent.mkdir(parents=True)
        new.touch()
        self.assertEqual(reader_paths.installed_paths(self.home, self.data), (self.hooks, new))

    def test_an_unrelated_hooks_directory_does_not_capture_player_settings(self):
        self.hooks.mkdir(parents=True)
        state, _ = reader_paths.installed_paths(self.home, self.data)
        self.assertEqual(state, self.data / "state")


class InitialClip(unittest.TestCase):
    def test_short_final_sentence_does_not_require_an_extra_device(self):
        for ending in ("Tack för idag.", "Thanks for today."):
            text = "Word " * 34 + "done. " + ending
            self.assertEqual(hook.split_text(text), [text])
            self.assertTrue(all(len(part) <= 180 for part in hook.split_text(text, 180)))

    def test_long_answers_start_at_the_first_substantial_sentence_break(self):
        examples = (
            "På morgonen läser jag igenom dagens anteckningar. Sedan väljer jag en uppgift och sätter igång. När den är klar tar jag en kort promenad. Det ger mig tid att tänka. Vid sjön finns en liten brygga där jag brukar slå mig ner och se på båtarna som glider förbi.",
            "Every morning I read through my notes for the day. Then I choose a task and get started. When the work is done, I go for a short walk. That gives me time to think. There is a small dock by the lake where I like to sit down and watch the boats go by.",
        )
        for paragraph in examples:
            parts = hook.split_text(paragraph)
            self.assertTrue(90 <= len(parts[0]) <= 140)
            self.assertTrue(parts[0].endswith("."))
            self.assertEqual(len(parts), 2)
            self.assertEqual(" ".join(parts), paragraph)

    def test_keep_short_sentence_endings_with_their_sentence(self):
        examples = (
            "Under vår promenad genom den gamla stadsdelen berättade guiden om flera av de vackra husen som fortfarande står kvar längs den smala gatan där hennes familj bodde när hon var liten i början av sextiotalet.",
            "On a sunny afternoon the guide led us down the old street where her parents used to live and explained how the buildings had changed since the town opened its new railway station in the early sixties.",
        )
        for sentence in examples:
            with self.subTest(sentence=sentence[:10]):
                self.assertEqual(hook.split_text(sentence), [sentence])
                more = sentence + " More text." * 40
                self.assertEqual(hook.split_text(more)[0], sentence)
                self.assertLessEqual(max(map(len, hook.split_text(sentence, 180))), 180)

    def test_short_greeting_borrows_a_clause_from_a_long_sentence(self):
        greeting = ("Hi. The new reader can use two different languages on this computer, "
                    "and when the next part of your article is particularly long,")
        text = greeting + " the voice should stay smooth" * 10 + "."
        parts = hook.split_text(text)
        self.assertEqual(parts[0], greeting)
        self.assertEqual(" ".join(parts), text)

    def test_clips_grow_gradually_after_short_sentences(self):
        text = "Hej. " + "Ett kort stycke. " * 7 + "En lång mening utan punkt " * 120
        parts = hook.split_text(text)
        self.assertEqual(" ".join(parts), text.strip())
        self.assertTrue(parts[0].endswith("."))
        self.assertLessEqual(len(parts[1]), 181 + len(parts[0]))
        self.assertLessEqual(len(parts[2]), 182 + len(parts[0]) + len(parts[1]))
        self.assertGreater(max(map(len, parts)), 600)

    def test_split_retry_honors_smaller_limits(self):
        text = "One. Two. Three. " + "variable" * 20
        parts = hook.split_text(text, 45)
        self.assertTrue(all(0 < len(part) <= 45 for part in parts))
        self.assertEqual("".join(parts).replace(" ", ""), text.replace(" ", ""))

    def test_swedish_speech_rules_are_independent_of_ui_language(self):
        self.assertEqual(hook.speech_text("t.ex. 3 × 5"), "till exempel 3 gånger 5.")
        self.assertEqual(hook.speech_text("s. 2–5"), "sidan 2 till 5.")

    def test_long_first_sentence(self):
        text = "Testing a long sentence that continues without a period " * 60
        parts = hook.split_text(text)
        self.assertLessEqual(len(parts[0]), 180)
        self.assertEqual(" ".join(parts), text.strip())
        self.assertLessEqual(len(parts[1]), 420)
        self.assertGreater(max(map(len, parts[2:])), 600)
