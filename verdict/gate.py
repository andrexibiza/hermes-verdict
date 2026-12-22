"""Gate: the single path from a brief to a recorded decision.

Order of operations: redact state, size-check, resolve the route chain, answer from the
decision cache when allowed, otherwise walk the routes with a budget hold, circuit breaker
and failover; then run the recipe's policy, record the decision in the journal and cache
the raw answers.

Redaction is a boundary, not a best effort: if the redactor fails the call is refused rather
than sending the original state. Every reserved budget hold is released on any failure, and
a route whose per-route limits reject the brief is recorded and skipped instead of aborting
the chain.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from .breaker import Breaker
from .cache import DecisionCache
from .endpoints import resolve_chain
from .errors import (BudgetError, ReadingError, RouteError, SpecError, TransportError,
                     UnsupportedBrief)
from .journal import Journal
from .purse import Purse
from .recipes import Recipe, all_recipes, get as get_recipe
from .schema import Brief, Question, Reading
from .settings import Settings
from .transport import Response
from . import routing
from . import wire as wire_module


class Transport(Protocol):
    def post(self, url: str, payload: bytes, headers: Mapping[str, str]) -> Response: ...


logger = logging.getLogger(__name__)
USER_AGENT = "hermes-verdict"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def redact_state(state: Any, redact: Callable[[str], str]) -> Any:
    """Apply *redact* to every string in a state (keys, values, list items) before it leaves the machine."""
    if isinstance(state, str):
        return redact(state)
    if isinstance(state, dict):
        return {(redact(key) if isinstance(key, str) else key): redact_state(value, redact)
                for key, value in state.items()}
    if isinstance(state, (list, tuple)):
        return [redact_state(value, redact) for value in state]
    return state


def redact_questions(questions: Mapping[str, Question], redact: Callable[[str], str]) -> dict:
    """Redact question instructions and option descriptions: agent-authored calls can interpolate
    text into them just as they do into state.

    Score options are plain level labels, not (key, description) pairs; unpacking them as
    pairs raises on every recipe with a `score` question (approval's harm, tool_gate's
    severity) and made the live redactor refuse every such call.
    """
    out = {}
    for qid, question in questions.items():
        if question.kind == "score":
            options = tuple(redact(text) if isinstance(text, str) else text
                            for text in question.options)
        else:
            options = tuple((key, redact(text) if isinstance(text, str) else text)
                            for key, text in question.options)
        out[qid] = Question(question.kind, redact(question.prompt), options)
    return out


def _usage_tokens(value, default: int) -> int:
    """Parse a provider usage token count, falling back to *default* on bad data."""
    if isinstance(value, bool) or value is None:
        return default
    try:
        tokens = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return tokens if tokens >= 0 else default


@dataclass(frozen=True)
class Decision:
    recipe: str
    reading: Reading | None
    outcome: Any | None
    route: str
    model: str
    usd: float
    latency_ms: int
    cached: bool
    decision_id: str = ""
    attempts: tuple = ()
    dry_run: bool = False
    est_usd: float = 0.0
    est_tokens: int = 0
    tokens_in: int = 0
    tokens_out: int = 0

    def as_dict(self) -> dict:
        if self.dry_run:
            return {"dry_run": True, "provider": self.route, "model": self.model,
                    "est_tokens": self.est_tokens, "est_usd": self.est_usd}
        out: dict[str, Any] = {
            "recipe": self.recipe, "provider": self.route, "model": self.model,
            "usd": self.usd, "latency_ms": self.latency_ms, "cached": self.cached,
            "id": self.decision_id,
        }
        if self.reading is not None:
            out["answers"] = dict(self.reading.values)
        if self.outcome is not None:
            out["decision"] = self.outcome.as_dict()
        if self.attempts:
            out["attempts"] = [dict(attempt) for attempt in self.attempts]
        return out


class Gate:
    def __init__(self, settings: Settings, *, transport: Transport, purse: Purse,
                 cache: DecisionCache, journal: Journal, breaker: Breaker | None = None,
                 get_secret: Callable[[str], str] | None = None,
                 redact: Callable[[str], str] | None = None, version: str = "0.8.9",
                 payload_path: str | os.PathLike | None = None,
                 now: Callable[[], float] = time.time, improver: Any = None):
        self.settings = settings
        self.transport = transport
        self.purse = purse
        self.cache = cache
        self.journal = journal
        self.breaker = breaker
        self._get_secret = get_secret or (lambda _name: "")
        self._redact = redact
        self.version = version
        self.payload_path = payload_path
        self._now = now
        self.improver = improver

    # -- public -----------------------------------------------------------
    def base_recipes(self, path: str | os.PathLike | None = None) -> dict[str, Recipe]:
        found_path = path if path is not None else (self.settings.recipes_file or None)
        return all_recipes(found_path)

    def recipes(self, path: str | os.PathLike | None = None) -> dict[str, Recipe]:
        found = self.base_recipes(path)
        return self.improver.effective_recipes(found) if self.improver is not None else found

    def recipe(self, name: str, path: str | os.PathLike | None = None) -> Recipe | None:
        found_path = path if path is not None else (self.settings.recipes_file or None)
        found = get_recipe(name, path=found_path)
        if found is None:
            return None
        return self.improver.effective_recipe(found) if self.improver is not None else found

    def self_improve(self, *, trigger: str = "manual", force: bool = False) -> dict | None:
        if self.improver is None:
            return {"action": "unavailable", "note": "no self-improvement store on this gate"}
        return self.improver.run(self.journal, self.base_recipes(), trigger=trigger, force=force)

    def maybe_self_improve(self, *, trigger: str = "auto") -> dict | None:
        """Run the loop after an outcome; failures are logged, never raised into the flow."""
        if self.improver is None:
            return None
        try:
            return self.self_improve(trigger=trigger, force=False)
        except Exception as exc:
            logger.warning("verdict self-improve failed (%s: %s)", type(exc).__name__, exc)
            return None

    def ask(self, brief: Brief, *, tag: str = "", dry_run: bool = False,
            use_cache: bool = True, model: str = "") -> Decision:
        return self._execute(brief, recipe=None, context={}, tag=tag, dry_run=dry_run,
                             use_cache=use_cache, model=model)

    def run(self, recipe: Recipe | str, state: Any, *, tag: str = "", context: Mapping | None = None,
            dry_run: bool = False, use_cache: bool = True, model: str = "") -> Decision:
        if isinstance(recipe, str):
            found = self.recipe(recipe)
            if found is None:
                raise SpecError(f"unknown recipe {recipe!r}")
            chosen = found
        elif self.improver is not None:
            chosen = self.improver.effective_recipe(recipe)
        else:
            chosen = recipe
        prepared, auto = chosen.prepare(state) if chosen.prepare else (state, {})
        merged = {**auto, **dict(context or {})}
        brief = Brief.build(prepared, chosen.ask(prepared))
        return self._execute(brief, recipe=chosen, context=merged, tag=tag or chosen.name,
                             dry_run=dry_run, use_cache=use_cache, model=model)

    # -- internals --------------------------------------------------------
    def _caps(self, tag: str = "") -> dict:
        """Every enabled cap for a call with *tag*.

        ``tag_caps`` adds ``<window>:<tag>`` caps for one kind of call. ``approval_reserve_usd``
        keeps a slice of the daily cap for approvals: other tags see the daily cap reduced by
        the reserve, so a runaway sweep or custom recipe cannot starve the approval reviewer
        (which would fail closed into human noise).
        """
        s = self.settings
        caps = {"per_call": s.per_call_cap_usd, "hourly": s.hourly_cap_usd,
                "daily": s.daily_cap_usd, "monthly": s.monthly_cap_usd, "total": s.total_cap_usd}
        reserve = max(0.0, float(s.approval_reserve_usd))
        if tag != "approval" and reserve > 0 and caps["daily"] >= 0:
            caps["daily"] = max(0.0, caps["daily"] - reserve)
        for cap_tag, limit in (s.tag_caps or {}).items():
            if str(cap_tag).strip():
                caps[f"daily:{str(cap_tag).strip()}"] = float(limit)
        return caps

    def _secret(self, name: str) -> str:
        try:
            return (self._get_secret(name) or "").strip()
        except Exception:
            return ""

    def _route_usable(self, brief: Brief, route) -> bool:
        """Whether *route* could actually answer this brief right now."""
        if self.breaker is not None and self.breaker.is_open(route.name):
            return False
        if not self._secret(route.key_env) and not route.key_optional:
            return False
        try:
            body = self._wire_bytes(brief, route.model, route.wire)
            self._check_limits(brief, route, len(body))
        except (SpecError, UnsupportedBrief):
            return False
        return True

    def _redacted(self, brief: Brief) -> Brief:
        if self._redact is None:
            return brief
        try:
            state = redact_state(brief.state, self._redact)
            questions = redact_questions(brief.questions, self._redact)
        except Exception as exc:
            # Fail closed: an unredacted state must never leave the machine.
            raise SpecError(f"redaction failed, refusing to send the state: {exc}") from None
        if state == brief.state and questions == brief.questions:
            return brief
        return Brief.build(state, questions)

    def _cache_key(self, brief: Brief, recipe: Recipe | None, routes) -> str:
        # The cache holds the model's raw answers, which depend on the brief and on which
        # route (name, model, URL) answered it — not on the policy context (the policy is
        # re-run on every hit) or on the price (a pricing change is not a different answer).
        blob = json.dumps({
            "v": self.version,
            "recipe": recipe.name if recipe else "manual",
            "brief": brief.fingerprint(),
            "routes": [[route.name, route.model, route.url] for route in routes],
        }, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _wire_bytes(self, brief: Brief, model: str, wire: str = "systemone") -> bytes:
        return wire_module.encode(brief, model, wire)

    def _check_limits(self, brief: Brief, route, body_bytes: int) -> None:
        limits = route.limits
        if limits is None:
            return
        if limits.max_questions is not None and len(brief.items) > limits.max_questions:
            raise UnsupportedBrief(
                f"{route.name}/{route.model} takes at most {limits.max_questions} questions per request")
        if limits.max_body is not None and body_bytes > limits.max_body:
            raise UnsupportedBrief(
                f"{route.name}/{route.model} takes request bodies up to {limits.max_body} bytes")
        for qid, question in brief.items:
            if question.kind not in limits.kinds:
                raise UnsupportedBrief(
                    f"question {qid!r}: type {question.kind!r} is not supported by {route.name}/{route.model}")

    def _record(self, *, recipe: str, tag: str, reading: Reading, outcome, route: str,
                model: str, usd: float, latency_ms: int, cached: bool, state_chars: int,
                attempts: tuple, context: Mapping, state_hash: str) -> str:
        return self.journal.record({
            "recipe": recipe, "tag": tag,
            "verdict": outcome.verdict if outcome is not None else "",
            "rule": outcome.rule if outcome is not None else "",
            "because": outcome.because if outcome is not None else "",
            "trace": [dict(step) for step in outcome.trace] if outcome is not None else [],
            "answers": dict(reading.values),
            "repairs": list(reading.repairs),
            "context": dict(context),
            "state_hash": state_hash,
            "provider": route, "model": model, "usd": round(usd, 8),
            "latency_ms": int(latency_ms), "cached": cached, "state_chars": state_chars,
            "attempts": [dict(attempt) for attempt in attempts],
        })

    def _write_payload(self, row: dict) -> None:
        if not self.payload_path:
            return
        try:
            path = os.fspath(self.payload_path)
            line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError as exc:
            logger.debug("verdict: could not write payload log: %s", exc)

    @staticmethod
    def state_hash(state: Any) -> str:
        """A non-reversible key for the redacted state, so a later human response can find
        the decision without the journal ever storing the state itself."""
        blob = json.dumps(state, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]

    def _pay_for_unreadable(self, hold, *, route, recipe: str, tokens: int, elapsed_ms: int, tag: str) -> None:
        """Settle a hold for a 200 response the gate could not read: the provider may bill it."""
        usd = max(1, int(tokens)) * route.price_per_token
        try:
            self.purse.settle(hold, provider=route.name, model=route.model, recipe=recipe,
                              usd=usd, tokens_in=max(1, int(tokens)), tokens_out=0,
                              latency_ms=int(elapsed_ms), now=self._now(), tag=tag)
        except Exception as exc:  # the ledger must never mask the provider error
            logger.debug("verdict: could not settle unreadable response hold %s: %s", hold, exc)

    def _disagreement_active(self, recipe_name: str) -> bool:
        return routing.disagreement_enabled(self.settings, recipe_name)

    def _secondary_reading(self, brief: Brief, routes, primary_route, attempts: list[dict], *,
                           recipe_name: str, tag: str,
                           attempted_routes: set[tuple[str, str]] | None = None) -> dict:
        """Ask another route the same brief, trying candidates until one answers.

        A route is identified by ``(provider, model)`` so a single-key chain with two models
        can still cross-check itself. Failed candidates are recorded in ``attempts`` and the
        next candidate is tried before giving up.
        """
        settings = self.settings
        used: set[tuple[str, str]] = set(attempted_routes or ())
        used.add((primary_route.name, primary_route.model))
        for attempt in attempts:
            if attempt.get("route") and attempt.get("model"):
                used.add((str(attempt["route"]), str(attempt["model"])))
        candidates = [route for route in routes
                      if (route.name, route.model) not in used
                      and not (self.breaker is not None and self.breaker.is_open(route.name))]
        if not candidates:
            return {"reading": None, "route": None, "usd": 0.0, "latency_ms": 0,
                    "attempts": [], "error": {"outcome": "no_second_route"}}
        if routing.is_preferred(primary_route):
            paid = [route for route in candidates if not routing.is_preferred(route)]
            if paid:
                candidates = paid + [route for route in candidates if routing.is_preferred(route)]
        failures: list[dict] = []
        spent = 0.0
        for route in candidates:
            identity = {"route": route.name, "model": route.model}
            try:
                body = self._wire_bytes(brief, route.model, route.wire)
                self._check_limits(brief, route, len(body))
            except (SpecError, UnsupportedBrief) as exc:
                failures.append({**identity, "outcome": "unsupported", "detail": str(exc)})
                continue
            tokens = max(1, len(body) // 4)
            estimate = tokens * route.price_per_token
            key = self._secret(route.key_env)
            if not key and not route.key_optional:
                failures.append({**identity, "outcome": "missing_key", "reason": route.key_env})
                continue
            try:
                hold = self.purse.reserve(estimate, caps=self._caps(tag),
                                          utc_offset_hours=settings.cap_utc_offset_hours,
                                          now=self._now(), tag=tag)
            except BudgetError as exc:
                failures.append({**identity, "outcome": "budget", "detail": str(exc)})
                continue
            settled = False
            billed_tokens = tokens
            try:
                headers = {"Content-Type": "application/json", "Accept": "application/json",
                           "User-Agent": f"{USER_AGENT}/{self.version}"}
                if key:
                    headers["Authorization"] = f"Bearer {key}"
                try:
                    response = self.transport.post(route.url, body, headers)
                except TransportError as exc:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    failures.append({**identity, "outcome": "network_error", "detail": str(exc)})
                    continue
                if response.status != 200:
                    if self.breaker is not None and (response.status >= 500 or response.status in (401, 403, 429)):
                        self.breaker.fail(route.name)
                    failures.append({**identity, "outcome": "http_error",
                                     "status": response.status})
                    continue
                if len(response.body) > MAX_RESPONSE_BYTES:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    failures.append({**identity, "outcome": "oversized_response"})
                    continue
                try:
                    data = json.loads(response.body)
                except ValueError:
                    data = None
                if isinstance(data, Mapping) and isinstance(data.get("usage"), Mapping):
                    billed_tokens = _usage_tokens(data["usage"].get("input_tokens") or billed_tokens,
                                                  billed_tokens)
                try:
                    answers = wire_module.decode(brief, route.wire, data) if data is not None else None
                except (ReadingError, SpecError) as exc:
                    answers = None
                    decode_error = str(exc)
                else:
                    decode_error = ""
                if answers is None:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    error_usd = billed_tokens * route.price_per_token
                    spent += error_usd
                    self._pay_for_unreadable(hold, route=route, recipe=recipe_name,
                                             tokens=billed_tokens,
                                             elapsed_ms=response.elapsed_ms, tag=tag)
                    settled = True
                    failures.append({**identity, "outcome": "malformed_response",
                                     "detail": decode_error or "response has no answers object",
                                     "billed_usd": round(error_usd, 12)})
                    continue
                try:
                    reading = Reading.from_wire(brief, answers)
                except ReadingError as exc:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    error_usd = billed_tokens * route.price_per_token
                    spent += error_usd
                    self._pay_for_unreadable(hold, route=route, recipe=recipe_name,
                                             tokens=billed_tokens,
                                             elapsed_ms=response.elapsed_ms, tag=tag)
                    settled = True
                    failures.append({**identity, "outcome": "malformed_answers",
                                     "detail": str(exc),
                                     "billed_usd": round(error_usd, 12)})
                    continue
                usage = data.get("usage") if isinstance(data, Mapping) else None
                if not isinstance(usage, Mapping):
                    usage = {}
                tokens_in = _usage_tokens(usage.get("input_tokens") or tokens, tokens)
                tokens_out = _usage_tokens(usage.get("output_tokens") or 0, 0)
                usd = tokens_in * route.price_per_token
                model_used = str((data.get("model") if isinstance(data, Mapping) else None) or route.model)
                latency = int(response.elapsed_ms)
                self.purse.settle(hold, provider=route.name, model=model_used, recipe=recipe_name,
                                  usd=usd, tokens_in=tokens_in, tokens_out=tokens_out,
                                  latency_ms=latency, now=self._now(), tag=tag)
                settled = True
                if self.breaker is not None:
                    self.breaker.success(route.name)
                return {"reading": reading, "route": route, "usd": spent + usd,
                        "latency_ms": latency, "tokens_in": tokens_in,
                        "tokens_out": tokens_out, "attempts": failures, "error": None}
            finally:
                if not settled:
                    try:
                        self.purse.release(hold)
                    except Exception as exc:
                        logger.debug("verdict: could not release secondary hold %s: %s", hold, exc)
        return {"reading": None, "route": None, "usd": spent, "latency_ms": 0,
                "attempts": failures,
                "error": failures[-1] if failures else {"outcome": "no_second_route"}}

    def _check_disagreement(self, brief: Brief, route, routes, attempts: list[dict],
                            reading: Reading, outcome, recipe: Recipe | None, recipe_name: str,
                            context: Mapping, *,
                            tag: str,
                            attempted_routes: set[tuple[str, str]] | None = None) -> tuple[Any, float, list[dict]]:
        if outcome is None or not self._disagreement_active(recipe_name):
            return outcome, 0.0, []
        mode = self.settings.disagreement_mode
        secondary = self._secondary_reading(brief, routes, route, attempts,
                                            recipe_name=recipe_name, tag=tag,
                                            attempted_routes=attempted_routes)
        spent = float(secondary.get("usd") or 0.0)
        if secondary.get("reading") is None:
            failures = [dict(item) for item in (secondary.get("attempts") or ())]
            cause = secondary.get("error") or {"outcome": "no_second_route"}
            reason = str(cause.get("detail") or cause.get("reason") or cause.get("status")
                         or cause.get("outcome") or "unavailable")
            detail = {key: value for key, value in cause.items()
                      if key not in ("outcome", "route", "model")}
            detail["outcome"] = "disagreement_unavailable"
            detail["cause"] = cause.get("outcome") or "no_second_route"
            if cause.get("route"):
                detail["route"] = cause["route"]
            if cause.get("model"):
                detail["model"] = cause["model"]
            if failures:
                detail["failed_attempts"] = len(failures)
            if mode == "enforce":
                outcome = routing.disagreement_unavailable_outcome(
                    recipe_name, outcome.verdict, reason)
            return outcome, spent, failures + [detail]
        second_route = secondary["route"]
        second_reading = secondary["reading"]
        second_outcome = recipe.conclude(second_reading, context) if recipe is not None else None
        second_verdict = second_outcome.verdict if second_outcome is not None else ""
        primary_verdict = outcome.verdict
        failed = [dict(item) for item in (secondary.get("attempts") or ())]
        detail = {"route": second_route.name, "model": second_route.model,
                  "outcome": "agree", "verdict": second_verdict,
                  "usd": round(spent, 8), "latency_ms": int(secondary.get("latency_ms") or 0)}
        if second_verdict != primary_verdict:
            detail["outcome"] = "disagreement"
            detail["primary"] = primary_verdict
            if mode == "enforce":
                outcome = routing.disagreement_outcome(
                    recipe_name, primary_verdict, second_verdict, route.name, second_route.name)
        return outcome, spent, failed + [detail]

    def _execute(self, brief: Brief, *, recipe: Recipe | None, context: Mapping, tag: str,
                 dry_run: bool, use_cache: bool, model: str) -> Decision:
        settings = self.settings
        brief = self._redacted(brief)
        try:
            state_chars = len(json.dumps(brief.state, ensure_ascii=False))
        except (TypeError, ValueError):
            raise SpecError("state must be JSON-serializable") from None
        if state_chars > settings.max_state_chars:
            raise UnsupportedBrief(
                f"state is {state_chars} characters; max_state_chars is {settings.max_state_chars}")
        state_hash = self.state_hash(brief.state)
        routes = routing.order_routes(
            resolve_chain(settings.provider, model=model or settings.model,
                          base_url=settings.base_url, usd_per_mtok=settings.usd_per_mtok),
            local_first=settings.local_first)
        recipe_name = recipe.name if recipe is not None else "manual"
        disagreement_active = self._disagreement_active(recipe_name)
        kinds = {qid: question.kind for qid, question in brief.items}

        if dry_run:
            route = routes[0]
            body = self._wire_bytes(brief, route.model, route.wire)
            self._check_limits(brief, route, len(body))
            tokens = max(1, len(body) // 4)
            return Decision(recipe=recipe_name, reading=None, outcome=None, route=route.name,
                            model=route.model, usd=0.0, latency_ms=0, cached=False, dry_run=True,
                            est_tokens=tokens, est_usd=round(tokens * route.price_per_token, 8))

        ttl = settings.cache_ttl_s
        cache_key = self._cache_key(brief, recipe, routes)
        cache_enabled = use_cache and ttl > 0 and not disagreement_active
        if cache_enabled:
            hit = self.cache.get(cache_key, ttl, now=self._now())
            if hit and isinstance(hit.get("answers"), Mapping):
                try:
                    reading = Reading.from_wire(brief, hit["answers"])
                except ReadingError:
                    reading = None
                if reading is not None:
                    outcome = recipe.conclude(reading, context) if recipe is not None else None
                    route_name = str(hit.get("route") or routes[0].name)
                    model_used = str(hit.get("model") or routes[0].model)
                    decision_id = self._record(
                        recipe=recipe_name, tag=tag, reading=reading, outcome=outcome,
                        route=route_name, model=model_used, usd=0.0, latency_ms=0, cached=True,
                        state_chars=state_chars, attempts=(), context=context, state_hash=state_hash)
                    return Decision(recipe=recipe_name, reading=reading, outcome=outcome,
                                    route=route_name, model=model_used, usd=0.0, latency_ms=0,
                                    cached=True, decision_id=decision_id)

        attempts: list[dict] = []
        tried_routes: set[tuple[str, str]] = set()
        preferred_fallback: dict | None = None
        last_error: TransportError | None = None
        spent_extra = 0.0
        for index, route in enumerate(routes):
            tried_routes.add((route.name, route.model))
            if self.breaker is not None and self.breaker.is_open(route.name):
                attempts.append({"route": route.name, "outcome": "skipped", "reason": "breaker open"})
                continue
            body = self._wire_bytes(brief, route.model, route.wire)
            try:
                self._check_limits(brief, route, len(body))
            except UnsupportedBrief as exc:
                # A route that cannot take this brief is skipped, not fatal to the chain.
                attempts.append({"route": route.name, "outcome": "unsupported", "detail": str(exc)})
                last_error = TransportError(str(exc), retryable=False)
                continue
            tokens = max(1, len(body) // 4)
            estimate = tokens * route.price_per_token
            key = self._secret(route.key_env)
            if not key and not route.key_optional:
                # Checked before the budget hold: an unconfigured route must not touch the
                # spend ledger at all.
                attempts.append({"route": route.name, "outcome": "missing_key", "reason": route.key_env})
                last_error = TransportError(f"{route.name}: no {route.key_env} credential", retryable=False)
                continue
            hold = self.purse.reserve(estimate, caps=self._caps(tag),
                                      utc_offset_hours=settings.cap_utc_offset_hours,
                                      now=self._now(), tag=tag)
            settled = False
            billed_tokens = 0  # input tokens a 200 response consumed, by usage or by request size
            try:
                headers = {"Content-Type": "application/json", "Accept": "application/json",
                           "User-Agent": f"{USER_AGENT}/{self.version}"}
                if key:
                    headers["Authorization"] = f"Bearer {key}"
                try:
                    response = self.transport.post(route.url, body, headers)
                except TransportError as exc:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    attempts.append({"route": route.name, "outcome": "network_error", "detail": str(exc)})
                    last_error = exc
                    continue
                if response.status != 200:
                    if self.breaker is not None and (response.status >= 500 or response.status in (401, 403, 429)):
                        self.breaker.fail(route.name)
                    snippet = response.body[:300].decode("utf-8", "replace")
                    if 300 <= response.status < 400:
                        message = f"{route.name}: redirect HTTP {response.status} refused"
                    else:
                        message = f"{route.name}: HTTP {response.status}: {snippet}"
                    last_error = TransportError(message, status=response.status, retryable=False)
                    attempts.append({"route": route.name, "outcome": "http_error", "status": response.status})
                    continue
                if len(response.body) > MAX_RESPONSE_BYTES:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    attempts.append({"route": route.name, "outcome": "oversized_response"})
                    last_error = TransportError(f"{route.name}: response larger than 8 MiB", retryable=False)
                    continue
                # The provider answered 200: it may bill for this even if we cannot read it.
                billed_tokens = tokens
                try:
                    data = json.loads(response.body)
                except ValueError:
                    data = None
                if isinstance(data, Mapping) and isinstance(data.get("usage"), Mapping):
                    billed_tokens = _usage_tokens(
                        data["usage"].get("input_tokens") or billed_tokens, billed_tokens)
                try:
                    answers = wire_module.decode(brief, route.wire, data) if data is not None else None
                except (ReadingError, SpecError) as exc:
                    answers = None
                    decode_error = str(exc)
                else:
                    decode_error = ""
                if answers is None:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    attempt = {"route": route.name, "outcome": "malformed_response",
                               "billed_usd": round(billed_tokens * route.price_per_token, 12)}
                    if decode_error:
                        attempt["detail"] = decode_error
                    attempts.append(attempt)
                    last_error = TransportError(
                        f"{route.name}: {decode_error or 'response has no answers object'}",
                        retryable=False)
                    self._pay_for_unreadable(hold, route=route, recipe=recipe_name, tokens=billed_tokens,
                                             elapsed_ms=response.elapsed_ms, tag=tag)
                    settled = True
                    continue
                try:
                    reading = Reading.from_wire(brief, answers)
                except ReadingError as exc:
                    if self.breaker is not None:
                        self.breaker.fail(route.name)
                    attempts.append({"route": route.name, "outcome": "malformed_answers", "detail": str(exc),
                                     "billed_usd": round(billed_tokens * route.price_per_token, 12)})
                    last_error = TransportError(f"{route.name}: {exc}", retryable=False)
                    self._pay_for_unreadable(hold, route=route, recipe=recipe_name, tokens=billed_tokens,
                                             elapsed_ms=response.elapsed_ms, tag=tag)
                    settled = True
                    continue

                usage = data.get("usage") if isinstance(data, Mapping) and isinstance(data.get("usage"), Mapping) else {}
                tokens_in = _usage_tokens(usage.get("input_tokens") or tokens, tokens)
                tokens_out = _usage_tokens(usage.get("output_tokens") or 0, 0)
                usd = tokens_in * route.price_per_token
                model_used = str((data.get("model") if isinstance(data, Mapping) else None) or route.model)
                latency = int(response.elapsed_ms)
                self.purse.settle(hold, provider=route.name, model=model_used, recipe=recipe_name,
                                  usd=usd, tokens_in=tokens_in, tokens_out=tokens_out,
                                  latency_ms=latency, now=self._now(), tag=tag)
                settled = True
                if self.breaker is not None:
                    self.breaker.success(route.name)
                has_alternative = any(self._route_usable(brief, other)
                                      for other in routes[index + 1:])
                fallback_reason = routing.local_fallback_reason(
                    route, reading, latency, settings,
                    has_alternative=has_alternative, kinds=kinds)
                if fallback_reason is not None:
                    detail = {"route": route.name, "model": route.model,
                              "outcome": fallback_reason,
                              "usd": round(usd, 8), "latency_ms": latency}
                    if fallback_reason == "low_confidence":
                        detail["confidence"] = round(routing.reading_confidence(reading, kinds), 4)
                        detail["minimum"] = settings.local_first_min_confidence
                    else:
                        detail["maximum_ms"] = settings.local_first_max_latency_ms
                    attempts.append(detail)
                    spent_extra += usd
                    preferred_fallback = {"route": route, "reading": reading,
                                          "model_used": model_used, "latency": latency,
                                          "tokens_in": tokens_in, "tokens_out": tokens_out,
                                          "usd": usd}
                    continue
                outcome = recipe.conclude(reading, context) if recipe is not None else None
                if disagreement_active:
                    outcome, extra_spent, extra_attempts = self._check_disagreement(
                        brief, route, routes, attempts, reading, outcome, recipe, recipe_name,
                        context, tag=tag, attempted_routes=tried_routes)
                    spent_extra += extra_spent
                    attempts.extend(extra_attempts)
                total_usd = usd + spent_extra
                if cache_enabled:
                    try:
                        self.cache.put(cache_key, {"answers": reading.raw, "route": route.name,
                                                   "model": model_used}, now=self._now())
                    except Exception as exc:
                        logger.debug("verdict: cache write skipped: %s", exc)
                    try:
                        # Keep the cache bounded without a background job.
                        self.cache.prune(ttl, now=self._now())
                    except Exception as exc:
                        logger.debug("verdict: cache prune skipped: %s", exc)
                decision_id = self._record(recipe=recipe_name, tag=tag, reading=reading,
                                           outcome=outcome, route=route.name, model=model_used,
                                           usd=total_usd, latency_ms=latency, cached=False,
                                           state_chars=state_chars, attempts=tuple(attempts),
                                           context=context, state_hash=state_hash)
                self._write_payload({"recipe": recipe_name, "tag": tag, "state": brief.state,
                                     "questions": brief.wire()["questions"], "answers": reading.raw,
                                     "provider": route.name, "model": model_used,
                                     "usd": round(total_usd, 8)})
                return Decision(recipe=recipe_name, reading=reading, outcome=outcome,
                                route=route.name, model=model_used, usd=round(total_usd, 8),
                                latency_ms=latency, cached=False, decision_id=decision_id,
                                attempts=tuple(attempts), tokens_in=tokens_in, tokens_out=tokens_out)
            finally:
                if not settled:
                    try:
                        self.purse.release(hold)
                    except Exception as exc:  # a failed release must not mask the real error
                        logger.debug("verdict: could not release hold %s: %s", hold, exc)

        if preferred_fallback is not None:
            fb = preferred_fallback
            route = fb["route"]
            reading = fb["reading"]
            outcome = recipe.conclude(reading, context) if recipe is not None else None
            if disagreement_active:
                outcome, extra_spent, extra_attempts = self._check_disagreement(
                    brief, route, routes, attempts, reading, outcome, recipe, recipe_name,
                    context, tag=tag, attempted_routes=tried_routes)
                spent_extra += extra_spent
                attempts.extend(extra_attempts)
            total_usd = spent_extra
            decision_id = self._record(
                recipe=recipe_name, tag=tag, reading=reading, outcome=outcome,
                route=route.name, model=fb["model_used"], usd=total_usd,
                latency_ms=fb["latency"], cached=False, state_chars=state_chars,
                attempts=tuple(attempts), context=context, state_hash=state_hash)
            self._write_payload({"recipe": recipe_name, "tag": tag, "state": brief.state,
                                 "questions": brief.wire()["questions"], "answers": reading.raw,
                                 "provider": route.name, "model": fb["model_used"],
                                 "usd": round(total_usd, 8)})
            return Decision(recipe=recipe_name, reading=reading, outcome=outcome,
                            route=route.name, model=fb["model_used"],
                            usd=round(total_usd, 8), latency_ms=fb["latency"],
                            cached=False, decision_id=decision_id, attempts=tuple(attempts),
                            tokens_in=fb["tokens_in"], tokens_out=fb["tokens_out"])

        detail = str(last_error) if last_error is not None else "no route answered"
        raise RouteError(f"all routes failed: {detail}", attempts=tuple(attempts))
