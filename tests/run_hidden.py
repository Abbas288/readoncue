"""Run hidden GUI tests without stealing focus or registering desktop hotkeys."""
import gc
import sys
import threading
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch
from test_support import gui

class HiddenSurface:
    def __init__(self, hwnd):
        pass
    def resize(self, layout, scale):
        self.width = round(layout.width * scale)
        self.height = round(28 * scale)
    def text_width(self, text):
        return 7*len(text)
    def show(self, view):
        pass
    def close(self):
        pass

def disable_hotkey(k):
    k._hotkey_thread = None
    k._hotkey_focus = threading.Event()

def hidden(init):
    def create(window, *args, **kwargs):
        init(window, *args, **kwargs)
        window.attributes("-alpha",0)
    return create

with patch.object(tk.Tk,"__init__",hidden(tk.Tk.__init__)), patch.object(tk.Toplevel,"__init__",hidden(tk.Toplevel.__init__)), patch.object(tk.Misc,"focus_force"), patch.object(gui["Controller"],"register_hotkey",disable_hotkey), patch.dict(gui,WidgetSurface=HiddenSurface,WEB_QUEUE=Path("no-browser-tests")):
    tests = ["test_languages", "test_app", "test_clip_transitions", "test_audio_cache", "test_navigation", "test_tempo",
             "test_voice_selection", "test_startup", "test_progressive_playback", "test_terminal", "test_claude_integration",
             "test_browser_selection", "test_desktop_selection", "test_source_selection", "test_playback_menu", "test_menu_placement",
             "test_keyboard.GlobalShortcuts", "test_keyboard.Keyboard.test_keyboard_commands", "test_site_widget"]
    suite=unittest.defaultTestLoader.loadTestsFromNames(tests)
    result=unittest.TextTestRunner(verbosity=1).run(suite)
    gc.collect()
    sys.exit(not result.wasSuccessful())
