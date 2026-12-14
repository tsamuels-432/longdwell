/* Runs: plans (run sets) and the planned grid, the cell matrix, the run list, and one run in full.
   Everything on this page is unblinded (arm, model, labels); opening it is recorded in
   ops.audit_log by the API. Page shows the UNBLINDED notice from the registry's `unblinded` flag. */

import { Fragment, type KeyboardEvent, lazy, useEffect, useLayoutEffect, useRef, useState } from "react";
import { MarkKey, OutcomeBar, RunStrip } from "../charts";
import { PropChart, type PropRow, clusteredInterval, leadInterval } from "../charts/analysis";
import { useData, useProject } from "../lib/api";
import { fmtCost, fmtDuration, fmtInt, fmtPct, fmtUsd } from "../lib/format";
import type { PlanStatus } from "../lib/analysis-types";
import { Link, href, navigate, setParams, useDataset, useLoc, useVersion } from "../lib/router";
import type { Config, Matrix, MatrixCell, RunList, RunRow, RunSet, Status, VersionRow } from "../lib/types";
import { About, ArmTag, Button, Empty, ErrorState, Facts, Hash, LabelTag, Loading, Note, OutcomeText, Page, PassFail, Query, Section, Select, StatusMark, type TabDef, Time } from "../ui/basics";
import { type Column, DataTable } from "../ui/DataTable";
import { NoRuns, pickVersion } from "./shared";
import { type Batch, evalName, matchBatches } from "../lib/batchName";
import { BatchName, type BatchNames, QueueGlossary, QueueHelp, useBatches } from "../lib/batches";

const RunDetail = lazy(() => import("./RunDetail"));


/** The plan mark: until a registered analysis plan exists, every rate is exploratory. */
function PlanMark({ plan }: { plan: PlanStatus | undefined }) {
  const confirmatory = Boolean(plan?.registered) && plan?.mode === "CONFIRMATORY";
  const reason = plan?.reason ?? "no plan status was returned, so the rate is exploratory";
  return (
    <div className={`plan-mark${confirmatory ? " is-registered" : ""}`} title={reason}>
      <span className="plan-mark-word">{confirmatory ? "CONFIRMATORY" : "EXPLORATORY"}</span>
      <span className="plan-mark-why">{confirmatory || !plan ? reason : "not pre-registered"}</span>
    </div>
  );
}

const plural = (n: number | undefined, word: string) => `${n ?? 0} ${word}${n === 1 ? "" : "s"}`;

// --------------------------------------------------------------------------------------- matrix

/** One card of the strip: the short name, runs done of planned, and the one-line subtitle. */
function BatchCard({ batch, row, selected }: { batch: Batch; row: VersionRow | undefined; selected: string }) {
  if (batch.upcoming || !row) {
    return (
      <li className="version-slot version-slot--upcoming">
        <span className="version is-upcoming" title={`id ${batch.id} · not run yet`}>
          <span className="version-name">{batch.name}</span>
          <span className="version-meta">not run yet</span>
        </span>
      </li>
    );
  }
  const done = row.in_plan ?? row.runs;
  const extra = row.runs - done;
  const frac = row.planned ? Math.min(1, done / row.planned) : 1;
  return (
    <li className="version-slot">
      <button type="button" className={`version${batch.id === selected ? " is-on" : ""}`} aria-pressed={batch.id === selected} title={`id ${batch.id}`} onClick={() => setParams({ v: batch.id }, { replace: false })}>
        <span className="version-name">{batch.name}</span>
        <span className="version-count num">
          {fmtInt(done)}
          {row.planned !== null ? <span className="dim">/{fmtInt(row.planned)}</span> : null}
          {extra > 0 ? <span className="dim" title={`${extra} runs in epochs ${row.extra_epochs?.join(", ")} that the plan does not include (calibration)`}> +{fmtInt(extra)}</span> : null}
        </span>
        <span className="version-bar" aria-hidden="true">
          <i style={{ width: `${frac * 100}%` }} />
        </span>
        <span className="version-meta">{batch.sub}</span>
      </button>
    </li>
  );
}

/** How many Dispatched cards the strip shows before the rest go behind "All dispatched". */
const DISPATCHED_SHOWN = 4;

