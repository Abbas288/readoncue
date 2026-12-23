"""Opt-in registration of the installed Windows Stop hook."""

import ctypes
import json
import os
import re
import tempfile
from pathlib import Path

_LEGACY = re.compile(r"""(?:^|[\s\\/"'])(reader_hook|las_upp)\.py(?:$|[\s"'])""", re.IGNORECASE)


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys in Claude settings")
    return result


def _update(settings, location, enable):
    if not isinstance(settings, dict) or not isinstance(settings.get("hooks", {}), dict):
        raise ValueError("Invalid Claude settings")
    hooks = settings.setdefault("hooks", {})
    groups = hooks.setdefault("Stop", [])
    if not isinstance(groups, list):
        raise ValueError("Invalid Stop hook list")
    entry = {"type": "command", "command": f'"{location}"'}
    installed = False
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise ValueError("Invalid Stop hook group")
        for item in group["hooks"]:
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                raise ValueError("Invalid Stop hook")
            if item["type"] == "command":
                value = item.get("command")
                if not isinstance(value, str):
                    raise ValueError("Invalid Stop hook command")
                normalized = value.strip().strip("\"'").replace("\\", "/").casefold()
                if normalized == location.casefold() or _LEGACY.search(value):
                    installed = True
    if enable:
        if installed:
            return False
        groups.append({"hooks": [entry]})
        return True

    changed = False
    for index in reversed(range(len(groups))):
        group = groups[index]
        if entry in group["hooks"]:
            group["hooks"] = [item for item in group["hooks"] if item != entry]
            changed = True
            if not group["hooks"]:
                del groups[index]
    if not groups:
        del hooks["Stop"]
    if not hooks:
        del settings["hooks"]
    return changed


def _replace(path, staged, backup):
    # Keep the original file and its ACLs using the Windows replacement API.
    replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace.argtypes = [ctypes.c_wchar_p] * 3 + [ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    replace.restype = ctypes.c_int
    if not replace(str(path), str(staged), str(backup), 0, None, None):
        error = ctypes.get_last_error()
        if not path.exists() and backup.exists():
            backup.rename(path)
        raise ctypes.WinError(error)


def configure(path: Path, executable: Path, enable: bool) -> None:
    """Change only Reader's Stop hook. Leave missing or unchanged files alone."""
    location = executable.as_posix()
    if (not re.fullmatch(r"[a-z]:/[\w .\-/]+\.exe", location, re.IGNORECASE)
            or any(part.endswith((" ", ".")) for part in executable.parts)):
        raise ValueError("Unsupported shell characters in the Reader installation path")
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        if not enable:
            return
        original = None
    settings = {} if original is None else json.loads(original, object_pairs_hook=_unique_keys)
    if not _update(settings, location, enable):
        return
    result = (json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".reader-",
                                     suffix=".tmp", delete_on_close=False) as output:
        staged = Path(output.name)
        output.write(result)
        output.flush()
        os.fsync(output.fileno())
        output.close()
        if original is None:
            # On Windows rename fails if another writer created the file first.
            staged.rename(path)
            return
        if path.read_bytes() != original:
            raise OSError("Claude settings changed during setup")
        backup = staged.with_suffix(".bak")
        _replace(path, staged, backup)
        if backup.read_bytes() != original:
            # Restore a racing write only if our revision is still current.
            if path.read_bytes() == result:
                recovery = staged.with_suffix(".conflict.bak")
                _replace(path, backup, recovery)
                if recovery.read_bytes() == result:
                    recovery.unlink()
            raise OSError("Claude settings changed during setup")
