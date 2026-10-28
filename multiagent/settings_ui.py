"""Settings page (F10 / /settings / the ⚙ chip) and the unlock prompt.

  Model       the dispatcher (Gemini picks the model and thinking level per task), choose a model by hand or leave
              it on Auto, auto-switch, thinking level, shell, colours, refresh / add models
  API keys    one list per provider: add, replace, remove, reorder, show/hide
  Security    optional password that encrypts the saved keys
"""
from __future__ import annotations

import hmac

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import (Button, DataTable, Footer, Input, Label, OptionList, Select, Static, Switch,
                             TabbedContent, TabPane, Tabs)
from textual.widgets.option_list import Option

from .choices import EFFORT_LABELS, describe_efforts
from .config import NOTE_MARK
from .quota import STATE_SHORT
from .render import KEY_STATUS, plan_text
from .themes import THEMES, paint
from .store import MIN_PASSWORD, VaultError, hide

TABS = ["s-model", "s-keys", "s-sec"]
TAB_NAMES = {"model": "s-model", "models": "s-model", "keys": "s-keys", "key": "s-keys", "api": "s-keys",
             "security": "s-sec", "password": "s-sec"}
EFFORT_OPTIONS = [(label, name) for name, label in EFFORT_LABELS.items()]
THEME_OPTIONS = [(n, n) for n in THEMES]
ROTATION = [("Balanced - most quota left first", "balance"),
            ("In order - key #1 until limited", "ordered")]


class UnlockScreen(ModalScreen):
    """Asks for the vault password. Dismisses with True (unlocked) or False (skipped)."""
    BINDINGS = [Binding("escape", "skip", "Skip")]
    CSS = """
    UnlockScreen { align: center middle; }
    #ul { width: 60; max-width: 95%; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #ul Input { margin: 1 0; }
    #ul-msg { height: auto; }
    """

    def __init__(self, vault):
        super().__init__()
        self.vault = vault

    def compose(self) -> ComposeResult:
        with Vertical(id="ul"):
            yield Static(Text("MultiAgent - your API keys are locked", style="bold"))
            yield Static("Enter your password to load them. Esc skips (only keys from environment variables "
                         "will be available).", id="ul-msg")
            yield Input(password=True, placeholder="password", id="ul-pw")
            with Horizontal():
                yield Button("Unlock", id="ul-ok", variant="success")
                yield Button("Skip", id="ul-skip")

    def on_mount(self) -> None:
        self.query_one("#ul-pw", Input).focus()

    def _try(self) -> None:
        pw = self.query_one("#ul-pw", Input)
        if self.vault.unlock(pw.value):
            self.dismiss(True)
        else:
            pw.value = ""
            self.query_one("#ul-msg", Static).update(
                Text("Wrong password. Try again, or Esc to skip.", style=paint(self.app.session.settings.theme, "bold red")))

    @on(Input.Submitted, "#ul-pw")
    def _submit(self, e) -> None:
        self._try()

    @on(Button.Pressed)
    def _pressed(self, e: Button.Pressed) -> None:
        if e.button.id == "ul-ok":
            self._try()
        elif e.button.id == "ul-skip":
            self.dismiss(False)

    def action_skip(self) -> None:
        self.dismiss(False)