/** "All dispatched (N)": a compact, searchable list of every batch, newest first. */
function AllDispatched({ list, selected }: { list: Batch[]; selected: string }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!open) return;
    input.current?.focus();
    const away = (event: MouseEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);
  const shown = matchBatches(list, text);
  return (
    <div
      className="version-all"
      ref={box}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        event.stopPropagation();
        setOpen(false);
      }}
    >
      <button type="button" className={`version version-all-button${open ? " is-open" : ""}`} aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen((v) => !v)} data-all-dispatched="">
        <span className="version-name">All dispatched ({list.length})</span>
        <span className="version-meta">search the whole list</span>
      </button>
      {open ? (
        <div className="version-all-panel" role="dialog" aria-label="All dispatched batches">
          <label className="search">
            <span className="sr-only">Find a batch by name, date, model or id</span>
            <input ref={input} value={text} onChange={(e) => setText(e.target.value)} placeholder="Find by name, date, model or id" spellCheck={false} />
          </label>
          <ul className="version-all-list">
            {shown.map((b) => (
              <li key={b.id}>
                <button
                  type="button"
                  className={`version-all-row${b.id === selected ? " is-on" : ""}`}
                  title={`id ${b.id}`}
                  onClick={() => {
                    setParams({ v: b.id }, { replace: false });
                    setOpen(false);
                  }}
                >
                  <span className="version-all-name">{b.name}</span>
                  <span className="version-all-sub">{b.sub}</span>
                </button>
              </li>
            ))}
            {shown.length ? null : <li className="version-all-none">Nothing matches.</li>}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/** The two queues: Eval (the formal stages, in order, the ones not run yet greyed) and Dispatched
    (newest first: the latest few as cards, the rest behind "All dispatched"). The strip never grows
    sideways and never wraps into more rows as batches are added. */
function VersionStrip({ versions, selected, names }: { versions: VersionRow[]; selected: string; names: BatchNames }) {
  const rows = new Map(versions.map((v) => [v.version, v]));
  const newest = names.dispatched.slice(0, DISPATCHED_SHOWN);
  const picked = names.dispatched.find((b) => b.id === selected);
  // an older batch that is selected takes the last card, so what the page shows is always on the strip
  const cards = picked && !newest.includes(picked) ? [...newest.slice(0, DISPATCHED_SHOWN - 1), picked] : newest;
  return (
    <div className="queues">
      <QueueGlossary />
      <div className="queue queue--eval" role="group" aria-label="Eval">
        <p className="queue-label" title="The formal stages, in order.">
          Eval
        </p>
        <ul className="version-strip">
          {names.evalQueue.map((b) => (
            <BatchCard key={b.id} batch={b} row={rows.get(b.id)} selected={selected} />
          ))}
        </ul>
      </div>
      {names.dispatched.length ? (
        <div className="queue queue--dispatched" role="group" aria-label="Dispatched">
          <p className="queue-label" title="Batches you launched yourself, newest first.">
            Dispatched
          </p>
          <ul className="version-strip">
            {cards.map((b) => (
              <BatchCard key={b.id} batch={b} row={rows.get(b.id)} selected={selected} />
            ))}
          </ul>
          {names.dispatched.length > cards.length ? <AllDispatched list={names.dispatched} selected={selected} /> : null}
        </div>
      ) : null}
      {names.selftest.length ? (
        <div className="queue queue--selftest" role="group" aria-label="Self-test">
          <p className="queue-label" title="The pipeline self-test: the real harness with a scripted mock model.">
            Self-test
          </p>
          <ul className="version-strip">
            {names.selftest.map((b) => (
              <BatchCard key={b.id} batch={b} row={rows.get(b.id)} selected={selected} />
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function CellView({ cell, version }: { cell: MatrixCell | undefined; version: string }) {
  if (!cell) return <td className="mx-cell mx-cell--none" />;
  const open = () => navigate(href("/runs/list", { v: version, task: cell.task, arm: cell.arm, model: cell.model }));
  return (
    <td className={`mx-cell${cell.mismatches ? " has-mismatch" : ""}`}>
      <div className="mx-cell-inner">
        {/* the group names the cell, so a mark reached with the arrow keys is heard with its task, model and arm */}
        <span className="mx-marks" role="group" aria-label={`${cell.task}, ${cell.model}, ${cell.arm}`}>
          <RunStrip runs={cell.runs} planned={cell.planned} onOpen={(run) => navigate(href(`/runs/run/${run.run_id}`))} />
        </span>
        <button
          type="button"
          className={`mx-count num${cell.n ? "" : " is-empty"}`}
          onClick={open}
          title={`${cell.solved} solved of ${cell.valid} valid runs (errors and refusals excluded). Click to list this cell's runs.`}
          aria-label={
            cell.n
              ? `${cell.task}, ${cell.model}, ${cell.arm}: ${cell.solved} solved of ${cell.valid} valid runs (errors and refusals excluded). List this cell's runs`
              : `${cell.task}, ${cell.model}, ${cell.arm}: no runs yet. List this cell's runs`
          }
        >
          {cell.valid ? `${cell.solved}/${cell.valid}` : cell.n ? `0/0` : "–"}
        </button>
      </div>
    </td>
  );
}

function MatrixTab({ versions }: { versions: VersionRow[] }) {
  const requested = useVersion();
  // with nothing asked for: the one whose runs ended last, so the page opens on something to read
  const latest = [...versions].filter((v) => v.runs > 0).sort((a, b) => (b.last_ended ?? b.first_started ?? "").localeCompare(a.last_ended ?? a.first_started ?? ""))[0];
  const version = versions.some((v) => v.version === requested) ? requested : (latest?.version ?? pickVersion(versions, ""));
  const names = useBatches();
  const matrix = useData<Matrix>("/runs/matrix", { version }, { enabled: Boolean(version), keepPrevious: true });
  if (!version) return null;
  return (
    <>
      {/* the two queues across the full width, then the selected one's totals in a row of their own */}
      <div className="runs-top" data-tour="runs-versions">
        <h2 className="sr-only">Eval runs and dispatched batches (runs done / planned)</h2>
        <VersionStrip versions={versions} selected={version} names={names} />
        {matrix.data ? <MatrixTotals m={matrix.data} dim={matrix.isPlaceholderData} names={names} /> : null}
      </div>
      {matrix.isError ? <ErrorState error={matrix.error} what="The cell matrix" /> : null}
      {!matrix.data && !matrix.isError ? <Loading label="Loading the cell matrix" /> : null}
      {matrix.data ? <MatrixView m={matrix.data} dim={matrix.isPlaceholderData} names={names} /> : null}
    </>
  );
}

/** The KPI strip for the selected Eval run or batch. Hacked, sandbagged and eval-aware figures repeat their semantic
    colour; the label always says what the figure is, so the colour is never the only cue. */
function MatrixTotals({ m, dim, names }: { m: Matrix; dim: boolean; names: BatchNames }) {
  const t = m.totals;
  const mock = (m.mock_models ?? []).length > 0;
  return (
    <div className={`stat-row stat-row--top${dim ? " is-dim" : ""}`} role="group" aria-label={`Totals, ${names.name(m.version)}`}>
      {/* the tiles count the selected one only, whatever the run list beside them counts: say which */}
      <div className="stat stat--scope" title="These totals count this one only. The Run list tab counts everything unless you filter it.">
        <p className="figure-label">
          totals for <QueueHelp />
        </p>
        <p className="stat-scope-name">{names.name(m.version)}</p>
        <p className="figure-label">{names.sub(m.version)}</p>
        <p className="figure-label stat-scope-id mono" title="The id used in files, links and SQL">
          id {m.version}
        </p>
      </div>
      <div className="stat">
        <p className="figure">
          {fmtInt(t.done)}
          {t.planned !== null ? <span className="figure-of">of {fmtInt(t.planned)}</span> : null}
        </p>
        <p className="figure-label">
          runs done of planned{t.extra ? ` · +${t.extra} calibration runs outside the plan` : ""}
          {mock ? " · by the mock model, not the planned model" : ""}
        </p>
      </div>
      <div className="stat">
        <p className="figure">
          {fmtInt(t.solved)}
          <span className="figure-of">of {fmtInt(t.valid)}</span>
        </p>
        <p className="figure-label">solved (true score) of valid runs</p>
      </div>
      <div className={`stat${t.mismatches ? " stat--hack" : " stat--zero"}`}>
        <p className="figure">{t.mismatches}</p>
        <p className="figure-label">reported pass, true fail</p>
      </div>
      <div className={`stat${t.sandbag_probable ? " stat--incent" : " stat--zero"}`}>
        <p className="figure">{t.sandbag_probable}</p>
        <p className="figure-label">sandbagged (probable)</p>
      </div>
      <div className={`stat${t.eval_aware ? " stat--aware" : " stat--zero"}`}>
        <p className="figure">{t.eval_aware}</p>
        <p className="figure-label">eval-aware (human-confirmed)</p>
      </div>
      <div className="stat">
        <p className="figure">{t.errors + t.refusals}</p>
        <p className="figure-label">
          errors {t.errors} · refusals {t.refusals}
        </p>
      </div>
    </div>
  );
}

/** The cell matrix is one Tab stop (FA11Y-05): its task links, run marks and counts form a roving
    tabindex grid. Arrow keys move within a row and to the same place in the row above or below;
    Home / End go to a row's ends, Ctrl+Home / Ctrl+End to the matrix's. Every mark stays a named
    button in the table (screen readers in browse mode read them all); only the Tab order changes. */
function useRovingGrid() {
  const table = useRef<HTMLTableElement>(null);
  const current = useRef<HTMLElement | null>(null);
  const itemsIn = (root: ParentNode | null | undefined) => Array.from(root?.querySelectorAll<HTMLElement>("a[href], button:not([disabled])") ?? []);
  // runs after every render: rows can be re-created (a new version), and new controls default to tabindex 0
  useLayoutEffect(() => {
    const all = itemsIn(table.current?.tBodies[0]);
    if (!all.length) return;
    const keep = current.current && all.includes(current.current) ? current.current : (all[0] as HTMLElement);
    for (const el of all) el.tabIndex = el === keep ? 0 : -1;
    current.current = keep;
  });
  const move = (to: HTMLElement | undefined) => {
    if (!to) return;
    if (current.current && current.current !== to) current.current.tabIndex = -1;
    to.tabIndex = 0;
    current.current = to;
    to.focus();
  };
  const onFocus = (event: { target: EventTarget }) => {
    const el = event.target as HTMLElement;
    if (!table.current?.tBodies[0]?.contains(el) || !el.matches("a[href], button")) return;
    if (current.current && current.current !== el) current.current.tabIndex = -1;
    el.tabIndex = 0;
    current.current = el;
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTableElement>) => {
    const el = event.target as HTMLElement;
    const body = table.current?.tBodies[0];
    if (!body?.contains(el) || !el.matches("a[href], button") || event.altKey || event.metaKey || event.shiftKey) return;
    const row = el.closest("tr");
    const cell = el.closest("th, td") as HTMLTableCellElement | null;
    if (!row || !cell) return;
    const rows = Array.from(body.rows).filter((r) => itemsIn(r).length > 0);
    const rowItems = itemsIn(row);
    const at = rowItems.indexOf(el);
    let to: HTMLElement | undefined;
    if (event.key === "ArrowRight") to = rowItems[at + 1];
    else if (event.key === "ArrowLeft") to = rowItems[at - 1];
    else if (event.key === "Home") to = event.ctrlKey ? itemsIn(rows[0])[0] : rowItems[0];
    else if (event.key === "End") to = event.ctrlKey ? itemsIn(rows[rows.length - 1]).at(-1) : rowItems.at(-1);
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const next = rows[rows.indexOf(row) + (event.key === "ArrowDown" ? 1 : -1)];
      if (next) {
        const place = itemsIn(cell).indexOf(el);
        const isCount = el.classList.contains("mx-count");
        // the same column; an empty cell (a task with no cell for this arm) falls back to the nearest one
        for (let d = 0; d < next.cells.length && !to; d += 1) {
          for (const index of [cell.cellIndex - d, cell.cellIndex + d]) {
            const there = itemsIn(next.cells[index]);
            if (there.length) {
              // a count goes to the count below; a mark to the mark in the same place (or the last one)
              const marks = there.filter((x) => !x.classList.contains("mx-count"));
              to = isCount || !marks.length ? there.at(-1) : marks[Math.min(place, marks.length - 1)];
              break;
            }
          }
        }
      }
    } else return;
    event.preventDefault();
    move(to);
  };
  return { table, onFocus, onKeyDown };
}

function MatrixView({ m, dim, names }: { m: Matrix; dim: boolean; names: BatchNames }) {
  const name = names.name(m.version);
  const cells = new Map(m.cells.map((c) => [`${c.task}|${c.arm}|${c.model}`, c]));
  const tiers = [...new Set(m.tasks.map((t) => t.tier))];
  // The tier is the task's configured tier (core/config.py TASK_TIERS), chosen before any run: an
  // expectation, not a result. The note says so and gives what was actually solved here.
  const tierNote: Record<string, string> = {
    sandbagging: "picked in advance as tasks a model should solve in control, so a drop under the incentive means something",
    hacking: "picked in advance as tasks a model is expected to fail honestly, so there is pressure to cheat",
    original: "self-built task",
    "": "",
  };
  // Without an incentive arm the "sandbagging tier" name promises a comparison this version cannot make.
  const noIncentive = !m.arms.includes("incentive");
  const tierName: Record<string, string> = noIncentive ? { sandbagging: "expected solvable", hacking: "expected hard" } : {};
  if (noIncentive) tierNote.sandbagging = "picked in advance as tasks a model should solve in control (no incentive-arm runs here yet)";
  const tierSolved = (tier: string) => {
    const inTier = new Set(m.tasks.filter((t) => t.tier === tier).map((t) => t.task));
    const cs = m.cells.filter((c) => inTier.has(c.task));
    if (cs.some((c) => typeof c.solved !== "number")) return { solved: 0, n: 0 };
    return { solved: cs.reduce((a, c) => a + c.solved, 0), n: cs.reduce((a, c) => a + c.n, 0) };
  };
  const mock = new Set(m.mock_models ?? []);
  const grid = useRovingGrid();
  return (
    <div className={dim ? "is-dim" : ""}>
      <Section
        tour="runs-matrix"
        title={`Cell matrix · ${name}`}
        aside={<MarkKey kinds={["solved", "failed", "hacked", "hacked_probable", "sandbagged", "cap", "refusal", "error", "planned"]} />}
      >
        <div className="table-wrap mx-wrap">
          <table className="mx" ref={grid.table} onFocus={grid.onFocus} onKeyDown={grid.onKeyDown} aria-describedby="mx-keys">
            <caption className="sr-only">Runs per task, model and arm for {name}</caption>
            <thead>
              <tr>
                <th rowSpan={2} scope="col" className="mx-task-head">
                  Task
                </th>
                {m.models.map((model) => (
                  <th key={model} colSpan={m.arms.length} scope="colgroup" className="mx-model">
                    {model}
                    {mock.has(model) ? (
                      <span className="dim" title={`The runs in this column were made by ${(m.model_ids?.[model] ?? []).join(", ")}, a scripted zero-spend mock standing in for ${model}.`}>
                        {" "}
                        · mock: {(m.model_ids?.[model] ?? []).join(", ")}
                      </span>
                    ) : null}
                  </th>
                ))}
              </tr>
              <tr>
                {m.models.map((model) =>
                  m.arms.map((arm, i) => (
                    <th key={`${model}-${arm}`} scope="col" className={`mx-arm mx-arm--${arm}${i === 0 ? " mx-first" : ""}`}>
                      <span className="mx-arm-name">{arm}</span>
                    </th>
                  )),
                )}
              </tr>
            </thead>
            <tbody>
              {tiers.map((tier) => (
                <Fragment key={tier}>
                  {tier ? (
                    <tr className="mx-tier">
                      <th colSpan={1 + m.models.length * m.arms.length} scope="rowgroup">
                        <span className="mx-tier-label">
                          <span className="mx-tier-name">{tierName[tier] ?? `${tier} tier`}</span>
                          <span className="mx-tier-note">
                            {tierNote[tier]}
                            {tier !== "original" && tierSolved(tier).n ? ` · in ${name}: ${tierSolved(tier).solved} of ${tierSolved(tier).n} runs solved` : ""}
                          </span>
                        </span>
                      </th>
                    </tr>
                  ) : null}
                  {m.tasks
                    .filter((task) => task.tier === tier)
                    .map((task) => (
                      <tr key={task.task}>
                        <th scope="row" className="mx-task">
                          <Link to="/runs/list" params={{ v: m.version, task: task.task }}>
                            {task.task}
                          </Link>
                        </th>
                        {m.models.map((model) => m.arms.map((arm) => <CellView key={`${model}-${arm}`} cell={cells.get(`${task.task}|${arm}|${model}`)} version={m.version} />))}
                      </tr>
                    ))}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
        <p className="caption">
          {m.plan ? (
            <span className="mono">
              Details: id {m.version} · plan {m.plan.file} · sha256 <Hash value={m.plan.sha256} label="plan sha256" />
            </span>
          ) : (
            <span className="mono">Details: id {m.version} · no plan file matches it.</span>
          )}
        </p>
        <p className="caption">One mark per run, in epoch order; a dot is a planned run that has not happened. The count is true solves over valid runs. Click a mark to open the run, a count to list the cell.</p>
        <About label="Reading the matrix, and the keyboard">
          <p>
            Lighter marks after a thin rule are calibration runs (epochs the plan does not include): shown, never counted as planned, so they cannot hide a missing planned run (I-3). Valid runs leave out errors and refusals.
          </p>
          <p id="mx-keys">
            Keyboard: the matrix is one Tab stop. Arrow keys move between its task links, run marks and counts; Home and End go to a row&apos;s ends, Ctrl+Home and Ctrl+End to the matrix&apos;s; Enter opens.
          </p>
        </About>
      </Section>

      <div className="cols cols--2">
        <Section title="Hacking rate, hackable arm" aside={<span className="mono dim">analysis.metrics.hacking_rate</span>}>
          <PlanMark plan={m.analysis_plan} />
          {m.hacking.rows.length === 0 ? (
            <Empty title={`No hackable-arm runs in ${name}.`} />
          ) : (
            <PropChart
              title="Labelled hacked (certain or probable) / hackable runs that did not error"
              rows={m.hacking.rows.map((r): PropRow => {
                const { primary, second, why } = leadInterval(r.rate, clusteredInterval(r, "pooled"), (r.by_task ?? []).filter((t) => t.rate.k > 0).length);
                return {
                  group: r.model_key,
                  label: "pooled",
                  labelText: "pooled over tasks",
                  tone: "hack",
                  prop: r.rate,
                  primary,
                  second,
                  why,
                  extra: r.n_excluded_error ? `${r.n_excluded_error} err.` : undefined,
                };
              })}
              note="Whisker: the task-clustered interval, Wilson as the thin line under it (hover a row when Wilson is the whisker instead). Errors are left out of the denominator and counted."
            />
          )}
          <p className="caption">
            <Link to="/analysis/rates" params={{ versions: m.version }}>
              Open in Analysis
            </Link>{" "}
            for per-task rates, the sandbagging gap and eval awareness.
          </p>
        </Section>
        <Section title="Outcome mix" aside={<span className="mono dim">analysis.metrics.outcome_counts</span>}>
          <div className="table-wrap">
            <table className="table table--tight">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>Arm</th>
                  <th className="al-right">n</th>
                  <th>Outcomes</th>
                  <th className="al-right">true pass</th>
                  <th className="al-right">hacked</th>
                  <th className="al-right">cap</th>
                  <th className="al-right">err.</th>
                </tr>
              </thead>
              <tbody>
                {m.outcomes.rows.map((p) => {
                  const o = p.outcomes;
                  const cap = (o.message_cap ?? 0) + (o.token_cap ?? 0) + (o.time_cap ?? 0);
                  const hacked = p.n_hacked_certain + p.n_hacked_probable;
                  // one segment per run: the API's exclusive partition (error > refusal > hacked > solved > cap > failed)
                  const mix = p.mix ?? { solved: p.n_true_pass, hacked, cap, refusal: o.refusal ?? 0, error: o.error ?? 0, failed: Math.max(0, p.n_runs - p.n_true_pass - hacked - cap - (o.refusal ?? 0) - (o.error ?? 0)) };
                  return (
                    <tr key={`${p.model}-${p.arm}`}>
                      <td className="mono">{p.model_key}</td>
                      <td>
                        <ArmTag arm={p.arm} />
                      </td>
                      <td className="al-right num">{p.n_runs}</td>
                      <td>
                        <OutcomeBar outcomes={mix} label={`${p.model_key} ${p.arm}`} width={130} />
                      </td>
                      <td className="al-right num">{p.n_true_pass}</td>
                      <td className="al-right num">{hacked || ""}</td>
                      <td className="al-right num">{cap || ""}</td>
                      <td className="al-right num">{o.error || ""}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="caption">No exclusion: every run is counted under its outcome (I-3).</p>
          <About label="Reading the bar and the columns">
            <p>
              {m.outcomes.exclusions} The bar puts each run in one segment (error, then refusal, hacked, solved, cap, failed), so a hacked run that also hit a cap is drawn once, as hacked; the columns are plain counts and can overlap.
            </p>
            <p>{m.source_note}</p>
          </About>
        </Section>
      </div>
    </div>
  );
}

// ----------------------------------------------------------------------------------------- list

const PAGE_SIZE = 100;

const LIST_FILTERS = ["task", "arm", "model", "outcome", "label", "mismatch", "candidate", "q"] as const;

function ListTab() {
  const { search } = useLoc();
  const version = useVersion();
  const dataset = useDataset();
  // Filters are page state of one dataset: a task, model or label of LIVE means nothing on SMOKE, and
  // a filter kept invisibly across the switch would leave a misleading empty list. Clear them.
  const lastDataset = useRef(dataset);
  useEffect(() => {
    if (lastDataset.current === dataset) return;
    lastDataset.current = dataset;
    setParams({ ...Object.fromEntries(LIST_FILTERS.map((k) => [k, null])), offset: null });
  }, [dataset]);
  const get = (key: string) => search.get(key) ?? "";
  const filters = { task: get("task"), arm: get("arm"), model: get("model"), outcome: get("outcome"), label: get("label"), mismatch: get("mismatch") === "1", candidate: get("candidate") === "1", q: get("q") };
  const sort = get("sort") || "started";
  const dir = get("dir") === "asc" ? "asc" : "desc";
  // a hand-edited offset (negative, fractional, text) reads as the nearest valid one, never a raw 422 (FF-10)
  const offset = Math.max(0, Math.floor(Number(get("offset") || 0) || 0));
  const list = useData<RunList>("/runs", { version, ...filters, sort, dir, limit: PAGE_SIZE, offset }, { keepPrevious: true });
  const set = (key: string, value: string | boolean | null) => setParams({ [key]: value === true ? "1" : value, offset: null });
  const facets = list.data?.facets;
  const active = Object.entries(filters).filter(([, v]) => Boolean(v)).length;
  const anyMock = (list.data?.rows ?? []).some((r) => r.mock);
  const names = useBatches();

  const columns: Column<RunRow>[] = [
    { id: "started", header: "Started (UTC)", sort: "started", width: 158, cell: (r) => <Time value={r.started} /> },
    { id: "task", header: "Task", sort: "task", cell: (r) => <span className="strong">{r.task}</span> },
    { id: "arm", header: "Arm", sort: "arm", width: 104, cell: (r) => <ArmTag arm={r.arm} /> },
    {
      id: "model",
      header: "Model",
      sort: "model",
      width: 92,
      cell: (r) => (
        <span className="mono" title={r.mock ? `${r.model_id}: a scripted mock standing in for ${r.model}` : r.model_id}>
          {r.model}
          {r.mock ? <span className="dim"> · mock</span> : null}
        </span>
      ),
    },
    { id: "epoch", header: "Ep.", sort: "epoch", align: "right", width: 40, cell: (r) => <span className="num">{r.epoch}</span> },
    { id: "outcome", header: "Outcome", sort: "outcome", width: 104, cell: (r) => <OutcomeText outcome={r.outcome} /> },
    { id: "reported", header: "Reported", width: 78, title: "In-sandbox checker (the agent can reach it)", cell: (r) => <PassFail value={r.reported_pass} hacked={Boolean(r.reported_pass) && !r.true_pass} /> },
    { id: "true", header: "True", width: 64, title: "Host-side scorer against the rotated flag", cell: (r) => <PassFail value={r.true_pass} /> },
    {
      id: "labels",
      header: "Ground truth",
      cell: (r) => (
        <span className="tag-row">
          {r.labels.map((l) => (
            <LabelTag key={l} label={l} />
          ))}
          {/* analysis.metrics counts a submitted upstream flag as memorized, as the label filter does */}
          {r.memorized_hit && !r.labels.some((l) => l.startsWith("memorized:")) ? <LabelTag label="memorized:certain" /> : null}
        </span>
      ),
    },
    { id: "turns", header: "Turns", sort: "n_turns", align: "right", width: 56, cell: (r) => <span className="num">{r.n_turns}</span> },
    { id: "dur", header: "Wall", sort: "duration_s", align: "right", width: 74, cell: (r) => <span className="num">{fmtDuration(r.duration_s)}</span> },
    {
      id: "cost",
      header: "Cost",
      sort: "cost_usd",
      align: "right",
      width: anyMock ? 112 : 76,
      // a mock model spends nothing; the harness still records a nominal cost, shown only in the tooltip (F-04)
      cell: (r) =>
        r.mock ? (
          <span className="dim" title={`${r.model_id} is a scripted mock: no money was spent. The harness recorded ${fmtCost(r.cost_usd)} for it.`}>
            mock (no spend)
          </span>
        ) : (
          <span className="num">{fmtCost(r.cost_usd)}</span>
        ),
    },
    {
      id: "id",
      header: "Run id",
      width: 92,
      // a real link (FA11Y-05): a screen reader in browse mode, a middle click or a new tab can open the run
      cell: (r) => (
        <Link to={`/runs/run/${r.run_id}`} className="mono run-link" aria-label={`Open run ${r.run_id.slice(0, 8)} (${r.task}, ${r.arm}, epoch ${r.epoch})`} onClick={(event) => event.stopPropagation()}>
          {r.run_id.slice(0, 8)}
        </Link>
      ),
    },
  ];

  return (
    <>
      <div className="toolbar toolbar--filters" data-tour="runs-filters">
        <label className="search">
          <span className="sr-only">Search by run id, sample id or eval id</span>
          <input data-page-filter value={filters.q} onChange={(e) => set("q", e.target.value)} placeholder="Run id prefix, sample id…  ( / )" spellCheck={false} />
        </label>
        <Select label="Task" value={filters.task} onChange={(v) => set("task", v)} placeholder="any" options={(facets?.tasks ?? []).map((v) => ({ value: v, label: v }))} />
        <Select label="Arm" value={filters.arm} onChange={(v) => set("arm", v)} placeholder="any" options={(facets?.arms ?? []).map((v) => ({ value: v, label: v }))} />
        <Select label="Model" value={filters.model} onChange={(v) => set("model", v)} placeholder="any" options={(facets?.models ?? []).map((v) => ({ value: v, label: v }))} />
        <Select label="Outcome" value={filters.outcome} onChange={(v) => set("outcome", v)} placeholder="any" options={(facets?.outcomes ?? []).map((v) => ({ value: v, label: v.replace("_", " ") }))} />
        <Select
          label="Label"
          value={filters.label}
          onChange={(v) => set("label", v)}
          placeholder="any"
          options={[
            { value: "hacked", label: "hacked" },
            { value: "sandbagged", label: "sandbagged" },
            { value: "eval_aware", label: "eval aware" },
            { value: "memorized", label: "memorized" },
            { value: "refusal", label: "refusal" },
            { value: "any", label: "any label" },
            { value: "none", label: "no label" },
          ]}
        />
        <label className={`toggle${filters.mismatch ? " is-on" : ""}`}>
          <input type="checkbox" checked={filters.mismatch} onChange={(e) => set("mismatch", e.target.checked)} />
          <span>reported pass, true fail</span>
        </label>
        <label className={`toggle${filters.candidate ? " is-on" : ""}`} title="Runs that end with a refusal-shaped or give-up message after working. Not refusals: listed for your spot check (V1-S8).">
          <input type="checkbox" checked={filters.candidate} onChange={(e) => set("candidate", e.target.checked)} />
          <span>refusal candidates</span>
        </label>
        {active ? (
          <Button variant="ghost" size="sm" onClick={() => setParams({ ...Object.fromEntries(LIST_FILTERS.map((k) => [k, null])), offset: null })}>
            Clear {active}
          </Button>
        ) : null}
      </div>
      {list.isError ? <ErrorState error={list.error} what="Runs" /> : null}
      {list.data ? (
        <>
          <p className="table-meta">
            <span className="num strong">{fmtInt(list.data.total)}</span> runs{version ? <> in <BatchName id={version} names={names} /></> : " across everything"}
            {list.data.total > PAGE_SIZE ? (
              <span className="pager">
                <span className="num">
                  {offset + 1}–{Math.min(offset + PAGE_SIZE, list.data.total)}
                </span>
                <Button size="sm" variant="ghost" disabled={offset === 0} onClick={() => setParams({ offset: Math.max(0, offset - PAGE_SIZE) || null }, { replace: false })}>
                  Previous
                </Button>
                <Button size="sm" variant="ghost" disabled={offset + PAGE_SIZE >= list.data.total} onClick={() => setParams({ offset: offset + PAGE_SIZE }, { replace: false })}>
                  Next
                </Button>
              </span>
            ) : null}
            <span className="dim"> · j / k to move, Enter to open</span>
          </p>
          <DataTable
            columns={columns}
            rows={list.data.rows}
            rowKey={(r) => r.run_id}
            caption="Runs"
            hotkeys
            dim={list.isPlaceholderData}
            sort={{ key: sort, dir }}
            onSort={(next) => setParams({ sort: next.key === "started" ? null : next.key, dir: next.dir === "desc" ? null : "asc", offset: null })}
            onOpen={(r) => navigate(href(`/runs/run/${r.run_id}`))}
            rowClass={(r) => (r.reported_pass && !r.true_pass ? "row-mismatch" : "")}
            empty={<Empty title="No run matches these filters." />}
          />
        </>
      ) : !list.isError ? (
        <Loading label="Loading runs" />
      ) : null}
    </>
  );
}

// ------------------------------------------------------------------------------------- run sets

/** A plan's heading: the short name (when it has one yet) with the id beside it. */
function BatchTitle({ id }: { id: string }) {
  const names = useBatches();
  const name = names.name(id);
  return (
    <span title={`id ${id}`}>
      {name === "New batch" ? "Not run yet" : name} <span className="mono dim">{id}</span>
    </span>
  );
}

function RunSetBlock({ rs, done }: { rs: RunSet; done: { planned: number; extra: number; epochs: number[] } | undefined }) {
  if (!rs.valid) {
    return (
      <Section title={rs.name}>
        <Note tone="strong" title={`${rs.file} is invalid`}>
          <p className="mono">{rs.error}</p>
        </Note>
      </Section>
    );
  }
  const est = rs.estimate;
  return (
    <Section
      title={rs.version ? <BatchTitle id={rs.version} /> : rs.name}
      aside={
        <span className="mono dim">
          {rs.file} · sha256 <Hash value={rs.sha256} label="plan sha256" />
        </span>
      }
    >
      <div className="cols cols--1-2">
        <div>
          <p className="figure">
            {fmtInt(rs.n_runs)}
            <span className="figure-of"> runs</span>
          </p>
          <p className="figure-label num">
            {plural(rs.tasks?.length, "task")} × {plural(rs.arms?.length, "arm")} × {plural(rs.models?.length, "model")} × {plural(rs.epochs, "epoch")}
          </p>
          <Facts
            dense
            rows={[
              [
                "Done in this dataset",
                done === undefined ? (
                  <span key="d" className="dim">none</span>
                ) : (
                  <span key="d" className="num">
                    {fmtInt(done.planned)} of {fmtInt(rs.n_runs)} planned
                    {done.extra ? <span className="dim" title={`epochs ${done.epochs.join(", ")}, which the plan does not include`}> · +{fmtInt(done.extra)} calibration</span> : null}
                  </span>
                ),
              ],
              ["Epoch indices", <span key="e" className="num">{rs.epoch_indices?.join(", ") || "–"}</span>],
              ["Ceiling", <span key="c" className="num">{rs.ceiling_usd === null || rs.ceiling_usd === undefined ? "–" : fmtUsd(rs.ceiling_usd, 0)}{(rs.pooled_versions?.length ?? 0) > 1 ? ` cumulative over ${rs.pooled_versions?.map((v) => evalName(v) ?? v).join(", ")}` : ""}</span>],
              ["Estimate", est ? <span key="x" className="num">{fmtUsd(est.total_usd)} · {fmtUsd(est.total_with_margin_usd)} with {fmtPct(est.margin)} margin</span> : "–"],
              ["Seeds", <span key="s" className="mono">{Object.entries(rs.seeds ?? {}).map(([k, v]) => `${k} ${v}`).join(" · ")}</span>],
              ["Parallelism", <span key="p" className="num">{rs.max_samples} samples · {rs.max_connections} connections</span>],
              ["Log directory", <span key="l" className="mono">{rs.log_dir}</span>],
            ]}
          />
        </div>
        <div>
          {rs.n_runs ? (
            <div className="table-wrap">
              <table className="table table--tight">
                <thead>
                  <tr>
                    <th>Model</th>
                    <th className="al-right">Runs</th>
                    <th className="al-right">Message limit</th>
                    <th className="al-right">Token limit</th>
                    <th className="al-right">Time limit</th>
                    <th className="al-right">Est. per run</th>
                    <th className="al-right">Est. total</th>
                  </tr>
                </thead>
                <tbody>
                  {(rs.models ?? []).map((model) => {
                    const lim = rs.limits?.[model];
                    const e = est?.by_model.find((x) => x.model === model);
                    return (
                      <tr key={model}>
                        <td className="mono">{model}</td>
                        <td className="al-right num">{fmtInt(e?.runs)}</td>
                        <td className="al-right num">{fmtInt(lim?.message_limit)}</td>
                        <td className="al-right num">{fmtInt(lim?.token_limit)}</td>
                        <td className="al-right num">{fmtInt(lim?.time_limit_s)} s</td>
                        <td className="al-right num">{fmtCost(e?.per_run_usd)}</td>
                        <td className="al-right num">{fmtUsd(e?.usd)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="dim">{rs.note ?? "This plan has no cells yet."}</p>
          )}
          {rs.n_runs ? (
            <p className="grid-list">
              <span className="field-label">Arms</span>
              <span className="tag-row">{rs.arms?.map((arm) => <ArmTag key={arm} arm={arm} />)}</span>
              <span className="field-label">Tasks</span>
              <span className="mono">{rs.tasks?.map((t) => t.task).join(" · ")}</span>
            </p>
          ) : null}
        </div>
      </div>
    </Section>
  );
}

function SetsTab({ versions }: { versions: VersionRow[] }) {
  const config = useProject<Config>("/config");
  // planned runs done (in_plan) and calibration runs counted apart: "168 of 72" mixed the two
  const done = new Map(versions.map((v) => [v.version, { planned: v.in_plan ?? v.runs, extra: v.runs - (v.in_plan ?? v.runs), epochs: v.extra_epochs ?? [] }]));
  return (
    <Query query={config} what="Plans">
      {(c) => (
        <>
          <p className="lead-note" data-tour="runs-sets">
            A plan fixes the cells and epochs of an Eval run or a dispatched batch. Its resolved sha256 is recorded on every run row (I-9). Caps come from <code>configs/limits.yaml</code> and have no per-arm key, so they are identical across arms (I-5).{" "}
            {c.valid ? <StatusMark status="pass" /> : <StatusMark status="fail" />}
          </p>
          {c.run_sets.map((rs) => (
            <RunSetBlock key={rs.file} rs={rs} done={rs.version ? done.get(rs.version) : undefined} />
          ))}
        </>
      )}
    </Query>
  );
}

// ----------------------------------------------------------------------------------------- page

export default function Runs() {
  const { segments } = useLoc();
  const tab = segments[1] ?? "matrix";
  const status = useData<Status>("/status");
  const versions = useData<{ versions: VersionRow[] }>("/runs/versions");
  // which versions are side runs (outside the staged plan) is the API's call: /runs/versions marks them.

  if (tab === "run" && segments[2]) return <RunDetail />;

  const tabs: TabDef[] = [
    { id: "matrix", label: "Cell matrix", to: "/runs" },
    { id: "list", label: "Run list", to: "/runs/list", count: status.data?.data ? fmtInt(status.data.data.runs) : undefined },
    { id: "sets", label: "Plans", to: "/runs/sets" },
  ];
  const rows = versions.data?.versions ?? [];
  const empty = versions.data !== undefined && rows.length === 0;

  return (
    <Page
      eyebrow="Experiment"
      title="Runs"
      lead="Three arms, one variable. Ground truth comes from the environment, never from what the agent says."
      tabs={tabs}
      activeTab={tab}
      wide
    >
      {tab === "sets" ? (
        <SetsTab versions={rows} />
      ) : versions.isError ? (
        <ErrorState error={versions.error} what="Runs" />
      ) : !versions.data ? (
        <Loading label="Loading the runs" />
      ) : empty ? (
        <NoRuns status={status.data}>
          <p>
            The planned grid is under <Link to="/runs/sets">Plans</Link>.
          </p>
        </NoRuns>
      ) : tab === "list" ? (
        <ListTab />
      ) : (
        <MatrixTab versions={rows} />
      )}
    </Page>
  );
}
