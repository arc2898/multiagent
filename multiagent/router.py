"""Router: chooses where each request goes and handles failures.

Choosing. Nothing is tried "in order": every task gets a Plan from dispatch.py (Gemini, or local rules when Gemini
isn't available) naming the one model that can take it RIGHT NOW. The plan sticks for the task; when its model hits
a limit or fails, the dispatcher is asked again (local rules if it can't answer) with whatever is available then.
A model you pinned in Settings goes first; with auto-switch off it is the only one that is ever used.

Failure semantics (per attempt):
  401, "API key not valid"      key is dead on every model
  402                           the provider wants credits: that key waits 6 hours (on every model)
  403                           that slot cools for 10 min (model/region not allowed); key stays alive
  429                           that key on that model cools down (until the daily reset if it says "per day");
                                for providers whose limit covers all models together, every model of the key waits
  5xx / network                 short cooldown on that slot
  400 about reasoning/effort    retry without the effort parameter, remembered per model
  400 about tools               model is skipped for tool-using runs (still fine for chat / /btw)
  Groq-style tool_use_failed    transient: retry; after 2 hits skip the model for this request
  413 / "too large"             skip that model for this one request only
  404 / other 400               model paused for 10 minutes (wrong id, ...); for image requests only skipped once
When nothing is available the router waits for the soonest slot (up to max_wait seconds).
"""
from __future__ import annotations

import random
import re
import threading
import time

from .catalog import profile
from .choices import resolve_effort
from .dispatch import Candidate, Plan, rank, read_reply, shortlist, suggest_effort, system_prompt, user_prompt
from .messages import estimate_tokens, has_images
from .providers import ProviderError
from .quota import INF, describe_state, fmt_wait

BAD_KEY = re.compile(r"api[ _-]?key (?:not valid|is invalid|invalid)|API_KEY_INVALID|invalid[_ ]api[_ ]key|"
                     r"incorrect api key|unauthorized|leaked|expired", re.I)
TRANSIENT_GEN = re.compile(r"tool_use_failed|failed_generation|failed to call a function|failed to generate", re.I)
TOOLS_UNSUPPORTED = re.compile(r"\btools?\b|function.?call|tool_choice", re.I)
DAILY = re.compile(r"per[ _-]?day|daily|rpd|tpd", re.I)
MAX_CONSULTS = 4           # times the dispatcher model is asked about one task (the first choice and re-choices)


class AllTargetsFailed(Exception):
    pass


class Cancelled(Exception):
    pass


def used_tokens(usage: dict) -> int | None:
    t = usage.get("total_tokens")
    if t is None and ("prompt_tokens" in usage or "completion_tokens" in usage):
        t = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
    return t


