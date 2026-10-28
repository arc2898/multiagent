from __future__ import annotations

import argparse
import sys

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax

from . import __version__
from .choices import EFFORT_CHOICES, MODES
from .commands import EXIT
from .config import load_config
from .session import Session
from .themes import THEMES


def make_printer(con: Console):
    def say(kind: str, text: str, via: str | None = None) -> None:
        if kind == "assistant":
            con.print(f"[dim]▸ {via or ''}[/dim]")
            con.print(Markdown(text))
        elif kind == "thought":
            con.print(f"[italic dim]{text}[/italic dim]")
        elif kind == "tool":
            con.print(f"  ⚙ {text}", style="dim", markup=False, highlight=False)
        elif kind == "result":
            con.print(f"    ↳ {text}", style="red dim" if text.startswith("error") else "green dim", markup=False, highlight=False)
        elif kind == "error":
            con.print(text, style="bold red", markup=False)
        elif kind == "system":
            con.print(text, style="cyan", markup=False)
        elif kind == "route":
            con.print(f"→ {text}", style="dim", markup=False, highlight=False)
        elif kind == "btw":
            con.print(Panel(Markdown(text), title="btw", title_align="left", border_style="magenta"))
        elif kind == "report":
            con.print(Panel(Markdown(text), title="research report", title_align="left", border_style="cyan"))
        elif kind == "diff":
            con.print(Syntax(text, "diff", theme="ansi_dark", word_wrap=True))
        else:
            con.print(text, markup=False)
    return say


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(
        prog="multiagent", description="Multi-provider, multi-key, quota-aware coding agent",
        epilog="Windows: run add-to-path.cmd (in the MultiAgent folder) once, then 'multiagent' works from any folder "
               "(take it off again with: add-to-path.cmd remove).  Linux / macOS: run ./add-to-path.sh instead "
               "(./add-to-path.sh remove to undo).")
    ap.add_argument("task", nargs="*", help="run one task and exit; omit for interactive mode")
    ap.add_argument("-c", "--config", help="path to config JSON")
    ap.add_argument("-w", "--workdir", default=".", help="workspace directory (default: .)")
    ap.add_argument("-m", "--model", help="provider/model to pin first")
    ap.add_argument("-e", "--effort", choices=list(EFFORT_CHOICES),
                    help="thinking level: auto = chosen per task, off = send none, or low..max (default: auto)")
    ap.add_argument("-s", "--shell", help="default shell for commands: bash, sh, zsh (Linux/macOS); cmd, powershell, wsl (Windows)")
    ap.add_argument("--theme", choices=list(THEMES), help="colour scheme")
    ap.add_argument("--mode", choices=list(MODES), help="start in this mode")
    ap.add_argument("-y", "--yes", action="store_true", help="auto-approve file writes and commands")
    ap.add_argument("--resume", action="store_true", help="continue the saved conversation in this workspace")
    ap.add_argument("--plain", action="store_true", help="line-based REPL instead of the full-screen TUI")
    ap.add_argument("--init-config", action="store_true",
                    help="write the built-in provider setup to multiagent.json so you can edit limits and models")
    ap.add_argument("--web", action="store_true", help="also start the local web dashboard")
    ap.add_argument("--version", action="version", version=f"multiagent {__version__}")
    a = ap.parse_args(argv)

    err = Console(stderr=True)
    if a.init_config:
        _init_config()
        return
    # Start-up messages are collected, not printed on the spot: the full-screen app hides anything printed before it
    # opens, so it shows them inside the chat; plain mode prints them below.
    notes: list[str] = []
    cfg = load_config(a.config, log=notes.append)

    def flush() -> None:
        while notes:
            err.print(notes.pop(0), style="yellow", markup=False)

    plain = bool(a.task) or a.plain
    if plain:
        flush()
        if cfg.vault.locked:
            _unlock_plain(cfg, err)

    # ---- full-screen TUI (default for interactive use) ----
    if not plain:
        try:
            from .tui import MultiApp
        except ImportError:
            from .checks import missing_packages_hint
            flush()
            err.print(missing_packages_hint(["textual"]) + "\nUsing plain mode for now.", style="yellow", markup=False)
            if cfg.vault.locked:
                _unlock_plain(cfg, err)
        else:
            app = MultiApp(cfg, a.workdir, notes)
            notes.extend(_apply(app.session, a))
            app.run()
            return

    # ---- plain mode / one-shot ----
    con = Console()

    def ask(name, args):
        detail = args.get("command") or args.get("path") or args.get("url") or args.get("query") or ""
        sh = f"[{args['shell']}] " if args.get("shell") else ""
        try:
            r = input(f"  allow {name}: {sh}{detail}? [y/N/a=always] ").strip().lower()
        except (EOFError, KeyboardInterrupt):        # nobody is there to answer (piped input, Ctrl+C): that's a no
            return False
        if r == "a":
            print(sess.set_auto_approve(True))
        return r in ("y", "yes", "a")

    sess = Session(cfg, a.workdir, approve=ask, say=make_printer(con))
    flush()
    for line in _apply(sess, a):
        print(line)
    cfg.manager.listeners.append(lambda k, t: err.print(f"· {t}", style="dim", markup=False) if k != "call" else None)

    if a.task:
        # One-shot: uses the model list saved by an earlier run, never waits for the network. A task prints its answer
        # as it goes; a slash command (multiagent /models) hands its answer back, so that is printed here.
        out = sess.handle(" ".join(a.task))
        if out and out != EXIT:
            print(out)
        return
    sess.start_discovery()                   # which models do the providers offer today? (background, only when the list is old)
    print("multiagent (plain mode). /help for commands, /exit to quit.")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        try:
            out = sess.handle(line)
        except KeyboardInterrupt:
            sess.agent.cancel()
            print("(interrupted)")
            continue
        if out == EXIT:
            break
        if out:
            print(out)


