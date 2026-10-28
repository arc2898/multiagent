"""python -m multiagent  - checks that Python and the packages are usable, then starts the app."""
import os
import sys

from . import checks


def drop_current_folder_from_path() -> None:
    """`python -m` puts the folder you are in first on the import path. A file there named like a package MultiAgent
    needs (requests.py, a rich/ folder ...) would then replace the real one. Python 3.11+ can be told not to
    (PYTHONSAFEPATH, which the launchers set); this does the same on every version. The folder of MultiAgent itself stays."""
    here = os.path.abspath(os.getcwd())
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if here != root:
        sys.path[:] = [p for p in sys.path if os.path.abspath(p or here) != here]


def run() -> None:
    drop_current_folder_from_path()
    checks.need_python()
    if len(sys.argv) in (2, 3) and sys.argv[1] in ("--add-to-path", "--remove-from-path"):
        from .pathsetup import main
        sys.exit(main(remove=sys.argv[1] == "--remove-from-path", quiet="/q" in sys.argv[2:]))
    checks.need_packages()
    from .cli import main
    main()


if __name__ == "__main__":
    run()
# Updated 2026-10-28
