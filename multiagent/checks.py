"""Start-up checks: a Python that is new enough and has the packages, with a message that says exactly what to run."""
from __future__ import annotations      # keeps `str | None` annotations harmless on Python 3.9

import importlib.util
import re
import sys
from pathlib import Path

TEXTUAL_TESTED = (6, 0)           # the oldest Textual the screens were tested with (requirements.txt says the same)


def need_python() -> None:
    if sys.version_info < (3, 9):
        sys.exit(f"MultiAgent needs Python 3.9 or newer (this is {sys.version_info[0]}.{sys.version_info[1]}, "
                 f"{sys.executable}).")


def missing_packages_hint(names) -> str:
    req = Path(__file__).resolve().parent.parent / "requirements.txt"
    text = (f"MultiAgent needs the Python package(s): {', '.join(names)} - this Python does not have them yet.\n"
            f"  Python in use: {sys.executable}\n"
            f'  Install them:  "{sys.executable}" -m pip install -r "{req}"')
    if sys.platform.startswith("linux"):         # many distributions refuse pip installs into the system Python
        text += ("\n  If pip answers \"externally-managed-environment\", let MultiAgent make its own environment instead:\n"
                 f'  run  sh "{req.parent / "add-to-path.sh"}"  (it asks first), or install python3-venv and run\n'
                 f'  python3 -m venv ~/.local/share/multiagent/venv && ~/.local/share/multiagent/venv/bin/pip install -r "{req}"')
    return text


def need_packages() -> None:
    missing = [m for m in ("requests", "rich") if importlib.util.find_spec(m) is None]
    if missing:
        sys.exit(missing_packages_hint(missing))


def textual_too_old() -> str | None:
    """The installed Textual version if it is older than TEXTUAL_TESTED, else None (also None when it can't be told)."""
    try:
        from importlib import metadata
        have = metadata.version("textual")
        nums = tuple(int(n) for n in re.findall(r"\d+", have)[:2])
    except Exception:
        return None
    return have if nums and nums < TEXTUAL_TESTED else None


def old_textual_hint() -> str | None:
    have = textual_too_old()
    if not have:
        return None
    want = ".".join(str(n) for n in TEXTUAL_TESTED)
    return (f"Your Textual ({have}) is older than {want}, the oldest version MultiAgent was tested with, so parts of the "
            f'screen may not work. Update it:  "{sys.executable}" -m pip install -U "textual>={want}"')
# Updated 2026-10-28
