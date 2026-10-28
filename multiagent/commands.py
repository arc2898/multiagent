"""Slash commands. Each command is `fn(session, arg) -> str | None` (text to show, or None).

slow=True       runs an agent/model call: UIs run it in a worker thread
concurrent=True may run while another task is already running (e.g. /btw)
Custom commands: drop markdown files in <workspace>/.multiagent/commands/NAME.md, or in the commands folder next to
your settings (~/.config/multiagent/commands/, or $MULTIAGENT_HOME/commands/), containing a prompt template; $ARGS is
replaced with whatever you type after the command. Optional header:
    ---
    mode: plan        (code | ask | plan | chat)
    help: one line shown in /help
    ---
"""
from __future__ import annotations

import io
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import media
from .choices import EFFORT_CHOICES, MODE_HELP, MODES, describe_efforts
from .quota import describe_state, fmt_wait
from .render import KEY_STATUS, plan_text
from .themes import THEMES
from .router import AllTargetsFailed, Cancelled

EXIT = "\x00exit"
REGISTRY: dict[str, "Command"] = {}


@dataclass
class Command:
    name: str
    help: str
    fn: Callable = None
    usage: str = ""
    slow: bool = False
    concurrent: bool = False
    group: str = "session"
    aliases: tuple = field(default_factory=tuple)


def command(name, help, usage="", slow=False, concurrent=False, group="session", aliases=()):
    def deco(fn):
        c = Command(name, help, fn, usage, slow, concurrent, group, tuple(aliases))
        REGISTRY[name] = c
        for a in aliases:
            REGISTRY[a] = c
        return fn
    return deco


def template(name, help, tmpl, usage="<text>", mode="code", group="agent"):
    def fn(s, arg):
        if "$ARGS" in tmpl and not arg:
            return f"usage: /{name} {usage}"
        s.run_task(tmpl.replace("$ARGS", arg), mode=mode)
    REGISTRY[name] = Command(name, help, fn, usage if "$ARGS" in tmpl else "", slow=True, group=group)


def _table_text(s, detail: bool) -> str:
    from rich.console import Console
    from .render import quota_table
    con = Console(width=110, record=True, file=io.StringIO())
    con.print(quota_table(s.manager.snapshot(), s.settings.pinned, detail))
    return con.export_text()


# ------------------------------------------------------------------ info ------------------------------
@command("help", "list commands (or /help <command>)", "[command]", group="info", aliases=("?",))
def _help(s, arg):
    if arg:
        c = s.commands.get(arg.lstrip("/"))
        return f"/{c.name} {c.usage}\n  {c.help}" if c else f"no such command: {arg}"
    names = {"info": "Info", "model": "Models, thinking & mode", "agent": "Work", "media": "Screen, images & voice",
             "session": "Conversations"}
    out = []
    for g, title in names.items():
        rows = sorted({c.name: c for c in s.commands.values() if c.group == g}.values(), key=lambda c: c.name)
        if rows:
            out.append(f"{title}")
            for c in rows:
                head = f"  /{c.name} {c.usage}".rstrip()
                if len(head) < 26:
                    out.append(head.ljust(26) + c.help)
                else:                                                    # a long usage keeps its description on the next line
                    out += [head, " " * 26 + c.help]
    out.append("\nTips: @path attaches a file or image to your message · Esc cancels · F10 settings (models, dispatcher, "
               "colours, API keys) · F2/F3/F4/F7 pick model/thinking/shell/mode · Ctrl+P opens the command palette")
    return "\n".join(out)


@command("limits", "show the live quota table", group="info")
def _limits(s, arg):
    return None if s.ui("tab", "quota") else _table_text(s, False)


@command("keys", "show every key on every model (Enter on a dead key revives it)", group="info")
def _keys(s, arg):
    return None if s.ui("tab", "keys") else _table_text(s, True)


