"""Full-screen terminal UI (Textual). Settings (F10) lives in settings_ui.py.

Everything is reachable by mouse or keyboard:
  top bar     clickable chips: mode / model / thinking / shell / auto-approve / auto-switch / dispatcher / settings
  left        chat (markdown), prompt box with history (Up/Down) and /command suggestions (Right arrow accepts)
  right       tabs: Quota (Enter pins a model) | Keys (Enter revives a dead key) | Events | Changes | Plan
  Ctrl+P      command palette with every slash command
"""
from __future__ import annotations

import threading
import time
from functools import partial

from rich.cells import cell_len
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.css.query import NoMatches
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.theme import Theme
from textual.widgets import DataTable, Footer, Input, OptionList, RichLog, Static, TabbedContent, TabPane
from textual.widgets.option_list import Option

from . import media
from .choices import EFFORT_LABELS, MODE_HELP, MODES
from .commands import EXIT
from .config import Config
from .quota import describe_state
from .render import KEY_COLS, QUOTA_COLS, SEP, key_rows, quota_rows, slot_label
from .session import Session
from .dispatch import own_words
from .messages import text_of
from .settings_ui import SettingsScreen, UnlockScreen
from .themes import SCHEMES, paint

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
CHAT_EVENTS = {"limit", "wait", "error", "key", "model", "dispatch"}
EVENT_STYLE = {"call": "dim", "limit": "yellow", "wait": "yellow", "error": "red", "key": "red", "model": "magenta",
               "dispatch": "cyan"}
TABS = ["t-quota", "t-keys", "t-events", "t-changes", "t-plan"]
TAB_OF = {"quota": "t-quota", "keys": "t-keys", "events": "t-events", "changes": "t-changes", "plan": "t-plan"}


def textual_theme(name: str) -> Theme:
    """The colour scheme `name` (themes.py) as a Textual theme called ma-<name>."""
    s = SCHEMES[name]
    return Theme(name=f"ma-{name}", primary=s["accent"], secondary=s["accent"], accent=s["accent"], warning=s["warn"],
                 error=s["bad"], success=s["ok"], foreground=s["fg"], background=s["bg"], surface=s["surface"],
                 panel=s["panel"], dark=s["dark"],
                 variables={"text-muted": s["dim"], "border": s["border"], "border-blurred": s["border"]})


# ------------------------------------------------------------------------------ widgets -----------------
class Chip(Static):
    """A clickable status-bar segment."""

    def __init__(self, action: str, id: str):
        super().__init__("", id=id, classes="chip")
        self.action_name = action

    async def on_click(self) -> None:
        await self.app.run_action(self.action_name)


class PromptInput(Input):
    BINDINGS = [Binding("up", "hist_prev", show=False), Binding("down", "hist_next", show=False)]

    def __init__(self, **kw):
        super().__init__(**kw)
        self.history: list[str] = []
        self._pos: int | None = None
        self._draft = ""

    def remember(self, text: str) -> None:
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self._pos = None

    def action_hist_prev(self) -> None:
        if not self.history:
            return
        if self._pos is None:
            self._draft, self._pos = self.value, len(self.history)
        self._pos = max(0, self._pos - 1)
        self.value = self.history[self._pos]
        self.cursor_position = len(self.value)

    def action_hist_next(self) -> None:
        if self._pos is None:
            return
        self._pos += 1
        if self._pos >= len(self.history):
            self._pos, self.value = None, self._draft
        else:
            self.value = self.history[self._pos]
        self.cursor_position = len(self.value)


class Picker(ModalScreen):
    """Pick one item from a list (mouse or keyboard). Dismisses with the chosen value or None."""
    BINDINGS = [Binding("escape", "close", "Close")]
    CSS = """
    Picker { align: center middle; }
    #pk { width: 70; max-width: 90%; height: auto; max-height: 80%; border: round $accent; background: $surface; padding: 0 1; }
    #pk-title { text-style: bold; padding: 0 1; }
    #pk-list { height: auto; max-height: 24; border: none; }
    """

    def __init__(self, title: str, items: list[tuple[str, str]], current: str | None = None):
        super().__init__()
        self.title_text, self.items, self.current = title, items, current

    def compose(self) -> ComposeResult:
        with Vertical(id="pk"):
            yield Static(Text(self.title_text + "   (Enter = choose, Esc = close)"), id="pk-title")
            yield OptionList(*[Option(Text(("● " if v == self.current else "  ") + label), id=v)
                               for v, label in self.items], id="pk-list")

    def on_mount(self) -> None:
        ol = self.query_one("#pk-list", OptionList)
        for i, (v, _) in enumerate(self.items):
            if v == self.current:
                ol.highlighted = i
        ol.focus()

    @on(OptionList.OptionSelected)
    def _chosen(self, e: OptionList.OptionSelected) -> None:
        self.dismiss(e.option.id)

    def action_close(self) -> None:
        self.dismiss(None)


