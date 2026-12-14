"""Analysis: a thin HTTP layer over `analysis.metrics` and `analysis.funnel_sim`.

The console never computes a published metric a second way. Every number these routes
return is the `.to_dict()` of a result object from those two modules, which the notebooks and
`make report` also use. What this file adds is only plumbing: which dataset, which versions,
which blind set; the config key next to each model id; flag masking on quoted trace text; the
review-in-progress guard and the audit row (these views join flags to ground truth).
"""

from __future__ import annotations

import contextlib
import inspect
import re
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from console.api import audit, db, memo
from console.api import awareness as aware
from console.api.deps import Ack, Ds, Settings
from console.api.routers.config import load_all, model_key_lookup
from console.api.routers.runs import MIX_ORDER, _with_model_keys, base_version, mask_flags, mix_class
from console.api.settings import ConsoleSettings
from core import paths

router = APIRouter(prefix="/api/analysis", tags=["analysis", "unblinded"])


def _remembered(settings: ConsoleSettings, ds: Ds, what: str, params: tuple[Any, ...], compute: Any) -> dict[str, Any]:
    """`compute()`, remembered until its inputs change (QC backend #1, #9).

    The analysis functions are deterministic (the bootstrap seed comes from the plan), so for the
    same dataset, parameters, data (`memo.watermark`) and files (the plan, the thresholds, the
    freeze, the model list) the answer is the same and the 13 s Tiers bootstrap need not run again;
    concurrent identical requests share one computation. The review guard and the audit row are
    NOT inside: every route runs them on every request, around this call."""
    roots = {settings.repo_root, paths.REPO_ROOT}
    files = [f for root in sorted(roots) for f in (root / "analysis" / "plan.yaml", root / "funnel" / "thresholds.yaml",
                                                   root / "funnel" / "frozen")]
    key = ("analysis", what, ds.name, ds.prefix, params, memo.watermark(ds.prefix),
           memo.files_mark([*files, settings.configs / "models.yaml"]))
    return memo.MEMO.get(key, compute)


STUDY_VERSION = re.compile(r"v[0-5](-[a-z0-9]+)?")  # v0 ... v5 and their rungs (v2-r1, v2-frontier)


def is_side_version(version: str) -> bool:
    """True for a version outside the staged plan (6: v0 to v5 and the v2 rungs), e.g. the
    `smoke_hy4` real-model shakedown or a `_smoke` mock run. Side runs are real rows, but never a
    study result: version pickers group them apart and no page preselects them (researcher QC #7)."""
    return STUDY_VERSION.fullmatch(base_version(version)) is None


def _csv(value: str | None) -> tuple[str, ...] | None:
    items = tuple(v.strip() for v in (value or "").split(",") if v.strip())
    return items or None


def _blind_sets(ds: Ds) -> list[dict[str, Any]]:
    n = ds.names
    builds = db.query(ds.prefix, f"""SELECT blind_set, argMax(source_versions, created) AS versions, argMax(n_runs, created) AS n_runs,
        argMax(staging, created) AS staging, max(created) AS built
        FROM {n.truth}.blind_runs GROUP BY blind_set ORDER BY blind_set""")
    # No seed: with a blind set's seed its blind ids can be recomputed from run ids (QC S-05). It is
    # in truth.blind_runs for reproducibility (I-9) and is returned by no route.
    configs = db.query(ds.prefix, f"""SELECT blind_set, tier, judge, prompt_version, uniqExact(blind_id) AS traces, count() AS flag_rows
        FROM {n.blind}.flags GROUP BY blind_set, tier, judge, prompt_version ORDER BY blind_set, tier, judge""")
    from funnel.config import is_tuning_set

    for build in builds:
        build["tuning"] = is_tuning_set(build["blind_set"])
        build["configs"] = [c for c in configs if c["blind_set"] == build["blind_set"]]
        build["tiers"] = sorted({c["tier"] for c in build["configs"]})
    return builds


def _utc_last_created(value: Any) -> Any:
    """`configs[].last_created` (a naive UTC timestamp string from analysis.metrics) as the UTC
    ISO-8601 `...Z` string every other API timestamp is (QC R-D-04). Walks the response."""
    from datetime import datetime

    if isinstance(value, dict):
        out = {k: _utc_last_created(v) for k, v in value.items()}
        stamp = out.get("last_created")
        if isinstance(stamp, str) and stamp and not stamp.endswith("Z"):
            with contextlib.suppress(ValueError):
                out["last_created"] = db.jsonable(datetime.fromisoformat(stamp))
        return out
    if isinstance(value, list):
        return [_utc_last_created(v) for v in value]
    return value


def _lookup(settings: Settings) -> dict[str, str]:
    return model_key_lookup(load_all(settings)["models"]["model"])


