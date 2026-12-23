"""Link live Windows Terminal tabs to the hook and widget."""

import ctypes
import hashlib
import json
import os
import re
import subprocess
import threading
from ctypes import wintypes as w
from reader_paths import STATE_DIR, TERMINAL_BRIDGE, session_dir

BRIDGE = TERMINAL_BRIDGE
TAB_BINDINGS = STATE_DIR / "tab_bindings.json"
SESSIONS = session_dir(STATE_DIR)
_TAB_ID = re.compile(r"[1-9]\d{0,9}:[1-9]\d{0,19}")


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
        ("module", w.DWORD), ("threads", w.DWORD), ("parent_pid", w.DWORD), ("priority", w.LONG),
        ("flags", w.DWORD), ("name", w.WCHAR * 260),
    ]


def source_key(tab):
    return "@t" + hashlib.sha256(tab.encode("ascii")).hexdigest()[:24]


def tab_file(folder, tab):
    return folder / ("c" + source_key(tab)[2:14] + ".txt")


def session_file(tab):
    return tab_file(SESSIONS, tab).with_suffix(".session")


def _cached_tab():
    try:
        bindings = json.loads(TAB_BINDINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(bindings, dict):
        return None
    clients = {
        entry["ClientId"]: (tab, entry["CreatedAt"]) for tab, entry in bindings.items()
        if _TAB_ID.fullmatch(tab) and isinstance(entry, dict)
        and type(entry.get("ClientId")) is int and type(entry.get("CreatedAt")) is int
    }
    if not clients:
        return None

    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.argtypes = (w.DWORD, w.DWORD)
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = (w.HANDLE, ctypes.POINTER(_ProcessEntry))
    k.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
    k.OpenProcess.restype = w.HANDLE
    k.GetProcessTimes.argtypes = (w.HANDLE, *((ctypes.POINTER(ctypes.c_int64),) * 4))
    k.CloseHandle.argtypes = (w.HANDLE,)
    snapshot = k.CreateToolhelp32Snapshot(2, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return None
    table = {}
    try:
        row = _ProcessEntry(size=ctypes.sizeof(_ProcessEntry))
        valid = k.Process32FirstW(snapshot, ctypes.byref(row))
        while valid:
            table[row.pid] = row.parent_pid, row.name.casefold()
            valid = k.Process32NextW(snapshot, ctypes.byref(row))
    finally:
        k.CloseHandle(snapshot)

    pid = os.getpid()
    for _ in range(32):
        if pid not in table:
            break
        parent_pid, name = table[pid]
        if name in ("claude.exe", "node.exe"):
            # Another Claude process may be nested in this tab. Avoid guessing.
            if pid not in clients:
                return None
            tab, start = clients[pid]
            process = k.OpenProcess(0x1000, False, pid)
            if not process:
                return None
            try:
                times = [ctypes.c_int64() for _ in range(4)]
                if k.GetProcessTimes(process, *(ctypes.byref(timestamp) for timestamp in times)) and times[0].value == start:
                    return tab
            finally:
                k.CloseHandle(process)
            return None
        pid = parent_pid
    return None


def current_tab():
    if os.name != "nt" or not BRIDGE.is_file():
        return None
    tab = _cached_tab()
    if tab or not os.environ.get("WT_SESSION"):
        return tab
    try:
        response = subprocess.run(
            [str(BRIDGE), "--identify", str(os.getpid()), str(TAB_BINDINGS)], stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8-sig", timeout=.8, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    tab = response.stdout.strip()
    return tab if response.returncode == 0 and _TAB_ID.fullmatch(tab) else None


def parse_tabs(row):
    data = json.loads(row)
    if not isinstance(data, dict):
        raise ValueError("Invalid tab snapshot")
    return {
        tab: "".join(t for t in name if t.isprintable()).strip()[:160]
        for tab, name in data.items() if _TAB_ID.fullmatch(tab) and isinstance(name, str)
    }


class TerminalWatcher:
    """Read tab metadata from a local process outside the Tk thread."""

    def __init__(self, bindings):
        self._bindings = bindings
        self._snapshot = None
        self._process = None
        self._stop = threading.Event()
        self._mutex = threading.Lock()
        self._thread = threading.Thread(target=self._watch, name="Terminal tabs", daemon=True)
        self._thread.start()

    def snapshot(self):
        with self._mutex:
            return None if self._snapshot is None else self._snapshot.copy()

    def _watch(self):
        while not self._stop.is_set():
            try:
                with self._mutex:
                    if self._stop.is_set():
                        return
                    p = subprocess.Popen(
                        [str(BRIDGE), "--watch", str(os.getpid()), str(self._bindings)],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        encoding="utf-8-sig", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    self._process = p
                with p.stdout as stream:
                    for row in stream:
                        try:
                            snapshot = parse_tabs(row)
                        except ValueError:
                            continue
                        with self._mutex:
                            self._snapshot = snapshot
                p.wait()
            except OSError:
                pass
            finally:
                with self._mutex:
                    self._process = None
                    self._snapshot = None
            self._stop.wait(2)

    def close(self):
        self._stop.set()
        with self._mutex:
            if self._process is not None and self._process.poll() is None:
                try:
                    self._process.terminate()
                except OSError:
                    pass
        self._thread.join(timeout=.5)
