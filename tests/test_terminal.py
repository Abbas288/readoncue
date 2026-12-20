import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_support import gui
hook = gui["reader_hook"]


class TerminalTests(unittest.TestCase):
    def test_existing_tab_colors_and_process_ids_survive_upgrade(self):
        old = hook.TEXT_DIR / "las_upp_flikminne.json"
        target = hook.TEXT_DIR / "tab_bindings.json"
        record = {"Farg": 54, "Klient": 300, "Skapad": 77, "Element": "sample"}
        old.write_text(json.dumps({"192:300": record}), encoding="utf-8")
        gui["reader_paths"].import_tab_bindings(target, hook.write_atomic)
        converted = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(converted["192:300"], {
            "Color": 54, "ClientId": 300, "CreatedAt": 77, "Element": "sample"
        })
        target.write_text("{}", encoding="utf-8")
        gui["reader_paths"].import_tab_bindings(target, hook.write_atomic)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}")

    def setUp(self):
        test = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(test.cleanup)
        patcher = patch.object(hook, "TEXT_DIR", Path(test.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(hook.terminal,"SESSIONS",Path(test.name)/"sessions")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_open_tabs_including_those_waiting_for_first_response(self):
        (hook.TEXT_DIR/"closed.txt").write_text("Old response.", encoding="utf-8")
        k = gui["list_sources"]({"192:300": "Claude A", "370:500": "Claude B"})
        self.assertEqual({f.name for f in k.values()}, {"Claude A", "Claude B"})
        self.assertTrue(all(f.modified_at == 0 for f in k.values()))
        self.assertFalse(gui["list_sources"]({}))

    def test_existing_hook_writes_its_first_response_after_startup(self):
        desktop = hook.TEXT_DIR
        with patch.object(hook, "TEXT_DIR", desktop / "Read on Cue"):
            self.assertFalse(gui["list_sources"]())
            previous = desktop / "Claude Reader"
            previous.mkdir()
            file = hook.terminal.tab_file(previous, "192:300")
            file.write_text("Test.", encoding="utf-8")
            [source] = gui["list_sources"]({"192:300": "Test"}).values()
            self.assertEqual(source.file, file)
            self.assertEqual([s.file for s in gui["list_sources"]().values()], [file])

    def test_empty_older_folders_do_not_hide_saved_responses(self):
        desktop = hook.TEXT_DIR
        current = desktop / "Read on Cue"
        previous = desktop / "Claude Reader"
        for folder in (desktop / "Uppläsning", previous, current):
            folder.mkdir()
        (previous / "settings.json").write_text("{}")
        for active in (current, previous):
            with self.subTest(active=active.name), patch.object(hook, "TEXT_DIR", current):
                file = hook.terminal.tab_file(active, "192:300")
                file.write_text("Test.", encoding="utf-8")
                [source] = gui["list_sources"]({"192:300": "Test"}).values()
                self.assertEqual(source.file, file)
                self.assertTrue(source.modified_at)
                self.assertEqual([s.file for s in gui["list_sources"]().values()], [file])
                file.unlink()

    def test_rename_preserves_file_and_source_key(self):
        [key] = gui["list_sources"]({"192:300": "One tab"})
        file = gui["list_sources"]({"192:300": "One tab"})[key].file
        self.assertRegex(file.name, r"^c[a-f0-9]{12}\.txt$")
        file.write_text("Test.", encoding="utf-8")
        new_sources = gui["list_sources"]({"192:300": "ABC"})
        self.assertEqual(list(new_sources), [key])
        self.assertEqual(new_sources[key].name, "ABC")
        self.assertEqual(new_sources[key].file, file)

    def test_duplicate_tab_names_keep_separate_files_and_sources(self):
        k = gui["list_sources"]({"192:300": "ABC", "370:500": "ABC"})
        self.assertEqual(len(k), 2)
        self.assertEqual(len({f.file for f in k.values()}), 2)

    def test_hook_associates_existing_response_with_correct_tab(self):
        slot = "192:300"
        older = hook.source_file({"session_id":"synthetic", "cwd":str(hook.TEXT_DIR)})
        older.write_text("Old response.", encoding="utf-8")
        payload = {"session_id":"synthetic", "cwd":str(hook.TEXT_DIR)}
        new = hook.save_response(payload, "Test.", slot)
        self.assertTrue(older.exists())
        self.assertEqual(new.read_text(encoding="utf-8"), "Test.\n")
        [visible] = gui["list_sources"]({slot: "ABC"}).values()
        self.assertEqual(visible.file, new)
        self.assertEqual(visible.name, "ABC")

    def test_latest_fallback_appears_in_linked_tab(self):
        slot = "192:300"
        payload = {"session_id": "synthetic", "cwd": str(hook.TEXT_DIR)}
        original = hook.save_response(payload, "Old response.", slot)
        newer = hook.save_response(payload, "New response.", None)
        os.utime(original, (1000, 1000))
        os.utime(newer, (1010, 1010))
        key = hook.terminal.source_key(slot)
        snapshot = gui["list_sources"]({slot: "ABC"})
        self.assertEqual(list(snapshot), [key])
        source = snapshot[key]
        self.assertEqual(source.name, "ABC")
        self.assertEqual(source.file.read_text(encoding="utf-8"), "New response.\n")
        self.assertEqual(source.modified_at, 1010)
        os.utime(original, (1020, 1020))
        self.assertEqual(gui["list_sources"]({slot: "ABC"})[key].file, original)

    def test_fallback_responses_are_isolated_by_tab(self):
        payload = {"session_id": "synthetic", "cwd": str(hook.TEXT_DIR)}
        a = hook.save_response(payload, "Own response A.", "192:300")
        b = hook.save_response(payload, "Own response B.", "370:500")
        newer = hook.save_response(payload, "Cannot associate with a tab.", None)
        other = hook.save_response({**payload, "session_id": "other"}, "Another session.", None)
        for file, timestamp in ((a, 1000), (b, 1010), (newer, 1020), (other, 1030)):
            os.utime(file, (timestamp, timestamp))
        [source] = gui["list_sources"]({"192:300": "ABC"}).values()
        self.assertEqual(source.file, newer)
        list_sources = gui["list_sources"]({"192:300": "ABC", "370:500": "DEF"})
        self.assertEqual({k.file for k in list_sources.values()}, {a, b})

    def test_each_session_has_its_own_fallback(self):
        tabs = {"192:300": "ABC", "370:500": "DEF"}
        for tab in tabs:
            payload = {"session_id": tab, "cwd": str(hook.TEXT_DIR)}
            original = hook.save_response(payload, "Old response.", tab)
            newer = hook.save_response(payload, f"New response for {tabs[tab]}.", None)
            os.utime(original, (1000, 1000))
            os.utime(newer, (1010, 1010))
        list_sources = gui["list_sources"](tabs)
        for tab, name in tabs.items():
            with self.subTest(name=name):
                source = list_sources[hook.terminal.source_key(tab)]
                self.assertEqual(source.file.read_text(encoding="utf-8"), f"New response for {name}.\n")

    def test_rename_preserves_autoplay_queue(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        file = hook.TEXT_DIR/"test.txt"
        previous = gui["Source"]("Before", file, 5)
        current_item = gui["Source"]("ABC", file, 5)
        k = SimpleNamespace(selected="@test", sources={"@test":current_item}, _last_seen=("@test",previous),
                            _pending_autoplay=previous, _played_version=None, _audio_requests={}, autoplay=True,
                            prefetch_sources=set(), player=Mock(), read_audio_request=Mock(return_value=None))
        k._claude_player = k.player
        k._web_sources, k._web_player = {}, None
        gui["Controller"].update_automation(k)
        self.assertEqual(k._pending_autoplay, current_item)


if __name__ == "__main__":
    unittest.main()