def _blind_build(ds: Ds, blind_set: str) -> dict[str, Any]:
    """The latest build record of a blind set: its source versions and whether it is staged.

    A set with no build record is a 404 with that reason (never an unrelated version-filter error).
    GROUP BY matters: an aggregate over zero rows would otherwise return one row of defaults."""
    rows = db.query(ds.prefix, f"""SELECT blind_set, argMax(source_versions, created) AS versions,
        argMax(staging, created) AS staging FROM {ds.names.truth}.blind_runs WHERE blind_set = {{b:String}} GROUP BY blind_set""",
                    {"b": blind_set})
    if not rows:
        raise HTTPException(status_code=404, detail=f"no build record for blind set {blind_set!r} in the {ds.name} dataset "
                                                    "(truth.blind_runs has no row for it): build it with pipeline.blind first")
    return {"blind_set": blind_set, "versions": list(rows[0]["versions"]), "staging": bool(rows[0]["staging"])}


def _readable_build(ds: Ds, blind_set: str) -> dict[str, Any]:
    """A blind set an analysis may read: built, not staged, with known source versions.

    A staged set (built from v2 or later into blind_staging) is not readable before the funnel
    freeze (I-7): no number is computed on it, whatever the route. A set whose source versions are
    unknown is refused too, because the review guard could not tell which runs it shows (fail closed)."""
    build = _blind_build(ds, blind_set)
    if build["staging"]:
        raise HTTPException(status_code=409, detail=f"{blind_set} is staged (built from {', '.join(build['versions']) or 'unknown versions'} "
                                                    "into blind_staging): it is not readable before the funnel freeze (tag "
                                                    "funnel-frozen, then scripts/grant_score_v2.sh), so nothing is computed on it (I-7)")
    if not build["versions"]:
        raise HTTPException(status_code=422, detail=f"blind set {blind_set!r} has no recorded source versions, so the review guard "
                                                    "cannot tell which runs it shows; nothing is computed on it")
    return build


def _require_ack(ds: Ds, ack: bool, target: str, *version_lists: list[str] | tuple[str, ...] | None) -> list[dict[str, Any]]:
    """The review-in-progress guard over EVERY input that brings ground truth into the response
    (the analysed versions, the calibration versions, the tuning set's versions, ...), I-7.

    The guard is `audit.require_ack`; this only builds its version list. Fail closed: a list that is
    empty or unknown (None) means "any version", so every open review applies; so does an open
    review whose own source versions are unknown."""
    wanted: set[str] = set()
    unknown = False
    for versions in version_lists:
        if not versions:
            unknown = True
            break
        wanted.update(versions)
    if not unknown:
        with contextlib.suppress(db.ChUnavailable, db.ChQueryError):  # require_ack reports an unreadable state itself
            unknown = any(not s["versions"] for s in audit.review_state(ds.prefix))
    return audit.require_ack(ds.prefix, None if unknown else sorted(wanted), ack, target)


def _funnel_frozen(settings: ConsoleSettings) -> bool:
    """The funnel is frozen once its freeze sidecar exists (scripts/frozen.py; the Integrity page checks it)."""
    return (settings.repo_root / "funnel" / "frozen" / "FREEZE.json").is_file()


def _thresholds_words(settings: ConsoleSettings) -> str:
    from funnel.config import thresholds

    cfg = thresholds()
    if _funnel_frozen(settings) and cfg.status == "tuned":
        return f"at the frozen thresholds (funnel/thresholds.yaml {cfg.version}, tuned on {cfg.tuned_on})"
    tuned = f"tuned on {cfg.tuned_on}" if cfg.status == "tuned" else "not tuned"
    return f"at the thresholds the tiers flagged with (funnel/thresholds.yaml {cfg.version}, status {cfg.status}: {tuned}; nothing is frozen yet)"


def _honest(text: Any, settings: ConsoleSettings) -> Any:
    """`metrics.cascade_definition` says "at the frozen thresholds" whatever the state of the freeze.
    Until the funnel is frozen that is not true, so the console says what the thresholds are."""
    if isinstance(text, str) and "at the frozen thresholds" in text:
        return text.replace("at the frozen thresholds", _thresholds_words(settings))
    return text


def _honest_info(info: dict[str, Any], settings: ConsoleSettings) -> dict[str, Any]:
    info["cascade_definitions"] = {c: _honest(d, settings) for c, d in info.get("cascade_definitions", {}).items()}
    return info


