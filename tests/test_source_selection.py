import json
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_support import gui, stage
h = gui["reader_hook"]
t = gui["terminal"]
original_start = gui["Player"].start_playback


class TabSnapshot:
    def __init__(self):
        self.tabs = {"100:1000": "Other", "200:1000": "demo"}

    def snapshot(self):
        return self.tabs.copy()

    def close(self):
        pass


class ControllerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=stage)
        self.addCleanup(temp.cleanup)
        m = self.folder = Path(temp.name)
        self.tabs = TabSnapshot()
        self.other = t.source_key("100:1000")
        self.demo = t.source_key("200:1000")
        self.state = m/"preferences.json"
        self.write_preferences(self.other)
        for tab in self.tabs.snapshot():
            t.tab_file(m, tab).write_text(f"Sample response from {self.tabs.tabs[tab]}.", encoding="utf-8")
        globals_patch = patch.dict(gui, PREFERENCES=self.state, AUDIO_CACHE=m/"cache")
        globals_patch.start()
        self.addCleanup(globals_patch.stop)
        for obj, settings in ((h, {"TEXT_DIR": m, "COMMAND_FILE": m/"cmd", "LOG_FILE": m/"log", "TMP": m/"audio"}),
                               (t, {"SESSIONS": m/"sessions"})):
            test = patch.multiple(obj, **settings)
            test.start()
            self.addCleanup(test.stop)
        # Keep even mutations that bypass prefetch preferences inside the test environment.
        audio = patch.multiple(gui["Player"], prefetch=Mock(), start_playback=Mock())
        audio.start()
        self.addCleanup(audio.stop)
    def write_preferences(self, selected, **state):
        self.state.write_text(json.dumps({"selected": selected, "pos": [170, 140], **state}), "utf-8")

    def start_controller(self, watcher):
        self.k = gui["Controller"](watcher)
        self.addCleanup(self.k.shutdown)
        self.error = []
        self.k.root.report_callback_exception = lambda kind, error, tb: self.error.append(error)


class PreferenceUpgrade(ControllerTest):
    def test_player_window_uses_the_current_product_name(self):
        self.start_controller(self.tabs)
        self.assertEqual(self.k.root.title(), "Read on Cue")

    def test_quit_and_resume_claude_after_reading_a_private_selection(self):
        k = gui["Controller"](self.tabs)
        with patch.object(gui["Player"], "_start_engine"), patch.object(gui["Player"], "start_playback", original_start):
            try:
                k.switch_source(self.demo)
                k.play_pause()
                k.player._position = 9567
                k.player.toggle_pause()
                with patch.dict(gui, WEB_QUEUE=self.folder/"inbox"):
                    gui["WEB_QUEUE"].mkdir()
                    (gui["WEB_QUEUE"]/"test.json").write_text(json.dumps({"title": "Secret", "text": "Private."}))
                    k.receive_selection()
                    k.player._position = 3813
            finally:
                k.shutdown()
            saved = self.state.read_text("utf-8")
            for value in ("web-local:", "Secret", "Private.", "Sample response"):
                self.assertNotIn(value, saved)
            self.start_controller(self.tabs)
            self.assertEqual(self.k.selected, self.demo)
            self.assertEqual(self.k.player.state, "idle")
            self.k.play_pause()
            self.assertEqual(self.k.player.playback_time()[0], 9567)
            self.k.stop_playback()
            self.k.save()
            self.assertFalse(self.k.load_preferences()["bookmarks"])

    def test_restored_positions_require_identical_text_and_valid_metadata(self):
        digest = gui["AudioCache"]._hash("Same text")
        self.write_preferences(self.other, bookmarks={
            "ok": [1.5, digest, 4321], "changed": [1.5, digest, 4321],
            "updated": [1.5, digest, 4321], "old": [1.5, digest, -1],
            "bad": [True, digest, 987], "invalid": [1, [], 100], "broken": "bad",
            "web-local:x": [1.5, digest, 1234]})
        self.start_controller(self.tabs)
        player = self.k.player
        self.assertEqual(set(player._bookmarks), {"ok", "changed", "updated"})
        with patch.object(player, "_start_engine"):
            for key, text, stamp, expected in (("ok", "Same text", 1.5, 4321),
                    ("changed", "Different text", 1.5, 0), ("updated", "Same text", 2, 0)):
                original_start(player, text, key, stamp)
                self.assertEqual(player.playback_time()[0], expected)

    def test_legacy_preferences_migrate_without_changing_original(self):
        self.state = self.folder / "reader_preferences.json"
        legacy = self.folder / "las_upp_gui.json"
        data = {"vald": self.demo, "hastighet": 1.5, "kompakt": False,
                "lyssnat": {self.demo: 7}, "forbered_fonster": [self.demo], "pos": [120, 140]}
        legacy.write_text(json.dumps(data), "utf-8")
        with patch.dict(gui, PREFERENCES=self.state):
            self.start_controller(self.tabs)
            self.assertEqual(self.k.selected, self.demo)
            self.assertEqual(self.k.player.speed, 1.5)
            self.assertEqual(self.k.prefetch_sources, {self.demo})
            self.assertFalse(self.k.compact)
            self.assertEqual(self.k.listened[self.demo], 7)
            self.k.save()
            saved = json.loads(self.state.read_text("utf-8"))
            self.assertEqual(saved["selected"], self.demo)
            self.assertNotIn("vald", saved)
            self.assertEqual(json.loads(legacy.read_text("utf-8")), data)
            self.k.switch_source(self.other)
            self.assertEqual(self.k.load_preferences()["selected"], self.other)