@command("usage", "requests and tokens used this session, per provider/model", group="info")
def _usage(s, arg):
    rows: dict = {}
    for x in s.manager.snapshot():
        r = rows.setdefault((x["provider"], x["model"]), [0, 0])
        r[0] += x["total_req"]
        r[1] += x["total_tok"]
    if not any(r[0] for r in rows.values()):
        return "no requests yet"
    lines = [f"{p}/{m}".ljust(46) + f"{r[0]:>5} req {r[1]:>9} tok" for (p, m), r in rows.items() if r[0]]
    lines.append("total".ljust(46) + f"{sum(r[0] for r in rows.values()):>5} req {sum(r[1] for r in rows.values()):>9} tok")
    return "\n".join(lines)


@command("web", "start the local web dashboard and print its address", group="info")
def _web(s, arg):
    from .web import start_dashboard
    return start_dashboard(s)


# -------------------------------------------------------- model, effort, mode, shell -------------------
@command("models", "list the models by provider (* = the one you chose); 'refresh' asks the providers again",
         "[refresh]", group="model")
def _models(s, arg):
    if arg.strip().lower() == "refresh":
        if s.start_discovery(force=True):
            return "asking the providers which models they offer... the result follows in a moment"
        return "nothing to ask: no provider with a key can list its models (or a lookup is already running)"
    lines, away = [], []
    for p in s.model_rows():
        if not p["models"]:
            if p["reason"]:
                away.append(p["reason"])
            continue
        lines.append(f"{p['name']}  {plan_text(s.cfg.defs[p['name']])}")
        for m in p["models"]:
            tags = "  ".join(x for x in (describe_efforts(m["efforts"]), "[vision]" if m["vision"] else "",
                                         "" if m["ready"] else f"waiting {fmt_wait(m['wait'])}" if m["wait"] < 10 ** 9
                                         else "no usable key") if x)
            lines.append(f"  {'*' if m['pinned'] else ' '} {m['spec']}".ljust(50) + tags)
    if not lines:
        lines.append("no models yet - add an API key (Settings: F10 > API keys)")
    lines.append("\nThere is no order of use: the dispatcher picks per task (/dispatch), or /model <name> to choose one.")
    if away:
        lines += ["", "not available right now:"] + [f"  {x}" for x in away]
    return "\n".join(lines)


# The commands below only translate your words; the checks, the saved choice and the confirmation come from the
# Session methods that Settings, the top bar and the web dashboard use too (see Session.set_model and friends).
@command("model", "use one model for everything, or 'auto' to let the dispatcher pick for each task",
         "<provider/model | part-of-name | auto>", group="model")
def _model(s, arg):
    try:
        return s.set_model(arg)
    except ValueError as e:
        return str(e)


@command("effort", "thinking level: auto (per task), off, or low / medium / high / xhigh / max (a model with fewer "
         "levels gets its nearest one)", "<" + "|".join(EFFORT_CHOICES) + ">", group="model", aliases=("think",))
def _effort(s, arg):
    if not arg:
        return f"effort: {s.settings.effort or 'off'}   (usage: /effort {'|'.join(EFFORT_CHOICES)})"
    try:
        return s.set_effort(arg)
    except ValueError:
        return f"usage: /effort {'|'.join(EFFORT_CHOICES)}"


@command("dispatch", "who chooses the model for each task: 'on' / 'off' (Gemini or local rules), 'rewrite on|off', "
         "'last' shows the latest decision", "[on|off|rewrite on|rewrite off|last]", group="model")
def _dispatch(s, arg):
    word, _, rest = arg.strip().lower().partition(" ")
    if word == "rewrite":
        if rest.strip() not in ("on", "off"):
            return f"usage: /dispatch rewrite on|off   (now: {'on' if s.settings.rewrite else 'off'})"
        return s.set_rewrite(rest.strip() == "on")
    if word in ("on", "off"):
        return s.set_dispatch(word == "on")
    if word == "last":
        plan = s.router.last_plan
        if not plan or not plan.model:
            return "nothing has been dispatched yet"
        lines = [plan.summary()]
        if plan.brief:
            lines += ["", "brief sent with your request:", plan.brief]
        lines += [f"  {n} couldn't continue: {why}" for n, why in plan.tried]
        return "\n".join(lines)
    if word:
        return "usage: /dispatch [on|off|rewrite on|rewrite off|last]"
    return "dispatcher: " + s.router.dispatcher_status() + \
        "\n  /dispatch off = local rules only · /dispatch rewrite off = send your request as typed · /dispatch last"