class ApprovalScreen(ModalScreen):
    BINDINGS = [Binding("y", "choose('y')", "Allow"), Binding("n", "choose('n')", "Deny"),
                Binding("a", "choose('a')", "Always"), Binding("escape", "choose('n')", "Deny")]
    CSS = """
    ApprovalScreen { align: center middle; }
    #dlg { width: 90%; max-width: 110; height: auto; max-height: 85%; border: round $warning; padding: 1 2; background: $surface; }
    #btns { height: 3; margin-top: 1; }
    .abtn { width: auto; padding: 0 2; margin-right: 2; background: $boost; }
    .abtn:hover { background: $accent; }
    #allow { background: $success; color: $background; } #deny { background: $error; color: $background; }
    """

    def __init__(self, title: str, detail: Text):
        super().__init__()
        self.title_text, self.detail = title, detail

    def compose(self) -> ComposeResult:
        with Vertical(id="dlg"):
            yield Static(Text(self.title_text, style=paint(self.app.session.settings.theme, "bold yellow")))
            yield Static(self.detail)
            with Horizontal(id="btns"):
                yield _Btn("  Allow (y)  ", "y", id="allow")
                yield _Btn("  Deny (n)  ", "n", id="deny")
                yield _Btn("  Always (a)  ", "a", id="always")

    def action_choose(self, v: str) -> None:
        self.dismiss(v)


class _Btn(Static):
    def __init__(self, label: str, value: str, id: str):
        super().__init__(Text(label), id=id, classes="abtn")
        self.value = value

    def on_click(self) -> None:
        self.screen.dismiss(self.value)


class SlashProvider(Provider):
    """Ctrl+P: fuzzy-search every slash command."""

    def _cmds(self):
        seen, out = set(), []
        for c in self.app.session.commands.values():
            if c.name not in seen:
                seen.add(c.name)
                out.append(c)
        return sorted(out, key=lambda c: c.name)

    async def discover(self) -> Hits:
        for c in self._cmds():
            yield DiscoveryHit(f"/{c.name} {c.usage}".strip(), partial(self.app.palette_pick, c.name), help=c.help)

    async def search(self, query: str) -> Hits:
        m = self.matcher(query)
        for c in self._cmds():
            text = f"/{c.name} {c.usage}".strip()
            score = m.match(text)
            if score > 0:
                yield Hit(score, m.highlight(text), partial(self.app.palette_pick, c.name), help=c.help)