class SettingsScreen(Screen):
    BINDINGS = [Binding("escape", "back", "Back to chat"), Binding("f10", "back", "Back", show=False),
                Binding("ctrl+t", "next_tab", "Next tab")]
    CSS = """
    SettingsScreen { background: $surface; }
    #st-title { height: 1; background: $panel; padding: 0 1; text-style: bold; }
    #st-tabs { height: 1fr; }
    .hint { color: $text-muted; height: auto; margin: 0 0 1 0; }
    .msg { height: auto; min-height: 1; margin: 1 0 0 0; }
    .row { height: 3; margin: 0; }
    .lbl { width: auto; min-width: 8; padding: 1 1 0 0; }
    .gap { margin-right: 2; }
    #sw-text { height: auto; margin: 0 0 1 0; }
    #sel-effort { width: 1fr; min-width: 22; max-width: 34; margin-right: 1; }
    #sel-shell { width: 1fr; min-width: 14; max-width: 26; margin-right: 1; }
    #sel-theme { width: 1fr; min-width: 13; max-width: 18; }
    #sel-rot { width: 1fr; max-width: 50; }
    #m-pane { height: 1fr; }
    #m-list { height: 1fr; min-height: 5; border: round $primary; }
    #k-wrap { height: 1fr; }
    #k-prov { width: 26; border: round $primary; }
    #k-right { width: 1fr; height: 1fr; padding: 0 1; }
    #k-table { height: auto; min-height: 4; max-height: 14; }
    #k-title { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    #k-in { margin: 1 0 0 0; }
    #k-btns, #k-btns2 { height: 3; }
    #k-btns Button, #k-btns2 Button, .row2 Button { margin-right: 1; min-width: 8; }
    .row2 { height: 3; }
    #m-add { width: 1fr; }
    #sec-body Input { margin: 0 0 1 0; width: 50; }
    """

    def __init__(self, session, tab: str = "s-model"):
        super().__init__()
        self.s = session
        self.cfg = session.cfg
        self.start_tab = TAB_NAMES.get((tab or "").strip().lower(), tab if tab in TABS else "s-model")
        self.prov = next(iter(self.cfg.defs), "")
        self.reveal = False
        self._confirm: tuple | None = None

    # ------------------------------------------------------------------------------------------ layout ---
    def compose(self) -> ComposeResult:
        st, s = self.s.settings, self.s
        yield Static("MultiAgent settings        Esc = back to chat   ·   Ctrl+T = next tab", id="st-title")
        with TabbedContent(id="st-tabs", initial=self.start_tab):
            with TabPane("Model", id="s-model"):
                with Vertical(id="m-pane"):
                    yield Static("Leave the model on Auto and the dispatcher (Gemini) picks the model and the thinking "
                                 "level for each task; pick a model below to use only that one.", classes="hint")
                    with Horizontal(classes="row"):
                        yield Label("Dispatcher", classes="lbl")
                        yield Switch(value=st.dispatch, id="sw-disp", classes="gap")
                        yield Label("Briefs", classes="lbl")
                        yield Switch(value=st.rewrite, id="sw-brief", classes="gap")
                        yield Label("Auto-switch", classes="lbl")
                        yield Switch(value=st.auto_switch, id="sw-auto")
                    yield Static("", id="sw-text")
                    with Horizontal(classes="row"):
                        yield Label("Thinking", classes="lbl")
                        yield Select(EFFORT_OPTIONS, value=st.effort or "off", allow_blank=False, id="sel-effort")
                        yield Label("Shell", classes="lbl")
                        yield Select([(sh.title, n) for n, sh in s.shells.items()], value=st.shell,
                                     allow_blank=False, id="sel-shell")
                        yield Label("Colours", classes="lbl")
                        yield Select(THEME_OPTIONS, value=st.theme, allow_blank=False, id="sel-theme")
                    yield OptionList(id="m-list")
                    yield Static("", id="m-msg", classes="msg")
                    with Horizontal(classes="row2"):
                        yield Input(placeholder="add a model:  provider/model-id   (e.g. gemini/gemini-3.6-flash)",
                                    id="m-add")
                        yield Button("Add", id="m-add-btn")
                        yield Button("Remove", id="m-rm-btn")
                        yield Button("Refresh models", id="m-refresh")
            with TabPane("API keys", id="s-keys"):
                yield Static("", id="k-banner", classes="hint")
                with Horizontal(id="k-wrap"):
                    yield OptionList(id="k-prov")
                    with VerticalScroll(id="k-right"):
                        yield Static("", id="k-title")
                        yield DataTable(id="k-table", cursor_type="row", zebra_stripes=True)
                        yield Input(password=True, placeholder="paste an API key (several: separate with spaces or commas)",
                                    id="k-in")
                        with Horizontal(id="k-btns"):
                            yield Button("Add", id="k-add", variant="success")
                            yield Button("Replace", id="k-rep")
                            yield Button("Remove", id="k-del", variant="error")
                            yield Button("▲ Up", id="k-up")
                            yield Button("▼ Down", id="k-down")
                        with Horizontal(id="k-btns2"):
                            yield Button("Disable key", id="k-toggle")
                            yield Button("Disable provider", id="k-ptoggle")
                            yield Button("Show keys", id="k-eye")
                        yield Static("", id="k-msg", classes="msg")
                        with Horizontal(classes="row"):
                            yield Label("Key rotation", classes="lbl")
                            yield Select(ROTATION, value=self.cfg.manager.key_order, allow_blank=False, id="sel-rot")
            with TabPane("Security", id="s-sec"):
                with VerticalScroll(id="sec-body"):
                    yield Static("", id="sec-status", classes="hint")
                    yield Input(password=True, placeholder="current password (needed to unlock, change or remove)", id="pw-cur")
                    yield Input(password=True, placeholder="new password", id="pw-new")
                    yield Input(password=True, placeholder="repeat new password", id="pw-new2")
                    with Horizontal(classes="row2"):
                        yield Button("Set / change password", id="pw-set", variant="success")
                        yield Button("Remove password", id="pw-clear")
                    yield Static("", id="sec-msg", classes="msg")
        yield Footer()

    def on_mount(self) -> None:
        t = self.query_one("#k-table", DataTable)
        for label in ("#", "key", "source", "status"):
            t.add_column(label)
        self._fill_models()
        self._fill_providers()
        self._fill_keys()
        self._sec_refresh()
        self._switch_text()
        if self.start_tab == "s-keys" and not self.cfg.vault.locked:
            self.query_one("#k-in", Input).focus()          # opened to add keys: ready to paste

    # ------------------------------------------------------------------------------------- helpers ---
    def _p(self, style: str) -> str:
        """A style written with plain colour words ('bold yellow'), in the colours of the current colour scheme."""
        return paint(self.s.settings.theme, style)

    def _say(self, wid: str, text: str, bad: bool = False) -> None:
        style = "bold red" if bad else ("yellow" if NOTE_MARK in text else "green")
        self.query_one(wid, Static).update(Text(text, style=self._p(style)))

    def action_back(self) -> None:
        self.s.save_prefs()
        self.dismiss(None)

    def goto(self, tab: str) -> None:
        """Switch tab. Focus must leave the old pane first, otherwise Textual snaps back to the pane that still has it."""
        tabs = self.query_one("#st-tabs", TabbedContent)
        tabs.query_one(Tabs).focus()
        tabs.active = tab

    def action_next_tab(self) -> None:
        cur = self.query_one("#st-tabs", TabbedContent).active
        self.goto(TABS[(TABS.index(cur) + 1) % len(TABS)] if cur in TABS else TABS[0])

    # ------------------------------------------------------------------------------------- model tab ---
    def _switch_text(self) -> None:
        st = self.s.settings
        if st.auto_switch:
            txt = "Auto-switch ON - if the chosen model is limited or failing, another one takes over"
        elif st.pinned:
            txt = f"Auto-switch OFF - locked to {st.pinned}; it waits for quota instead of switching"
        else:
            txt = "Auto-switch OFF - but no model is chosen, so the dispatcher still picks for each task"
        self.query_one("#sw-text", Static).update(Text(f"Dispatcher: {self.s.router.dispatcher_status()}\n{txt}",
                                                       style="dim"))

    def _fill_models(self) -> None:
        cfg, st = self.cfg, self.s.settings
        added, pool = set(cfg.prefs.get("models_added", [])), set(cfg.pool)
        opts = [Option(Text(("● " if st.pinned is None else "  ") + "Auto - the dispatcher picks for each task",
                            style="bold"), id="auto")]
        for p in cfg.defs:
            ks = cfg.manager.keys.get(p, [])
            usable = cfg.provider_usable(p)
            state = cfg.manager.provider_state(p)
            if state == "ok":
                on = sum(1 for e in ks if not e.disabled)
                tail = f"({on} key{'s' if on != 1 else ''}" + (f", {len(ks) - on} disabled)" if on != len(ks) else ")")
            else:
                tail = f"({STATE_SHORT[state]})"
            opts.append(Option(Text(f"── {p}  {tail}", style=self._p("bold cyan") if usable else "dim"), disabled=True))
            if plan_text(cfg.defs[p]):
                opts.append(Option(Text("    " + plan_text(cfg.defs[p]), style="dim"), disabled=True))
            models = cfg.models_of(p)
            for m in models:
                spec = f"{p}/{m}"
                can = (p, m) in pool
                label = ("● " if st.pinned == spec else "  ") + "  " + m + "   " + describe_efforts(cfg.efforts_for(p, m)) \
                    + ("   [vision]" if cfg.is_vision(p, m) else "") + ("   (added by you)" if spec in added else "")
                opts.append(Option(Text(label, style="" if can else "dim"), id=spec, disabled=not can))
            if not models:
                opts.append(Option(Text("    no models listed - add one below", style="dim"), disabled=True))
        ol = self.query_one("#m-list", OptionList)
        ol.clear_options()
        ol.add_options(opts)
        want = st.pinned or "auto"
        for i, o in enumerate(opts):
            if o.id == want:
                ol.highlighted = i

    @on(OptionList.OptionSelected, "#m-list")
    def _model_chosen(self, e: OptionList.OptionSelected) -> None:
        try:
            msg = self.s.set_model(None if e.option.id == "auto" else e.option.id)
        except ValueError as ex:
            self._say("#m-msg", str(ex), True)
            return
        self._fill_models()
        self._switch_text()
        self._say("#m-msg", msg)

    @on(Switch.Changed, "#sw-auto")
    def _auto_changed(self, e: Switch.Changed) -> None:
        self.s.set_auto_switch(e.value)
        self._switch_text()

    @on(Switch.Changed, "#sw-disp")
    def _disp_changed(self, e: Switch.Changed) -> None:
        if e.value != self.s.settings.dispatch:
            self.s.set_dispatch(e.value)
        self._switch_text()

    @on(Switch.Changed, "#sw-brief")
    def _brief_changed(self, e: Switch.Changed) -> None:
        if e.value != self.s.settings.rewrite:
            self._say("#m-msg", self.s.set_rewrite(e.value))

    @on(Select.Changed, "#sel-effort")
    def _effort(self, e: Select.Changed) -> None:
        if e.value is Select.BLANK or (None if e.value == "off" else e.value) == self.s.settings.effort:
            return                           # nothing changed (this also fires when the page opens)
        try:
            self._say("#m-msg", self.s.set_effort(e.value))
        except ValueError as ex:
            self._say("#m-msg", str(ex), True)

    @on(Select.Changed, "#sel-theme")
    def _theme(self, e: Select.Changed) -> None:
        if e.value is Select.BLANK or e.value == self.s.settings.theme:
            return
        try:
            self._say("#m-msg", self.s.set_theme(e.value))
        except ValueError as ex:
            self._say("#m-msg", str(ex), True)

    def _refresh_models(self) -> None:
        def done(notes):
            def show():
                try:
                    self._fill_models()
                    self._say("#m-msg", "models: " + "; ".join(notes))
                except Exception:
                    pass                      # the page was closed meanwhile
            self.app.call_from_thread(show)
        if self.s.start_discovery(force=True, done=done):
            self._say("#m-msg", "asking the providers which models they offer...")
        else:
            self._say("#m-msg", "nothing to ask: no provider with a key can list its models (or a lookup is running)", True)

    @on(Select.Changed, "#sel-shell")
    def _shell(self, e: Select.Changed) -> None:
        if e.value is Select.BLANK or e.value == self.s.settings.shell:
            return
        try:
            self._say("#m-msg", self.s.set_shell(e.value))
        except ValueError as ex:
            self._say("#m-msg", str(ex), True)

    @on(Select.Changed, "#sel-rot")
    def _rotation(self, e: Select.Changed) -> None:
        if e.value is Select.BLANK or e.value == self.cfg.manager.key_order:
            return
        try:
            note = self.cfg.set_key_order(e.value)
        except ValueError as ex:
            self._say("#k-msg", str(ex), True)
            return
        self._say("#k-msg", f"key rotation: {e.value}{note}")

    def _add_model(self) -> None:
        inp = self.query_one("#m-add", Input)
        try:
            msg = self.cfg.add_model(inp.value.strip())
        except VaultError as ex:
            self._say("#m-msg", str(ex), True)
            return
        inp.value = ""
        self._fill_models()
        self._say("#m-msg", msg)

    @on(Input.Submitted, "#m-add")
    def _m_add_submit(self, e) -> None:
        self._add_model()

    # -------------------------------------------------------------------------------------- keys tab ---
    def _fill_providers(self) -> None:
        ol = self.query_one("#k-prov", OptionList)
        keep = self.prov
        ol.clear_options()
        opts = []
        for p in self.cfg.defs:
            rows = self.cfg.key_rows(p)
            n, on = len(rows), sum(1 for r in rows if not r["disabled"])
            off = not self.cfg.provider_enabled(p)
            label = f"{p}   ({on}/{n})" if on != n else f"{p}   ({n})"
            opts.append(Option(Text(label + ("   OFF" if off else ""), style=self._p("grey50") if (off or not n) else ""), id=p))
        ol.add_options(opts)
        names = list(self.cfg.defs)
        if keep in names:
            ol.highlighted = names.index(keep)

    @on(OptionList.OptionHighlighted, "#k-prov")
    def _prov_highlight(self, e: OptionList.OptionHighlighted) -> None:
        if e.option.id and e.option.id != self.prov:
            self.prov, self._confirm = e.option.id, None
            self._fill_keys()

    def _fill_keys(self, row: int | None = None) -> None:
        cfg, v = self.cfg, self.cfg.vault
        banner = self.query_one("#k-banner", Static)
        if v.locked:
            banner.update(Text("The key vault is locked. Unlock it on the Security tab to see and edit saved keys.",
                               style=self._p("bold yellow")))
        elif cfg.needs_keys():
            banner.update(Text("No API keys yet. Pick a provider on the left, paste a key below and press Add. "
                               "Keys apply immediately - no restart needed.", style=self._p("bold yellow")))
        else:
            banner.update("Keys are tried in the order shown (see Key rotation below). "
                          "Keys from environment variables / your config file are read-only.")
        base = cfg.defs.get(self.prov, {}).get("base_url", "")
        self.query_one("#k-title", Static).update(Text(f"{self.prov}   {base}", style="bold"))
        t = self.query_one("#k-table", DataTable)
        cur = t.cursor_row
        t.clear()
        for i, r in enumerate(cfg.key_rows(self.prov)):
            shown = r["key"] if self.reveal else hide(r["key"])
            word, colour = KEY_STATUS[r["status"]]
            # the row's position is its key: keys from your config file have no saved position of their own
            t.add_row(str(i + 1), shown, "env/config" if r["src"] == "config" else "saved", Text(word, style=self._p(colour)),
                      key=str(i))
        n = t.row_count
        if n:
            t.move_cursor(row=min(cur if row is None else row, n - 1))
        self._sync_toggles()

    def _sync_toggles(self) -> None:
        """The two switch buttons say what they will do to the selected key / provider."""
        r = self._selected()
        self.query_one("#k-toggle", Button).label = "Enable key" if (r and r["disabled"]) else "Disable key"
        self.query_one("#k-ptoggle", Button).label = ("Disable provider" if self.cfg.provider_enabled(self.prov)
                                                      else "Enable provider")

    @on(DataTable.RowHighlighted, "#k-table")
    def _k_cursor(self, e) -> None:
        self._sync_toggles()

    def _selected(self) -> dict | None:
        rows = self.cfg.key_rows(self.prov)
        i = self.query_one("#k-table", DataTable).cursor_row
        return rows[i] if 0 <= i < len(rows) else None

    def _after_change(self, msg: str, row: int | None = None) -> None:
        self._confirm = None
        note = self.s.check_pin()
        self._fill_providers()
        self._fill_keys(row)
        self._fill_models()
        self._switch_text()
        if note:
            msg += "   " + note
        if not self.cfg.pool and any(self.cfg.manager.keys.get(p) for p in self.cfg.defs):
            msg += "   Everything is disabled now - nothing can run until you enable a provider or key again."
            self._say("#k-msg", msg, True)
        else:
            self._say("#k-msg", msg)

    def _vault_row(self, need_saved: bool = True) -> dict | None:
        r = self._selected()
        if r is None:
            self._say("#k-msg", "select a key in the list first", True)
            return None
        if need_saved and r["src"] != "saved":
            self._say("#k-msg", "that key comes from your config / environment - change it there", True)
            return None
        return r

    def _k_add(self) -> None:
        inp = self.query_one("#k-in", Input)
        try:
            msg = self.cfg.add_keys(self.prov, inp.value)
        except VaultError as ex:
            self._say("#k-msg", str(ex), True)
            return
        inp.value = ""
        n = len(self.cfg.key_rows(self.prov))
        self._after_change(msg, n - 1)

    def _k_replace(self) -> None:
        r = self._vault_row()
        if not r:
            return
        inp = self.query_one("#k-in", Input)
        try:
            msg = self.cfg.replace_key(self.prov, r["idx"], inp.value)
        except VaultError as ex:
            self._say("#k-msg", str(ex), True)
            return
        inp.value = ""
        self._after_change(msg)

    def _k_remove(self) -> None:
        r = self._vault_row()
        if not r:
            return
        if self._confirm != (self.prov, r["key"]):
            self._confirm = (self.prov, r["key"])
            self._say("#k-msg", "press Remove again to confirm", True)
            return
        try:
            msg = self.cfg.remove_key(self.prov, r["idx"])
        except VaultError as ex:
            self._say("#k-msg", str(ex), True)
            return
        self._after_change(msg)

    def _k_move(self, delta: int) -> None:
        r = self._vault_row()
        if not r:
            return
        try:
            new = self.cfg.move_key(self.prov, r["idx"], delta)
        except VaultError as ex:
            self._say("#k-msg", str(ex), True)
            return
        pos = next((i for i, x in enumerate(self.cfg.key_rows(self.prov)) if x["idx"] == new), None)
        self._after_change("moved " + ("up" if delta < 0 else "down"), pos)

    def _k_toggle(self) -> None:
        r = self._selected()
        if r is None:
            self._say("#k-msg", "select a key in the list first", True)
            return
        try:
            msg = self.cfg.set_key_enabled(self.prov, r["key"], enabled=r["disabled"])    # on if it is off, off if on
        except VaultError as ex:
            self._say("#k-msg", str(ex), True)
            return
        self._after_change(msg)

    def _k_ptoggle(self) -> None:
        try:
            msg = self.cfg.set_provider_enabled(self.prov, not self.cfg.provider_enabled(self.prov))
        except VaultError as ex:
            self._say("#k-msg", str(ex), True)
            return
        self._after_change(msg)

    def _k_eye(self) -> None:
        self.reveal = not self.reveal
        self.query_one("#k-eye", Button).label = "Hide keys" if self.reveal else "Show keys"
        self.query_one("#k-in", Input).password = not self.reveal
        self._fill_keys()
        self._say("#k-msg", "keys are visible - make sure nobody is looking" if self.reveal else "keys hidden")

    @on(Input.Submitted, "#k-in")
    def _k_submit(self, e) -> None:
        self._k_add()

    @on(DataTable.RowSelected, "#k-table")
    def _k_row(self, e: DataTable.RowSelected) -> None:
        r = self._selected()
        if r and r["dead"]:
            self.s.manager.revive(self.prov, key=r["key"])        # only the one you selected
            self._fill_keys()
            self._say("#k-msg", "key marked as working again - it will be tried on the next request"
                      + ("   (it is still switched off: press Enable key)" if r["disabled"] else ""))

    # ---------------------------------------------------------------------------------- security tab ---
    def _sec_refresh(self) -> None:
        v = self.cfg.vault
        where = str(v.path) if v.path else "(memory only)"
        if v.locked:
            msg, style = f"Vault is LOCKED. Type your password below and press Unlock. File: {where}", "bold yellow"
        elif v.encrypted:
            msg, style = f"Saved keys are ENCRYPTED with your password. File: {where}", "green"
        else:
            msg, style = (f"Saved keys are stored as plain text in {where} (owner-only permissions where the OS supports it). "
                          f"Set a password to encrypt them - you'll be asked for it each time MultiAgent starts. "
                          f"There is no recovery if you forget it."), ""
        self.query_one("#sec-status", Static).update(Text(msg, style=self._p(style)))
        self.query_one("#pw-set", Button).label = "Unlock" if v.locked else "Set / change password"
        self.query_one("#pw-cur", Input).display = v.encrypted
        self.query_one("#pw-clear", Button).display = v.encrypted and not v.locked
        self.query_one("#pw-new", Input).display = not v.locked
        self.query_one("#pw-new2", Input).display = not v.locked

    def _pw_set(self) -> None:
        v = self.cfg.vault
        cur, new, new2 = (self.query_one(i, Input) for i in ("#pw-cur", "#pw-new", "#pw-new2"))
        try:
            if v.locked:
                if not v.unlock(cur.value):
                    raise VaultError("wrong password")
                self.cfg.refresh_keys()
                self.s.restore_pin()
                self._reset_pw_fields()
                self._sec_refresh()
                self._fill_providers()
                self._fill_keys()
                self._fill_models()
                self._say("#sec-msg", "unlocked")
                return
            if v.encrypted and not hmac.compare_digest((v.password or "").encode(), cur.value.encode()):
                raise VaultError("current password is wrong")
            if new.value != new2.value:
                raise VaultError("the two new passwords don't match")
            if len(new.value) < MIN_PASSWORD:
                raise VaultError(f"use at least {MIN_PASSWORD} characters")
            v.set_password(new.value)
        except VaultError as ex:
            self._say("#sec-msg", str(ex), True)
            return
        self._reset_pw_fields()
        self._sec_refresh()
        self._say("#sec-msg", "password set - saved keys are now encrypted")

    def _pw_clear(self) -> None:
        v = self.cfg.vault
        cur = self.query_one("#pw-cur", Input)
        try:
            if not hmac.compare_digest((v.password or "").encode(), cur.value.encode()):
                raise VaultError("current password is wrong")
            v.clear_password()
        except VaultError as ex:
            self._say("#sec-msg", str(ex), True)
            return
        self._reset_pw_fields()
        self._sec_refresh()
        self._say("#sec-msg", "password removed - saved keys are stored as plain text again", True)

    def _reset_pw_fields(self) -> None:
        for i in ("#pw-cur", "#pw-new", "#pw-new2"):
            self.query_one(i, Input).value = ""

    # --------------------------------------------------------------------------------------- buttons ---
    @on(Button.Pressed)
    def _pressed(self, e: Button.Pressed) -> None:
        bid = e.button.id
        if bid == "m-add-btn":
            self._add_model()
        elif bid == "m-refresh":
            self._refresh_models()
        elif bid == "m-rm-btn":
            opt = self.query_one("#m-list", OptionList)
            hl = opt.highlighted
            spec = opt.get_option_at_index(hl).id if hl is not None else None
            try:
                msg = self.cfg.remove_model(spec or "")
            except VaultError as ex:
                self._say("#m-msg", str(ex), True)
                return
            note = self.s.check_pin()
            self._fill_models()
            self._switch_text()
            self._say("#m-msg", msg + ("   " + note if note else ""))
        elif bid == "k-add":
            self._k_add()
        elif bid == "k-rep":
            self._k_replace()
        elif bid == "k-del":
            self._k_remove()
        elif bid == "k-up":
            self._k_move(-1)
        elif bid == "k-down":
            self._k_move(1)
        elif bid == "k-toggle":
            self._k_toggle()
        elif bid == "k-ptoggle":
            self._k_ptoggle()
        elif bid == "k-eye":
            self._k_eye()
        elif bid == "pw-set":
            self._pw_set()
        elif bid == "pw-clear":
            self._pw_clear()
# Updated 2026-10-28