@command("status", "how things stand: dispatcher, model, thinking level, what can run now", group="info")
def _status(s, arg):
    rows = s.status_rows()
    return "\n".join(f"{k + ':':<13}{v}" for k, v in rows)


@command("theme", "colour scheme: " + ", ".join(THEMES), "[name]", group="info", aliases=("colors", "colours"))
def _theme(s, arg):
    if not arg:
        return "colour scheme: " + "  ".join(f"[{n}]" if n == s.settings.theme else n for n in THEMES) + \
            "\n  /theme <name> to change it"
    try:
        return s.set_theme(arg)
    except ValueError as e:
        return str(e)


@command("mode", "; ".join(f"{m} = {MODE_HELP[m]}" for m in MODES), "<" + "|".join(MODES) + ">", group="model")
def _mode(s, arg):
    try:
        return s.set_mode(arg)
    except ValueError:
        return f"mode: {s.settings.mode}   (usage: /mode {'|'.join(MODES)})"


@command("chat", "switch to plain chat mode (no tools)", group="model")
def _chat(s, arg):
    return s.set_mode("chat") + "  (no tools; /mode code to go back)"


@command("shells", "list shells the agent can use", group="model")
def _shells(s, arg):
    return "\n".join(f"{'*' if n == s.settings.shell else ' '} {sh.title}" for n, sh in s.shells.items())


@command("shell", "default shell for run_command", "<name>", group="model")
def _shell(s, arg):
    try:
        return s.set_shell(arg)
    except ValueError as e:
        return str(e)


def _on_off(arg: str):
    """'on' -> True, 'off' -> False, anything else -> None (flip)."""
    return (arg == "on") if arg in ("on", "off") else None


@command("auto", "auto-approve file writes and commands", "<on|off>", group="model")
def _auto(s, arg):
    return s.set_auto_approve(_on_off(arg))


@command("switch", "auto-switch: move to another model when the chosen one is limited or failing", "<on|off>",
         group="model")
def _switch(s, arg):
    return s.set_auto_switch(_on_off(arg))


def _provider_arg(s, word: str):
    """Exact name, else a unique prefix / substring of a provider name -> (name, error)."""
    names, w = list(s.cfg.defs), word.lower()
    hit = [n for n in names if n == w] or [n for n in names if n.startswith(w)] or [n for n in names if w in n]
    if len(hit) == 1:
        return hit[0], None
    return None, (f"unknown provider '{word}'" if not hit else f"'{word}' matches {', '.join(hit)}") + \
        f"  (providers: {', '.join(names)})"


def _switch_provider_or_key(s, arg: str, enabled: bool) -> str:
    verb = "enable" if enabled else "disable"
    parts = arg.split()
    if not 1 <= len(parts) <= 2:
        return f"usage: /{verb} <provider> [key-number{' | all' if enabled else ''}]   (key numbers are shown by /providers)"
    prov, err = _provider_arg(s, parts[0])
    if err:
        return err
    cfg, what = s.cfg, parts[1].lower() if len(parts) == 2 else ""
    try:
        if not what or (what == "all" and not enabled):
            out = cfg.set_provider_enabled(prov, enabled)
        elif what == "all":
            out = cfg.set_provider_enabled(prov, True)
            for r in cfg.key_rows(prov):
                if r["disabled"]:
                    cfg.set_key_enabled(prov, r["key"], True)
            out += "; all its keys enabled"
        elif what.isdigit():
            rows = cfg.key_rows(prov)
            n = int(what)
            if not 1 <= n <= len(rows):
                return f"{prov} has {len(rows)} key(s) - use 1..{len(rows)} (see /providers)"
            out = f"{prov} key #{n}: " + cfg.set_key_enabled(prov, rows[n - 1]["key"], enabled)
        else:
            return f"usage: /{verb} <provider> [key-number]"
    except Exception as e:                                  # VaultError and friends: show, don't crash the UI
        return str(e)
    note = s.check_pin()
    return out + (f"\n{note}" if note else "")