class Router:
    def __init__(self, cfg, settings):
        self.cfg, self.settings = cfg, settings
        self.manager = cfg.manager
        self.cancel = threading.Event()
        self.no_effort: set[tuple] = set()
        self.no_tools: set[tuple] = set()
        self._soft: dict[tuple, int] = {}
        self.rng = random.Random()
        self.last_plan: Plan | None = None            # what the dispatcher decided for the latest task (shown in the UIs)
        self._previous: Plan | None = None            # the latest plan that had a model (short follow-ups reuse it)
        self._dispatch_fails = 0
        self._dispatch_off_until = 0.0                # after repeated failures the dispatcher model is left alone for a while

    def forget(self) -> None:
        """A new conversation starts: nothing of the old tasks' choices should carry over."""
        self.last_plan = self._previous = None

    # -- what may be used ----------------------------------------------------------
    def pool(self, tools: bool = False, vision: bool = False) -> list[tuple[str, str]]:
        """The models this request may use, in no particular order. A pinned model with auto-switch off is alone."""
        base = list(self.cfg.pool)
        pin = self.settings.pinned
        if pin and not self.settings.auto_switch:      # locked to the chosen model: never fall over to another one
            p, _, m = pin.partition("/")
            base = [(p, m)] if (p, m) in base else []
        return [t for t in base
                if (not vision or self.cfg.is_vision(*t)) and not (tools and t in self.no_tools)]

    def candidates(self, pool, est: int, exclude=()) -> list[Candidate]:
        """The models of `pool` that can take a request of ~est tokens right now."""
        out = []
        for spec in pool:
            if spec in exclude:
                continue
            ready, headroom, _ = self.manager.status(spec[0], spec[1], est)
            if ready:
                out.append(Candidate(spec, headroom, profile(spec[1]), self.cfg.efforts_for(*spec),
                                     self.cfg.is_vision(*spec)))
        return out

    # -- the dispatcher ----------------------------------------------------------------
    def dispatcher_models(self) -> list[tuple[str, str]]:
        d = self.cfg.dispatcher
        prov = d.get("provider")
        if not self.settings.dispatch or prov not in self.cfg.providers or not self.cfg.provider_usable(prov):
            return []
        return [(prov, m) for m in d.get("models", []) if isinstance(m, str)]

    def dispatcher_ready(self) -> bool:
        if time.time() < self._dispatch_off_until:
            return False
        return any(self.manager.status(p, m, 900)[0] for p, m in self.dispatcher_models())

    def dispatcher_status(self) -> str:
        """One line saying whether Gemini is choosing, or why local rules are."""
        d, st = self.cfg.dispatcher, self.settings
        prov = d.get("provider", "gemini")
        if not st.dispatch:
            return "off (switched off in Settings or with /dispatch off) - local rules choose the model"
        if prov not in self.cfg.defs:
            return f"unavailable ({prov} is not configured) - local rules choose the model"
        state = self.manager.provider_state(prov)
        if state != "ok":       # "off" is kept for the one case where YOU switched it off, as on the top bar
            return f"unavailable - {describe_state(prov, state)}; local rules choose the model"
        if time.time() < self._dispatch_off_until:
            return f"paused for {fmt_wait(self._dispatch_off_until - time.time())} after errors - local rules choose the model"
        if not self.dispatcher_ready():
            return f"{prov} is at its limit right now - local rules choose the model"
        return f"on - {prov} chooses the model and thinking level" + (" and writes a brief for each task" if st.rewrite else "")

    def dispatcher_word(self) -> str:
        """'on' (the dispatcher model is choosing) | 'local' (switched on, but it can't be reached right now, so local
        rules choose) | 'off' (switched off). The short form of dispatcher_status() for top bars."""
        if not self.settings.dispatch:
            return "off"
        return "on" if self.dispatcher_ready() else "local"

    def _dispatch_failed(self, why: str) -> None:
        self._dispatch_fails += 1
        if self._dispatch_fails >= 2:
            self._dispatch_fails, self._dispatch_off_until = 0, time.time() + 120
        self.manager.emit("dispatch", f"the dispatcher couldn't help ({why[:90]}); local rules choose")

    def _ask(self, plan: Plan, cands, recent: str = "", again: bool = False):
        """Ask the dispatcher model. Returns read_reply()'s dict (plus "by"), or None - then local rules decide."""
        targets = self.dispatcher_models()
        if not targets or not cands:
            return None
        msgs = [{"role": "system", "content": system_prompt(again)},
                {"role": "user", "content": user_prompt(plan, cands, recent, plan.tried if again else ())}]

        def call(provider, slot, ctx):
            effort = None if (slot.provider, slot.model) in self.no_effort else "low"
            ctx["effort"] = effort
            r = provider.complete(slot.entry.key, slot.model, msgs, None, 700, effort=effort)
            r["via"] = f"{slot.provider}/{slot.model}"
            return r
        try:
            resp, slot = self._execute(targets, estimate_tokens(msgs, 700), call, max_wait=0)
        except AllTargetsFailed as e:
            self._dispatch_failed(str(e).splitlines()[0] if str(e) else "no answer")
            return None
        plan.consults += 1
        reply = read_reply(resp.get("content", ""), cands)
        if reply is None:
            self._dispatch_failed("its answer named no model I could use")
            return None
        self._dispatch_fails = 0
        reply["by"] = slot.model
        return reply

    def _apply(self, plan: Plan, reply: dict | None, cands, keep_brief: bool = False) -> None:
        """Put a decision into the plan: the dispatcher's reply, or (no reply) the local rules' choice."""
        if reply:
            plan.model, plan.by, plan.reason = reply["candidate"].spec, reply["by"], reply["reason"]
            plan.effort = reply["effort"] or plan.effort
            if not keep_brief and self.settings.rewrite:
                plan.brief = reply["brief"]
            return
        best = rank(cands, plan.task, plan.mode, self.rng)
        plan.model = best[0].spec if best else None
        plan.by, plan.reason = "local", "fits the task and has room" if best else ""

    def dispatch(self, task: str, mode: str = "code", images: bool = False, recent: str = "") -> Plan:
        """Decide, at the start of a task, which model takes it, how hard it thinks, and how it is briefed."""
        plan = Plan(task=task, mode=mode, images=images, effort=suggest_effort(task, mode))
        self.last_plan = plan
        pool = self.pool(mode != "chat", images)
        if not pool:                                      # chat() says why nothing can run
            return plan
        est = estimate_tokens([{"role": "user", "content": task}], 4096)
        pin = self.settings.pinned
        if pin:
            spec = (pin.partition("/")[0], pin.partition("/")[2])
            if spec in pool and self.manager.status(spec[0], spec[1], est)[0]:
                plan.model, plan.by, plan.reason = spec, "you", "the model you chose"
                self._finish(plan)
                return plan
        cands = self.candidates(pool, est)
        prev = self._previous
        if prev and prev.model and len(task.strip()) < 12 and any(c.spec == prev.model for c in cands):
            plan.model, plan.by, plan.reason = prev.model, prev.by, "short follow-up: same model as before"
            plan.effort = prev.effort or plan.effort
            self._finish(plan)
            return plan
        reply = None
        if cands and self.dispatcher_ready() and (len(cands) > 1 or self.settings.rewrite):
            reply = self._ask(plan, shortlist(cands, task, mode, rng=self.rng), recent)
        self._apply(plan, reply, cands)
        self._finish(plan)
        return plan

    def _finish(self, plan: Plan) -> None:
        if plan.model:
            self._previous = plan

    def _reassign(self, plan: Plan, pool, est: int, exclude, why: str) -> None:
        """The model the task was on can't continue: choose another (the dispatcher again, if it is up)."""
        if plan.model:
            plan.tried.append((f"{plan.model[0]}/{plan.model[1]}", why[:70] or "unavailable"))
            exclude = set(exclude) | {plan.model}
        cands = self.candidates(pool, est, exclude)
        if not cands:
            plan.model = None
            return
        reply = None
        if (not plan.quiet and plan.consults < MAX_CONSULTS and len(cands) > 1 and self.dispatcher_ready()):
            reply = self._ask(plan, shortlist(cands, plan.task, plan.mode, rng=self.rng), "", again=True)
        self._apply(plan, reply, cands, keep_brief=True)
        if not plan.quiet:
            self._finish(plan)
            if plan.model:                                 # the first choice is announced by the agent; this is a change
                self.manager.emit("dispatch", f"the task moves on: {plan.summary()}")

    # -- public calls ----------------------------------------------------------
    def chat(self, messages, tools, max_tokens=4096, plan: Plan | None = None) -> dict:
        vision = has_images(messages)
        pool = self.pool(bool(tools), vision)
        if not pool:
            pin = self.settings.pinned
            if pin and not self.settings.auto_switch:
                raise AllTargetsFailed(f"the model you chose ({pin}) can't take this request"
                                       + (" (no image support)" if vision else " (no key, disabled, or no tool support)")
                                       + " and auto-switch is off - pick another model or turn auto-switch on (F10)")
            if not self.cfg.pool:
                raise AllTargetsFailed(self.cfg.no_models_reason())
            raise AllTargetsFailed(
                "no vision-capable model is available - add one (or list it under the provider's "
                "'vision_models') to send images" if vision else "no model available for this request")
        est = estimate_tokens(messages, max_tokens)
        if plan is None:             # a one-off call (/btw, compact, ...): local choice, nothing is remembered
            plan = Plan(mode="code" if tools else "chat", images=vision, quiet=True)

        def order(exclude, errors):
            """The models to try, best first: the plan's model while it can serve, else a new choice."""
            if not (plan.model in pool and plan.model not in exclude and self.manager.status(*plan.model, est)[0]):
                self._reassign(plan, pool, est, exclude, errors[-1] if errors else "no quota left")
            first = [plan.model] if plan.model else []
            rest = [c.spec for c in rank(self.candidates(pool, est, set(exclude) | set(first)), plan.task, plan.mode, self.rng)]
            return first + rest + [t for t in pool if t not in first and t not in rest]

        def call(provider, slot, ctx):
            tgt = (slot.provider, slot.model)
            effort = None if tgt in self.no_effort else resolve_effort(self.settings.effort, plan.effort,
                                                                        self.cfg.efforts_for(*tgt))
            ctx["effort"] = effort
            r = provider.complete(slot.entry.key, slot.model, messages, tools, max_tokens, effort=effort)
            r["via"] = f"{slot.provider}/{slot.model}"
            r["effort"] = effort
            return r

        resp, slot = self._execute(pool, est, call, tools=bool(tools), soft=vision, order=order)
        plan.model = (slot.provider, slot.model)      # the task carries on with whoever answered
        return resp

    def transcribe(self, audio: bytes, provider: str, model: str, language: str | None = None) -> str:
        est = max(1, len(audio) // 32000)       # ~seconds of 16 kHz mono; tiny token cost

        def call(prov, slot, ctx):
            return {"text": prov.transcribe(slot.entry.key, slot.model, audio, language)}
        res, _ = self._execute([(provider, model)], est, call)
        return res["text"]

    def media_call(self, provider: str, tool_name: str, url: str, payload: dict) -> dict:
        def call(prov, slot, ctx):
            data, hdrs = prov.raw_post(slot.entry.key, url, payload)
            return {"data": data, "headers": hdrs}
        res, _ = self._execute([(provider, f"media:{tool_name}")], 1, call)
        return res["data"]

    # -- engine ------------------------------------------------------------------
    def _execute(self, chain, est, call, tools=False, soft=False, order=None, max_wait=None):
        """Run call(provider, slot, ctx) on the first usable slot of `order(exclude, errors)` (or of `chain`),
        handling failures until one succeeds. max_wait: seconds to wait for quota (default agent.max_wait_seconds)."""
        mgr = self.manager
        max_wait = self.cfg.agent.get("max_wait_seconds", 30) if max_wait is None else max_wait
        exclude: set = set()
        errors: list[str] = []
        waited, announced = 0.0, False
        for _ in range(300):
            if self.cancel.is_set():
                raise Cancelled()
            attempt = order(exclude, errors) if order else chain
            slot, ticket, wait = mgr.pick(attempt, est, "priority", exclude)
            if slot is None:
                if wait == INF:
                    raise AllTargetsFailed("no usable keys/models left:\n" + "\n".join(errors[-6:] or mgr.explain(chain)))
                if waited + wait > max_wait:
                    raise AllTargetsFailed(f"all quota exhausted; next slot frees in {fmt_wait(wait)} "
                                           f"(raise agent.max_wait_seconds to wait automatically)")
                if not announced:
                    mgr.emit("wait", f"all slots limited - waiting {fmt_wait(wait)} for quota")
                    announced = True
                step = min(wait + 0.05, 1.0)
                if self.cancel.wait(step):
                    raise Cancelled()
                waited += step
                continue
            provider = self.cfg.providers.get(slot.provider)
            if provider is None:            # its last key was removed in Settings while this request was queued
                mgr.release(slot, ticket, 0)
                exclude.add((slot.provider, slot.model))
                continue
            mgr.emit("call", f"{slot.provider}/{slot.model}  key {slot.entry.label}")
            ctx: dict = {}
            try:
                res = call(provider, slot, ctx)
            except ProviderError as e:
                mgr.release(slot, ticket, 0)
                errors.append(f"{slot.provider}/{slot.model}: {e}")
                self._on_error(e, slot, exclude, ctx, tools, soft)
                continue
            except BaseException:
                mgr.release(slot, ticket, 0)
                raise
            mgr.release(slot, ticket, used_tokens(res.get("usage") or {}) if isinstance(res, dict) else None)
            if isinstance(res, dict) and res.get("headers"):
                slot.apply_headers(res["headers"], time.time())
            return res, slot
        raise AllTargetsFailed("too many failed attempts:\n" + "\n".join(errors[-6:]))

    def _on_error(self, e: ProviderError, slot, exclude: set, ctx: dict, tools: bool, soft: bool) -> None:
        mgr, s, text = self.manager, e.status, str(e)
        tgt = (slot.provider, slot.model)
        where = f"{tgt[0]}/{tgt[1]} key {slot.entry.label}"
        if s == 401 or (s in (400, 403) and BAD_KEY.search(text)):
            mgr.kill_key(slot.provider, slot.entry, text)
        elif s == 402:
            mgr.hold_key(slot.provider, slot.entry, 6 * 3600, "needs credits (HTTP 402)")
            mgr.emit("limit", f"{where}: the provider wants credits for API use (402); leaving it alone for 6 h")
        elif s == 403:
            slot.cool(600, "forbidden for this model/key")
            mgr.emit("model", f"{where}: forbidden (403); skipping this slot for 10 min")
        elif TRANSIENT_GEN.search(text):
            self._soft[tgt] = self._soft.get(tgt, 0) + 1
            if self._soft[tgt] >= 2:
                self._soft[tgt] = 0
                exclude.add(tgt)
            slot.cool(1, "generation failed")
            mgr.emit("error", f"{tgt[0]}/{tgt[1]}: model produced a bad tool call; retrying")
        elif s == 400 and ctx.get("effort") and re.search(r"reasoning|effort", text, re.I):
            self.no_effort.add(tgt)
            mgr.emit("model", f"{tgt[0]}/{tgt[1]} ignores effort; retrying without it")
        elif s in (400, 404, 422) and tools and TOOLS_UNSUPPORTED.search(text) and s != 404:
            self.no_tools.add(tgt)
            exclude.add(tgt)
            mgr.emit("model", f"{tgt[0]}/{tgt[1]} does not support tools; using it for chat only")
        elif s == 413 or re.search(r"too large|context.?length|maximum context", text, re.I):
            exclude.add(tgt)
            mgr.emit("model", f"{tgt[0]}/{tgt[1]} rejected request size; trying another model")
        elif s == 429:
            shared = slot.parent is not None          # the allowance covers all of this key's models
            if DAILY.search(text):
                secs = slot.clock.next_reset(time.time()) - time.time()
                slot.cool(secs, "daily quota exhausted", shared=shared)
                mgr.emit("limit", f"{where}: daily quota used up")
            else:
                slot.cool(e.retry_after or 30, "rate limited", shared=shared)
                mgr.emit("limit", f"{where}: rate limited ({fmt_wait(e.retry_after or 30)})")
        elif s == 408 or s is None or s >= 500:
            slot.cool(e.retry_after or (5 if s == 408 else 8), text)
            mgr.emit("error", f"{tgt[0]}/{tgt[1]}: {text[:100]}")
        elif soft:   # e.g. a text-only model got an image: skip it for this request, don't disable it
            exclude.add(tgt)
            mgr.emit("model", f"{tgt[0]}/{tgt[1]} could not take this request; trying another model")
        else:        # 400 / 404 / 422 ... this model likely can't serve requests at all
            mgr.pause_model(slot.provider, slot.model, 600, text)
            exclude.add(tgt)
# Updated 2026-10-28
