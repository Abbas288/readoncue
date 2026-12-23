"""Use Read on Cue folders on first install and keep prior installations in place."""

import json
import os
import sys
from pathlib import Path


def existing_or_default(parent, *names):
    """Prefer existing legacy directories in order, otherwise use the final name."""
    for name in names[:-1]:
        path = parent / name
        if path.is_dir():
            return path
    return parent / names[-1]


def response_folder(folder):
    """Keep the hook and player together even when empty folders survive an upgrade."""
    names = ("Uppläsning", "Claude Reader", "Read on Cue")
    if folder.name not in names:
        return folder
    existing = [folder.parent / name for name in names if (folder.parent / name).is_dir()]
    if len(existing) > 1:
        for candidate in existing:
            if any(path.is_file() for path in candidate.glob("*.txt")):
                return candidate
    return existing[0] if existing else folder


def player_root(local):
    """Match Setup and the native host, even if an old browser left folders behind."""
    names = ("Claude-uppläsning", "Claude Reader", "Read on Cue")
    for player, candidates in (("ReadOnCue.exe", names), ("Claude-reader.exe", names[:-1])):
        for name in candidates:
            if (local / name / "app" / player).is_file():
                return local / name
    return existing_or_default(local, *names)


LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
DATA_DIR = player_root(LOCAL)
TEXT_DIR = response_folder(Path.home() / "Desktop" / "Read on Cue")
AUDIO_CACHE = existing_or_default(DATA_DIR, "ljudcache-nst-v2", "audio-cache-nst-v2")
# Cache identities must remain stable across upgrades.
CACHE_PREFIX = "NST-först:"
WEB_QUEUE = DATA_DIR / "browser-queue"


def ffmpeg_executable() -> str:
    """Prefer the per-user installation and keep PATH support for manual setups."""
    installed = DATA_DIR / "tools" / "ffmpeg.exe"
    return str(installed) if installed.is_file() else "ffmpeg"


def installed_paths(home, data):
    """Keep packaged apps out of the extraction folder, including the Stop hook."""
    state = data / "state"
    bridge = data / "app" / "TerminalBridge.exe"
    hooks = home / ".claude" / "hooks"
    if any((hooks / name).is_file() for name in ("reader_preferences.json", "las_upp_gui.json",
                                                 "reader_hook.py", "las_upp.py")):
        state = hooks
        if not bridge.is_file():
            bridge = hooks / bridge.name
    state.mkdir(parents=True, exist_ok=True)
    return state, bridge


def source_paths(folder):
    """Keep standalone hooks portable and checkout builds out of the source tree."""
    root = folder.parent
    if folder.name != "src" or not (root / "build.ps1").is_file():
        return folder, folder
    legacy = ("reader_preferences.json", "las_upp_gui.json", "tab_bindings.json",
              "las_upp_flikminne.json", "tab_sessions", "las_upp_fliksessioner")
    state = root if any((root / name).exists() for name in legacy) else root / ".state"
    state.mkdir(exist_ok=True)
    return state, root / "build/bin"


MODULE_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    STATE_DIR, TERMINAL_BRIDGE = installed_paths(Path.home(), DATA_DIR)
    SELECTION_BRIDGE = MODULE_DIR / "SelectionBridge.exe"
else:
    STATE_DIR, BRIDGE_DIR = source_paths(MODULE_DIR)
    TERMINAL_BRIDGE = BRIDGE_DIR / "TerminalBridge.exe"
    SELECTION_BRIDGE = BRIDGE_DIR / "SelectionBridge.exe"


def session_dir(folder):
    return existing_or_default(folder, "las_upp_fliksessioner", "tab_sessions")


def load_preferences(path):
    """Prefer current settings. Import older keys without modifying the original file."""
    try:
        if not path.exists():
            path = path.with_name("las_upp_gui.json")
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    aliases = {
        "vald": "selected", "hastighet": "speed", "kompakt": "compact",
        "lyssnat": "listened", "forbered_fonster": "prefetch_sources",
        "forbered_alla_fonster": "prefetch_all",
    }
    for old, new in aliases.items():
        if old in data:
            data.setdefault(new, data.pop(old))
    return data


def import_tab_bindings(path, write_atomic):
    """Carry over tab colors and process identities once before the watcher starts."""
    previous = path.with_name("las_upp_flikminne.json")
    if path.exists() or not previous.is_file():
        return
    try:
        old = json.loads(previous.read_text(encoding="utf-8"))
        if not isinstance(old, dict):
            return
        fields = {"Element": "Element", "Farg": "Color", "Klient": "ClientId", "Skapad": "CreatedAt"}
        migrated = {
            key: {new: item[name] for name, new in fields.items()}
            for key, item in old.items() if isinstance(item, dict) and fields.keys() <= item.keys()
        }
        write_atomic(path, json.dumps(migrated))
    except (OSError, ValueError):
        # The watcher can rebuild the tab map.
        return