@command("disable", "disable a provider, or one of its keys (it stays in your list, it just isn't used)",
         "<provider> [key-number]", group="model")
def _disable(s, arg):
    return _switch_provider_or_key(s, arg, False)


@command("enable", "enable a provider or key again ('all' also enables every one of its keys)",
         "<provider> [key-number | all]", group="model")
def _enable(s, arg):
    return _switch_provider_or_key(s, arg, True)


@command("providers", "list providers with what they offer, their keys and enabled / disabled state", group="model")
def _providers(s, arg):
    from .store import hide
    cfg, lines = s.cfg, []
    for name in cfg.defs:
        rows = cfg.key_rows(name)
        on = cfg.provider_enabled(name)
        head = f"{name}  ({len(rows)} key{'s' if len(rows) != 1 else ''})  " + ("enabled" if on else "DISABLED")
        lines.append(head)
        if plan_text(cfg.defs[name]):
            lines.append(f"   {plan_text(cfg.defs[name])}")
        for i, r in enumerate(rows, 1):
            lines.append(f"   {i}  {hide(r['key'])}  {KEY_STATUS[r['status']][0]}  "
                         f"({'from config/env' if r['src'] == 'config' else 'saved'})")
    lines.append("\n/disable <provider> [key#] · /enable <provider> [key#|all] · Settings (F10) > API keys")
    return "\n".join(lines)


@command("settings", "open the settings page: models, dispatcher, colours, API keys, password", "[model|keys|security]",
         group="info")
def _settings(s, arg):
    if s.ui("settings", arg):
        return None
    return "The settings page is in the full-screen app (start multiagent without --plain). Here: /model, /switch, /effort, /shell."


# ---------------------------------------------------------------------- work ---------------------------
@command("btw", "ask a quick side question without interrupting or polluting the session", "<question>", slow=True,
         concurrent=True, group="agent")
def _btw(s, arg):
    if not arg:
        return "usage: /btw <question>"
    try:
        s.say("btw", s.agent.side_question(arg))
    except (AllTargetsFailed, Cancelled) as e:
        s.say("error", f"/btw failed: {e}")


@command("plan", "read-only planning: investigate, then write a plan (refine with more /plan, run with /go)",
         "<what to build or change>", slow=True, group="agent")
def _plan(s, arg):
    if not arg:
        return "usage: /plan <what you want to build or change>"
    out = s.run_task(arg, mode="plan")
    if s.last_ok and out and not out.startswith("("):
        s.plan = out
        p = Path(s.workdir) / ".multiagent" / "plan.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(out, encoding="utf-8")
        s.ui("plan", out)
        s.say("system", "plan saved (.multiagent/plan.md). /go to execute it, or /plan <feedback> to refine.")


@command("go", "execute the current plan", slow=True, group="agent")
def _go(s, arg):
    if not s.plan:
        return "no plan yet - use /plan first"
    s.run_task("Carry out this plan step by step. Verify as you go and finish with a short summary.\n\n"
               f"Plan:\n{s.plan}" + (f"\n\nExtra instructions: {arg}" if arg else ""), mode="code")


@command("research", "multi-step web research; saves a sourced report to .multiagent/research/", "<topic>", slow=True,
         group="agent")
def _research(s, arg):
    return s.research(arg) if arg else "usage: /research <topic>"


@command("ask", "read-only question about this codebase", "<question>", slow=True, group="agent")
def _ask(s, arg):
    if not arg:
        return "usage: /ask <question>"
    s.run_task(arg, mode="ask")


template("explain", "explain a file, function or concept in this project",
         "Explain this clearly, pointing at the relevant files and lines: $ARGS", "<what>", mode="ask")