class SourceSelection(ControllerTest):
    def test_selection_notices_are_brief_and_do_not_steal_focus_or_stop_audio(self):
        k = self.k
        k.close_menu(k.menu)
        k.player._state, k.player._source = "playing", self.other
        with patch.object(k.root, "clipboard_get") as clipboard, patch.object(
                gui["user32"], "SetForegroundWindow") as activate, patch.object(
                tk.Misc, "focus_force") as focus:
            for status, hint in (("protected", "Protected"), ("long", "shorter"),
                                 ("empty", "Ctrl+V"), ("unavailable", "Ctrl+V")):
                with patch.object(k.desktop_reader, "take", return_value=(status, "")):
                    k.receive_desktop_selection()
                k.root.update_idletasks()
                self.assertIsNotNone(k.tips)
                self.assertTrue(gui["user32"].GetWindowLongW(gui["window_handle"](k.tips), -20) & 0x08000000)
                self.assertLessEqual(abs(k.tips.winfo_rooty() - k.root.winfo_rooty()),
                                     max(k.height, k.tips.winfo_height()) + round(5*k.scale) + 1)
                self.assertIn(hint, k._tooltip_label.cget("text"))
                self.assertTrue(k._tooltip_timer)
                self.assertIsNone(k.menu)
                self.assertEqual(k.player.status(), ("playing", self.other))
                k.player.start_playback.assert_not_called()
                k.hide_tip()
            clipboard.assert_not_called()
            focus.assert_not_called()
            activate.assert_not_called()
        self.assertFalse(self.error)

    def test_help_and_tooltip_show_the_actual_shortcut(self):
        k = self.k
        k.close_menu(k.menu)
        for shortcut in ("Ctrl+Alt+Shift+R", None):
            k.selection_shortcut = shortcut
            k.show_help()
            labels = [w.cget("text") for w in k.menu.winfo_children()[0].winfo_children() if isinstance(w, tk.Label)]
            self.assertIn(shortcut or "Unavailable", labels)
            self.assertIn(k.player_shortcut, labels)
            self.assertIn("Global", labels)
            self.assertIn("Player", labels)
            self.assertIn("Sources", labels)
            self.assertLess(k.menu.winfo_reqheight(), 400*k.scale)
            k.close_menu(k.menu)
            k.hover = "play"
            with patch.object(k, "has_response", return_value=False):
                k.show_tip("play")
            text = k._tooltip_label.cget("text")
            if shortcut:
                self.assertIn(shortcut, text)
            else:
                self.assertNotIn("Ctrl+Alt+R", text)
            k.hide_tip()
        self.assertFalse(self.error)

    def test_welcome_shows_the_registered_shortcut_without_taking_focus(self):
        k = self.k
        k.close_menu(k.menu)
        for key in ("Ctrl+Alt+R", "Ctrl+Alt+Shift+R", None):
            with self.subTest(key=key), patch.object(tk.Misc, "focus_force") as focus:
                k.selection_shortcut = key
                k.show_welcome()
                text = k._tooltip_label.cget("text")
                self.assertIn(key or "Ctrl+V", text)
                self.assertNotIn("None", text)
                focus.assert_not_called()
                k.hide_tip()
        k.player._state = "playing"
        k.show_welcome()
        self.assertIsNone(k.tips)

    def test_tooltips_follow_playback_without_repeating_the_shortcut_list(self):
        k = self.k
        k.close_menu(k.menu)
        k.hover = "stop"
        k.show_tip("stop")
        self.assertIsNone(k.tips)
        k.hover = "play"
        k.show_tip("play")
        self.assertIn("Other", k._tooltip_label.cget("text"))
        self.assertIn("Right-click", k._tooltip_label.cget("text"))
        k.player._source = self.other
        for state, hint in (("loading", "Preparing"), ("playing", "Pause"),
                            ("paused", "Resume"), ("error", "retry")):
            k.player._state = state
            k.update_tip()
            label = k._tooltip_label.cget("text")
            self.assertIn(hint, label)
            self.assertNotIn("Ctrl+", label)
            self.assertNotIn("\n", label)
            self.assertLess(k.tips.winfo_reqwidth(), 210*k.scale)
        k.hide_tip()
        k.player._state = "playing"
        k.hover = "stop"
        k.show_tip("stop")
        self.assertIn("Stop", k._tooltip_label.cget("text"))
        k.player.stop()
        k.update_tip()
        self.assertIsNone(k.tips)
        self.assertFalse(self.error)

    def test_global_selection_plays_once_locally_without_overwriting_clipboard_source(self):
        k = self.k
        k.close_menu(k.menu)
        k.read_selection(gui["CLIPBOARD_KEY"], "Clipboard", "Copied earlier.")
        k.switch_source(self.demo)
        k.player.start_playback.reset_mock()
        k.player._state, k.player._source = "playing", self.demo
        with patch.object(k.root, "clipboard_get") as clipboard, patch.object(
                k.desktop_reader, "take", side_effect=[("ok", "Private sample."), None, ("ok", "New sample.")]):
            k.receive_desktop_selection()
            k.receive_desktop_selection()
            self.assertEqual(k.selected, "web-local:selection")
            self.assertEqual(k.names[k.selected], "Selection")
            self.assertFalse(k.player._disk_cache)
            self.assertEqual(k._claude_player.state, "paused")
            k.player.start_playback.assert_called_once()
            self.assertEqual(k.player.start_playback.call_args.args[0], "Private sample.")
            k.receive_desktop_selection()
            self.assertEqual(k.player.start_playback.call_count, 2)
            self.assertEqual(k._web_requests[k.selected].text, "New sample.")
            self.assertEqual(k._web_requests[gui["CLIPBOARD_KEY"]].text, "Copied earlier.")
            self.assertEqual(len(k._web_sources), 2)
            self.assertIsNone(k.menu)
            clipboard.assert_not_called()
            k.save()
            saved = self.state.read_text("utf-8")
            self.assertNotIn("sample.", saved)
            self.assertNotIn("web-local:", saved)
            self.assertFalse(self.error)

    def test_new_playback_commands_cancel_slow_selections(self):
        k = self.k
        with patch.object(k.desktop_reader, "cancel") as cancel:
            for action in (k.stop_playback, lambda: k.switch_source(self.demo), k.play_pause,
                           lambda: k.read_selection("web-local:x", "Page", "Example.")):
                cancel.reset_mock()
                action()
                self.assertTrue(cancel.called)

    def test_closing_player_cancels_clipboard_notice(self):
        k = self.k
        k.close_menu(k.menu)
        k.open_playback_menu()
        def timers():
            return set(k.root.tk.call("after", "info"))
        before = timers()
        with patch.object(k.root, "clipboard_get", return_value=""):
            k.paste_selection()
        notices = timers() - before
        self.assertTrue(notices)
        k.close_menu(k.menu)
        self.assertFalse(notices & timers())
        self.assertFalse(self.error)

    def test_removed_selection_stays_out_of_preferences_after_late_events(self):
        k = self.k
        key = gui["CLIPBOARD_KEY"]
        k.read_selection(key, "Clipboard", "Sample.")
        k.player.listened.put((key, 1))
        k.read_selection("web-local:other", "Other page", "Another sample.")
        k.remove_web_source(key)
        k.drain_listened()
        self.assertNotIn(key, k.listened)
        k.save()
        self.assertNotIn(key, self.state.read_text("utf-8"))

    def test_paste_is_explicit_local_replaceable_and_never_saved(self):
        k = self.k
        with patch.object(k.root, "clipboard_get", return_value="First private paragraph.") as read:
            k.close_menu(k.menu)
            k.open_menu(actions=True)
            buttons = {w.cget("text"):w for r in k.menu.winfo_children()[0].winfo_children()[1:]
                       for w in r.winfo_children() if isinstance(w, tk.Button)}
            self.assertTrue(buttons["Paste"].cget("image"))
            read.assert_not_called()
            buttons["Paste"].invoke()
            read.assert_called_once()
            self.assertEqual(k.selected, "web-local:clipboard")
            self.assertEqual(k.names[k.selected], "Clipboard")
            self.assertFalse(k.player._disk_cache)
            self.assertEqual(k.player.start_playback.call_args.args[0], read.return_value)
            k.choose_language("sv")
            k.toggle_source_prefetch(k.selected)
            read.return_value = "New private paragraph."
            k.paste_selection()
            self.assertEqual(len(k._web_sources), 1)
            self.assertEqual(k._web_requests[k.selected].language, "auto")
            self.assertEqual(k._audio_requests[k.selected].text, read.return_value)
            k.save()
            saved = self.state.read_text("utf-8").lower()
            self.assertNotIn("clipboard", saved)
            self.assertNotIn("private", saved)
            self.assertFalse(self.error)

    def test_paste_retry_replaces_then_clears_the_clipboard_notice(self):
        k = self.k
        k.close_menu(k.menu)
        retry = [UnicodeError(), "x" * (gui["SELECTION_LIMIT"] + 1), "Read this."]
        with patch.object(k.root, "clipboard_get", side_effect=retry):
            for expected in (["Copy text first"], ["Copy less text"], []):
                self.assertEqual(k.paste_selection(), "break")
                notices = [w.cget("text") for w in k.menu.winfo_children() if isinstance(w, tk.Label)]
                self.assertEqual(notices, expected)
        k.player.start_playback.assert_called_once()
        self.assertEqual(k.player.start_playback.call_args.args[0], "Read this.")
        self.assertFalse(self.error)

    def test_unusable_clipboard_does_not_interrupt_playback(self):
        k = self.k
        k.close_menu(k.menu)
        k.open_playback_menu()
        self.assertTrue(k.menu.bind("<Control-v>"))
        with patch.object(k.root, "clipboard_get", side_effect=[tk.TclError(), " \n", "a"*200001]):
            for _ in range(3):
                self.assertEqual(k.paste_selection(), "break")
                self.assertEqual(k.selected, self.other)
                self.assertFalse(k._web_sources)
                k.player.start_playback.assert_not_called()
        self.assertFalse(self.error)

    def test_keyboard_moves_by_page_column_and_name_without_switching(self):
        k = self.k
        self.tabs.tabs.update({f"{300+i}:1000": f"Report {i:02}" for i in range(20)})
        bindings = {}
        bind = tk.Button.bind

        def capture(button, event, callback, *args, **kwargs):
            bindings[button, event] = callback
            return bind(button, event, callback, *args, **kwargs)

        with patch.object(tk.Button, "bind", capture):
            k._refresh_menu(k.refresh_sources())
            k.root.update_idletasks()
        current = self.button("demo")
        surface = current.master.master
        with patch.object(tk.Misc, "focus_set", autospec=True) as focus:
            for key, row, column in (("End",21,0), ("Prior",13,0), ("Right",13,1),
                                     ("Next",21,1), ("Home",0,1), ("Left",0,0)):
                event = SimpleNamespace(keysym=key, widget=current)
                self.assertEqual(bindings[current, f"<{key}>"](event), "break")
                current = focus.call_args.args[0]
                slot = current.grid_info()
                self.assertEqual((slot["row"], slot["column"]), (row, column))
                bindings[current, "<FocusIn>"](None)
                if key == "End":
                    self.assertAlmostEqual(surface.yview()[1], 1)
            self.assertAlmostEqual(surface.yview()[0], 0)
            for char in "RePoRt":
                bindings[current, "<KeyPress>"](SimpleNamespace(char=char, state=0))
                current = focus.call_args.args[0]
            self.assertIs(current, self.button("Report 00"))
            for char in " 15":
                result = bindings[current, "<KeyPress>"](SimpleNamespace(char=char, state=0))
                self.assertEqual(result, "break")
                current = focus.call_args.args[0]
            self.assertIs(current, self.button("Report 15"))
            with patch.object(gui["time"], "monotonic", return_value=1e12):
                self.assertIsNone(bindings[current, "<KeyPress>"](SimpleNamespace(char=" ", state=0)))
            self.assertEqual(k.selected, self.other)
            k.player.start_playback.assert_not_called()

    def test_remove_tracks_the_selection_in_an_open_menu(self):
        k = self.k
        k.close_menu(k.menu)
        k.open_menu(actions=True)

        def removal():
            return [w for row in k.menu.winfo_children()[0].winfo_children()[1:]
                    for w in row.winfo_children() if isinstance(w, tk.Button)
                    and w.cget("text") == "Remove selection" and w.winfo_manager()]

        self.assertFalse(removal())
        k.root.update_idletasks()
        def action_height():
            frame = k.menu.winfo_children()[0]
            return frame.winfo_reqheight() - frame.winfo_children()[0].winfo_reqheight()
        height = action_height()
        with patch.dict(gui, WEB_QUEUE=self.folder/"inbox"):
            gui["WEB_QUEUE"].mkdir()
            for name in ("first", "second"):
                (gui["WEB_QUEUE"]/f"{name}.json").write_text(json.dumps({"title": name, "text": name}))
                k.receive_selection()
                k._refresh_menu(False)
                k.root.update_idletasks()
                self.assertEqual(len(removal()), 1)
                self.assertEqual(action_height(), height)
                trash = removal()[0]
                self.assertTrue(trash.cget("image"))
                for event in ("<Enter>", "<FocusIn>", "<Return>"):
                    self.assertTrue(trash.bind(event))
                self.assertGreaterEqual(trash.winfo_width(), trash.winfo_reqwidth())
        k.switch_source(self.demo)
        k._refresh_menu(False)
        self.assertFalse(removal())
        k.switch_source("web-local:second")
        k._refresh_menu(False)
        removal()[0].invoke()
        self.assertEqual(list(k._web_sources), ["web-local:first"])
        self.assertIsNone(k.menu)
        self.assertFalse(self.error)

    def test_actions_are_labeled_and_prefetch_aligns_with_the_header(self):
        k = self.k
        k.close_menu(k.menu)
        k.open_menu(actions=True)
        k.root.update()
        frame = k.menu.winfo_children()[0]
        table = frame.winfo_children()[0]
        tools = {w.cget("text"): w for row in frame.winfo_children()[1:]
                 for w in row.winfo_children() if isinstance(w, tk.Button)}
        for label in ("Restart", "Autoplay", "Name", "Paste", "Folder", "Corner", "Help", "Quit"):
            control = tools[label]
            self.assertTrue(control.cget("image"))
            self.assertTrue(control.bind("<FocusIn>"))
            self.assertTrue(control.bind("<Enter>"))
            self.assertTrue(control.bind("<Return>"))
        self.assertFalse([label for label in tools if label.endswith("×")])
        self.assertTrue({"−10 s", "+10 s", "−", "+"}.isdisjoint(tools))
        restart = tools["Restart"]
        with patch.object(k, "has_response", return_value=False):
            k._refresh_menu(False)
            self.assertEqual(str(restart.cget("state")), "disabled")
            self.assertEqual(str(restart.cget("cursor")), "arrow")
        k._refresh_menu(False)
        self.assertEqual(str(restart.cget("state")), "normal")
        self.assertEqual(str(restart.cget("cursor")), "hand2")
        header = table.grid_slaves(row=0, column=1)[0]
        control = self.button("Off")

        def center(b):
            return b.winfo_rootx() + b.winfo_width() / 2

        self.assertAlmostEqual(center(header), center(control), delta=1)
        self.assertLessEqual(abs(frame.winfo_rootx() + frame.winfo_width() -
                                 control.winfo_rootx() - control.winfo_width()), 8*k.scale)
        with patch.object(k, "play_pause") as play:
            restart.invoke()
            play.assert_called_once_with(from_start=True)
        self.assertIsNone(k.menu)

    def test_compact_list_fits_source_buttons_at_different_scales(self):
        k = self.k
        k.close_menu(k.menu)
        k.read_selection(gui["CLIPBOARD_KEY"], "Clipboard", "Sample")
        for dpi in (96, 120, 144, 168, 192):
            with self.subTest(dpi=dpi), patch.object(gui["user32"], "GetDpiForWindow", return_value=dpi):
                k.rescale()
                k.open_menu()
                k.root.update()
                button = self.button("Clipboard")
                width, requested = button.winfo_width(), button.winfo_reqwidth()
                menu_width = k.menu.winfo_width()
                k.close_menu(k.menu)
                self.assertGreaterEqual(width, requested)
                self.assertLess(menu_width, 130*k.scale)
        self.assertFalse(self.error)

    def test_tool_hints_are_positioned_before_showing_without_taking_focus(self):
        k = self.k
        menu = k.menu
        more = menu.winfo_children()[0].winfo_children()[0].grid_slaves(row=0, column=0)[0]
        pending = []
        def capture(ms, callback):
            if ms == 450:
                pending.append(callback)
        with patch.object(menu, "after", side_effect=capture):
            more.event_generate("<Enter>")
        self.assertTrue(pending)
        moves = []
        move = gui["move_window"]
        def trace(tip, x, y):
            moves.append((tip, bool(tip.winfo_ismapped()), x, y))
            move(tip, x, y)
        with patch.dict(gui, move_window=trace), patch.object(tk.Misc, "focus_force") as focus:
            pending[-1]()
            k.root.update_idletasks()
        tip, visible, x, y = moves[-1]
        self.assertFalse(visible)
        self.assertTrue(tip.winfo_ismapped())
        self.assertEqual((tip.winfo_rootx(), tip.winfo_rooty()), (x, y))
        self.assertTrue(gui["user32"].GetWindowLongW(gui["window_handle"](tip), -20) & 0x08000000)
        self.assertIn("Shift+F10", tip.winfo_children()[0].cget("text"))
        focus.assert_not_called()
        more.event_generate("<Leave>")
        self.assertFalse(tip.winfo_exists())
        self.assertFalse(self.error)

    def test_tools_chevron_tracks_the_panel_at_each_scale(self):
        k = self.k
        for dpi in (96, 120, 144, 168, 192):
            with self.subTest(dpi=dpi), patch.object(gui["user32"], "GetDpiForWindow", return_value=dpi):
                k.close_menu(k.menu)
                k.rescale()
                k.open_menu(actions=True)
                k.root.update()
                table = k.menu.winfo_children()[0].winfo_children()[0]
                toggle = table.grid_slaves(row=0, column=0)[0]
                size = toggle.winfo_reqwidth(), toggle.winfo_reqheight()
                for expanded in (True, False, True):
                    image = str(toggle.cget("image"))
                    side = toggle.tk.call("image", "width", image)
                    center = [y for y in range(side) if not toggle.tk.getboolean(
                        toggle.tk.call(image, "transparency", "get", side // 2, y))]
                    self.assertTrue(center)
                    self.assertEqual(sum(center) / len(center) < (side - 1) / 2, expanded)
                    self.assertEqual(toggle.cget("text"), "Hide tools" if expanded else "Show tools")
                    self.assertEqual((toggle.winfo_reqwidth(), toggle.winfo_reqheight()), size)
                    toggle.invoke()
        self.assertFalse(self.error)

    def test_collapsing_tools_only_removes_rows_owned_by_the_panel(self):
        frame = self.k.menu.winfo_children()[0]
        table = frame.winfo_children()[0]
        toggle = table.grid_slaves(row=0, column=0)[0]
        toggle.invoke()
        status = tk.Label(frame, text="Reading")
        status.pack()
        toggle.invoke()
        self.assertEqual(frame.winfo_children(), [table, status])
        toggle.invoke()
        toggle.invoke()
        self.assertEqual(frame.winfo_children(), [table, status])
        self.assertFalse(self.error)

    def test_tools_toggle_in_place_without_losing_source_or_keyboard_focus(self):
        k = self.k
        k.close_menu(k.menu)
        bindings = {}
        bind = tk.Toplevel.bind
        def capture(widget, event, callback, *args, **kwargs):
            bindings[event] = callback
            return bind(widget, event, callback, *args, **kwargs)
        self.tabs.tabs.update({f"{n}:{n}": f"Report {n}" for n in range(20)})
        with patch.object(tk.Toplevel, "bind", capture):
            k.open_menu()
        k.root.update()
        menu = k.menu
        frame = menu.winfo_children()[0]
        table = frame.winfo_children()[0]
        more = table.grid_slaves(row=0, column=0)[0]
        self.assertIsInstance(more, tk.Button)
        self.assertTrue(more.cget("image"))
        collapsed = str(more.cget("image"))
        self.assertTrue(more.bind("<Return>"))
        self.assertTrue(more.bind("<FocusIn>"))
        self.assertIn("<Shift-F10>", bindings)
        def tools():
            return {button.cget("text") for row in frame.winfo_children()[1:] if row.winfo_ismapped()
                    for button in row.winfo_children() if isinstance(button, tk.Button)}
        self.assertFalse(tools())
        focused = self.button("Report 15")
        surface = focused.master.master
        surface.yview_moveto(.5)
        k.root.update()
        view = surface.yview()
        with patch.object(menu, "focus_displayof", return_value=focused), patch.object(
                tk.Misc, "focus_force") as force:
            self.assertEqual(bindings["<Shift-F10>"](None), "break")
            k.root.update()
            self.assertIn("Paste", tools())
            self.assertNotEqual(str(more.cget("image")), collapsed)
            self.assertIs(self.button("Report 15"), focused)
            self.assertEqual(view, surface.yview())
            self.assertIs(k.menu, menu)
            force.assert_not_called()
            more.invoke()
            k.root.update()
            self.assertFalse(tools())
            self.assertEqual(str(more.cget("image")), collapsed)
            self.assertEqual(view, surface.yview())
        self.assertEqual(k.selected, self.other)
        self.assertFalse(self.error)

    def test_hover_menu_closes_after_prefetch_dialog_without_taking_focus(self):
        k = self.k
        k.close_menu(k.menu)
        ticks = []
        after = tk.Toplevel.after
        def capture(menu, ms, callback, *args):
            if ms == 50:
                ticks.append(callback)
                return None
            return after(menu, ms, callback, *args)
        clock = Mock()
        clock.monotonic.return_value = 10
        with patch.object(tk.Toplevel, "after", capture), patch.dict(gui, time=clock), patch.object(
                k.root, "winfo_pointerxy", return_value=(-5000, -5000)), patch.object(
                tk.Misc, "focus_force") as focus:
            k.open_menu(via_hover=True)
            menu = k.menu
            def decline(*args, **kwargs):
                clock.monotonic.return_value = 13
                ticks.pop(0)()
                self.assertIs(k.menu, menu)
                return False
            with patch.object(gui["messagebox"], "askyesno", side_effect=decline) as ask:
                self.button("Off").invoke()
                ask.assert_called_once()
            focus.assert_not_called()
            self.assertTrue(ticks)
            clock.monotonic.return_value = 13.1
            ticks.pop(0)()
            self.assertIs(k.menu, menu)
            clock.monotonic.return_value = 13.5
            ticks.pop(0)()
            self.assertIsNone(k.menu)
        self.assertFalse(self.error)

    def test_prefetch_status_changes_without_rebuilding_the_list(self):
        k = self.k
        k.prefetch_sources.add(self.demo)
        k.update_automation()
        button = self.button("demo")
        control = button.master.grid_slaves(row=button.grid_info()["row"], column=1)[0]
        images = set()
        with patch.object(k.player, "prefetch_state") as status:
            for state, label in (("loading", "Preparing"), ("playable", "Playable"),
                                 ("ready", "Ready"), ("error", "Failed")):
                status.return_value = state
                k._refresh_menu(False)
                self.assertIs(button, self.button("demo"))
                self.assertEqual(control.cget("text"), label)
                images.add(str(control.cget("image")))
        self.assertEqual(len(images), 4)

    def test_local_selection_prefetch_does_not_prompt_for_cloud_access(self):
        k = self.k
        key = "web-local:demo"
        k._web_sources[key] = k.sources[key] = gui["Source"]("Page", self.folder/"web", 1)
        k._web_requests[key] = gui["AudioRequest"](key, 1, "Local selection.")
        k._web_player = gui["Player"](web=True)
        k.names[key] = "Page"
        with patch.object(gui["messagebox"], "askyesno", return_value=False) as confirm:
            k.toggle_source_prefetch(key)
            confirm.assert_not_called()
            self.assertIn(key, k.prefetch_sources)
            self.assertNotIn(key, k.load_preferences()["prefetch_sources"])
            k.toggle_source_prefetch(self.other)
            confirm.assert_called_once()
            self.assertNotIn(self.other, k.prefetch_sources)

    def test_enter_on_a_source_returns_to_playback_for_space(self):
        k = self.k
        k.close_menu(k.menu)
        bindings = {}
        bind = tk.Button.bind

        def capture(button, event, callback, *args, **kwargs):
            bindings[button, event] = callback
            return bind(button, event, callback, *args, **kwargs)

        with patch.object(tk.Button, "bind", capture):
            k.open_menu()
            source_menu = k.menu
            bindings[self.button("demo"), "<Return>"](None)
        self.assertEqual(k.selected, self.demo)
        self.assertIsNot(k.menu, source_menu)
        self.assertTrue(k.menu.bind("<space>"))
        self.assertTrue(k.menu.bind("<Escape>"))
        self.assertFalse(self.error)

    def test_rename_keeps_focus_on_the_same_tab_and_column(self):
        k = self.k
        button = self.button("demo")
        for column in (0, 1):
            slot = button.grid_info()
            focused = button.master.grid_slaves(row=slot["row"], column=column)[0]
            name = f"Updated {column}"
            self.tabs.tabs["200:1000"] = name
            with patch.object(k.menu, "focus_displayof", return_value=focused), patch.object(
                    tk.Misc, "focus_set", autospec=True) as focus:
                k._refresh_menu(k.refresh_sources())
            button = self.button(name)
            expected = button.master.grid_slaves(row=button.grid_info()["row"], column=column)[0]
            self.assertIs(focus.call_args.args[0], expected)
            self.assertEqual(k.selected, self.other)

    def test_menu_language_is_per_source_and_persisted(self):
        k = self.k
        k.close_menu(k.menu)
        k.open_playback_menu()
        def buttons(root):
            for widget in root.winfo_children():
                if isinstance(widget, tk.Button):
                    yield widget
                yield from buttons(widget)
        controls = {w.cget("text"): w for w in buttons(k.menu)}
        k.root.update()
        width = k.menu.winfo_reqwidth()
        language = controls["EN"]
        resting = str(language.cget("image"))
        language.event_generate("<Enter>", x=5, y=5)
        k.root.update()
        self.assertNotEqual(str(language.cget("image")), resting)
        language.event_generate("<Leave>")
        k.root.update()
        self.assertEqual(str(language.cget("image")), resting)
        selected = str(controls["Auto"].cget("image"))
        self.assertTrue(selected)
        self.assertNotEqual(selected, str(controls["EN"].cget("image")))
        controls["EN"].invoke()
        k.root.update_idletasks()
        self.assertEqual(k.menu.winfo_reqwidth(), width)
        self.assertEqual(str(controls["EN"].cget("image")), selected)
        self.assertNotEqual(str(controls["Auto"].cget("image")), selected)
        self.assertEqual(str(controls["EN"].cget("compound")), "center")
        self.assertEqual(k.read_audio_request(self.other, k.sources[self.other]).language, "en")
        self.assertEqual(k.read_audio_request(self.demo, k.sources[self.demo]).language, "auto")
        self.assertEqual(k.load_preferences()["languages"], {self.other: "en"})
        controls["Auto"].invoke()
        self.assertEqual(k.load_preferences()["languages"], {})

    def setUp(self):
        super().setUp()
        self.start_controller(self.tabs)
        self.k.open_menu()
        self.k.root.update()

    def rows(self):
        frame = self.k.menu.winfo_children()[0]
        table = frame.winfo_children()[0]
        surface = next(w for w in table.winfo_children() if isinstance(w, tk.Canvas))
        return {w.cget("text"): w for w in surface.winfo_children()[0].winfo_children()}

    def button(self, text):
        return self.rows()[text]

    def press(self, button):
        button.event_generate("<Enter>", x=8, y=8)
        button.event_generate("<ButtonPress-1>", x=8, y=8)
        self.k.root.update()

    def release(self, button):
        button.event_generate("<ButtonRelease-1>", x=8, y=8)
        self.k.root.update()

    def assert_switched(self):
        self.assertEqual(self.k.selected, self.demo)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["selected"], self.demo)
        self.assertFalse(self.error)

    def test_normal_click(self):
        button = self.button("demo")
        self.press(button)
        self.release(button)
        self.assert_switched()
        button.event_generate("<Leave>")
        self.assertEqual(button.cget("bg"), "#292929")
        self.assertEqual(self.button("Other").cget("bg"), "#0d0d0d")
        with patch.object(self.k, "play_request") as start_playback:
            self.k.play_pause()
        start_playback.assert_called_once()
        request = start_playback.call_args.args[0]
        self.assertEqual(request.source, self.demo)
        self.assertEqual(request.text.strip(), "Sample response from demo.")

    def test_click_while_another_tab_changes_name(self):
        button = self.button("demo")
        self.press(button)
        self.tabs.tabs["100:1000"] = "ZZ renamed"
        self.k._refresh_menu(self.k.refresh_sources())
        self.k.root.update()
        self.assertIs(self.button("demo"), button)
        self.release(button)
        self.assert_switched()
        self.assertEqual(self.button("ZZ renamed").cget("text"), "ZZ renamed")

    def test_click_during_brief_focus_change(self):
        button = self.button("demo")
        self.press(button)
        menu = self.k.menu
        with patch.object(menu, "focus_displayof", return_value=None):
            menu.event_generate("<FocusOut>")
            self.k.root.update()
        self.assertIs(self.k.menu, menu)
        self.release(button)
        self.assert_switched()

    def test_tab_closed_during_click_is_not_selected(self):
        button = self.button("demo")
        self.press(button)
        del self.tabs.tabs["200:1000"]
        self.release(button)
        self.assertEqual(self.k.selected, self.other)
        self.assertFalse(button.winfo_exists())
        self.assertFalse(self.error)

    def test_menu_shows_rename_after_stop_already_refreshed_tabs(self):
        self.tabs.tabs["200:1000"] = "ZZ renamed"
        h.COMMAND_FILE.write_bytes(b"stop")
        self.k.root.after_cancel(self.k._refresh_timer)
        self.k.update()
        self.assertIn("ZZ renamed", self.rows())
        self.assertNotIn("demo", self.rows())
        self.assertFalse(self.error)

    def test_pending_menu_refresh_runs_on_release_without_new_tab_event(self):
        button = self.button("demo")
        self.press(button)
        self.tabs.tabs["100:1000"] = "ZZ renamed"
        self.k.stop_playback()
        self.k._refresh_menu(False)
        # Releasing outside the row should finish the refresh without selecting the source.
        button.event_generate("<Leave>")
        self.release(button)
        self.assertEqual(self.k.selected, self.other)
        self.assertIn("ZZ renamed", self.rows())
        self.assertFalse(self.error)


class Autoplay(ControllerTest):
    def setUp(self):
        super().setUp()
        self.write_preferences(self.demo, autoplay=True)
        state = patch.object(gui["Player"], "prefetch_state", return_value="loading")
        state.start()
        self.addCleanup(state.stop)

    def reload_sources(self):
        self.k.refresh_sources()
        self.k.update_automation()

    def write_response(self, text, timestamp):
        source = self.k.sources[self.demo]
        source.file.write_text(text, encoding="utf-8")
        os.utime(source.file, (timestamp, timestamp))

    def new_response(self, text):
        self.write_response(text, self.k.sources[self.demo].modified_at + 10)
        self.reload_sources()

    def start_with_delayed_snapshot(self):
        with patch.object(t.threading, "Thread"):
            watcher = t.TerminalWatcher(self.folder/"tab_bindings.json")
        self.start_controller(watcher)
        return watcher

    def publish_snapshot(self, watcher, snapshot):
        with watcher._mutex:
            watcher._snapshot = snapshot
        self.reload_sources()

    def test_initial_snapshot_does_not_read_old_response(self):
        watcher = self.start_with_delayed_snapshot()
        self.assertIsNone(self.k.selected)
        self.publish_snapshot(watcher, self.tabs.snapshot())
        self.assertEqual(self.k.selected, self.demo)
        self.assertIsNone(self.k._pending_autoplay)
        self.assertEqual(self.k.player.prefetch.call_args.args[0], {})
        self.new_response("New response after startup.")
        self.k.player.prefetch_state.return_value = "ready"
        self.k.update_automation()
        self.k.player.start_playback.assert_called_once_with("New response after startup.", self.demo, self.k.sources[self.demo].modified_at, "auto")

    def test_empty_snapshot_is_valid_initial_state(self):
        watcher = self.start_with_delayed_snapshot()
        self.publish_snapshot(watcher, {})
        self.publish_snapshot(watcher, {"200:1000": "demo"})
        self.assertIsNotNone(self.k._pending_autoplay)

    def test_stop_cancels_autoplay_fetch(self):
        self.start_controller(self.tabs)
        self.new_response("New response.")
        self.assertIsNotNone(self.k._pending_autoplay)
        self.assertIn(self.demo, self.k.player.prefetch.call_args.args[0])
        self.k.player.prefetch.reset_mock()
        self.k.stop_playback()
        self.k.player.prefetch.assert_called_once_with({}, set())
        self.assertIsNone(self.k._pending_autoplay)

    def test_stop_preserves_explicit_prefetch(self):
        self.write_preferences(self.demo, autoplay=True, prefetch_sources=[self.demo])
        self.start_controller(self.tabs)
        self.new_response("New response.")
        with patch.object(self.k, "read_audio_request", return_value=None) as read_audio_request:
            self.k.stop_playback()
            self.k.update_automation()
        read_audio_request.assert_not_called()
        self.assertIn(self.demo, self.k.player.prefetch.call_args.args[0])
        self.assertIsNone(self.k._pending_autoplay)

    def test_final_synthesis_failure_clears_autoplay_queue(self):
        self.start_controller(self.tabs)
        self.new_response("New response.")
        self.assertIsNotNone(self.k._pending_autoplay)
        self.k.player.prefetch_state.return_value = "error"
        self.k.update_automation()
        self.assertIsNone(self.k._pending_autoplay)
        self.k.player.start_playback.assert_not_called()
        self.assertIn("retry", self.k.tooltip_text("play"))
        self.k.player.prefetch_state.return_value = "loading"
        self.new_response("Response after the error.")
        self.k.player.prefetch_state.return_value = "ready"
        self.k.update_automation()
        self.k.player.start_playback.assert_called_once_with("Response after the error.", self.demo, self.k.sources[self.demo].modified_at, "auto")

    def test_play_icon_shows_synthesis_failure(self):
        self.start_controller(self.tabs)
        self.new_response("New response.")
        self.k.player.prefetch_state.return_value = "error"
        self.k.update_automation()
        with patch.object(self.k.surface, "show") as show:
            self.k.redraw()
        self.assertEqual(show.call_args.args[0].state, "error")

    def test_autoplay_waits_for_current_version_if_text_changes_during_read(self):
        self.start_controller(self.tabs)
        timestamp = self.k.sources[self.demo].modified_at + 10
        self.write_response("First version.", timestamp)
        self.k.refresh_sources()
        self.write_response("Latest version.", timestamp + 10)
        self.k.player.prefetch_state.return_value = "ready"
        self.k.update_automation()
        self.k.player.start_playback.assert_not_called()
        self.reload_sources()
        self.k.player.start_playback.assert_called_once_with("Latest version.", self.demo, self.k.sources[self.demo].modified_at, "auto")


class Pause(ControllerTest):
    def test_only_left_click_stops_playback_in_both_layouts(self):
        k = self.k
        for compact in (True, False):
            if k.compact != compact:
                k.toggle_size()
            k.root.update()
            k.player._state, k.player._source, k.player._paused = "playing", self.other, False
            x, y = round(k.layout.centers[2]*k.scale), k.height//2
            k.backdrop.event_generate("<ButtonPress-3>", x=x, y=y)
            k.backdrop.event_generate("<ButtonRelease-3>", x=x, y=y)
            self.assertIsNone(k.menu)
            self.assertEqual(k.player.state, "playing")
            k.backdrop.event_generate("<ButtonPress-1>", x=x, y=y)
            k.backdrop.event_generate("<ButtonRelease-1>", x=x, y=y)
            self.assertEqual(k.player.state, "idle")
        self.assertFalse(self.error)

    def test_inactive_stop_preserves_bookmark_but_pending_selection_can_be_cancelled(self):
        k = self.k
        player = k.player
        player._request = k.read_audio_request(self.other, k.sources[self.other])
        player._position = 14300
        k.switch_source(self.demo)
        k.switch_source(self.other)
        stop = SimpleNamespace(x=k.width-6, y=k.height//2, x_root=200, y_root=150)
        with patch.object(k.desktop_reader, "cancel") as cancel, patch.object(k.surface, "show") as show:
            k.on_motion(stop)
            k.on_press(stop)
            k.on_release(stop)
            self.assertIn("0:14", k.tooltip_text("play"))
            self.assertFalse(show.call_args.args[0].can_stop)
            self.assertEqual(str(k.backdrop.cget("cursor")), "arrow")
            cancel.assert_not_called()
            k.desktop_reader._result = (None, ("ok", "Example"))
            k.redraw()
            self.assertTrue(show.call_args.args[0].can_stop)
            self.assertEqual(str(k.backdrop.cget("cursor")), "hand2")
            k.on_press(stop)
            k.on_release(stop)
            cancel.assert_called_once()
            self.assertIn("0:14", k.tooltip_text("play"))
        self.assertFalse(self.error)

    def test_disabled_play_can_still_drag_and_open_controls(self):
        k = self.k
        k.player.stop()
        play = SimpleNamespace(x=k.width-round(36*k.scale), y=k.height//2, x_root=200, y_root=150)
        with patch.object(k, "has_response", return_value=False), patch.object(k, "play_pause") as start:
            k.on_motion(play)
            self.assertEqual(str(k.backdrop.cget("cursor")), "arrow")
            k.on_press(play)
            k.on_release(play)
            start.assert_not_called()
            k.on_press(play)
            play.x_root += 30
            k.on_drag(play)
            self.assertTrue(k.dragging)
            k.on_release(play)
            k.show_menu(play)
            self.assertTrue(k.menu.bind("<space>"))
            start.assert_not_called()

    def test_remaining_time_tracks_speed_and_waits_for_the_full_recording(self):
        k = self.k
        k.player._position, k.player._duration = 10000, 70001
        k.player.set_speed(1.5)
        k.open_playback_menu()
        k.root.update()
        width = k.menu.winfo_reqwidth()
        frame = k.menu.winfo_children()[0]
        end = next(w for row in frame.winfo_children() for w in row.winfo_children()
                   if isinstance(w, tk.Label) and w.cget("text") == "1:10")
        self.assertEqual(str(end.cget("cursor")), "hand2")
        end.event_generate("<ButtonPress-1>", x=5, y=4)
        self.assertFalse(self.error)
        k.root.update_idletasks()
        self.assertEqual(end.cget("text"), "−0:41")
        self.assertEqual(k.menu.winfo_reqwidth(), width)
        self.assertTrue(k.menu.bind("<r>"))
        self.assertTrue(k.load_preferences()["remaining"])
        k.player.set_speed(2)
        k._refresh_menu(False)
        self.assertEqual(end.cget("text"), "−0:31")
        k.player._duration, k.player._buffered_ms = None, 20000
        k._refresh_menu(False)
        self.assertEqual(end.cget("text"), "0:20+")
        self.assertEqual(str(end.cget("cursor")), "arrow")
        k.player._duration = 70000
        k.toggle_remaining()
        self.assertEqual(end.cget("text"), "1:10")
        self.assertEqual(k.player.state, "paused")
        self.assertEqual(k.player.playback_time()[0], 10000)
        self.assertFalse(self.error)

    def test_many_web_selections_release_work_and_keep_positions(self):
        k = self.k
        players = set()
        with patch.object(gui["Player"], "_start_engine"), patch.object(gui["Player"], "start_playback", original_start):
            for i in range(10):
                key = f"web-local:{i}"
                k._web_sources[key] = gui["Source"](f"Page {i}", self.folder/key[-1], 10 + i)
                k._web_requests[key] = gui["AudioRequest"](key, 10 + i, f"Sample {i}.")
                k.refresh_sources()
                k.switch_source(key)
                k.play_pause()
                players.add(k.player)
                k.player._position = 2000 + i
            k.switch_source(self.other)
            self.assertEqual(len(players), 1)
            self.assertTrue(all(player._request is None for player in players))
            k.switch_source("web-local:9")
            k.play_pause()
            self.assertEqual(k.player.playback_time()[0], 2009)
            k.switch_source("web-local:1")
            k.play_pause()
            self.assertEqual(k.player.playback_time()[0], 2001)
            k.remove_web_source("web-local:0")
            self.assertEqual(k.player.source, "web-local:1")
            self.assertIsNone(k.player.saved_position("web-local:0", 10))
            k.toggle_source_prefetch("web-local:2")
            k.toggle_source_prefetch("web-local:3")
            self.assertEqual(set(k.player.prefetch.call_args.args[0]), {"web-local:2", "web-local:3"})

    def test_widget_shows_progress_without_resizing(self):
        k = self.k
        width = k.width
        with patch.object(k.surface, "show") as show:
            for position, length, expected in ((0, None, None), (6000, 24000, 25), (30000, 24000, 100)):
                k.player._position, k.player._duration = position, length
                k.redraw()
                self.assertEqual(show.call_args.args[0].progress, expected)
            k.player.stop()
            k.redraw()
            self.assertIsNone(show.call_args.args[0].progress)
        self.assertEqual(k.width, width)

    def test_switch_claude_tabs_and_resume(self):
        sp = self.k.player
        sp._request = self.k.read_audio_request(self.other, self.k.sources[self.other])
        sp._position = 14300
        self.k.switch_source(self.demo)
        self.k.switch_source(self.other)
        self.assertIn("0:14", self.k.tooltip_text("play"))
        with patch.object(sp, "_start_engine"), patch.object(sp, "start_playback", original_start.__get__(sp)):
            self.k.play_pause()
        self.assertEqual(sp.playback_time()[0], 14300)

    def setUp(self):
        super().setUp()
        self.start_controller(self.tabs)
        player = self.k.player
        player._state, player._source, player._paused = "playing", self.other, True
        self.file = self.k.sources[self.other].file

    def test_resume_same_response_after_new_text(self):
        self.file.write_text("New response while playback is paused.", encoding="utf-8")
        with patch.object(self.k, "play_request") as start_playback:
            self.k.play_pause()
        start_playback.assert_not_called()
        self.assertEqual(self.k.player.status(), ("playing", self.other))

    def test_resume_after_text_file_disappears(self):
        self.file.unlink()
        self.k.refresh_sources()
        with patch.object(self.k.surface, "show") as show:
            self.k.redraw()
        self.assertEqual(show.call_args.args[0].state, "paused")
        self.assertTrue(show.call_args.args[0].can_play)
        with patch.object(self.k, "play_request") as start_playback:
            self.k.play_pause()
        start_playback.assert_not_called()
        self.assertEqual(self.k.player.status(), ("playing", self.other))

    def test_restarting_from_beginning_is_explicit(self):
        with patch.object(self.k, "play_request") as start_playback:
            self.k.play_pause(from_start=True)
        start_playback.assert_called_once()
        self.assertEqual(start_playback.call_args.args[0].source, self.other)


if __name__ == "__main__":
    unittest.main()
