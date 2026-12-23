"""Console entry point for the optional, self-contained Claude Code integration."""

import sys
from pathlib import Path

import reader_hook
from claude_integration import configure


def run():
    args = sys.argv[1:]
    if args in (["--connect"], ["--disconnect"]):
        try:
            configure(Path.home() / ".claude" / "settings.json", Path(sys.executable), args == ["--connect"])
        except (ValueError, OSError):
            return 1
    else:
        try:
            reader_hook.main()
        except Exception as error:
            # Stop hooks must not block Claude, even if the reader failed.
            reader_hook.log(f"Hook error: {error!r}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