template("review", "review uncommitted changes for bugs and gaps (read-only)",
         "Review the uncommitted changes in this repo (run `git diff` and `git status`). Point out bugs, risky "
         "changes, missing tests and unclear code, most important first. Do not modify any files. $ARGS", "[focus]")
template("fix", "find and fix a bug or failing behaviour",
         "Find and fix this problem: $ARGS. Reproduce it first if you can, make the smallest correct change, and "
         "verify it.", "<problem>")
template("test", "run the project's tests and fix failures",
         "Find how this project runs its tests, run them, and if anything fails diagnose and fix it. $ARGS", "[hint]")


@command("init", "have the agent write MULTIAGENT.md (project notes it reads every session)", slow=True, group="agent")
def _init(s, arg):
    s.run_task("Explore this project (layout, language, how to run, build and test, conventions) and write a concise "
               "MULTIAGENT.md at the workspace root with what a new contributor would need. Keep it under 80 lines.",
               mode="code")


@command("compact", "summarise the conversation to free up context", slow=True, group="agent")
def _compact(s, arg):
    try:
        return s.agent.compact()
    except (AllTargetsFailed, Cancelled) as e:
        return f"compact failed: {e}"


@command("undo", "revert the file changes from the last agent turn", group="agent")
def _undo(s, arg):
    return s.tools.undo()


@command("diff", "show all file changes made this session", "[file]", group="agent")
def _diff(s, arg):
    ch = [c for c in s.tools.changes() if not arg or arg in c[0]]
    if not ch:
        return "no file changes yet"
    s.say("diff", "\n".join(c[3] for c in ch))
    return "  ".join(f"{r} +{a} -{d}" for r, a, d, _ in ch)


@command("queue", "show or clear queued prompts (TUI)", "[clear]", group="agent")
def _queue(s, arg):
    return None if s.ui("queue", arg) else "queueing is a TUI feature"


# ------------------------------------------------------------------ media ----------------------------
@command("img", "ask about an image file", "<path> [question]", slow=True, group="media", aliases=("image",))
def _img(s, arg):
    m = media.IMG_PATH_RE.match(arg.strip()) if arg else None
    if not m:
        return 'usage: /img <path-to-png|jpg|gif|webp> [question]   (quote paths with spaces)'
    path, q = m.group(1) or m.group(2), m.group(3).strip()
    try:
        part = media.load_image(Path(path) if Path(path).is_absolute() else Path(s.workdir) / path)
    except media.MediaError as e:
        s.say("error", str(e))
        return None
    s.run_task(q or "Describe this image in detail. If it shows code, an error or a UI, explain what matters.",
               images=[part])


@command("screen", "capture your screen and ask about it (needs a vision model)", "[question]", slow=True,
         group="media", aliases=("look",))
def _screen(s, arg):
    try:
        part = media.screen_part()
    except media.MediaError as e:
        s.say("error", str(e))
        return None
    s.say("system", "screen captured")
    s.run_task(arg or "Look at my screen. Tell me what I'm working on and point out any error, problem or next step.",
               images=[part])


@command("voice", "push-to-talk: run once to start recording, again to stop and transcribe", group="media",
         aliases=("talk",))
def _voice(s, arg):
    if not s.recording:
        err = s.voice_start()
        return err or "recording... run /voice again (or press F8) to stop"
    if s.ui("voice_stop"):
        return None
    return s.voice_finish_plain()


@command("speak", "read agent replies aloud", "<on|off>", group="media")
def _speak(s, arg):
    return s.set_speak(_on_off(arg))


@command("say", "speak some text aloud", "<text>", group="media")
def _say(s, arg):
    return (s.speaker.speak(arg) or "speaking...") if arg else "usage: /say <text>"


# ----------------------------------------------------------------- session ---------------------------
@command("new", "start a fresh conversation (the current one is kept; /session lists them)", group="session",
         aliases=("clear", "reset"))
def _new(s, arg):
    try:
        return s.new_session()
    except ValueError as e:
        return str(e)


