"""Session = everything a UI needs: config, quota manager, router, agent, settings, commands, media.
The TUI, the plain CLI and the web dashboard all drive this one object."""
from __future__ import annotations

import base64
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import media
from .agent import Agent
from .choices import EFFORT_AUTO, effort_name, parse_effort, parse_mode
from .commands import EXIT, REGISTRY, Command, load_custom
from .router import AllTargetsFailed, Cancelled, Router
from .shells import build_shells, default_shell
from .quota import describe_state
from .store import config_dir
from .themes import DEFAULT_THEME, parse_theme
from .tools import Tools

MENTION = re.compile(r'(?<!\S)@(?:"([^"]+)"|(\S+))')


@dataclass
class Settings:
    pinned: str | None = None
    effort: str | None = EFFORT_AUTO   # "auto" (chosen per task) | low..max | None (send no level)
    shell: str = "bash"
    auto_approve: bool = False
    mode: str = "code"
    speak: bool = False
    auto_switch: bool = True      # True: another model takes over when the chosen one is limited or failing
    dispatch: bool = True         # Gemini chooses the model and thinking level for each task
    rewrite: bool = True          # ... and writes a clear brief for it
    theme: str = DEFAULT_THEME


def _dig(obj, path: str):
    for part in path.split("."):
        if isinstance(obj, list):
            obj = obj[int(part)]
        else:
            obj = obj[part]
    return obj


def _fill(obj, args: dict):
    """Replace "{param}" placeholders in a JSON-ish template (whole-string placeholders keep their type)."""
    if isinstance(obj, str):
        m = re.fullmatch(r"\{(\w+)\}", obj)
        if m and m.group(1) in args:
            return args[m.group(1)]
        return re.sub(r"\{(\w+)\}", lambda mm: str(args.get(mm.group(1), mm.group(0))), obj)
    if isinstance(obj, dict):
        return {k: _fill(v, args) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, args) for v in obj]
    return obj