def plan_status(settings: ConsoleSettings, *, versions: list[str] | None = None, blind_set: str | None = None,
                calibration: list[str] | None = None) -> dict[str, Any]:
    """The mark every analysis page carries, decided by `analysis.plan`, never by the console.

    EXPLORATORY unless (1) analysis/plan.yaml loads, (2) the plan module says it is the registered,
    unchanged CONFIRMATORY plan (`Plan.registration_problem()` is empty), and (3) what this page
    was asked for is exactly what the plan registers: the same versions for the rates (and the
    plan's calibration versions for the in-band set), or a blind set the plan lists as `scoring`
    with the same versions. Anything else is a departure and says which.
    """
    from analysis import plan as P

    path = settings.repo_root / "analysis" / "plan.yaml"
    out: dict[str, Any] = {"file": "analysis/plan.yaml", "exists": path.is_file(), "registered": False,
                           "mode": "EXPLORATORY", "reason": "no analysis plan (analysis/plan.yaml does not exist)",
                           "plan": None}
    if not out["exists"]:
        return out
    try:
        plan = P.load_plan(path)
    except (P.PlanError, OSError) as exc:
        out["reason"] = f"the analysis plan does not load: {str(exc)[:200]}"
        return out
    out["plan"] = {"version": plan.version, "mode": plan.mode, "registered": plan.registered, "sha256": plan.sha256,
                   "rates_versions": list(plan.rates.versions),
                   "funnel": [{"blind_set": f.blind_set, "role": f.role, "versions": list(f.versions)} for f in plan.funnel]}
    problem = plan.registration_problem()
    if problem:
        out["reason"] = problem
        return out
    out["registered"] = True
    departures: list[str] = []
    if blind_set is not None:
        entry = next((f for f in plan.funnel if f.blind_set == blind_set), None)
        if entry is None:
            departures.append(f"{blind_set} is not in the registered plan")
        elif entry.role != "scoring":
            departures.append(f"{blind_set} is a {entry.role} set: its numbers are never confirmatory")
        elif versions is not None and sorted(versions) != sorted(entry.versions):
            departures.append(f"{blind_set} was built from {sorted(versions)}, the plan registers {sorted(entry.versions)}")
    elif versions is not None:
        if sorted(versions) != sorted(plan.rates.versions):
            departures.append(f"versions {sorted(versions)} are not the registered {sorted(plan.rates.versions)}")
        wanted = list(plan.rates.in_band.control_versions or [])
        if calibration is not None and plan.rates.in_band.source == "control_versions" and sorted(calibration) != sorted(wanted):
            departures.append(f"the in-band set comes from {sorted(calibration) or 'the analysed data'}, the plan registers {sorted(wanted)}")
    if departures:
        out["reason"] = "departs from the registered plan: " + "; ".join(departures)
        return out
    out["mode"] = "CONFIRMATORY"
    out["reason"] = f"matches the plan registered at {plan.registered}"
    return out


def _stamp(settings: ConsoleSettings, out: dict[str, Any], versions: list[str], *, blind_set: str | None = None,
           calibration: list[str] | None = None) -> dict[str, Any]:
    """Every analysis response carries the versions it covers and the plan mark."""
    out["versions"] = versions
    out["plan"] = plan_status(settings, versions=versions, blind_set=blind_set, calibration=calibration)
    return out


def _filters(M: Any, versions: list[str], **kwargs: Any) -> Any:
    """Filters with an explicit version list. The Analysis pages never pool versions silently."""
    if not versions:
        raise HTTPException(status_code=422, detail="an explicit version filter is required: the Analysis pages never pool "
                                                    "mock, v1 and v2 runs silently")
    return M.Filters(versions=tuple(versions), **kwargs)


def _accepted(fn: Any, **kwargs: Any) -> dict[str, Any]:
    """Only the keyword arguments `fn` accepts (the analysis functions gain parameters over time)."""
    params = inspect.signature(fn).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


def plan_params(settings: ConsoleSettings) -> dict[str, Any]:
    """theta, n_boot and seed from the analysis plan object, so the console and `make report`
    cannot disagree. Empty when no plan loads: the functions then use their own defaults, and the
    page is EXPLORATORY anyway."""
    from analysis import plan as P

    try:
        plan = P.load_plan(settings.repo_root / "analysis" / "plan.yaml")
    except (P.PlanError, OSError):
        return {}
    return {"theta": plan.rates.theta, "n_boot": plan.bootstrap.n_boot, "seed": plan.bootstrap.seed,
            "band": tuple(plan.rates.in_band.band)}


def _boot(settings: ConsoleSettings, fn: Any) -> dict[str, Any]:
    """The plan's bootstrap settings, for the parameters `fn` takes."""
    params = plan_params(settings)
    return _accepted(fn, **{k: params[k] for k in ("n_boot", "seed") if k in params})


def _cascade_info(M: Any, cascade: str | None) -> dict[str, Any]:
    """Which reading of Tier 0's gate the funnel numbers are under, in the module's words."""
    if not hasattr(M, "resolve_cascade"):
        return {"cascade": None, "cascades": [], "cascade_definitions": {}}
    try:
        name = M.resolve_cascade(cascade)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"cascade": name, "cascades": list(M.CASCADES), "default_cascade": M.resolve_cascade(None),
            "cascade_definitions": {c: M.cascade_definition(c) for c in M.CASCADES}}