def _saved_list(s) -> str:
    items, lines = s.sessions(), []
    if s.agent.has_content():
        lines.append(f"{'now':>3}  {'':<12}  {sum(1 for m in s.agent.messages if m.get('role') == 'user'):>3} turns  "
                     f"{s.agent.title()}   <- the conversation you are in")
    if not items:
        lines.append("no other saved conversations in this workspace yet (/new keeps the current one and starts another)")
        return "\n".join(lines)
    lines += [f"{i:>3}  {time.strftime('%d %b %H:%M', time.localtime(x['saved']))}  {x['turns']:>3} turn"
              f"{'s' if x['turns'] != 1 else ' '}  {x['title']}" for i, x in enumerate(items, 1)]
    return "\n".join(lines + ["", "/session <number> opens one (the current one is kept) · /session delete <number> · "
                                  "/new starts a fresh one"])


@command("session", "your conversations in this workspace: list, open one, delete one",
         "[list | <number> | delete <number> | new]", group="session", aliases=("sessions",))
def _session(s, arg):
    word, _, rest = arg.strip().lower().partition(" ")
    try:
        if word in ("", "list"):
            return _saved_list(s)
        if word == "new":
            return s.new_session()
        if word in ("delete", "rm") and rest.strip().isdigit():
            return s.delete_session(int(rest))
        number = rest.strip() if word in ("open", "resume") else word
        if number.isdigit():
            return s.open_session(int(number))
    except ValueError as e:
        return str(e)
    return "usage: /session [list | <number> | delete <number> | new]"


@command("resume", "reload the conversation you had last in this workspace, or open saved conversation <number>",
         "[number]", group="session")
def _resume(s, arg):
    try:
        return s.open_session(int(arg)) if arg.strip().isdigit() else s.resume()
    except ValueError as e:
        return str(e)


@command("export", "save the conversation as markdown", "[file]", group="session")
def _export(s, arg):
    from .dispatch import own_words
    from .messages import text_of
    name = arg or f"export-{time.strftime('%Y%m%d-%H%M%S')}.md"
    p = Path(s.workdir) / ".multiagent" / name if not Path(name).is_absolute() else Path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for m in s.agent.messages[1:]:
        if m["role"] == "user":
            lines.append(f"## You\n\n{own_words(m, attachments=True)}\n")      # what you sent: files yes, the brief no
        elif m["role"] == "assistant":
            body = text_of(m["content"]) or ""
            for tc in m.get("tool_calls") or []:
                body += f"\n`{tc['name']}({tc['arguments']})`"
            lines.append(f"## Agent\n\n{body.strip()}\n")
        elif m["role"] == "tool":
            lines.append(f"```\n{m['content'][:1500]}\n```\n")
    p.write_text("\n".join(lines), encoding="utf-8")
    return f"exported to {p}"


@command("reload", "reload custom commands and MULTIAGENT.md", group="session")
def _reload(s, arg):
    n = s.load_custom_commands()
    return f"reloaded ({n} custom command{'s' if n != 1 else ''})"


@command("exit", "quit", group="session", aliases=("quit",))
def _exit(s, arg):
    return EXIT


# ------------------------------------------------------------- custom commands -----------------------
def parse_custom(text: str) -> tuple[dict, str]:
    meta: dict = {}
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            k, _, v = line.partition(":")
            if v:
                meta[k.strip().lower()] = v.strip()
        text = m.group(2)
    return meta, text.strip()


def load_custom(dirs: list[Path]) -> dict[str, Command]:
    out: dict[str, Command] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.md")):
            name = f.stem.lower()
            if name in REGISTRY:          # never shadow a built-in
                continue
            meta, body = parse_custom(f.read_text(encoding="utf-8", errors="replace"))
            mode = meta.get("mode", "code")
            if mode not in ("code", "ask", "plan", "chat"):
                mode = "code"

            def fn(s, arg, body=body, mode=mode):
                s.run_task(body.replace("$ARGS", arg), mode=mode)
            out[name] = Command(name, meta.get("help", "custom command"), fn, "[text]" if "$ARGS" in body else "",
                                slow=True, group="agent")
    return out
# Updated 2026-10-28