class Session:
    def __init__(self, cfg, workdir: str, approve: Callable | None = None, say: Callable | None = None):
        self.cfg, self.workdir = cfg, os.path.abspath(workdir)
        self._ui_say = say or (lambda kind, text, via=None: None)
        self.log: deque = deque(maxlen=600)                    # (time, kind, text, via) for the dashboard
        self.ui_hook: Callable | None = None                   # UIs set this: hook(action, payload) -> handled?
        self.shells = build_shells()
        self.wanted_pin: str | None = None          # a model asked for on the command line while the keys were still locked
        self._save_warned = False
        self._discovering = False
        self.web_server = None                      # the local dashboard, once /web started it (see web.py)
        self.web_line = ""
        self.settings = Settings(shell=default_shell(self.shells, cfg.agent.get("shell")),
                                 effort=self._config_choice("effort", parse_effort, EFFORT_AUTO),
                                 mode=self._config_choice("mode", parse_mode, "code"),
                                 dispatch=bool(cfg.dispatcher.get("enabled", True)),
                                 rewrite=bool(cfg.dispatcher.get("rewrite", True)),
                                 theme=self._config_choice("theme", parse_theme, DEFAULT_THEME))
        self._load_prefs()
        self.router = Router(cfg, self.settings)
        self.tools = Tools(self.workdir, self.shells, self.settings, approve, cfg.search)
        self.agent = Agent(self.router, self.tools, cfg.agent.get("max_steps", 40), cfg.agent.get("max_tokens", 4096),
                           cfg.agent.get("context_chars", 300_000), self.say,
                           os.path.join(self.workdir, ".multiagent", "session.json"),
                           os.path.join(self.workdir, "MULTIAGENT.md"), cfg.agent.get("research_steps", 25))
        self.manager = cfg.manager
        self.recorder = media.Recorder()
        self.speaker = media.Speaker()
        self.plan = ""
        self.last_ok = True
        self._running = 0
        self.commands: dict[str, Command] = {}
        self.load_custom_commands()
        self._register_media_tools()

    # ------------------------------------------------------------------ remembered settings ---------------
    def _config_choice(self, name: str, parse, default):
        """agent.<name> from your config file, checked by the same rules the commands use."""
        try:
            return parse(self.cfg.agent.get(name, default))
        except ValueError as e:
            self.cfg.log(f"[config] agent.{name}: {e} - using '{default or 'off'}'")
            return default

    def _load_prefs(self) -> None:
        """Start-up values: what you chose last time (auto-switch, effort, shell, model)."""
        p, st = self.cfg.prefs, self.settings
        st.auto_switch = bool(p.get("auto_switch", st.auto_switch))
        if "effort" in p.data:               # what you chose last time (including "off") wins over the config file
            try:
                st.effort = parse_effort(p.get("effort"))
            except ValueError:
                pass                         # a hand-edited value that isn't a real choice: keep the config's
        if isinstance(p.get("shell"), str) and p.get("shell") in self.shells:
            st.shell = p.get("shell")
        for name in ("dispatch", "rewrite"):
            if isinstance(p.get(name), bool):
                setattr(st, name, p.get(name))
        if isinstance(p.get("theme"), str):
            try:
                st.theme = parse_theme(p.get("theme"))
            except ValueError:
                pass
        self.restore_pin()

    def restore_pin(self) -> None:
        """Choose the model you had last time (or named on the command line) once its keys are available. Only
        the model depends on the keys, so this is all that needs repeating after the key vault is unlocked; it
        never overrides a model picked in the meantime."""
        st = self.settings
        if st.pinned is not None:
            return
        if self.wanted_pin and not self.cfg.vault.locked:      # a model named at start-up waits for the key vault
            want, self.wanted_pin = self.wanted_pin, None
            try:
                self.set_model(want)
            except ValueError as e:
                self.say("system", str(e))
            if st.pinned:
                return
        pin = self.cfg.prefs.get("model")
        if pin in self.model_specs():
            st.pinned = pin

    def save_prefs(self) -> str | None:
        """Remember the model / auto-switch / effort / shell / dispatcher / colour choices for next time. Returns
        None, or why the file could not be written."""
        st = self.settings
        fields = {"auto_switch": st.auto_switch, "effort": st.effort, "shell": st.shell, "dispatch": st.dispatch,
                  "rewrite": st.rewrite, "theme": st.theme}
        if not self.cfg.vault.locked:        # while locked the models of the saved keys are unknown: keep the stored one
            fields["model"] = st.pinned
        return self.cfg.prefs.update(**fields)

    def _persist(self) -> None:
        err = self.save_prefs()
        if err and not self._save_warned:
            self._save_warned = True
            self.say("system", f"couldn't remember your choices ({err}); they still apply for this run")

    # ------------------------------------------------------------------ output ----------------------------
    def say(self, kind: str, text: str, via: str | None = None) -> None:
        self.log.append((time.time(), kind, text, via))
        try:
            self._ui_say(kind, text, via)
        except Exception:
            pass

    def ui(self, action: str, payload=None) -> bool:
        if self.ui_hook:
            try:
                return bool(self.ui_hook(action, payload))
            except Exception:
                return False
        return False

    # ------------------------------------------------------------------ commands --------------------------
    def load_custom_commands(self) -> int:
        self.commands = dict(REGISTRY)
        custom = load_custom([config_dir() / "commands", Path(self.workdir) / ".multiagent" / "commands"])
        self.commands.update(custom)
        return len(custom)

    def command_for(self, text: str) -> Command | None:
        if not text.startswith("/"):
            return None
        return self.commands.get(text[1:].partition(" ")[0].lower())

    def is_slow(self, text: str) -> bool:
        c = self.command_for(text)
        return c.slow if c else not text.startswith("/")

    def is_concurrent(self, text: str) -> bool:
        c = self.command_for(text)
        return bool(c and c.concurrent)

    def handle(self, text: str) -> str | None:
        """Run one line of user input. Returns text to display for instant commands; agent output is delivered
        through say() as it happens (so this returns None for those)."""
        text = text.strip()
        if not text:
            return None
        if text.startswith("/"):
            name, _, arg = text[1:].partition(" ")
            c = self.commands.get(name.lower())
            if not c:
                return f"unknown command /{name}. Try /help"
            return c.fn(self, arg.strip())
        prompt, images = self.expand_mentions(text)
        self.run_task(prompt, images=images or None, typed=text)
        return None

    def model_specs(self) -> list[str]:
        return sorted(f"{p}/{m}" for p, m in self.cfg.pool)

    def model_rows(self) -> list[dict]:
        """Every provider with the models it can offer right now - the one list /models, Settings and the dashboard
        show. Per model: spec, vision, efforts (the levels it takes), ready, wait (seconds until it has room again),
        pinned. A provider that can't be used has no models and a `reason` instead."""
        cfg, mgr, pool = self.cfg, self.manager, set(self.cfg.pool)
        out = []
        for name, d in cfg.defs.items():
            state = mgr.provider_state(name)
            models = []
            for m in cfg.models_of(name):
                if (name, m) not in pool:
                    continue
                ready, _, wait = mgr.status(name, m, 900)
                spec = f"{name}/{m}"
                models.append({"spec": spec, "id": m, "vision": cfg.is_vision(name, m), "efforts": cfg.efforts_for(name, m),
                               "ready": ready, "wait": wait, "pinned": spec == self.settings.pinned,
                               "found": m in cfg.discovered.get(name, {})})
            out.append({"name": name, "state": state, "plan": d.get("plan"), "note": d.get("note"), "models": models,
                        "reason": "" if state == "ok" else describe_state(name, state)})
        return out

    def status_rows(self) -> list[tuple[str, str]]:
        """(label, text) lines saying how things stand: who chooses models, what is chosen, what can run."""
        st, r = self.settings, self.router
        rows = [("dispatcher", r.dispatcher_status()),
                ("model", st.pinned or "auto - the dispatcher picks for each task"),
                ("thinking", effort_name(st.effort) + (" - chosen per task, within what each model takes"
                                                         if st.effort == EFFORT_AUTO else "")),
                ("auto-switch", "on" if st.auto_switch else "off"), ("mode", st.mode), ("colours", st.theme)]
        ready: dict[str, int] = {}
        waiting = 0
        for p in self.model_rows():
            for m in p["models"]:
                if m["ready"]:
                    ready[p["name"]] = ready.get(p["name"], 0) + 1
                else:
                    waiting += 1
        total = sum(ready.values())
        text = (f"{total} can take a request now (" + ", ".join(f"{n} {c}" for n, c in ready.items()) + ")") if total \
            else "none can take a request right now"
        rows.append(("models", text + (f"; {waiting} waiting for quota" if waiting else "")))
        away = [p["reason"] for p in self.model_rows() if p["reason"]]
        if away:
            rows.append(("not usable", "; ".join(away)))
        plan = r.last_plan
        if plan and plan.model:
            rows.append(("last task", plan.summary()))
        return rows

    def check_pin(self) -> str | None:
        """Call after keys / providers change: a chosen model that can no longer run goes back to Auto.
        Returns a note to show the user, or None."""
        st = self.settings
        if st.pinned and st.pinned not in self.model_specs():
            was, st.pinned = st.pinned, None
            self._persist()
            return f"{was} is no longer available (disabled or no key), so the model went back to Auto"
        return None

    # ------------------------------------------------------------------ running ---------------------------
    @property
    def busy(self) -> bool:
        return self._running > 0

    def run_task(self, task: str, mode: str | None = None, images: list[dict] | None = None,
                 typed: str | None = None) -> str:
        """typed: the person's own words (without the contents of @files) - all the dispatcher is shown."""
        mode = mode or self.settings.mode
        self._running += 1
        try:
            self.log.append((time.time(), "user", task[:500], None))
            out = self.agent.run(task, mode, images, typed)
            self.last_ok = True
            if out.startswith("(stopped"):
                self.say("system", out)
            elif self.settings.speak and out:
                err = self.speaker.speak(out)
                if err:
                    self.say("system", err)
            return out
        except Cancelled:
            self.last_ok = False
            self.say("system", "(cancelled)")
            return "(cancelled)"
        except AllTargetsFailed as e:
            self.last_ok = False
            msg = f"All providers failed:\n{e}"
            if self.cfg.needs_keys():
                where = ("Add them in Settings (F10 > API keys)" if self.ui_hook else
                         "Start the full-screen app (run multiagent without --plain) and add them in Settings (F10 > API keys)")
                msg += f"\n\nNo API keys are set yet. {where}, or set environment variables such as GEMINI_API_KEY."
            self.say("error", msg)
            return msg
        finally:
            self._running -= 1

    def research(self, topic: str) -> str | None:
        self.say("system", f"researching: {topic}")
        self._running += 1
        try:
            report = self.agent.run_isolated(f"Research this topic thoroughly: {topic}", "research",
                                             self.agent.research_steps)
        except Cancelled:
            self.say("system", "(cancelled)")
            return None
        except AllTargetsFailed as e:
            self.say("error", f"Research failed:\n{e}")
            return None
        finally:
            self._running -= 1
        slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:40] or "research"
        p = Path(self.workdir) / ".multiagent" / "research" / f"{time.strftime('%Y%m%d-%H%M')}-{slug}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {topic}\n\n{report}\n", encoding="utf-8")
        rel = p.relative_to(self.workdir)
        self.say("report", report)
        self.say("system", f"report saved to {rel}")
        self.agent.messages += [
            {"role": "user", "content": f"[/research {topic}]"},
            {"role": "assistant", "content": report[:4000] + ("\n..." if len(report) > 4000 else "")
             + f"\n(full report: {rel})"}]
        self.agent.save()
        return None

    # ------------------------------------------------------------------ @mentions ----------------------
    def expand_mentions(self, text: str) -> tuple[str, list[dict]]:
        """@file.py inlines a text file; @shot.png attaches an image. Unknown @words are left alone."""
        images: list[dict] = []
        attachments: list[str] = []

        def repl(m):
            name, trail = m.group(1), ""
            if name is None:                         # unquoted: "@app.py," -> file "app.py" + trailing ","
                raw = m.group(2)
                name = raw.rstrip(",.;:!?)]}'\"")
                trail = raw[len(name):]
            if not name:
                return m.group(0)
            p = (Path(self.workdir) / name).resolve() if not Path(name).is_absolute() else Path(name)
            if not p.is_file():
                return m.group(0)
            try:
                if p.suffix.lower() in media.IMAGE_EXT:
                    images.append(media.load_image(p))
                else:
                    body = p.read_text(encoding="utf-8")[:40_000]
                    attachments.append(f"[file: {name}]\n```\n{body}\n```")
            except (media.MediaError, UnicodeDecodeError, OSError):
                return m.group(0)
            return name + trail

        out = MENTION.sub(repl, text)
        if attachments:
            out += "\n\n" + "\n\n".join(attachments)
        return out, images

    # ------------------------------------------------------------------ changing settings ----------------
    # Slash commands, the Settings page, the top bar, the web dashboard and the command-line options all change
    # these through the methods below, so the checks, the remembered choice and the wording are the same everywhere.
    # Each returns a short confirmation, or raises ValueError with a message that is ready to show.
    def set_model(self, arg: str | None) -> str:
        """'auto' (or nothing) -> Auto. Otherwise the exact name, or a part of it that fits one model that can run now."""
        st, arg = self.settings, (arg or "").strip()
        if arg.lower() in ("", "auto"):
            st.pinned = None
        else:
            specs = self.model_specs()
            hit = [m for m in specs if m == arg] or [m for m in specs if arg.lower() in m.lower()]
            if len(hit) > 1:
                raise ValueError(f"ambiguous: {', '.join(hit)} for '{arg}'. Try /models")
            if not hit:
                raise ValueError(self.cfg.why_unavailable(arg) or f"no match for '{arg}'. Try /models")
            st.pinned = hit[0]
        self._persist()
        return f"model: {st.pinned or 'auto (the dispatcher picks for each task)'}"

    def set_effort(self, value) -> str:
        st = self.settings
        st.effort = parse_effort(value)
        self._persist()
        note = ("  (the dispatcher picks the level for each task)" if st.effort == EFFORT_AUTO else
                "  (no thinking level is sent)" if st.effort is None else
                "  (a model that stops at a lower level gets its highest one)" if st.effort in ("xhigh", "max") else "")
        return f"effort: {effort_name(st.effort)}{note}"

    def set_shell(self, name: str) -> str:
        if name not in self.shells:
            raise ValueError(f"unknown shell. Available: {', '.join(self.shells)}")
        self.settings.shell = name
        self._persist()
        return f"shell: {name}"

    def set_mode(self, mode: str) -> str:
        self.settings.mode = parse_mode(mode)
        return f"mode: {self.settings.mode}"

    def set_auto_switch(self, on: bool | None = None) -> str:
        """on=None flips it."""
        st = self.settings
        st.auto_switch = (not st.auto_switch) if on is None else bool(on)
        self._persist()
        return ("auto-switch: on  (another model takes over when the chosen one is limited or failing)" if st.auto_switch else
                "auto-switch: off  " + (f"(locked to {st.pinned})" if st.pinned else
                                        "(no model chosen, so the dispatcher still picks for each task)"))

    def set_dispatch(self, on: bool | None = None) -> str:
        """The Gemini dispatcher on or off (None flips it). Off: local rules choose the model."""
        st = self.settings
        st.dispatch = (not st.dispatch) if on is None else bool(on)
        self._persist()
        return "dispatcher: " + self.router.dispatcher_status()

    def set_rewrite(self, on: bool | None = None) -> str:
        """Whether the dispatcher also rewrites your request as a brief for the chosen model."""
        st = self.settings
        st.rewrite = (not st.rewrite) if on is None else bool(on)
        self._persist()
        return ("task briefs: on  (the dispatcher rewrites each request as a clear brief; your own words are always sent too)"
                if st.rewrite else "task briefs: off  (your request is sent as you wrote it)")

    def set_theme(self, name) -> str:
        self.settings.theme = parse_theme(name)
        self._persist()
        self.ui("theme", self.settings.theme)
        return f"colour scheme: {self.settings.theme}"

    def set_auto_approve(self, on: bool | None = None) -> str:
        """Never remembered between runs, on purpose."""
        st = self.settings
        st.auto_approve = (not st.auto_approve) if on is None else bool(on)
        return f"auto-approve: {'on' if st.auto_approve else 'off'}"

    def set_speak(self, on: bool | None = None) -> str:
        """Read the agent's replies aloud. Not remembered between runs."""
        st = self.settings
        st.speak = (not st.speak) if on is None else bool(on)
        if not st.speak:
            self.speaker.stop()
        return f"speak: {'on' if st.speak else 'off'}"

    def _idle(self) -> None:
        if self.busy:
            raise ValueError("a task is running - wait for it, or cancel it first (Esc)")

    def resume(self) -> str:
        """Load the conversation saved for this workspace. Same messages for /resume and --resume."""
        self._idle()
        try:
            restored = self.agent.load()
        except ValueError as e:
            raise ValueError(f"the saved conversation could not be used ({e})") from e
        if not restored:
            raise ValueError("no saved conversation")
        self.ui("reload")
        return f"conversation restored ({max(0, len(self.agent.messages) - 1)} messages)"

    # ------------------------------------------------------------------ several conversations -------------
    def new_session(self) -> str:
        """Start a fresh conversation. The one in progress is kept first (ValueError if it can't be, and then
        nothing is cleared)."""
        self._idle()
        kept = self.agent.new()
        self.plan = ""
        self.router.forget()
        self.ui("new")
        return "new conversation started" + ("; the previous one is kept (/session list)" if kept else "")

    def sessions(self) -> list[dict]:
        return self.agent.saved_sessions()

    def open_session(self, n: int) -> str:
        self._idle()
        items = self.sessions()
        if not 1 <= n <= len(items):
            raise ValueError(f"no saved conversation #{n} - /session list shows them")
        self.agent.open_saved(items[n - 1]["path"])
        self.plan = ""
        self.router.forget()
        self.ui("reload")
        return f"opened: {items[n - 1]['title']}  ({max(0, len(self.agent.messages) - 1)} messages)"

    def delete_session(self, n: int) -> str:
        items = self.sessions()
        if not 1 <= n <= len(items):
            raise ValueError(f"no saved conversation #{n} - /session list shows them")
        try:
            items[n - 1]["path"].unlink()
        except OSError as e:
            raise ValueError(f"couldn't delete it ({e.strerror or e})") from e
        return f"deleted: {items[n - 1]['title']}"

    # ------------------------------------------------------------------ model discovery -------------------
    def start_discovery(self, force: bool = False, done: Callable | None = None) -> bool:
        """Ask the providers which models they offer right now, in the background (so the app never waits for it).
        False when there is nothing to ask, a lookup is already running, or (unless force) the last one is recent."""
        if self._discovering or not self.cfg.discoverable() or not (force or self.cfg.discovery_due()):
            return False
        self._discovering = True

        def work():
            try:
                notes = self.cfg.discover()
            except Exception as e:                      # a thread must never die silently
                notes = [f"model lookup failed: {e}"]
            self._discovering = False
            for n in notes:
                self.manager.emit("models", n)
            if force:
                self.say("system", "models: " + "; ".join(notes))
            if done:
                try:
                    done(notes)
                except Exception:                       # e.g. the screen that asked has closed
                    pass
        threading.Thread(target=work, daemon=True, name="discover-models").start()
        return True

    # ------------------------------------------------------------------ voice ---------------------------
    @property
    def recording(self) -> bool:
        return self.recorder.recording

    def voice_start(self) -> str | None:
        stt = self.cfg.media.get("stt")
        if not stt:
            return ("no speech-to-text configured. Add to your config:\n"
                    '  "media": {"stt": {"provider": "groq", "model": "whisper-large-v3-turbo"}}')
        try:
            self.recorder.start()
        except media.MediaError as e:
            return str(e)
        return None

    def voice_stop(self) -> str:
        """Stops recording and returns the transcription (blocking network call). Raises MediaError."""
        stt = self.cfg.media["stt"]
        wav = self.recorder.stop()
        if not self.cfg.provider_usable(stt["provider"]):
            raise media.MediaError("speech-to-text: " + describe_state(stt["provider"], self.manager.provider_state(stt["provider"])))
        try:
            text = self.router.transcribe(wav, stt["provider"], stt["model"], stt.get("language"))
        except (AllTargetsFailed, Cancelled) as e:
            raise media.MediaError(f"transcription failed: {e}") from e
        if not text:
            raise media.MediaError("nothing was heard")
        return text

    def voice_finish_plain(self) -> str | None:
        try:
            text = self.voice_stop()
        except media.MediaError as e:
            return str(e)
        self.say("system", f'heard: "{text}"')
        self.run_task(text)
        return None

    # ------------------------------------------------------------------ custom media tools ---------------
    def _register_media_tools(self) -> None:
        for t in self.cfg.media.get("tools", []):
            try:
                name, prov = t["name"], t["provider"]
                t["url"], t["body"]
            except KeyError as e:
                self.say("system", f"media tool skipped: missing {e}")
                continue
            if prov not in self.cfg.defs:
                self.say("system", f"media tool '{name}' skipped: provider '{prov}' is not configured")
                continue
            params = t.get("params", {})
            schema = {"name": name, "description": t.get("description", f"Call the {name} media endpoint"),
                      "parameters": {"type": "object",
                                     "properties": {k: {"type": v if isinstance(v, str) else "string"}
                                                    for k, v in params.items()},
                                     "required": list(params)}}
            # offered to the model only while its provider can be used - it follows the keys you add, disable or
            # remove while the app runs, instead of being decided once at start-up
            self.tools.add_extra(schema, self._make_media_fn(t), available=lambda prov=prov: self.cfg.provider_usable(prov))

    def _make_media_fn(self, t: dict) -> Callable:
        def fn(**args):
            try:
                data = self.router.media_call(t["provider"], t["name"], t["url"], _fill(t["body"], args))
            except (AllTargetsFailed, Cancelled) as e:
                return f"error: {e}"
            spec = t.get("result", {})
            ext = spec.get("ext", "png")
            out = Path(self.workdir) / ".multiagent" / "media" / f"{t['name']}-{time.strftime('%H%M%S')}.{ext}"
            out.parent.mkdir(parents=True, exist_ok=True)
            try:
                if "base64" in spec:
                    out.write_bytes(base64.b64decode(_dig(data, spec["base64"])))
                elif "url" in spec:
                    import requests
                    out.write_bytes(requests.get(_dig(data, spec["url"]), timeout=120).content)
                elif "text" in spec:
                    return str(_dig(data, spec["text"]))
                else:
                    return str(data)[:4000]
            except (KeyError, IndexError, ValueError, TypeError) as e:
                return f"error: could not read result ({e}); response was: {str(data)[:400]}"
            return f"saved {out.relative_to(self.workdir)}"
        return fn
# Updated 2026-10-28