# ------------------------------------------------------------------------------ app ---------------------
class MultiApp(App):
    TITLE = "MultiAgent"
    COMMANDS = App.COMMANDS | {SlashProvider}
    CSS = """
    #bar { height: 1; background: $panel; }
    .chip { width: auto; padding: 0 1; margin-right: 1; background: $boost; }
    .chip:hover { background: $accent; }
    #c-state { width: 1fr; text-align: right; margin-right: 0; background: $panel; }
    #body { height: 1fr; }
    #left { width: 1fr; min-width: 40; }
    #chat { height: 1fr; border: round $primary; padding: 0 1; }
    #in { dock: bottom; }
    #right { width: 46%; min-width: 58; max-width: 110; }
    Screen.wide #right { width: 72%; max-width: 240; }
    #tabs { height: 1fr; }
    DataTable { height: 1fr; }
    #events, #changes, #plan { height: 1fr; padding: 0 1; }
    """
    BINDINGS = [
        Binding("f1", "help", "Help"), Binding("f10", "settings", "Settings"), Binding("f2", "pick_model", "Model"),
        Binding("f3", "pick_effort", "Effort"), Binding("f4", "pick_shell", "Shell"), Binding("f5", "toggle_auto", "Auto-OK"),
        Binding("f6", "toggle_wide", "Monitor"), Binding("f7", "pick_mode", "Mode"), Binding("f8", "voice", "Voice"),
        Binding("f9", "screen", "Screen"), Binding("ctrl+o", "settings", "Settings", show=False),
        Binding("ctrl+t", "next_tab", "Tab", show=False), Binding("ctrl+l", "clear_chat", "Clear view", show=False),
        Binding("escape", "cancel", "Cancel run"),
    ]

    def __init__(self, cfg: Config, workdir: str, notes: list[str] | None = None):
        super().__init__()
        self.cfg = cfg
        self.notes = notes if notes is not None else []      # startup messages: written into the chat once it exists
        self.busy, self.run_started, self.current_via = False, 0.0, ""
        self.queue: list[str] = []
        self._changes_ver = -1
        self._tick_error = ""
        self._closing = False
        self._approvals: list[tuple] = []                    # (event, answer) of "Allow this?" prompts being waited on
        self.session = Session(cfg, workdir, approve=self._approve, say=self._say)
        self.session.ui_hook = self._ui_hook
        for name in SCHEMES:
            self.register_theme(textual_theme(name))
        self.theme = f"ma-{self.session.settings.theme}"
        cfg.manager.listeners.append(self._event)

    # ---- layout ----------------------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Horizontal(id="bar"):
            yield Chip("app.pick_mode", "c-mode")
            yield Chip("app.pick_model", "c-model")
            yield Chip("app.pick_effort", "c-effort")
            yield Chip("app.pick_shell", "c-shell")
            yield Chip("app.toggle_auto", "c-auto")
            yield Chip("app.toggle_switch", "c-switch")
            yield Chip("app.toggle_dispatch", "c-disp")
            yield Chip("app.settings", "c-set")
            yield Chip("app.cancel", "c-state")
        with Horizontal(id="body"):
            with Vertical(id="left"):
                yield RichLog(id="chat", wrap=True, markup=False, highlight=False, min_width=1)
                yield PromptInput(id="in", placeholder="Message, /command or @file   ·   F10 settings · Ctrl+P commands",
                                  suggester=SuggestFromList(self._suggestions(), case_sensitive=False))
            with Vertical(id="right"):
                with TabbedContent(id="tabs", initial="t-quota"):
                    with TabPane("Quota", id="t-quota"):
                        yield DataTable(id="quota", cursor_type="row", zebra_stripes=True)
                    with TabPane("Keys", id="t-keys"):
                        yield DataTable(id="keys", cursor_type="row", zebra_stripes=True)
                    with TabPane("Events", id="t-events"):
                        yield RichLog(id="events", wrap=True, markup=False, min_width=1)
                    with TabPane("Changes", id="t-changes"):
                        yield RichLog(id="changes", wrap=False, markup=False, min_width=1)
                    with TabPane("Plan", id="t-plan"):
                        yield RichLog(id="plan", wrap=True, markup=False, min_width=1)
        yield Footer()

    # shortcuts that belong to the chat screen: hidden and inactive while Settings / the unlock prompt is open
    CHAT_ONLY = {"help", "pick_model", "pick_effort", "pick_shell", "toggle_auto", "pick_mode", "toggle_wide", "voice",
                 "screen", "settings", "clear_chat", "next_tab", "toggle_switch", "toggle_dispatch"}

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in self.CHAT_ONLY and isinstance(self.screen, (SettingsScreen, UnlockScreen)):
            return False
        return super().check_action(action, parameters)

    def _q(self, selector, expect=None):
        """Query the chat screen even while Settings or a dialog is on top (so output is never lost)."""
        root = self.screen_stack[0]
        return root.query_one(selector, expect) if expect else root.query_one(selector)

    def _suggestions(self) -> list[str]:
        return sorted({f"/{c.name}" for c in self.session.commands.values()})

    def on_mount(self) -> None:
        for table_id, cols in (("quota", QUOTA_COLS), ("keys", KEY_COLS)):
            table = self._q(f"#{table_id}", DataTable)
            for label, width in cols:
                table.add_column(label, width=width)
        self._timer = self.set_interval(0.4, self._refresh)
        self._refresh()
        s = self.session
        self._write(f"MultiAgent ready  ·  workspace {s.workdir}", "bold")
        self._write("Type a task, /help for commands, @file to attach a file or image. "
                    "F10 = settings (models, dispatcher, colours, API keys); click the top bar or press F2/F3/F4/F7 to "
                    "switch things; Ctrl+P searches every command; Esc cancels a run.", "dim")
        from .checks import old_textual_hint
        if (note := old_textual_hint()):
            self._write(note, "yellow")
        for note in self.notes:                  # things worth knowing from start-up (a bad setting, an unknown -m ...)
            self._write(note, "yellow")
        self._q("#in").focus()
        v = self.cfg.vault
        if v.locked:
            self.push_screen(UnlockScreen(v), self._unlocked)
        else:
            self._first_run()

    def _unlocked(self, ok: bool) -> None:
        if ok:
            self.cfg.refresh_keys()
            self.session.restore_pin()           # the model you pinned last time (and any -m) can exist now
            self.session.start_discovery()
            self._write("keys unlocked", "cyan")
        else:
            self._write("keys stay locked - only keys from environment variables are available. "
                        "Unlock later in Settings (F10) > Security.", "yellow")
        self._first_run()

    def _first_run(self) -> None:
        """No remote API key anywhere: open Settings on the keys tab (once, so local-only setups aren't nagged)."""
        prefs = self.cfg.prefs
        self.session.start_discovery()           # which models do the providers offer today? (in the background)
        if self.cfg.needs_keys() and not self.cfg.vault.locked and not prefs.get("welcome_done"):
            prefs.update(welcome_done=True)
            self._write("No API keys yet - opening Settings so you can add some.", "yellow")
            self.action_settings("keys")

    # ---- thread-safe helpers -------------------------------------------------------------------------
    def _ui(self, fn, *a):
        if self._closing:
            return                  # the screen is gone; a call into it from another thread could wait forever
        try:
            if threading.current_thread() is threading.main_thread():
                fn(*a)
            else:
                self.call_from_thread(fn, *a)
        except (RuntimeError, NoMatches):
            pass            # the app is shutting down while a worker thread was still reporting

    def _log(self, widget_id="chat") -> RichLog:
        return self._q(f"#{widget_id}", RichLog)

    def _p(self, style: str) -> str:
        """A style written with plain colour words ('bold yellow'), in the colours of the current colour scheme."""
        return paint(self.session.settings.theme, style)

    def _markdown(self, text: str) -> Markdown:
        dark = SCHEMES[self.session.settings.theme]["dark"]
        return Markdown(text, code_theme="monokai" if dark else "default")

    def _write(self, text: str, style: str = "") -> None:
        self._log().write(Text(text, style=self._p(style)))

    def _say(self, kind: str, text: str, via: str | None = None) -> None:
        self._ui(self._render_say, kind, text, via)

    def _render_say(self, kind: str, text: str, via: str | None) -> None:
        log = self._log()
        p = self._p
        if kind == "assistant":
            log.write(Text(f"▸ {via}" if via else "▸", style="dim"))
            log.write(self._markdown(text))
        elif kind == "thought":
            log.write(Text(text, style="italic dim"))
        elif kind == "tool":
            log.write(Text(f"  ⚙ {text}", style="dim"))
        elif kind == "result":
            log.write(Text(f"    ↳ {text}", style=p("red dim" if text.startswith("error") else "green dim")))
        elif kind == "error":
            log.write(Text(text, style=p("bold red")))
        elif kind == "system":
            log.write(Text(text, style=p("cyan")))
        elif kind == "route":
            log.write(Text(f"  → {text}", style=p("cyan dim")))
        elif kind == "btw":
            log.write(Panel(self._markdown(text), title="btw", title_align="left", border_style=p("magenta")))
        elif kind == "report":
            log.write(Panel(self._markdown(text), title="research report", title_align="left", border_style=p("cyan")))
        elif kind == "diff":
            dark = SCHEMES[self.session.settings.theme]["dark"]
            log.write(Syntax(text, "diff", theme="ansi_dark" if dark else "ansi_light", word_wrap=True))
        else:
            log.write(Text(text))

    def _event(self, kind: str, text: str) -> None:
        self._ui(self._render_event, kind, text)

    def _render_event(self, kind: str, text: str) -> None:
        if kind == "call":
            self.current_via = text.split("  ")[0]
        self._log("events").write(Text(f"{time.strftime('%H:%M:%S')}  {text}", style=self._p(EVENT_STYLE.get(kind, ""))))
        if kind in CHAT_EVENTS:
            self._log().write(Text(f"· {text}", style=self._p(EVENT_STYLE.get(kind, "dim"))))

    # ---- approvals -----------------------------------------------------------------------------------
    def _approve(self, name: str, args: dict) -> bool:
        t, p = Text(), self._p
        if name == "run_command":
            t.append(f"[{args.get('shell') or self.session.settings.shell}] ", style=p("cyan"))
            t.append(args.get("command", ""))
        elif name == "edit_file":
            t.append(f"{args.get('path')}\n", style="bold")
            t.append("- " + str(args.get("old_text", ""))[:500].replace("\n", "\n- ") + "\n", style=p("red"))
            t.append("+ " + str(args.get("new_text", ""))[:500].replace("\n", "\n+ "), style=p("green"))
        elif name == "write_file":
            t.append(f"{args.get('path')}  ({len(args.get('content', ''))} chars)\n", style="bold")
            t.append("\n".join(str(args.get("content", "")).splitlines()[:12]), style="dim")
        elif name == "screenshot":
            t.append("capture your screen and send it to the model")
        else:
            t.append(str(args.get("url") or args.get("query") or args.get("path") or args))
        if self._closing:
            return False
        holder, ev = {}, threading.Event()

        def done(res):
            holder.setdefault("r", res or "n")
            ev.set()
        entry = (ev, holder)
        self._approvals.append(entry)
        try:
            self.call_from_thread(self.push_screen, ApprovalScreen(f"Allow {name}?", t), done)
            ev.wait()                           # on_unmount answers "no" for a prompt still open when you quit
        except RuntimeError:                    # the app is closing
            return False
        finally:
            if entry in self._approvals:
                self._approvals.remove(entry)
        answer = holder.get("r", "n")
        if answer == "a":
            self._ui(self._write, self.session.set_auto_approve(True) + "  (F5 turns it off)", "yellow")
        return answer in ("y", "a")

    # ---- periodic refresh --------------------------------------------------------------------------------
    def _chip(self, id: str, text: str, style: str = "") -> None:
        self._q(f"#{id}", Chip).update(Text(text, style=self._p(style)))

    def _fill(self, table: DataTable, rows) -> None:
        cur = table.cursor_row
        table.clear()
        for key, cells in rows:
            table.add_row(*cells, key=key)
        if rows:
            table.move_cursor(row=min(cur, len(rows) - 1))

    def on_unmount(self) -> None:
        self._closing = True
        try:                                     # nothing may keep waiting for an answer that can no longer come
            self.session.agent.cancel()
        except Exception:
            pass
        for ev, holder in list(self._approvals):
            holder.setdefault("r", "n")
            ev.set()
        try:
            self.session.save_prefs()
        except Exception:
            pass
        timer = getattr(self, "_timer", None)
        if timer:
            timer.stop()

    def _refresh(self) -> None:
        try:
            self._refresh_inner()
        except NoMatches:   # a tick landed while widgets were being torn down (quit / screen change)
            pass
        except Exception as e:   # a monitor tick must never take the app down; the next tick simply retries
            if repr(e) != self._tick_error:
                self._tick_error = repr(e)
                try:
                    self._log("events").write(Text(f"(monitor refresh error: {e!r})", style=self._p("red dim")))
                except Exception:
                    pass

    def _chip_set(self, width: int) -> tuple:
        """(chip id, text, style) for the top bar: the most descriptive wording that still fits `width` columns, so
        the settings chip and the status never fall off the end of a narrow window."""
        st = self.session.settings
        pin, eff = st.pinned or "auto", st.effort or "off"
        ok, sw = ("ON" if st.auto_approve else "off"), ("auto" if st.auto_switch else "locked")
        disp = self.session.router.dispatcher_word()
        bold_mode, warn_ok, warn_sw = ("bold" if st.mode != "code" else ""), ("bold yellow" if st.auto_approve else ""), \
            ("" if st.auto_switch else "bold yellow")
        sty_disp = {"on": "", "local": "yellow", "off": "dim"}[disp]
        levels = (
            (("c-mode", f"mode: {st.mode}", bold_mode), ("c-model", f"model: {pin[:30]}", ""),
             ("c-effort", f"think: {eff}", ""), ("c-shell", f"shell: {st.shell}", ""),
             ("c-auto", f"auto-OK: {ok}", warn_ok), ("c-switch", f"switch: {sw}", warn_sw),
             ("c-disp", f"dispatch: {disp}", sty_disp), ("c-set", "⚙ F10", "")),
            (("c-mode", st.mode, bold_mode), ("c-model", f"model: {pin[:22]}", ""),
             ("c-effort", f"think: {eff}", ""), ("c-shell", st.shell, ""),
             ("c-auto", f"OK: {ok}", warn_ok), ("c-switch", f"switch: {sw}", warn_sw),
             ("c-disp", f"disp: {disp}", sty_disp), ("c-set", "⚙ F10", "")),
            (("c-mode", st.mode, bold_mode), ("c-model", f"m: {pin[:16]}", ""),
             ("c-effort", f"th: {eff}", ""), ("c-shell", st.shell, ""),
             ("c-auto", f"OK: {ok}", warn_ok), ("c-switch", f"sw: {sw}", warn_sw),
             ("c-disp", f"d: {disp}", sty_disp), ("c-set", "⚙ F10", "")),
        )
        for level in levels:
            if sum(cell_len(text) + 3 for _id, text, _style in level) + 7 <= width:      # 3 = padding + gap, 7 = room for "idle"
                return level
        return levels[-1]

    def _refresh_inner(self) -> None:
        s, st = self.session, self.session.settings
        for chip_id, text, style in self._chip_set(self.size.width or 200):
            self._chip(chip_id, text, style)
        if s.recording:
            state = Text(f"● REC {s.recorder.elapsed():.0f}s (F8 to stop)", style=self._p("bold red"))
        elif self.busy:
            spin = SPIN[int(time.time() * 8) % len(SPIN)]
            q = f" · queue {len(self.queue)}" if self.queue else ""
            state = Text(f"{spin} {time.time() - self.run_started:.0f}s  {self.current_via}{q}  (click or Esc to cancel)",
                         style=self._p("bold cyan"))
        else:
            state = Text("idle", style="dim")
        self._q("#c-state", Chip).update(state)

        snap = s.manager.snapshot()
        self._fill(self._q("#quota", DataTable), quota_rows(snap, st.pinned, st.theme))
        if self._q("#tabs", TabbedContent).active == "t-keys":
            self._fill(self._q("#keys", DataTable), key_rows(snap, st.theme))
        ver = s.tools.version                      # read once: a bump after this line is picked up by the next tick
        if ver != self._changes_ver:
            self._changes_ver = ver
            self._render_changes()

    def _render_changes(self) -> None:
        log = self._log("changes")
        log.clear()
        ch = self.session.tools.changes()
        if not ch:
            log.write(Text("No file changes yet.\n/diff shows full diffs · /undo reverts the last turn", style="dim"))
            return
        for rel, a, d, _ in ch:
            t = Text(f"{rel}  ")
            t.append(f"+{a}", style=self._p("green"))
            t.append(f" -{d}", style=self._p("red"))
            log.write(t)
        log.write(Text("\n/diff for full diffs · /undo reverts the last turn", style="dim"))

    # ---- actions -----------------------------------------------------------------------------------------------
    def _run_cmd(self, line: str) -> None:
        out = self.session.handle(line)
        if out and out != EXIT:
            self._write(out, "cyan")
        self._refresh()             # show the new mode / model / switch state right away, not on the next tick

    def _picker(self, title, items, current, apply) -> None:
        self.push_screen(Picker(title, items, current), lambda v: v is not None and apply(v))

    def action_pick_model(self) -> None:
        s = self.session
        items = [("auto", "auto - the dispatcher picks for each task")]
        for m in s.model_specs():
            p, _, mm = m.partition("/")
            items.append((m, m + ("   [vision]" if s.cfg.is_vision(p, mm) else "")))
        self._picker("Model", items, s.settings.pinned or "auto", lambda v: self._run_cmd(f"/model {v}"))

    def action_pick_effort(self) -> None:
        self._picker("Thinking level  (auto = chosen for each task)", list(EFFORT_LABELS.items()), self.session.settings.effort or "off",
                     lambda v: self._run_cmd(f"/effort {v}"))

    def action_pick_shell(self) -> None:
        s = self.session
        self._picker("Shell for run_command", [(n, sh.title) for n, sh in s.shells.items()],
                     s.settings.shell, lambda v: self._run_cmd(f"/shell {v}"))

    def action_pick_mode(self) -> None:
        items = [(m, f"{m} - {MODE_HELP[m]}") for m in MODES]
        self._picker("Mode", items, self.session.settings.mode, lambda v: self._run_cmd(f"/mode {v}"))

    def action_toggle_auto(self) -> None:
        self._run_cmd("/auto")

    def action_settings(self, tab: str = "model") -> None:
        if isinstance(self.screen, SettingsScreen):
            return
        self.push_screen(SettingsScreen(self.session, tab))

    def action_toggle_switch(self) -> None:
        self._run_cmd("/switch")

    def action_toggle_dispatch(self) -> None:
        self._run_cmd("/dispatch " + ("off" if self.session.settings.dispatch else "on"))

    def action_toggle_wide(self) -> None:
        """Give the monitor panel most of the screen (and back)."""
        self.screen.toggle_class("wide")

    def action_help(self) -> None:
        self._run_cmd("/help")

    def action_screen(self) -> None:
        self._set_input("/screen ")

    def action_clear_chat(self) -> None:
        self._log().clear()

    def action_next_tab(self) -> None:
        tabs = self._q("#tabs", TabbedContent)
        tabs.active = TABS[(TABS.index(tabs.active) + 1) % len(TABS)]

    def action_cancel(self) -> None:
        if self.busy:
            self.session.agent.cancel()
            n = len(self.queue)
            self.queue.clear()
            self._write("cancelling after the current call..." + (f" ({n} queued prompt(s) dropped)" if n else ""),
                        "yellow")
        elif self.session.recording:
            self.session.recorder.cancel()
            self.notify("recording discarded", title="voice")

    def action_voice(self) -> None:
        s = self.session
        if not s.recording:
            err = s.voice_start()
            if err:
                self._write(err, "yellow")
            else:
                self.notify("recording... press F8 again to stop", title="voice")
        else:
            self._voice_stop()

    def _voice_stop(self) -> None:
        self.run_worker(self._voice_work, thread=True)

    def _voice_work(self) -> None:
        try:
            text = self.session.voice_stop()
        except media.MediaError as e:
            self._ui(self._write, str(e), "yellow")
            return
        self._ui(self._set_input, text)

    def _set_input(self, text: str) -> None:
        inp = self._q("#in", PromptInput)
        inp.value = text
        inp.focus()
        inp.cursor_position = len(text)

    def palette_pick(self, name: str) -> None:
        c = self.session.commands.get(name)
        if c and c.usage:
            self._set_input(f"/{name} ")
        else:
            self._dispatch(f"/{name}")

    def _ui_hook(self, action: str, payload) -> bool:
        if action == "tab" and payload in TAB_OF:
            self._ui(setattr, self._q("#tabs", TabbedContent), "active", TAB_OF[payload])
            return True
        if action == "settings":
            self._ui(self.action_settings, payload or "model")
            return True
        if action == "plan":
            self._ui(self._render_plan, payload)
            return True
        if action == "theme":
            self._ui(self._apply_theme, payload)
            return True
        if action == "new":
            self._ui(self._log().clear)
            return True
        if action == "reload":
            self._ui(self._replay)
            return True
        if action == "voice_stop":
            self._ui(self._voice_stop)
            return True
        if action == "queue":
            if payload == "clear":
                self.queue.clear()
                self._ui(self._write, "queue cleared", "cyan")
            else:
                self._ui(self._write, "queue: " + (" | ".join(q[:40] for q in self.queue) or "empty"), "cyan")
            return True
        return False

    def _apply_theme(self, name: str | None = None) -> None:
        name = f"ma-{name or self.session.settings.theme}"
        if name in self.available_themes:
            self.theme = name
            self._refresh()

    def _replay(self) -> None:
        """Show the conversation that was just opened (/resume, /session <n>): your messages and the replies."""
        log = self._log()
        log.clear()
        for m in self.session.agent.messages[1:]:
            text = text_of(m.get("content")).strip()
            if m.get("role") == "user" and text:
                log.write(Text(f"\n❯ {own_words(m)[:1500]}", style=self._p("bold cyan")))      # as you typed it
            elif m.get("role") == "assistant":
                for tc in m.get("tool_calls") or []:
                    log.write(Text(f"  ⚙ {tc.get('name', '?')}", style="dim"))
                if text:
                    log.write(self._markdown(text))

    def _render_plan(self, text: str) -> None:
        log = self._log("plan")
        log.clear()
        log.write(self._markdown(text or "_No plan yet. Use /plan <task>._"))
        self._q("#tabs", TabbedContent).active = "t-plan"

    # ---- tables: click / Enter -------------------------------------------------------------------------------
    @on(DataTable.RowSelected, "#quota")
    def _quota_selected(self, e: DataTable.RowSelected) -> None:
        name = e.row_key.value
        pinned = self.session.settings.pinned
        self._run_cmd("/model auto" if name == pinned else f"/model {name}")

    @on(DataTable.RowSelected, "#keys")
    def _key_selected(self, e: DataTable.RowSelected) -> None:
        """Enter / click on a key: bring it back if it was marked dead, otherwise say why there is nothing to do."""
        prov, model, label = e.row_key.value.split(SEP)[:3]
        mgr = self.session.manager
        if mgr.revive(prov, label):
            msg = f"revived {label}"
        else:
            row = next((r for r in mgr.snapshot() if (r["provider"], r["model"], r["key"]) == (prov, model, label)), None)
            if row is None:
                msg = f"{label} is no longer listed"
            elif row["state"] == "off":
                msg = describe_state(prov, "off") if mgr.provider_state(prov) == "off" else \
                    f"{label} is disabled - turn it back on in Settings (F10) > API keys"
            else:
                msg = f"{label} is not dead ({slot_label(row)}), nothing to revive"
        self.notify(msg, title=prov)

    # ---- input ------------------------------------------------------------------------------------------------
    @on(Input.Submitted, "#in")
    def _submitted(self, e: Input.Submitted) -> None:
        text = e.value.strip()
        e.input.value = ""
        if text:
            e.input.remember(text)
            self._dispatch(text)

    def _dispatch(self, text: str) -> None:
        s = self.session
        if text.startswith("/"):
            cmd = s.command_for(text)
            if cmd is None:
                self._write(f"unknown command {text.split()[0]}. Try /help", "yellow")
                return
            if not cmd.slow:
                out = s.handle(text)
                if out == EXIT:
                    self.exit()
                elif out:
                    self._write(out, "cyan")
                return
            if cmd.concurrent:
                self._write(f"❯ {text}", "bold magenta")
                self.run_worker(partial(self._side, text), thread=True)
                return
        if self.busy:
            self.queue.append(text)
            self._write(f"queued ({len(self.queue)}): {text[:70]}", "yellow")
            return
        self._start(text)

    def _start(self, text: str) -> None:
        self._write(f"\n❯ {text}", "bold cyan")
        self.busy, self.run_started, self.current_via = True, time.time(), ""
        self.run_worker(partial(self._work, text), thread=True)

    def _side(self, text: str) -> None:
        try:
            out = self.session.handle(text)
            if out:
                self._ui(self._write, out, "cyan")
        except Exception as e:
            self._ui(self._write, f"error: {e}", "red")

    def _work(self, text: str) -> None:
        t0 = time.time()
        try:
            out = self.session.handle(text)
            if out == EXIT:
                self._ui(self.exit)
            elif out:
                self._ui(self._write, out, "cyan")
        except Exception as e:      # never leave the UI stuck in "busy"
            self._ui(self._write, f"internal error: {type(e).__name__}: {e}", "bold red")
        self._ui(self._finish, time.time() - t0)

    def _finish(self, dt: float) -> None:
        self.busy = False
        self._write(f"done in {dt:.0f}s", "dim")
        if self.queue:
            self._start(self.queue.pop(0))


def run_tui(cfg: Config, workdir: str) -> None:
    MultiApp(cfg, workdir).run()
# Updated 2026-10-28
