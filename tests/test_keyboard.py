import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from test_support import gui


class GlobalShortcuts(unittest.TestCase):
    def run_messages(self, registrations, messages):
        k = gui["Controller"].__new__(gui["Controller"])
        k._closing = False
        k._hotkey_focus = threading.Event()
        k.desktop_reader = Mock()
        api = Mock()
        api.RegisterHotKey.side_effect = registrations
        inbox = iter(messages)

        def receive(msg, *args):
            key = next(inbox, None)
            if key is None:
                return 0
            msg._obj.message = 0x0312
            msg._obj.wParam = key
            return 1

        api.GetMessageW.side_effect = receive
        with patch.dict(gui, user32=api), patch.object(gui["reader_hook"], "log"):
            k._watch_hotkeys(44)
        self.assertIsNone(k._hotkey_thread)
        return k, api

    def test_selection_hotkey_never_activates_the_widget(self):
        k, api = self.run_messages([True, True], [2, 99])
        self.assertEqual([call.args for call in api.RegisterHotKey.call_args_list],
                         [(None, 1, 0x4003, ord("U")), (None, 2, 0x4003, ord("R"))])
        k.desktop_reader.request.assert_called_once_with()
        api.SetForegroundWindow.assert_not_called()
        self.assertFalse(k._hotkey_focus.is_set())
        self.assertEqual({call.args[1] for call in api.UnregisterHotKey.call_args_list}, {1, 2})

    def test_shortcuts_can_fail_independently_and_show_the_active_binding(self):
        k, api = self.run_messages([False, True], [1, 2])
        self.assertEqual(k.selection_shortcut, "Ctrl+Alt+R")
        k.desktop_reader.request.assert_called_once_with()
        api.UnregisterHotKey.assert_called_once_with(None, 2)
        api.SetForegroundWindow.assert_not_called()
        k, api = self.run_messages([True, False, True], [2])
        self.assertEqual(k.selection_shortcut, "Ctrl+Alt+Shift+R")
        self.assertEqual(api.RegisterHotKey.call_args.args, (None, 2, 0x4007, ord("R")))
        k.desktop_reader.request.assert_called_once_with()
        k, api = self.run_messages([True, False, False], [1, 2])
        self.assertIsNone(k.selection_shortcut)
        api.SetForegroundWindow.assert_called_once_with(44)
        self.assertTrue(k._hotkey_focus.is_set())
        k.desktop_reader.request.assert_not_called()
        api.UnregisterHotKey.assert_called_once_with(None, 1)

class Keyboard(unittest.TestCase):
    def test_keyboard_commands(self):
        k=gui["Controller"].__new__(gui["Controller"])
        k.player=Mock(speed=1.0)
        k.play_pause=Mock()
        k.stop_playback=Mock()
        k.choose_speed=Mock()
        k.choose_language=Mock()
        k.open_menu=Mock()
        k._refresh_menu=k.menu=None
        k.root=Mock()
        bindings={}
        k.root.bind=bindings.__setitem__
        k.bind_playback_keys(k.root)
        for key in ("space","Left","Right","Home","End","plus","minus","Key-0","KP_0","Down","Shift-F10","e","s","a"):
            self.assertEqual(bindings[f"<{key}>"](SimpleNamespace(keysym=key.split("-")[-1],widget=k.root)),"break")
        k.play_pause.assert_called_once()
        k.stop_playback.assert_called_once()
        k.player.seek_to.assert_called_once_with(0)
        self.assertEqual([x.args[0] for x in k.choose_language.call_args_list],["en","sv","auto"])
        self.assertEqual([x.args[0] for x in k.player.jump_by.call_args_list],[-10,10])
        self.assertEqual([x.args[0] for x in k.choose_speed.call_args_list],[1.25,0.75,1,1])
        self.assertEqual(k.open_menu.call_args_list, [call(actions=False), call(actions=True)])

    def test_windows_message_wakes_widget(self):
        k=gui["Controller"].__new__(gui["Controller"])
        k.root=Mock()
        k._closing=False
        k.desktop_reader=Mock()
        u=gui["user32"]
        with patch.dict(gui,window_handle=lambda _:0),patch.object(u,"SetForegroundWindow"):
            k.register_hotkey()
            try:
                for _ in range(100):
                    if k._hotkey_thread:
                        break
                    time.sleep(.01)
                self.assertIsNotNone(k._hotkey_thread)
                self.assertTrue(u.PostThreadMessageW(k._hotkey_thread,0x0312,1,0))
                self.assertTrue(k._hotkey_focus.wait(1))
            finally:
                if k._hotkey_thread:
                    u.PostThreadMessageW(k._hotkey_thread,0x0012,0,0)