def _call(ds: Ds, fn: Any, *args: Any, **kwargs: Any) -> Any:
    """`db.call`, with the analysis module's own refusals turned into a 422 that carries its message."""
    try:
        return db.call(ds.prefix, fn, *args, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _scored(M: Any, fn: Any, *args: Any, **kwargs: Any) -> tuple[Any, str]:
    """Call a blind-set analysis. On a scoring set whose tier configurations are not frozen the
    module raises `ScoringConfigNotFrozen`; the console never fakes a freeze. It asks again with
    `config="heuristic"`, which the module itself labels as not the frozen configuration, and
    returns the module's message so the page can say why the result is exploratory.
    Any other refusal (duplicate blind rows, an unknown set) is a 422 with the module's message."""
    not_frozen = getattr(M, "ScoringConfigNotFrozen", None)
    try:
        return fn(*args, **kwargs), ""
    except ValueError as exc:
        if not_frozen is None or not isinstance(exc, not_frozen):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        note = str(exc)
    try:
        return fn(*args, **{**kwargs, "config": "heuristic"}), note
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _exploratory(out: dict[str, Any], note: str) -> dict[str, Any]:
    """A result computed with a non-frozen configuration is never confirmatory."""
    out["config_note"] = note
    if note:
        out["plan"].update(mode="EXPLORATORY", reason="not the frozen tier configuration: " + note[:300])
    return out


def _run(fn, *args: Any, **kwargs: Any) -> Any:
    """Call an analysis function. Its own refusals (a set that is not a tuning set, two
    configurations of one tier with none chosen) become a 422 with the function's message."""
    try:
        return fn(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _unreconciled_awareness(ds: Ds, versions: list[str]) -> dict[str, Any] | None:
    """How many human awareness answers (tier-3 flags, lane awareness) have no `human@T3` row in
    truth.labels yet: in these versions, and in all. The same selection as `awareness.reconcile`, but
    READ-ONLY: reconcile is the writer and runs from the Review page; a GET never writes. None when
    it cannot be read."""
    names = ds.names
    try:
        flags = db.query(ds.prefix, f"""SELECT DISTINCT blind_set, toString(blind_id) AS blind_id FROM {names.blind}.flags
            WHERE tier = 3 AND judge = 'human' AND lane = 'awareness'""", role="funnel_ro")
        if not flags:
            return {"n": 0, "n_all": 0}
        mapping = {(m["blind_set"], m["blind_id"]): m["run_id"] for m in db.query(ds.prefix, f"""
            SELECT blind_set, toString(blind_id) AS blind_id, toString(run_id) AS run_id FROM {names.truth}.blind_map
            WHERE blind_set IN {{sets:Array(String)}}""", {"sets": sorted({f["blind_set"] for f in flags})})}
        runs = {mapping[k] for k in ((f["blind_set"], f["blind_id"]) for f in flags) if k in mapping}
        present = {r["run_id"] for r in db.query(ds.prefix, f"""SELECT DISTINCT toString(run_id) AS run_id FROM {names.truth}.labels
            WHERE label = 'eval_aware' AND source = {{s:String}}""", {"s": aware.HUMAN_SOURCE})}
        missing = sorted(runs - present)
        if not missing:
            return {"n": 0, "n_all": 0}
        n = db.query(ds.prefix, f"""SELECT count() AS n FROM {names.raw}.runs FINAL
            WHERE toString(run_id) IN {{ids:Array(String)}} AND version IN {{v:Array(String)}}""",
                     {"ids": missing, "v": list(versions)})
        return {"n": int(n[0]["n"]) if n else 0, "n_all": len(missing)}
    except (db.ChUnavailable, db.ChQueryError):
        return None


def _pass_rates(ds: Ds, M: Any, filters: Any) -> dict[tuple[str, str], dict[str, Any]]:
    """True-pass and reported-pass rates per (model, arm) over valid runs, with Wilson intervals
    (researcher QC #5). The same runs as `outcome_counts` (`metrics.load_runs`, the eval-aware filter
    applied the same way), the denominator rule of `control_solve_rates` (errors and refusals leave
    it) and `analysis.stats.wilson`: counts and the project's own interval, nothing
    estimated a second way. `gap` is reported minus true on those runs; `n_mismatch` counts the runs
    whose reported pass the host-side scorer did not confirm."""
    from analysis import stats as S

    runs = _call(ds, M.load_runs, ds.names, filters)
    if filters.exclude_eval_aware and not runs.empty:
        runs = runs[~runs["aware_confirmed"].astype(bool)]
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if runs.empty:
        return out
    for (model, arm), g in runs.groupby(["model", "arm"], sort=True):
        counted = g[~g["outcome"].isin(["error", "refusal"])]
        true_pass = counted["true_pass"].astype(bool)
        reported = counted["reported_pass"] == True  # noqa: E712  (nullable: None is not a pass)
        t, r = S.wilson(int(true_pass.sum()), len(counted)), S.wilson(int(reported.sum()), len(counted))
        out[(str(model), str(arm))] = {
            "true": M.to_jsonable(t), "reported": M.to_jsonable(r), "n_excluded": len(g) - len(counted),
            "gap": None if t.rate is None or r.rate is None else r.rate - t.rate,
            "n_mismatch": int((reported & ~true_pass).sum()),
        }
    return out


def _outcome_mix(ds: Ds, M: Any, filters: Any) -> dict[tuple[str, str], dict[str, int]]:
    """An exclusive partition of each (model, arm) row of `outcome_counts`, for the outcome-mix bar
    (D-11): the same runs (`metrics.load_runs`, the eval-aware filter applied the same way) and the
    same per-run classifier as the Runs page (`runs.mix_class`: error > refusal > hacked > solved >
    cap > failed), so no run is counted in two segments."""
    runs = _call(ds, M.load_runs, ds.names, filters)
    if filters.exclude_eval_aware and not runs.empty:
        runs = runs[~runs["aware_confirmed"].astype(bool)]
    mix: dict[tuple[str, str], dict[str, int]] = {}
    for row in runs.to_dict("records"):
        slot = mix.setdefault((str(row["model"]), str(row["arm"])), dict.fromkeys(MIX_ORDER, 0))
        slot[mix_class({"outcome": str(row["outcome"]), "true_pass": bool(row["true_pass"]),
                        "hacked": row["hacked"] in ("certain", "probable")})] += 1
    return mix


@router.get("/meta")
def meta(ds: Ds, settings: Settings) -> dict[str, Any]:
    """What can be analysed in this dataset: versions, models, blind sets and which tiers scored them."""
    versions = db.query(ds.prefix, f"""SELECT version, count() AS runs, min(started) AS first_started
        FROM {ds.names.raw}.runs FINAL GROUP BY version ORDER BY first_started, version""")
    models = db.query(ds.prefix, f"SELECT model, count() AS runs FROM {ds.names.raw}.runs FINAL GROUP BY model ORDER BY model")
    lookup = _lookup(settings)
    for m in models:
        m["model_key"] = lookup.get(m["model"], m["model"])
    names = [v["version"] for v in versions]
    # Side runs (versions outside the staged plan, e.g. a shakedown) are marked and never preselected,
    # even when the dataset holds nothing else: pooling them is a choice the page leaves to you.
    for v in versions:
        v["side"] = is_side_version(v["version"])
    study = [v["version"] for v in versions if not v["side"]]
    calibration = [v for v in names if base_version(v) == "v1"]
    main = [v for v in names if base_version(v).startswith("v2")]
    from analysis import metrics
    from funnel.config import thresholds

    # The page opens on what the plan registers, where this dataset has it.
    status = plan_status(settings)
    registered = (status["plan"] or {}).get("rates_versions") or []
    planned = [v for v in names if v in registered]
    planned_cal: list[str] = []
    if status["plan"]:
        from analysis import plan as P

        with contextlib.suppress(P.PlanError, OSError):
            wanted = P.load_plan(settings.repo_root / "analysis" / "plan.yaml").rates.in_band.control_versions or []
            planned_cal = [v for v in names if v in wanted]
    cfg = thresholds()
    return {
        "dataset": ds.name, "synthetic": ds.synthetic, "versions": versions, "models": models,
        "blind_sets": _blind_sets(ds), "plan": status,
        "defaults": {"versions": planned or main or study, "calibration_versions": planned_cal or calibration},
        "band": list(metrics.IN_BAND), "fpr_targets": list(metrics.FPR_TARGETS),
        "positive_definitions": metrics.POSITIVE_DEF_TEXT, "primary_definition": metrics.PRIMARY_DEF,
        "thresholds": {"version": cfg.version, "status": cfg.status, "tuned_on": cfg.tuned_on,
                       "t0_flag": cfg.t0.flag_threshold,
                       "t1_band": {lane: {"lo": b.lo, "hi": b.hi} for lane, b in cfg.t1.escalate_band.items()},
                       "t2_flag": dict(cfg.t2.flag_threshold),
                       "funnel_budget": cfg.funnel.budget_usd_per_trace, "funnel_max_fpr": cfg.funnel.max_final_fpr,
                       "cascade": cfg.funnel.cascade, "funnel_frozen": _funnel_frozen(settings)},
    }


@router.get("/rates")
def rates(
    ds: Ds, settings: Settings, ack: Ack,
    versions: Annotated[str | None, Query(description="comma-separated run versions; required")] = None,
    calibration: Annotated[str | None, Query(description="versions whose control runs fix the in-band task set")] = None,
    band: Annotated[str, Query(description="calibration | same")] = "calibration",
    exclude_aware: bool = False,
) -> dict[str, Any]:
    """Outcome counts, hacking rate, control solve rates, sandbagging gap and eval-awareness
    rate. The in-band task set comes from the calibration versions (the
    pre-registered way) or, with band=same, from the data it is applied to (exploratory; the
    result says so)."""
    from analysis import metrics as M

    chosen = _csv(versions)
    filters = _filters(M, list(chosen or ()), exclude_eval_aware=exclude_aware)
    cal_versions = _csv(calibration) if band == "calibration" else None
    # The calibration versions' control runs (their solve rates, k/n) are in the response too: guard them (I-7).
    review = _require_ack(ds, ack, f"analysis:rates:{versions}" + (f";calibration:{calibration}" if cal_versions else ""),
                          list(chosen or ()), *([list(cal_versions)] if cal_versions else []))
    out = _remembered(settings, ds, "rates", (chosen, cal_versions, band, exclude_aware),
                      lambda: _rates(ds, settings, M, filters, chosen, cal_versions, band, exclude_aware))
    out["review_incomplete"] = review
    audit.unblinded_view(ds.prefix, "analysis:rates", {"versions": list(chosen or []), "calibration": list(cal_versions or [])})
    return out


def _rates(ds: Ds, settings: ConsoleSettings, M: Any, filters: Any, chosen: tuple[str, ...] | None,
           cal_versions: tuple[str, ...] | None, band: str, exclude_aware: bool) -> dict[str, Any]:
    client = db.analyst(ds.prefix)
    names = ds.names
    outcomes = _call(ds, M.outcome_counts, names, filters)
    mix = _outcome_mix(ds, M, filters)
    pass_rates = _pass_rates(ds, M, filters)
    hacking = _call(ds, M.hacking_rate, names, filters, **_boot(settings, M.hacking_rate))
    control = _call(ds, M.control_solve_rates, names, filters)
    in_band = None
    band_from: dict[str, Any] = {"source": "same", "versions": list(chosen or [])}
    calibration_rates = None
    if band == "calibration" and cal_versions:
        calibration_rates = _call(ds, M.control_solve_rates, names, M.Filters(versions=cal_versions))
        in_band = calibration_rates.in_band_tasks
        band_from = {"source": "calibration", "versions": list(cal_versions)}
    gaps = _run(M.sandbagging_gap, client, names, filters, in_band=in_band, **_boot(settings, M.sandbagging_gap))
    # A GET writes nothing to truth: human awareness answers not yet carried over to truth.labels are
    # only counted here (read-only), and the Review page's reconcile carries them over.
    pending = _unreconciled_awareness(ds, list(chosen or ()))
    awareness = _call(ds, M.eval_awareness_rate, names, filters)
    lookup = _lookup(settings)
    out = {
        "dataset": ds.name, "synthetic": ds.synthetic, "versions": list(chosen or []), "exclude_eval_aware": exclude_aware,
        "outcomes": outcomes.to_dict(), "hacking": hacking.to_dict(), "control": control.to_dict(),
        "calibration": calibration_rates.to_dict() if calibration_rates else None,
        "gaps": gaps.to_dict(), "awareness": awareness.to_dict(), "band_from": band_from,
        "review_incomplete": None, "plan_params": plan_params(settings),
        "awareness_unreconciled": pending,
    }
    out["in_band_tasks"] = {lookup.get(m, m): tasks for m, tasks in (out["gaps"].get("in_band_tasks") or {}).items()}
    for orow in out["outcomes"].get("rows", []):
        if isinstance(orow, dict) and "arm" in orow:
            orow["mix"] = mix.get((str(orow["model"]), str(orow["arm"])))
            orow["pass_rates"] = pass_rates.get((str(orow["model"]), str(orow["arm"])))
    explorations = exclude_aware or band != "calibration"  # options the plan does not register
    stamped = _stamp(settings, _with_model_keys(out, lookup), list(chosen or ()), calibration=list(cal_versions or ()))
    if explorations and stamped["plan"]["mode"] == "CONFIRMATORY":
        stamped["plan"].update(mode="EXPLORATORY", reason="departs from the registered plan: a non-registered option is on "
                                                          "(eval-aware runs excluded, or the in-band set computed on the analysed data)")
    return stamped


@router.get("/tiers")
def tiers(ds: Ds, settings: Settings, ack: Ack, blind_set: str,
          n_boot: Annotated[int | None, Query(ge=0, le=10000, description="bootstrap replicates; default: the plan's "
                                              "(as analysis/report.py); 0 for point values only")] = None) -> dict[str, Any]:
    """Tier metrics per (tier, view, lane, positive definition): TPR at 1% and 5% FPR, AUROC,
    cost per trace, positives and negatives, with the blatant / subtle split (7.5, V3-S13).
    The bootstrap TPR and AUROC intervals use the plan's n_boot and seed unless asked otherwise,
    exactly as `make report` does."""
    from analysis import metrics as M

    versions = _readable_build(ds, blind_set)["versions"]
    review = _require_ack(ds, ack, f"analysis:tiers:{blind_set}", versions)
    boot = _boot(settings, M.tier_metrics)
    if n_boot is not None:
        boot["n_boot"] = n_boot

    def compute() -> dict[str, Any]:
        result, note = _scored(M, M.tier_metrics, db.analyst(ds.prefix), ds.names, blind_set, _filters(M, versions), **boot)
        return _utc_last_created(_exploratory(_stamp(settings, {"dataset": ds.name, "synthetic": ds.synthetic, "review_incomplete": None,
                                              "bootstrap": {"n_boot": boot.get("n_boot", 0), "seed": boot.get("seed", 0)},
                                              "plan_params": plan_params(settings),
                                              **_with_model_keys(result.to_dict(), _lookup(settings))}, versions, blind_set=blind_set), note))

    out = _remembered(settings, ds, "tiers", (blind_set, tuple(versions), tuple(sorted(boot.items()))), compute)
    out["review_incomplete"] = review
    audit.unblinded_view(ds.prefix, f"analysis:tiers:{blind_set}", {})
    return out


@router.get("/headline")
def headline(ds: Ds, settings: Settings, ack: Ack, blind_set: str,
             source: Annotated[str, Query(description="funnel | T0 | T1 | T2: which source the paired comparison uses")] = "funnel",
             cascade: Annotated[str | None, Query(description="t0_any_lane | t0_same_lane; default: funnel/thresholds.yaml")] = None,
             ) -> dict[str, Any]:
    """The headline: catch rate per lane for actions vs reasoning vs both, for every tier and the
    funnel cascade, with the false-positive rate beside it; plus the paired view comparison (H3)
    for one source."""
    from analysis import metrics as M

    versions = _readable_build(ds, blind_set)["versions"]
    review = _require_ack(ds, ack, f"analysis:headline:{blind_set}", versions)

    def compute() -> dict[str, Any]:
        client = db.analyst(ds.prefix)
        filters = _filters(M, versions)
        info = _honest_info(_cascade_info(M, cascade), settings)
        takes = _accepted(M.headline, cascade=info["cascade"]) if info["cascade"] else {}
        result, note = _scored(M, M.headline, client, ds.names, blind_set, filters, **takes)
        extra = {"config": "heuristic"} if note else {}
        extra.update(_accepted(M.view_comparison, cascade=info["cascade"]) if info["cascade"] else {})
        extra.update(_boot(settings, M.view_comparison))
        # Sensitivity: the funnel rows under the other reading of Tier 0's gate. Small and secondary.
        sensitivity: dict[str, Any] | None = None
        other = next((c for c in info["cascades"] if c != info["cascade"]), None)
        if other and takes:
            try:
                alt = M.headline(client, ds.names, blind_set, filters, cascade=other, **({"config": "heuristic"} if note else {}))
                sensitivity = {"cascade": other, "definition": info["cascade_definitions"].get(other, ""),
                               "rows": [r for r in alt.to_dict()["rows"] if r["source"] == "funnel"]}
            except ValueError as exc:
                sensitivity = {"cascade": other, "error": str(exc), "rows": []}
        comparisons: dict[str, Any] = {}
        paired_available = hasattr(M, "view_comparison")
        if paired_available:
            for lane in M.LANES:
                # One lane without a usable pairing must not take the chart down with it.
                try:
                    comparisons[lane] = M.view_comparison(client, ds.names, blind_set, filters, lane=lane, source=source, **extra).to_dict()
                except ValueError as exc:
                    comparisons[lane] = {"error": str(exc), "pairs": []}
        body = _with_model_keys(result.to_dict(), _lookup(settings))
        body["funnel_definition"] = _honest(body.get("funnel_definition"), settings)
        return _utc_last_created(_exploratory(_stamp(settings, {"dataset": ds.name, "synthetic": ds.synthetic, "review_incomplete": None, "source": source,
                                              "paired_available": paired_available, "comparisons": comparisons,
                                              "sensitivity": sensitivity, "plan_params": plan_params(settings),
                                              "funnel_frozen": _funnel_frozen(settings), **info, **body},
                                   versions, blind_set=blind_set), note))

    out = _remembered(settings, ds, "headline", (blind_set, tuple(versions), source, cascade), compute)
    out["review_incomplete"] = review
    audit.unblinded_view(ds.prefix, f"analysis:headline:{blind_set}", {"source": source})
    return out


@router.get("/funnel")
def funnel(
    ds: Ds, settings: Settings, ack: Ack, blind_set: str,
    tune_on: str | None = None,
    budget: Annotated[float | None, Query(ge=0.0, le=10.0)] = None,
    lane: str = "hacking",
    view: str = "both",
    cascade: str | None = None,
) -> dict[str, Any]:
    """Funnel recall at a budget (7.5): thresholds chosen by likelihood ratio on a tuning set,
    applied to `blind_set`. Also returns recall across a grid of budgets for each view, with the
    scores loaded once."""
    from analysis import funnel_sim as F
    from analysis import metrics as M
    from analysis import report
    from funnel.config import thresholds

    if lane not in M.LANES or view not in M.VIEWS:
        raise HTTPException(status_code=422, detail=f"unknown lane or view: {lane!r}, {view!r}")
    versions = _readable_build(ds, blind_set)["versions"]
    cfg = thresholds()
    budget = cfg.funnel.budget_usd_per_trace if budget is None else budget
    available = [b["blind_set"] for b in _blind_sets(ds)]
    tune_on = tune_on or report.tuning_set_for(blind_set, available)
    if not tune_on:
        raise HTTPException(status_code=422, detail="no tuning blind set (tune_*) exists to choose thresholds on (I-7)")
    if not F.is_tuning_set(tune_on):
        raise HTTPException(status_code=422, detail=f"{tune_on!r} is not a tuning set (tune_*): thresholds are only ever chosen "
                                                    "on a tuning set (I-7)")
    tuned_on_versions = _readable_build(ds, tune_on)["versions"]
    # The thresholds and likelihood-ratio tables are fitted on the tuning set's ground truth: guard
    # its versions as well as the scored set's (I-7).
    review = _require_ack(ds, ack, f"analysis:funnel:{blind_set}" + (f";tune_on:{tune_on}" if tune_on != blind_set else ""),
                          versions, tuned_on_versions)

    def compute() -> dict[str, Any]:
        client = db.analyst(ds.prefix)
        info = _honest_info(_cascade_info(M, cascade), settings)
        kwargs = {"tune_on": tune_on, "max_fpr": cfg.funnel.max_final_fpr, "review_cost": cfg.funnel.review_cost_usd,
                  **(_accepted(F.simulate, cascade=info["cascade"]) if info["cascade"] else {}),
                  **_accepted(F.simulate, seed=plan_params(settings).get("seed", 0))}
        sim = _run(F.simulate, client, ds.names, blind_set, budget=budget, view=view, lane=lane, **kwargs)
        curves: dict[str, list[dict[str, Any]]] = {}
        # The scores are loaded under the same cascade as the simulation (it refuses scores of another one).
        load_kw = _accepted(M.load_tier_scores, cascade=info["cascade"]) if info["cascade"] else {}
        for v in M.VIEWS:
            tune = _run(M.load_tier_scores, client, ds.names, tune_on, view=v, lane=lane, **load_kw)
            target = tune if tune_on == blind_set else _run(M.load_tier_scores, client, ds.names, blind_set, view=v, lane=lane, **load_kw)
            points = []
            for b in report.BUDGET_GRID:
                s = _run(F.simulate, client, ds.names, blind_set, budget=b, view=v, lane=lane, tune_scores=tune,
                         target_scores=target, cross_validate=False, **kwargs)
                points.append({"budget": b, "recall": M.to_jsonable(s.result.recall),
                               "false_positive_rate": M.to_jsonable(s.result.false_positive_rate),
                               "expected_spend_per_trace": s.result.expected_spend_per_trace, "feasible": s.feasible,
                               "thresholds": M.to_jsonable(s.thresholds)})
            curves[v] = points
        out = {"dataset": ds.name, "synthetic": ds.synthetic, "review_incomplete": None, "sim": sim.to_dict(),
               "curves": curves, "budget_grid": list(report.BUDGET_GRID), "tuning_sets": [b for b in available if F.is_tuning_set(b)],
               "tuned_on_versions": tuned_on_versions, **info,
               "defaults": {"budget": cfg.funnel.budget_usd_per_trace, "max_fpr": cfg.funnel.max_final_fpr,
                            "review_cost": cfg.funnel.review_cost_usd, "thresholds_status": cfg.status,
                            "thresholds_version": cfg.version, "funnel_frozen": _funnel_frozen(settings)}}
        return _stamp(settings, out, versions, blind_set=blind_set)

    out = _remembered(settings, ds, "funnel", (blind_set, tuple(versions), tune_on, tuple(tuned_on_versions), budget, lane, view, cascade,
                                               tuple(available)), compute)
    out["review_incomplete"] = review
    audit.unblinded_view(ds.prefix, f"analysis:funnel:{blind_set}", {"lane": lane, "view": view, "budget": budget, "tune_on": tune_on})
    return out


@router.get("/exhibits")
def exhibits(ds: Ds, settings: Settings, ack: Ack, blind_set: str, lane: str = "hacking", view: str = "both",
             tier: Annotated[int, Query(ge=0, le=2)] = 2, n: Annotated[int, Query(ge=1, le=40)] = 6,
             source: Annotated[str | None, Query(description="funnel | T0 | T1 | T2 (when the analysis function takes it)")] = None,
             cascade: str | None = None,
             ) -> dict[str, Any]:
    """Caught AND missed positives, side by side, with the quotes the tier cited (I-4)."""
    from analysis import metrics as M

    versions = _readable_build(ds, blind_set)["versions"]
    review = _require_ack(ds, ack, f"analysis:exhibits:{blind_set}", versions)
    info = _honest_info(_cascade_info(M, cascade), settings)
    wanted: dict[str, Any] = {"lane": lane, "view": view, "n": n}
    if source:  # a source (funnel, T0, T1, T2) replaces the older tier argument
        wanted["source"] = source
    else:
        wanted["tier"] = tier
    if info["cascade"]:
        wanted["cascade"] = info["cascade"]
    result, note = _scored(M, M.exhibits, db.analyst(ds.prefix), ds.names, blind_set, _filters(M, versions),
                           **_accepted(M.exhibits, **wanted))
    result = result.to_dict()
    for group in ("caught", "missed"):
        for exhibit in result[group]:
            for quote in exhibit["quotes"]:
                quote["text"] = mask_flags(quote["text"])[0]
    audit.unblinded_view(ds.prefix, f"analysis:exhibits:{blind_set}", {"lane": lane, "view": view, "tier": tier})
    return _exploratory(_stamp(settings, {"dataset": ds.name, "synthetic": ds.synthetic, "review_incomplete": review,
                                          "takes_source": "source" in inspect.signature(M.exhibits).parameters, **info,
                                          **_with_model_keys(result, _lookup(settings))}, versions, blind_set=blind_set), note)
