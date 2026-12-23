"""On-demand selection capture. No keyboard hooks, clipboard access or text files."""

import ctypes
import subprocess
import threading
from ctypes import wintypes as w
from reader_paths import SELECTION_BRIDGE as BRIDGE


LIMIT = 200_000


class _GuiInfo(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND),
                ("capture", w.HWND), ("menu", w.HWND), ("move", w.HWND), ("caret", w.HWND),
                ("rect", w.RECT)]


_user = ctypes.WinDLL("user32")
_user.GetGUIThreadInfo.argtypes = (w.DWORD, ctypes.POINTER(_GuiInfo))
_user.GetForegroundWindow.restype = w.HWND


def foreground():
    info = _GuiInfo(ctypes.sizeof(_GuiInfo))
    if (_user.GetGUIThreadInfo(0, ctypes.byref(info)) and info.active
            and info.active == _user.GetForegroundWindow()):
        return info.active, info.focus or 0
    return None


class Reader:
    """Run at most one UI Automation client and coalesce repeated requests."""

    def __init__(self):
        self._lock = threading.Lock()
        self._pending = self._result = None
        self._serial = 0
        self._closed = False
        self._process = None
        self.busy = False

    @property
    def pending(self):
        with self._lock:
            return self.busy or self._result is not None

    def _interrupt(self):
        # Called under the lock. Only the worker waits for the process to exit.
        if self._process is not None:
            try:
                self._process.kill()
            except OSError:
                pass  # The worker also enforces a deadline.
            self._process = None

    def _capture(self, serial, target):
        try:
            process = subprocess.Popen([str(BRIDGE), *map(str, target)],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            with self._lock:
                self._process = process
                if serial != self._serial:
                    self._interrupt()
            try:
                data, _ = process.communicate(timeout=2.5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                return "unavailable", ""
            finally:
                with self._lock:
                    self._process = None
            if process.returncode:
                errors = {1: "empty", 2: "protected", 3: "long", 4: "changed"}
                return errors.get(process.returncode, "unavailable"), ""
            text = data.decode("utf-8")
        except (OSError, UnicodeError):
            return "unavailable", ""
        if len(text) > LIMIT:
            return "long", ""
        return ("ok", text) if text.strip() else ("empty", "")

    def request(self):
        with self._lock:
            if self._closed:
                return
            self._serial += 1
            self._interrupt()
            self._result = None
            self._pending = self._serial, foreground()
            if not self.busy:
                self.busy = True
                threading.Thread(target=self._work, name="Read selection", daemon=False).start()

    def _work(self):
        while True:
            with self._lock:
                if self._pending is None:
                    self.busy = False
                    return
                (serial, target), self._pending = self._pending, None
            result = self._capture(serial, target) if target else ("empty", "")
            with self._lock:
                if serial == self._serial:
                    self._result = target, result

    def take(self):
        with self._lock:
            if self._result is not None:
                (target, result), self._result = self._result, None
                if result[0] != "changed" and (not target or foreground() == target):
                    return result
        return None

    def cancel(self, *, close=False):
        with self._lock:
            self._serial += 1
            self._interrupt()
            self._pending = self._result = None
            self._closed |= close

    def close(self):
        self.cancel(close=True)
