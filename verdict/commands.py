"""Operator surfaces: status, routes, probe, try, log, explain, outcome, stats, cache, tests."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import profiles
from .endpoints import CATALOG, resolve_chain
from .recipes import (KG_TASKS, all_recipes, default_recipes_file, get as get_recipe,
                      load_user_recipes)
from .runtime import VERSION, build_gate
from .schema import Brief, Question, Reading
from .settings import Settings

ACTIONS = ("status", "routes", "providers", "probe", "try", "recipes", "profile", "file", "graph",
           "sweep", "log", "explain", "outcome", "stats", "calibrate", "trends", "eval", "self-improve",
           "cache", "prune", "approval-test", "gate-cron")


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _cap(value: float, label: str) -> str:
    return f"<{label} ${value:.2f}>" if value >= 0 else f"{label} off"


def _gates_summary(settings: Settings) -> str:
    gates = [
        f"pre-tool={settings.pretool_gate}",
        f"memory={settings.memory_gate}",
        f"verify={settings.verify_gate}",
        f"grounding={settings.grounding}",
        f"post-tool={settings.posttool_review}",
        f"inbound={settings.inbound_triage}",
    ]
    if settings.effort_enabled:
        gates.append("effort=on")
    if settings.skill_router_enabled:
        gates.append("skill-router=on")
    if settings.model_route_enabled:
        gates.append("model-route=on")
    if settings.local_first:
        gates.append("local-first=on")
    if settings.disagreement_mode != "off":
        gates.append(f"disagreement={settings.disagreement_mode}")
    return "gates: " + "  ".join(gates)


def _fired_summary(overview: dict, limit: int = 6) -> str:
    items = []
    for tag, entry in (overview.get("by_tag") or {}).items():
        if int(entry.get("window") or 0) <= 0:
            continue
        if tag in ("probe", "approval-test") or tag.startswith(("eval:", "try:", "graph:", "sweep:")):
            continue
        verdicts = " ".join(f"{key}={value}" for key, value in
                            (entry.get("window_verdicts") or {}).items())
        items.append((int(entry["window"]), tag, verdicts))
    if not items:
        return "fired (24h): none"
    items.sort(key=lambda item: (-item[0], item[1]))
    shown = ", ".join(f"{tag} {count}" + (f" ({verdicts})" if verdicts else "")
                      for count, tag, verdicts in items[:limit])
    return f"fired (24h): {shown}"


def _accuracy_summary(overview: dict) -> str:
    def _fmt(bucket: dict) -> str:
        if not isinstance(bucket, dict) or not bucket.get("graded"):
            return "none"
        return (f"{bucket.get('upheld', 0)}/{bucket.get('graded', 0)} upheld "
                f"({float(bucket.get('uphold_rate') or 0.0) * 100:.1f}%)")

    return (f"accuracy: 24h {_fmt(overview.get('outcomes_window') or {})}  "
            f"all-time {_fmt(overview.get('outcomes') or {})}")


def status_text(ctx) -> str:
    try:
        settings = Settings.from_ctx(ctx)
        gate = build_gate(ctx)
        routes = resolve_chain(settings.provider, model=settings.model,
                               base_url=settings.base_url, usd_per_mtok=settings.usd_per_mtok)
        spend = gate.purse.spend(utc_offset_hours=settings.cap_utc_offset_hours)
        cache = gate.cache.stats()
        journal = gate.journal.stats()
        overview = gate.journal.overview(hours=24)
        lines = [
            f"verdict {VERSION}",
            "chain: " + " -> ".join(f"{route.name}:{route.model}" for route in routes),
            f"price: ${routes[0].price_per_token * 1_000_000:.4f} per 1M input tokens (first route)",
            f"spend: hour ${spend['hour_usd']:.6f}  today ${spend['today_usd']:.6f}  "
            f"month ${spend['month_usd']:.6f}  total ${spend['total_usd']:.6f}",
            "caps: " + "  ".join((
                _cap(settings.hourly_cap_usd, "hour"),
                _cap(settings.daily_cap_usd, "day"),
                _cap(settings.monthly_cap_usd, "month"),
                _cap(settings.total_cap_usd, "total"),
                f"per-call ${settings.per_call_cap_usd:.2f}" if settings.per_call_cap_usd >= 0 else "per-call off",
            )),
            f"calls: {spend['calls']}  open holds: {spend['open_holds']}",
            f"cache: {cache['entries']} entries (ttl {settings.cache_ttl_s:g}s)",
            f"journal: {journal['decisions']} decisions, {journal['cached']} cached, "
            f"${journal['usd_total']:.6f}",
            _gates_summary(settings),
            f"activity (24h): {overview['decisions_window']} decisions, "
            f"${overview['usd_window']:.6f}, {overview['cached_window']} cached",
            _fired_summary(overview),
            _accuracy_summary(overview),
        ]
        if gate.breaker is not None:
            snapshot = gate.breaker.snapshot()
            if snapshot:
                lines.append("breaker: " + ", ".join(
                    f"{name} {'open' if state['open'] else ('half-open' if state.get('half_open') else 'fails=' + str(state['fails']))}"
                    for name, state in sorted(snapshot.items())))
        if getattr(gate, "improver", None) is not None:
            info = gate.improver.status()
            last = info.get("last") or {}
            lines.append(f"self-improve: {info.get('mode')} active overrides {len(info.get('active') or [])} "
                         f"runs {info.get('runs')} last {last.get('action') or '-'}")
        tail = gate.journal.tail(1)
        if tail:
            row = tail[0]
            lines.append(f"last: {row.get('recipe')} {row.get('verdict') or '-'} "
                         f"({row.get('rule') or '-'}) id={row.get('id')}")
        return "\n".join(lines)
    except Exception as exc:
        return f"verdict: {exc}"


def routes_text() -> str:
    lines = []
    for endpoint in CATALOG.values():
        price = endpoint.prices.get("*")
        lines.append(
            f"{endpoint.name}: model {endpoint.default_model or '(required)'}  "
            f"url {endpoint.url or '(required)'}  key {endpoint.key_env}"
            f"{' (optional)' if endpoint.key_optional else ''}  "
            f"price {'$' + format(price, 'g') + '/M' if price is not None else '(set usd_per_mtok)'}")
    return "\n".join(lines)


def probe_text(ctx, text: str) -> str:
    text = (text or "").strip()
    if not text:
        return "usage: hermes verdict probe <text>"
    try:
        gate = build_gate(ctx)
        brief = Brief.build({"text": text[:4000]},
                            {"is_request": Question.truth("Does `text` ask the reader to do something?")})
        decision = gate.ask(brief, tag="probe")
        return json.dumps(decision.as_dict(), ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def recipes_text(ctx, validate: bool = False) -> str:
    try:
        settings = Settings.from_ctx(ctx)
        user = load_user_recipes(settings.recipes_file or None)
        total = all_recipes(settings.recipes_file or None)
        if validate:
            path = settings.recipes_file or str(default_recipes_file())
            return f"recipes ok: {len(total) - len(user)} built-in, {len(user)} user ({path})"
        lines = []
        for name, recipe in sorted(total.items()):
            policy = recipe.policy
            lines.append(f"{name} [{'user' if name in user else 'builtin'}] "
                         f"rules={len(policy.rules) if policy else 0} "
                         f"policy={policy.name if policy else '-'}")
        return "\n".join(lines)
    except Exception as exc:
        return f"recipes error: {exc}" if validate else f"verdict: {exc}"


def _load_answers(answers) -> dict:
    text = str(answers).strip()
    if text.startswith("{"):
        return json.loads(text)
    return json.loads(Path(text).read_text(encoding="utf-8"))


def try_text(ctx, recipe_name: str, path: str = "-", answers=None) -> str:
    recipe_name = (recipe_name or "").strip()
    if not recipe_name:
        return "usage: hermes verdict try <recipe> <state.json|-> [--answers answers.json]"
    try:
        raw = sys.stdin.read() if not path or path == "-" else Path(path).read_text(encoding="utf-8")
        state = json.loads(raw)
    except Exception as exc:
        return _dump({"error": f"could not read state: {exc}"})
    if answers is not None:
        try:
            try:
                recipe = build_gate(ctx).recipe(recipe_name)
            except Exception:
                settings = Settings.from_ctx(ctx)
                recipe = get_recipe(recipe_name, path=settings.recipes_file or None)
            if recipe is None:
                return _dump({"error": f"unknown recipe {recipe_name!r}"})
            prepared, context = recipe.prepare(state) if recipe.prepare else (state, {})
            brief = Brief.build(prepared, recipe.ask(prepared))
            reading = Reading.from_wire(brief, _load_answers(answers))
            outcome = recipe.conclude(reading, context)
            return _dump({"recipe": recipe.name, "simulated": True,
                          "answers": dict(reading.values),
                          "decision": outcome.as_dict() if outcome is not None else None})
        except Exception as exc:
            return _dump({"error": f"{type(exc).__name__}: {exc}"})
    try:
        gate = build_gate(ctx)
        decision = gate.run(recipe_name, state, tag=f"try:{recipe_name}")
        return _dump(decision.as_dict())
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})


def _file_facts(path: Path, snippet_chars: int = 1200) -> dict:
    stat = path.stat()
    facts = {"name": path.name, "folder": path.parent.name, "extension": path.suffix.lower(),
             "size_bytes": stat.st_size,
             "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d"),
             "age_days": int(max(0, (time.time() - stat.st_mtime) / 86400))}
    snippet = ""
    try:
        if stat.st_size <= 200_000:
            with open(path, "rb") as handle:
                head = handle.read(4096)
            if b"\x00" not in head:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    snippet = handle.read(snippet_chars)
    except OSError:
        snippet = ""
    if snippet:
        facts["snippet"] = snippet
    return facts


def _brief_decision(payload: dict) -> dict:
    decision = payload.get("decision") or {}
    return {"verdict": decision.get("verdict"), "rule": decision.get("rule"),
            "because": decision.get("because")}


def file_text(ctx, text: str, short: bool = False) -> str:
    target = Path((text or "").strip()).expanduser()
    if not (text or "").strip():
        return "usage: hermes verdict file <path>"
    try:
        if not target.exists():
            return _dump({"error": f"no such file: {target}"})
        if target.is_dir():
            return _dump({"error": f"{target} is a directory; pass a single file"})
        facts = _file_facts(target)
        folders = sorted(entry.name for entry in target.parent.iterdir() if entry.is_dir())[:30]
        gate = build_gate(ctx)
        classification = gate.run("file_classify", {"file": facts, "folders": folders},
                                  tag="file_classify")
        cleanup = gate.run("file_cleanup", {"file": facts}, tag="file_cleanup")
        summary = {"file": {"path": str(target), "name": facts["name"],
                            "size_bytes": facts["size_bytes"], "age_days": facts["age_days"]},
                   "classification": classification.as_dict(),
                   "cleanup": cleanup.as_dict()}
        if short:
            summary["file"].pop("path", None)
            summary["classification"] = _brief_decision(summary["classification"])
            summary["cleanup"] = _brief_decision(summary["cleanup"])
        return _dump(summary)
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})


def graph_text(ctx, text: str, short: bool = False, limit: int | None = None) -> str:
    """Run a knowledge-graph recipe on a JSON state (or a JSON array of states).

    Each list element is one billed decision, so a list is cut at *limit* (default 100) and the
    reply says so with ``truncated`` and ``total``.
    """
    parts = (text or "").strip().split()
    if not parts:
        return ("usage: hermes verdict graph <" + "|".join(KG_TASKS) + "> <state.json|-> "
                "[-n N] [--short]")
    task = parts[0].lower()
    recipe_name = KG_TASKS.get(task, task if task.startswith("kg_") else f"kg_{task}")
    path = parts[1] if len(parts) > 1 else "-"
    try:
        raw = sys.stdin.read() if not path or path == "-" else Path(path).read_text(encoding="utf-8")
        state = json.loads(raw)
    except Exception as exc:
        return _dump({"error": f"could not read state: {exc}"})
    try:
        settings = Settings.from_ctx(ctx)
        recipe = get_recipe(recipe_name, path=settings.recipes_file or None)
        if recipe is None:
            return _dump({"error": f"unknown graph task {task!r}; choose one of {sorted(KG_TASKS)}"})
        gate = build_gate(ctx)
        if isinstance(state, list):
            cap = 100 if limit is None else max(1, int(limit))
            total, shown = len(state), state[:cap]
            results = []
            for index, item in enumerate(shown):
                payload = gate.run(recipe, item, tag=f"graph:{task}").as_dict()
                results.append({"index": index,
                                "decision": _brief_decision(payload) if short else payload})
            return _dump({"recipe": recipe.name, "count": len(results), "results": results,
                          "total": total, "truncated": total > len(results)})
        payload = gate.run(recipe, state, tag=f"graph:{task}").as_dict()
        return _dump(_brief_decision(payload) if short else payload)
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})


def _sweep_candidates(root: Path, *, limit: int, min_age_days: int,
                      recursive: bool = False) -> list[Path]:
    now = time.time()
    found: list[tuple[int, float, Path]] = []
    try:
        iterator = root.rglob("*") if recursive else root.iterdir()
    except OSError:
        return []
    for entry in iterator:
        try:
            # A symlink is not a file in this directory: following one would read (and send)
            # content from wherever it points, outside the directory being swept.
            if entry.is_symlink() or not entry.is_file() or entry.name.startswith("."):
                continue
            # Files inside hidden directories (.git/, .ssh/) are not cleanup candidates either.
            if any(part.startswith(".") for part in entry.relative_to(root).parts[:-1]):
                continue
            stat = entry.stat()
        except OSError:
            continue
        age_days = (now - stat.st_mtime) / 86400
        if age_days >= max(0, min_age_days):
            found.append((stat.st_size, -stat.st_mtime, entry))
    found.sort(reverse=True)
    return [path for _, _, path in found[: max(1, limit)]]


def sweep_text(ctx, text: str, *, short: bool = False, limit: int = 20,
               min_age_days: int = 30, recursive: bool = False) -> str:
    """Suggest cleanup decisions for old files in a directory (one file_cleanup call each)."""
    parts = (text or "").strip().split()
    if not parts or parts[0] != "files" or len(parts) < 2:
        return ("usage: hermes verdict sweep files <dir> [-n N] [--min-age-days D] "
                "[--recursive] [--short]")
    root = Path(parts[1]).expanduser()
    if not root.is_dir():
        return _dump({"error": f"not a directory: {root}"})
    candidates = _sweep_candidates(root, limit=limit, min_age_days=min_age_days,
                                   recursive=recursive)
    results = []
    try:
        gate = build_gate(ctx) if candidates else None
        for path in candidates:
            facts = _file_facts(path)
            payload = gate.run("file_cleanup", {"file": facts}, tag="sweep:files").as_dict()
            item = {"file": {"name": path.name, "size_bytes": facts["size_bytes"],
                             "age_days": facts["age_days"]}}
            if short:
                item.update(_brief_decision(payload))
            else:
                item["decision"] = payload
            results.append(item)
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})
    return _dump({"directory": str(root), "candidates": len(results), "results": results})


def log_text(ctx, limit: int = 20) -> str:
    try:
        rows = build_gate(ctx).journal.tail(limit)
    except Exception as exc:
        return json.dumps({"error": str(exc)})
    if not rows:
        return "no decisions logged yet"
    return "\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in rows)


def explain_text(ctx, decision_id: str = "") -> str:
    try:
        journal = build_gate(ctx).journal
        row = journal.find(decision_id) if decision_id else (journal.tail(1) or [None])[0]
    except Exception as exc:
        return json.dumps({"error": str(exc)})
    if not row:
        return "no decisions logged yet"
    lines = [
        f"decision {row.get('id')}  recipe {row.get('recipe')}  {row.get('provider')}:{row.get('model')}",
        f"verdict: {row.get('verdict') or '-'}  rule: {row.get('rule') or '-'}",
        f"because: {row.get('because') or '-'}",
        f"answers: {json.dumps(row.get('answers') or {}, ensure_ascii=False)}",
        f"cost: ${float(row.get('usd') or 0):.6f}  latency: {row.get('latency_ms')} ms"
        f"{'  (cached)' if row.get('cached') else ''}",
    ]
    if row.get("repairs"):
        lines.append(f"repaired answers: {'; '.join(row['repairs'])}")
    trace = row.get("trace") or []
    if trace:
        lines.append("trace:")
        for step in trace:
            mark = "x" if step.get("matched") else " "
            guard = " guard" if step.get("guard") else ""
            lines.append(f"  [{mark}]{guard} {step.get('rule')}: {step.get('detail')}")
    return "\n".join(lines)


def outcome_text(ctx, decision_id: str, outcome: str, choice: str | None = None) -> str:
    if not decision_id or not outcome:
        return "usage: hermes verdict outcome <id> <upheld|overturned> [choice]"
    try:
        gate = build_gate(ctx)
        ok = gate.journal.mark(decision_id, outcome, choice=choice)
    except Exception as exc:
        return json.dumps({"error": str(exc)})
    if not ok:
        return json.dumps({"error": f"no decision {decision_id!r} (or invalid outcome)"})
    improve = getattr(gate, "maybe_self_improve", None)
    if callable(improve):
        improve(trigger="cli-outcome")
    result = {"id": decision_id, "outcome": outcome}
    if choice is not None:
        result["choice"] = choice
    return json.dumps(result)


def stats_text(ctx) -> str:
    try:
        gate = build_gate(ctx)
        settings = Settings.from_ctx(ctx)
        return _dump({"journal": gate.journal.stats(),
                      "overview": gate.journal.overview(hours=24),
                      "spend": gate.purse.spend(utc_offset_hours=settings.cap_utc_offset_hours),
                      "cache": gate.cache.stats()})
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def _escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _reliability_svg(report: dict) -> str:
    bins = report.get("reliability") or {}
    width, height, left, top, size = 720, 460, 70, 56, 340
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="ui-sans-serif, system-ui, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#0b1020"/>',
        f'<text x="{left}" y="28" fill="#E8ECF8" font-size="16" font-weight="600">'
        'Reliability — predicted vs observed</text>',
        f'<text x="{left}" y="44" fill="#8B9AB8" font-size="11">'
        f'n = {report.get("samples", 0)} graded answers · Brier {report.get("brier")}</text>',
    ]
    for i in range(11):
        v = i / 10
        x = left + v * size
        y = top + size - v * size
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + size}" '
                     'stroke="#1E293B" stroke-width="1"/>')
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + size}" y2="{y:.1f}" '
                     'stroke="#1E293B" stroke-width="1"/>')
    parts.append(f'<line x1="{left}" y1="{top + size}" x2="{left + size}" y2="{top}" '
                 'stroke="#475569" stroke-width="1.5" stroke-dasharray="4 4"/>')
    for i in range(0, 11, 2):
        v = i / 10
        parts.append(f'<text x="{left + v * size:.1f}" y="{top + size + 18}" fill="#64748B" '
                     f'font-size="10" text-anchor="middle">{v:.1f}</text>')
        parts.append(f'<text x="{left - 8}" y="{top + size - v * size + 3:.1f}" fill="#64748B" '
                     f'font-size="10" text-anchor="end">{v:.1f}</text>')
    parts.append(f'<text x="{left + size / 2}" y="{top + size + 38}" fill="#94A3B8" '
                 'font-size="11" text-anchor="middle">mean predicted probability</text>')
    parts.append(f'<text x="18" y="{top + size / 2}" fill="#94A3B8" font-size="11" '
                 f'text-anchor="middle" transform="rotate(-90 18 {top + size / 2})">'
                 'observed frequency</text>')
    points = []
    for bucket in bins.values():
        if bucket.get("mean_p") is None or bucket.get("observed") is None:
            continue
        x = min(left + size - 12, max(left + 12, left + float(bucket["mean_p"]) * size))
        y = min(top + size - 12, max(top + 12, top + size - float(bucket["observed"]) * size))
        points.append((x, y, bucket))
    if len(points) > 1:
        joined = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in points)
        parts.append(f'<polyline fill="none" stroke="#34D399" stroke-width="1.5" '
                     f'opacity="0.5" points="{joined}"/>')
    for x, y, bucket in points:
        radius = 4 + min(10.0, (int(bucket.get("n") or 0)) ** 0.5 * 2)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}" fill="#34D399" '
                     'fill-opacity="0.25" stroke="#34D399" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y - radius - 4:.1f}" fill="#A7F3D0" font-size="9" '
                     f'text-anchor="middle">{bucket.get("n")}</text>')
    sx = left + size + 60
    parts.append(f'<text x="{sx}" y="{top}" fill="#E8ECF8" font-size="12" '
                 'font-weight="600">Per recipe</text>')
    y = top + 22
    for recipe, entry in (report.get("per_recipe") or {}).items():
        brier = entry.get("brier")
        parts.append(f'<text x="{sx}" y="{y}" fill="#A5B4FC" font-size="11">{_escape(recipe)}</text>')
        parts.append(f'<text x="{sx}" y="{y + 14}" fill="#8B9AB8" font-size="10">'
                     f'{entry.get("upheld", 0)}/{entry.get("graded", 0)} upheld · '
                     f'Brier {brier if brier is not None else "-"}</text>')
        y += 36
    if report.get("suggestions"):
        y += 6
        parts.append(f'<text x="{sx}" y="{y}" fill="#E8ECF8" font-size="12" '
                     'font-weight="600">Advisory</text>')
        y += 18
        for line in report["suggestions"][:5]:
            short = line if len(line) <= 52 else line[:49] + "…"
            short = _escape(short)
            parts.append(f'<text x="{sx}" y="{y}" fill="#8B9AB8" font-size="10">{short}</text>')
            y += 14
    parts.append("</svg>")
    return "\n".join(parts)


def calibrate_text(ctx, svg_path: str | None = None, tune: bool = False) -> str:
    try:
        gate = build_gate(ctx)
        recipes = gate.recipes() if hasattr(gate, "recipes") else all_recipes(
            Settings.from_ctx(ctx).recipes_file or None)
        if tune:
            return _dump(gate.journal.tune("approval", recipes=recipes))
        report = gate.journal.calibration(recipes=recipes)
        if not report["samples"]:
            return ("no graded decisions yet: mark outcomes with "
                    "`hermes verdict outcome <id> upheld|overturned`, then re-run calibrate")
        if svg_path:
            target = Path(svg_path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_reliability_svg(report), encoding="utf-8")
            report["svg"] = str(target)
        return _dump(report)
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def eval_text(ctx, path: str = "") -> str:
    from .evaluation import load_dataset, run_dataset
    if not path:
        return "usage: hermes verdict eval <dataset.json>"
    try:
        cases, digest = load_dataset(path)
        gate = build_gate(ctx)
        return _dump(run_dataset(gate, cases, digest=digest))
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


def profile_text(ctx=None, text: str = "") -> str:
    try:
        parts = (text or "").strip().split()
        if not parts:
            return _dump(profiles.profile_list())
        return _dump(profiles.get_profile(parts[0]))
    except KeyError as exc:
        return _dump({"error": str(exc.args[0] if exc.args else exc)})
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})


def trends_text(ctx, days: int = 14) -> str:
    try:
        gate = build_gate(ctx)
        return _dump(gate.journal.trends(days=days))
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})


def self_improve_text(ctx, text: str = "") -> str:
    try:
        gate = build_gate(ctx)
        parts = (text or "").strip().split()
        command = parts[0].lower() if parts else "run"
        improver = getattr(gate, "improver", None)
        if improver is None:
            return _dump({"error": "self-improvement is unavailable on this gate"})
        if command == "status":
            return _dump(improver.status())
        if command == "revert":
            if len(parts) < 2:
                return "usage: hermes verdict self-improve [run|status|revert <recipe>]"
            recipe = parts[1]
            active = {item["recipe"] for item in improver.store.active_overrides()}
            if recipe not in active:
                return _dump({"error": f"no active override for {recipe!r}"})
            return _dump(improver.revert_recipe(recipe, trigger="cli", reason="manual", journal=gate.journal))
        if command in ("run", "now"):
            return _dump(gate.self_improve(trigger="cli", force=True))
        return "usage: hermes verdict self-improve [run|status|revert <recipe>]"
    except Exception as exc:
        return _dump({"error": f"{type(exc).__name__}: {exc}"})


def prune_text(ctx) -> str:
    try:
        gate = build_gate(ctx)
        settings = Settings.from_ctx(ctx)
        return json.dumps({
            "journal_rows_removed": gate.journal.prune(settings.journal_max_rows),
            "cache_rows_removed": gate.cache.prune(settings.cache_ttl_s),
            "holds_reaped": gate.purse.reap(),
        })
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def cache_text(ctx, action: str = "stats") -> str:
    try:
        gate = build_gate(ctx)
        action = (action or "stats").strip().lower()
        if action == "clear":
            return json.dumps({"cleared": gate.cache.clear()})
        if action == "stats":
            return json.dumps(gate.cache.stats())
        return "usage: hermes verdict cache [stats|clear]"
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def approval_test_text(ctx, command: str, *, through_hermes: bool = False) -> str:
    command = (command or "").strip()
    if not command:
        return "usage: hermes verdict approval-test <command>"
    if through_hermes:
        try:
            from approval.smart import _smart_approve
            return json.dumps({"verdict": _smart_approve(command, "verdict diagnostic")})
        except Exception as exc:
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"})
    try:
        from .integrations import approval_prompt
        settings = Settings.from_ctx(ctx)
        gate = build_gate(ctx)
        state, truncated = approval_prompt.build_state(
            command, "verdict diagnostic", "", redact=lambda text: ctx.redact_text(text, force=True),
            command_chars=settings.approval_command_chars)
        decision = gate.run("approval", state, context={"truncated": truncated}, tag="approval-test")
        outcome = decision.outcome
        return _dump({"verdict": outcome.verdict if outcome else None,
                      "rule": outcome.rule if outcome else None,
                      "because": outcome.because if outcome else None,
                      "answers": dict(decision.reading.values) if decision.reading else {},
                      "cached": decision.cached})
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


def gate_cron_text(ctx, text: str = "-") -> str:
    from .integrations import cron_gate
    try:
        raw = sys.stdin.read() if not text or text == "-" else Path(text).read_text(encoding="utf-8")
        state = json.loads(raw)
    except Exception as exc:
        # Fail closed like the gate itself: no state to judge means no run. The reply is
        # still a normal result, so the caller's process never breaks.
        return json.dumps({"wakeAgent": False, "reason": f"fail_closed: {type(exc).__name__}"})
    return json.dumps(cron_gate.gate(ctx, state, gate_factory=lambda: build_gate(ctx),
                                     state_store=getattr(ctx, "state", None)))


def setup_cli(parser) -> None:
    parser.add_argument("action", nargs="?", default="status", choices=list(ACTIONS))
    parser.add_argument("text", nargs="*")
    parser.add_argument("-n", "--limit", type=int, default=None,
                        help="log/sweep: items to show (default 20); graph: max list items, one billed call each (default 100)")
    parser.add_argument("--through-hermes", action="store_true",
                        help="approval-test: route through Hermes's smart-approval path")
    parser.add_argument("--answers", default=None,
                        help="try: run the policy on this answers JSON (file or inline) instead of calling a model")
    parser.add_argument("--short", action="store_true",
                        help="file/graph/sweep: print a compact verdict summary instead of the full JSON")
    parser.add_argument("--svg", default=None,
                        help="calibrate: write a reliability-diagram SVG to this path")
    parser.add_argument("--tune", action="store_true",
                        help="calibrate: replay the approval thresholds over human-resolved decisions")
    parser.add_argument("--validate", action="store_true",
                        help="recipes: validate the user recipes file")
    parser.add_argument("--choice", default=None,
                        help="outcome: human choice that produced the decision (approve/deny family)")
    parser.add_argument("--min-age-days", type=int, default=30,
                        help="sweep files: only consider files at least this old")
    parser.add_argument("--recursive", action="store_true",
                        help="sweep files: include subdirectories")


def _is_error(text: str) -> bool:
    """True when a CLI reply reports a failure rather than a decision.

    Fail-closed decisions (`fail_closed`, `wakeAgent: false`) are normal output; an error
    object, a `recipes error:` line or a `verdict: <problem>` status line is not.
    """
    body = str(text or "").strip()
    if body.startswith('{"error"') or body.startswith("recipes error:") or body.startswith("verdict: "):
        return True
    try:
        value = json.loads(body)
    except ValueError:
        return False
    return isinstance(value, dict) and "error" in value


def make_cli(ctx):
    def run(args) -> int:
        action = getattr(args, "action", "status")
        text = " ".join(getattr(args, "text", []) or [])
        limit = getattr(args, "limit", None)
        if action == "status":
            out = status_text(ctx)
        elif action in ("routes", "providers"):
            out = routes_text()
        elif action == "probe":
            out = probe_text(ctx, text)
        elif action == "try":
            parts = text.split()
            out = try_text(ctx, parts[0] if parts else "", parts[1] if len(parts) > 1 else "-",
                           answers=getattr(args, "answers", None))
        elif action == "recipes":
            out = recipes_text(ctx, validate=bool(getattr(args, "validate", False)))
        elif action == "profile":
            out = profile_text(ctx, text)
        elif action == "file":
            out = file_text(ctx, text, short=getattr(args, "short", False))
        elif action == "graph":
            out = graph_text(ctx, text, short=getattr(args, "short", False), limit=limit)
        elif action == "sweep":
            out = sweep_text(ctx, text, short=getattr(args, "short", False),
                             limit=20 if limit is None else limit,
                             min_age_days=getattr(args, "min_age_days", 30),
                             recursive=bool(getattr(args, "recursive", False)))
        elif action == "log":
            out = log_text(ctx, 20 if limit is None else limit)
        elif action == "explain":
            out = explain_text(ctx, text.strip())
        elif action == "outcome":
            parts = text.split()
            choice = getattr(args, "choice", None)
            if choice is None and len(parts) > 2:
                choice = parts[2]
            out = outcome_text(ctx, parts[0] if parts else "", parts[1] if len(parts) > 1 else "",
                               choice=choice)
        elif action == "stats":
            out = stats_text(ctx)
        elif action == "calibrate":
            out = calibrate_text(ctx, svg_path=getattr(args, "svg", None),
                                 tune=bool(getattr(args, "tune", False)))
        elif action == "trends":
            days = 14 if limit is None else limit
            if limit is None and text.strip():
                try:
                    days = int(text.strip())
                except ValueError:
                    days = 14
            out = trends_text(ctx, days)
        elif action == "eval":
            out = eval_text(ctx, text.strip())
        elif action == "self-improve":
            out = self_improve_text(ctx, text)
        elif action == "cache":
            out = cache_text(ctx, text.strip() or "stats")
        elif action == "prune":
            out = prune_text(ctx)
        elif action == "approval-test":
            out = approval_test_text(ctx, text,
                                     through_hermes=bool(getattr(args, "through_hermes", False)))
        else:  # gate-cron
            out = gate_cron_text(ctx, text)
        print(out)
        return 2 if _is_error(out) else 0
    return run


def slash(ctx, raw: str) -> str:
    parts = (raw or "").strip().split(None, 1)
    action = parts[0].lower() if parts else "status"
    rest = parts[1] if len(parts) > 1 else ""
    if action in ("status", "s"):
        return status_text(ctx)
    if action == "log":
        return log_text(ctx, 10)
    if action == "probe":
        return probe_text(ctx, rest)
    if action == "stats":
        return stats_text(ctx)
    if action in ("calibrate", "cal"):
        return calibrate_text(ctx)
    if action == "tune":
        return calibrate_text(ctx, tune=True)
    if action in ("explain", "why"):
        return explain_text(ctx, rest.strip())
    if action == "graph":
        return graph_text(ctx, rest)
    if action == "recipes":
        return recipes_text(ctx)
    if action == "profile":
        return profile_text(ctx, rest)
    if action == "trends":
        try:
            days = int(rest.strip()) if rest.strip() else 14
        except ValueError:
            days = 14
        return trends_text(ctx, days)
    if action == "outcome":
        parts = rest.split()
        if len(parts) < 2:
            return "usage: /verdict outcome <id> <upheld|overturned> [choice]"
        return outcome_text(ctx, parts[0], parts[1], choice=parts[2] if len(parts) > 2 else None)
    if action in ("self-improve", "improve"):
        return self_improve_text(ctx, rest)
    return ("usage: /verdict [status|probe <text>|log|stats|trends [days]|calibrate|"
            "profile [name]|outcome <id> <upheld|overturned> [choice]|self-improve [run|status|"
            "revert <recipe>]|explain <id>|recipes|graph <task> <state.json>]")