def _init_config() -> None:
    import json
    from pathlib import Path

    from .defaults import DEFAULT_CONFIG
    from .store import config_dir
    p = Path("multiagent.json")
    if p.exists():
        print(f"{p.resolve()} already exists - not overwriting it.")
        return
    p.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
    print(f"Wrote {p.resolve()}\n"
          "Edit limits, models and provider URLs in it. API keys go in Settings or environment variables, not here.\n"
          "MultiAgent uses this file whenever you start it in this folder. For one config that applies in every folder,\n"
          f"save it as {config_dir() / 'config.json'} instead.")


def _unlock_plain(cfg, err) -> None:
    """Plain / one-shot mode: unlock the encrypted key vault with MULTIAGENT_PASSWORD or a prompt."""
    import getpass
    import os
    pw = os.environ.get("MULTIAGENT_PASSWORD")
    for attempt in range(3):
        if pw is None:
            try:
                pw = getpass.getpass("MultiAgent key password (empty = skip): ")
            except (EOFError, KeyboardInterrupt):
                break
        if not pw:
            break
        if cfg.vault.unlock(pw):
            cfg.refresh_keys()
            return
        err.print("wrong password", style="red")
        pw = None
    err.print("keys stay locked - only keys from environment variables are available.", style="yellow")


def _apply(sess: Session, a) -> list[str]:
    """The command-line options, applied through the same Session methods as the slash commands, the Settings page and
    the web dashboard (so they are checked, remembered and worded the same way). Returns what to tell the user:
    confirmations and problems alike, in order."""
    out: list[str] = []

    def run(fn, *args) -> None:
        try:
            msg = fn(*args)
        except ValueError as e:
            msg = str(e)
        if msg:
            out.append(msg)

    if a.model:
        if sess.cfg.vault.locked:
            sess.wanted_pin = a.model          # the saved keys decide which models exist: pinned once they're unlocked
        else:
            run(sess.set_model, a.model)
    if a.effort:
        run(sess.set_effort, a.effort)
    if a.shell:
        run(sess.set_shell, a.shell)
    if a.theme:
        run(sess.set_theme, a.theme)
    if a.mode:
        run(sess.set_mode, a.mode)
    if a.yes:
        run(sess.set_auto_approve, True)
    if a.resume:
        run(sess.resume)
    if a.web:
        run(sess.handle, "/web")
    return out


if __name__ == "__main__":
    main()
# Updated 2026-10-28
