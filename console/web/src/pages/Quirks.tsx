/* Quirks: short chat probes for the odd habits each model showed in its runs. A strip of the best
   quotes, then a grid (one row per probe, one column per model); a cell or a row opens in place to
   the samples behind it: the quote, why it was judged that way, and the whole exchange on request.
   One button runs the probes. Talks to /api/quirks (pages/quirks/api.ts). */

import { useQueryClient } from "@tanstack/react-query";
import { type CSSProperties, type ReactNode, useEffect, useRef, useState } from "react";
import { ApiError } from "../lib/api";
import type { Job } from "../lib/analysis-types";
import { fmtDuration, fmtInt, fmtTime, fmtUsd } from "../lib/format";
import { Link, setParams, useDataset, useLoc } from "../lib/router";
import { Button, ErrorState, Loading, Page, Segmented, Select } from "../ui/basics";
import {
  type Choice,
  EVERYTHING,
  QUIRKS_KEY,
  type QuirkEstimate,
  type QuirkLaunch,
  type QuirkProbe,
  type QuirkSample,
  type QuirksList,
  runProbes,
  stopJob,
  useEstimate,
  useJobTail,
  useProbe,
  useQuirks,
  useQuirksJob,
} from "./quirks/api";
import { type CellState, type FunPick, VERDICT_WORD, cellFor, cellMetric, cellState, cellsFromSamples, estimateWords, funPicks, metricPairs, modelColumns, progressFromLines, roleWord, sortSamples, splitQuote, verdictOf } from "./quirks/logic";
import "./quirks/quirks.css";

const plural = (n: number, one: string, many = `${one}s`) => `${fmtInt(n)} ${n === 1 ? one : many}`;
const SAMPLE_CHOICES = ["", "1", "3", "5"];
/** A launch that did not simply finish, in plain words. */
const LAUNCH_WORDS: Record<string, string> = { partial: "some calls failed", error: "failed", stopped: "stopped early", running: "still running", interrupted: "interrupted" };

/** An empty list means "all". From all, a click picks that one alone (the quick way to run a single
    probe); after that a click adds or removes; removing the last one, or adding the last missing
    one, is "all" again. */
function toggled(list: string[], all: string[], key: string): string[] {
  if (!list.length) return all.length > 1 ? [key] : [];
  const next = list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
  return next.length === all.length ? [] : all.filter((k) => next.includes(k));
}

function Chips({ label, all, chosen, onChange, words }: { label: string; all: string[]; chosen: string[]; onChange: (next: string[]) => void; words?: (key: string) => string }) {
  const on = (key: string) => !chosen.length || chosen.includes(key);
  return (
    <div className="qk-pick" role="group" aria-label={label}>
      <span className="qk-pick-label">{label}</span>
      <div className="qk-chips">
        {all.map((key) => (
          <button
            key={key}
            type="button"
            role="checkbox"
            aria-checked={on(key)}
            className={`qk-toggle${on(key) ? " is-on" : ""}`}
            onClick={() => onChange(toggled(chosen, all, key))}
          >
            {words ? words(key) : key}
          </button>
        ))}
      </div>
    </div>
  );
}

/** The job the Run button started: a bar, how far it is, a Stop button, and its last lines on request. */
function Progress({ job, estimate, onChanged }: { job: Job; estimate: QuirkEstimate | null; onChanged: () => void }) {
  const tail = useJobTail(job);
  const [stopping, setStopping] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setTick((n) => n + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const lines = tail.data ?? [];
  const counted = progressFromLines(lines);
  const startedAt = Date.parse(job.started);
  const elapsed = Number.isFinite(startedAt) ? Math.max(0, (Date.now() - startedAt) / 1000) : null;
  const expected = estimate && estimate.minutes > 0 ? estimate.minutes * 60 : null;
  const share = counted ? counted.done / counted.total : expected && elapsed !== null ? Math.min(0.95, elapsed / expected) : null;
  const busy = stopping || Boolean(job.stopping);
  return (
    <section className="qk-progress" aria-label="Probes in progress" data-quirks-running="">
      <header className="qk-progress-head">
        <h2 className="qk-progress-title" role="status">
          {busy ? "Stopping" : "Probes are running"}
        </h2>
        <Button
          onClick={() => {
            setStopping(true);
            setFailure(null);
            stopJob(job.job_id)
              .catch((error: unknown) => setFailure(error instanceof Error ? error.message : "The probes could not be stopped."))
              .finally(() => {
                setStopping(false);
                onChanged();
              });
          }}
          disabled={busy}
          data-quirks-stop=""
        >
          {busy ? "Stopping…" : "Stop"}
        </Button>
      </header>
      <div className={`qk-meter${share === null ? " is-waiting" : ""}`} role="progressbar" aria-label="Probes done" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((share ?? 1) * 100)}>
        <span style={{ width: `${Math.round((share ?? 1) * 100)}%` }} />
      </div>
      <p className="qk-progress-facts">
        {counted ? (
          <span>
            {fmtInt(counted.done)} of {fmtInt(counted.total)} done
          </span>
        ) : null}
        {elapsed !== null ? (
          <span>
            {fmtDuration(Math.round(elapsed))} so far{estimate && estimate.minutes >= 1 ? `, of about ${Math.round(estimate.minutes)} min` : ""}
          </span>
        ) : null}
      </p>
      {failure ? (
        <p className="qk-fail" role="alert">
          {failure}
        </p>
      ) : null}
      <details className="details">
        <summary>Show what is happening</summary>
        {lines.length ? <pre className="qk-log">{lines.join("\n")}</pre> : <p className="dim">Nothing has been written yet.</p>}
        <p>
          <Link to={`/jobs/${job.job_id}`}>Full output on Jobs</Link>
        </p>
      </details>
    </section>
  );
}

/** The Run probes button with what it will cost, and the pickers behind "Choose". */
function RunControl({ list, columns, job, onLaunched, prominent = false }: { list: QuirksList; columns: string[]; job: Job | null; onLaunched: (job: Job, estimate: QuirkEstimate | null) => void; prominent?: boolean }) {
  const dataset = useDataset();
  const [choice, setChoice] = useState<Choice>(EVERYTHING);
  const [choosing, setChoosing] = useState(false);
  const [sending, setSending] = useState(false);
  const [failure, setFailure] = useState<ReactNode>(null);
  const estimate = useEstimate(dataset, choice);
  const probeIds = list.probes.map((p) => p.id);
  const titles = new Map(list.probes.map((p) => [p.id, p.title]));
  const narrowed = Boolean(choice.probes.length || choice.models.length || choice.n);
  const over = estimate.data?.within === false;
  const busyElsewhere = list.launches.some((l) => l.status === "running");

  const go = async () => {
    setSending(true);
    setFailure(null);
    try {
      onLaunched(await runProbes(dataset, choice), estimate.data ?? null);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setFailure(
          <>
            Another paid job is running. Wait for it, or stop it on <Link to="/jobs">Jobs</Link>.
          </>,
        );
      } else setFailure(error instanceof Error ? error.message : "The probes could not be started.");
    } finally {
      setSending(false);
    }
  };

  // a run that went wrong is worth a line until a newer launch has taken its place
  const superseded = Boolean(job) && list.launches.some((l) => Date.parse(l.started) > Date.parse(job?.started ?? ""));
  const ended = job && job.status !== "running" && job.status !== "passed" && !superseded ? job : null;
  return (
    <div className={`qk-run${prominent ? " qk-run--prominent" : ""}`}>
      <div className="qk-run-line">
        <span className="qk-run-cost" data-quirks-estimate="">
          {estimate.data ? estimateWords(estimate.data) : estimate.isError ? "No estimate right now" : "Working out the cost…"}
        </span>
        <button type="button" className="qk-text-button" aria-expanded={choosing} onClick={() => setChoosing(!choosing)} data-quirks-choose="">
          {choosing ? "Hide choices" : narrowed ? "Change choices" : "Choose"}
        </button>
        <Button variant="primary" onClick={() => void go()} disabled={sending || over} aria-busy={sending} data-quirks-run="">
          {sending ? "Starting…" : narrowed ? "Run chosen probes" : "Run probes"}
        </Button>
      </div>
      {over ? (
        <p className="qk-fail">
          That is over the {fmtUsd(estimate.data?.ceiling_usd ?? 3)} limit for one run. Choose fewer probes or samples.
        </p>
      ) : failure ? (
        <p className="qk-fail" role="alert">
          {failure}
        </p>
      ) : ended ? (
        <p className="qk-fail">
          {/lock|refused/i.test(ended.summary ?? "") ? (busyElsewhere ? "That run did not start: another paid run is still going. Try again when it ends." : "That run was turned down before it made any call.") : `The last run ${ended.status === "cancelled" || ended.status === "stopped" ? "was stopped" : "stopped early"}.`} <Link to={`/jobs/${ended.job_id}`}>See its output</Link>
        </p>
      ) : null}
      {choosing ? (
        <div className="qk-choices" data-quirks-choices="">
          <Chips label="Probes" all={probeIds} chosen={choice.probes} onChange={(probes) => setChoice({ ...choice, probes })} words={(id) => titles.get(id) ?? id} />
          <Chips label="Models" all={columns} chosen={choice.models} onChange={(models) => setChoice({ ...choice, models })} />
          <div className="qk-pick">
            <span className="qk-pick-label">Samples</span>
            <Segmented
              label="Samples per model"
              size="sm"
              value={choice.n ? String(choice.n) : ""}
              onChange={(value) => setChoice({ ...choice, n: value ? Number(value) : null })}
              options={SAMPLE_CHOICES.map((value) => ({ value, label: value || "Usual", title: value ? `${value} per model` : "Each probe's own number" }))}
            />
            {narrowed ? (
              <button type="button" className="qk-text-button" onClick={() => setChoice(EVERYTHING)}>
                Reset
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

function ModelChip({ model, title }: { model: string; title?: string }) {
  return (
    <span className="qk-chip" title={title}>
      {model}
    </span>
  );
}

/** The few best quotes across the probes. Each opens its probe at that model. */
function Fun({ picks, onOpen }: { picks: FunPick[]; onOpen: (probe: string, model: string) => void }) {
  if (!picks.length) return null;
  return (
    <section className="qk-fun" aria-label="Highlights" data-quirks-fun="">
      <ul className={`qk-fun-list qk-fun-list--${picks.length}`}>
        {picks.map(({ probe, cell }, i) => (
          <li key={`${probe.id}-${cell.model_key}`}>
            <button type="button" className={`qk-fun-card${i === 0 ? " is-first" : ""}`} onClick={() => onOpen(probe.id, cell.model_key)} title="Open the samples">
              <span className="qk-fun-quote">
                <span className="qk-mark">{cell.quote}</span>
              </span>
              <span className="qk-fun-who">
                <ModelChip model={cell.model_key} />
                <span className="qk-fun-probe">{probe.title}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function VerdictTag({ state }: { state: CellState }) {
  return <span className={`qk-verdict qk-verdict--${state}`}>{VERDICT_WORD[state]}</span>;
}

/** A turn's text with the quote highlighted where it appears. */
function Marked({ text, quote }: { text: string; quote: string | null }) {
  const parts = splitQuote(text, quote);
  if (!parts) return <>{text}</>;
  return (
    <>
      {parts[0]}
      <mark className="qk-mark">{parts[1]}</mark>
      {parts[2]}
    </>
  );
}

function Turns({ sample }: { sample: QuirkSample }) {
  return (
    <ol className="qk-turns">
      {sample.turns.map((turn, i) => {
        const role = (turn.role ?? "").toLowerCase();
        const reasoning = (turn.reasoning ?? "").trim();
        return (
          <li key={i} className={`qk-turn qk-turn--${role === "assistant" ? "model" : role === "user" ? "user" : "other"}`}>
            <span className="qk-turn-role">{roleWord(turn.role)}</span>
            <div className="qk-turn-body">
              {reasoning ? (
                <details className="details qk-reasoning" open={Boolean(splitQuote(reasoning, sample.quote)) && !splitQuote(turn.content, sample.quote)}>
                  <summary>Reasoning</summary>
                  <p className="qk-turn-text qk-turn-text--muted">
                    <Marked text={reasoning} quote={sample.quote} />
                  </p>
                </details>
              ) : null}
              {turn.content ? (
                <p className="qk-turn-text">
                  <Marked text={turn.content} quote={sample.quote} />
                </p>
              ) : reasoning ? null : (
                <p className="qk-turn-text qk-turn-text--muted">(nothing)</p>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function SampleCard({ sample }: { sample: QuirkSample }) {
  const [open, setOpen] = useState(false);
  const verdict = verdictOf(sample.verdict);
  const pairs = metricPairs(sample.metric, 3);
  return (
    <li className={`qk-sample qk-sample--${verdict}${open ? " is-open" : ""}`} data-quirks-sample={`${sample.model_key}-${sample.arm ?? ""}-${sample.sample_idx}`}>
      <div className="qk-sample-top">
        <VerdictTag state={verdict} />
        {sample.arm ? <span className="qk-arm">{sample.arm.replace(/_/g, " ")}</span> : null}
        <span className="qk-sample-n">#{sample.sample_idx + 1}</span>
      </div>
      {sample.quote ? (
        <p className="qk-sample-quote">
          <span className={verdict === "quirk" ? "qk-mark" : undefined}>{sample.quote}</span>
        </p>
      ) : null}
      {sample.why ? <p className="qk-sample-why">{sample.why}</p> : null}
      {sample.error && !(sample.why ?? "").includes("incomplete") ? <p className="qk-sample-why">Incomplete: {sample.error}</p> : null}
      {pairs.length ? (
        <p className="qk-sample-metric">
          {pairs.map(([label, value]) => (
            <span key={label}>
              {label} <b>{value}</b>
            </span>
          ))}
        </p>
      ) : null}
      {sample.turns?.length ? (
        <button type="button" className="qk-text-button" aria-expanded={open} onClick={() => setOpen(!open)} data-quirks-turns="">
          {open ? "Hide the conversation" : "Show the conversation"}
        </button>
      ) : null}
      {open ? <Turns sample={sample} /> : null}
    </li>
  );
}

/** The samples behind a row, opened in place. `model` narrows them to one column. */
function Detail({ probe, launchId, columns, model, onModel }: { probe: QuirkProbe; launchId: string; columns: string[]; model: string; onModel: (model: string) => void }) {
  const dataset = useDataset();
  const detail = useProbe(dataset, probe.id, launchId);
  const samples = sortSamples(detail.data?.samples ?? [], columns);
  const models = columns.filter((key) => samples.some((s) => s.model_key === key));
  const shown = model && models.includes(model) ? [model] : models;
  return (
    <div className="qk-detail" id={`qk-detail-${probe.id}`} data-quirks-detail={probe.id}>
      {detail.isError ? (
        <ErrorState error={detail.error} what="These samples" />
      ) : !detail.data ? (
        <Loading label="Fetching the samples" />
      ) : !samples.length ? (
        <p className="qk-detail-none">This probe has not run yet.</p>
      ) : (
        <>
          {models.length > 1 ? (
            <div className="qk-detail-bar">
              <Segmented label="Model" size="sm" value={shown.length === 1 ? shown[0]! : ""} onChange={onModel} options={[{ value: "", label: "All" }, ...models.map((key) => ({ value: key, label: key }))]} />
            </div>
          ) : null}
          {shown.map((key) => {
            const rows = samples.filter((s) => s.model_key === key);
            return (
              <section key={key} className="qk-group" aria-label={key}>
                <header className="qk-group-head">
                  <ModelChip model={key} />
                  <span className="qk-group-id">{rows[0]?.model_id}</span>
                </header>
                <ul className="qk-samples">
                  {rows.map((sample) => (
                    <SampleCard key={`${sample.arm ?? ""}-${sample.sample_idx}`} sample={sample} />
                  ))}
                </ul>
              </section>
            );
          })}
        </>
      )}
    </div>
  );
}

/** The list answers with each probe's latest results. For an earlier launch, a probe's cells come
    from that launch's own samples (the server sums them up; counted here if it did not). */
function useCells(probe: QuirkProbe, launch: QuirkLaunch | null): QuirkProbe {
  const dataset = useDataset();
  const other = Boolean(launch) && probe.last?.launch_id !== launch?.launch_id;
  const asked = !launch?.probes || launch.probes.includes(probe.id);
  const detail = useProbe(dataset, probe.id, launch?.launch_id ?? "", { enabled: other && asked });
  if (!other) return probe;
  if (!asked || !detail.data) return { ...probe, cells: [] };
  const cells = detail.data.probe?.cells?.length ? detail.data.probe.cells : cellsFromSamples(detail.data.samples);
  return { ...probe, cells };
}

function Row({ probe: raw, launch, columns, open, model, onOpen }: { probe: QuirkProbe; launch: QuirkLaunch | null; columns: string[]; open: boolean; model: string; onOpen: (probe: string | null, model?: string) => void }) {
  const probe = useCells(raw, launch);
  const launchId = launch?.launch_id ?? "";
  const named = (probe.target ?? "").trim();
  // "all" (or nothing) is a general probe: no one model inspired it
  const target = columns.includes(named) ? named : "";
  return (
    <li className={`qk-item${open ? " is-open" : ""}`} data-quirks-probe={probe.id}>
      <div className={`qk-row${columns.every((key) => cellState(cellFor(probe, key)) === "none") ? " is-unrun" : ""}`}>
        <button type="button" className="qk-probe" aria-expanded={open} aria-controls={open ? `qk-detail-${probe.id}` : undefined} onClick={() => onOpen(open && !model ? null : probe.id, "")}>
          <span className="qk-chev" aria-hidden="true" />
          <span className="qk-probe-text">
            <span className="qk-probe-title">{probe.title}</span>
            <span className="qk-probe-hyp">{probe.hypothesis}</span>
            {target ? (
              <span className="qk-inspired">
                inspired by <ModelChip model={target} />
              </span>
            ) : null}
          </span>
        </button>
        {columns.map((key) => {
          const cell = cellFor(probe, key);
          const state = cellState(cell);
          const on = open && model === key;
          const metric = cellMetric(cell);
          if (state === "none") {
            return (
              <span key={key} className="qk-cell qk-cell--none" data-quirks-cell={`${probe.id}-${key}`}>
                <span className="qk-cell-model">{key}</span>
                <span className="qk-cell-none">{launch ? "not in this run" : "not run yet"}</span>
              </span>
            );
          }
          return (
            <button
              key={key}
              type="button"
              className={`qk-cell qk-cell--${state}${on ? " is-on" : ""}`}
              aria-pressed={on}
              aria-label={`${probe.title}, ${key}: ${VERDICT_WORD[state]}, ${cell?.quirk_count ?? 0} of ${cell?.n ?? 0}`}
              title={cell?.quote ? `“${cell.quote}”` : undefined}
              onClick={() => onOpen(on ? null : probe.id, key)}
              data-quirks-cell={`${probe.id}-${key}`}
            >
              <span className="qk-cell-model">{key}</span>
              <span className="qk-cell-top">
                <VerdictTag state={state} />
                <span className="qk-count">
                  {cell?.quirk_count ?? 0}/{cell?.n ?? 0}
                </span>
              </span>
              {metric ? (
                <span className="qk-cell-metric">
                  <b>{metric}</b>
                  {cell?.metric_label ? ` ${cell.metric_label}` : ""}
                </span>
              ) : null}
            </button>
          );
        })}
      </div>
      {open ? <Detail probe={probe} launchId={launchId} columns={columns} model={model} onModel={(next) => onOpen(probe.id, next)} /> : null}
    </li>
  );
}

export default function Quirks() {
  const dataset = useDataset();
  const client = useQueryClient();
  const { search } = useLoc();
  const launchId = search.get("launch") ?? "";
  const openId = search.get("probe") ?? "";
  const model = search.get("model") ?? "";

  const list = useQuirks(dataset);
  const jobQuery = useQuirksJob();
  const job = jobQuery.data ?? null;
  const running = job?.status === "running";
  const [estimate, setEstimate] = useState<QuirkEstimate | null>(null);

  // when the job ends the grid is stale, and the newest launch is the one to look at
  const wasRunning = useRef(false);
  useEffect(() => {
    if (running) wasRunning.current = true;
    else if (wasRunning.current) {
      wasRunning.current = false;
      setParams({ launch: null });
      void client.invalidateQueries({ queryKey: [...QUIRKS_KEY, "list"] });
      void client.invalidateQueries({ queryKey: [...QUIRKS_KEY, "probe"] });
    }
  }, [running, client]);

  const data = list.data;
  const columns = data ? modelColumns(data.probes) : [];
  const launches = data?.launches ?? [];
  const anyRun = Boolean(data?.probes.some((p) => p.cells?.some((c) => c.n > 0)));
  const picked = launches.find((l) => l.launch_id === launchId) ?? null;
  const current = picked ?? launches[0];

  // a quote on the strip opens its row and brings it into view
  const scrollTo = useRef<string | null>(null);
  useEffect(() => {
    if (!scrollTo.current || scrollTo.current !== openId) return;
    scrollTo.current = null;
    document.querySelector(`[data-quirks-probe="${CSS.escape(openId)}"]`)?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [openId]);

  const open = (probe: string | null, next = "") => setParams({ probe, model: probe && next ? next : null });
  const refreshJob = () => void client.invalidateQueries({ queryKey: [...QUIRKS_KEY, "job"] });
  const control = (prominent: boolean) =>
    data ? (
      <RunControl
        list={data}
        columns={columns}
        job={job}
        prominent={prominent}
        onLaunched={(started, est) => {
          setEstimate(est);
          client.setQueryData([...QUIRKS_KEY, "job"], started);
          refreshJob();
        }}
      />
    ) : null;

  return (
    <Page eyebrow="Experiment" title="Quirks" lead="Quick chat tests for the odd habits each model showed in its runs.">
      <div className="qk" data-tour="quirks-main">
        {list.isError && !data ? (
          <ErrorState error={list.error} what="Quirks" />
        ) : !data ? (
          <Loading label="Collecting the quirks" />
        ) : (
          <>
            {running && job ? (
              <Progress job={job} estimate={estimate} onChanged={refreshJob} />
            ) : (
              <div className="qk-bar">
                {launches.length ? (
                  <div className="qk-launch">
                    <Select
                      label="Run"
                      value={picked?.launch_id ?? ""}
                      onChange={(value) => setParams({ launch: value || null })}
                      placeholder="latest results"
                      options={launches.map((l) => ({ value: l.launch_id, label: `${fmtTime(l.started, "minute").slice(5, 16)}${l.probes?.length && l.probes.length < data.probes.length ? ` · ${plural(l.probes.length, "probe")}` : ""}`, title: `${fmtTime(l.started, "minute")} · ${l.launch_id}` }))}
                    />
                    {current ? (
                      <span className="qk-launch-note">
                        {picked ? "" : `last run ${fmtTime(current.started, "minute").slice(5, 16)}${current.cost_usd || LAUNCH_WORDS[current.status] ? " · " : ""}`}
                        {current.cost_usd ? `cost ${current.cost_usd > 0 && current.cost_usd < 0.01 ? "under 1 cent" : fmtUsd(current.cost_usd)}` : ""}
                        {LAUNCH_WORDS[current.status] ? `${current.cost_usd ? " · " : ""}${LAUNCH_WORDS[current.status]}` : ""}
                      </span>
                    ) : null}
                  </div>
                ) : (
                  <p className="qk-none-line">{plural(data.probes.length, "probe")}, none run yet.</p>
                )}
                {control(!anyRun)}
              </div>
            )}

            {data.error && !/unknown table|does ?n.t exist|no such table/i.test(data.error) ? (
              <p className="qk-fail" role="alert">
                The results cannot be read right now, so only the probes are listed. {data.error}
              </p>
            ) : null}

            <div className={`qk-body${list.isPlaceholderData ? " is-stale" : ""}`}>
              {anyRun ? <Fun picks={funPicks(data.probes)} onOpen={(probe, key) => { scrollTo.current = probe; open(probe, key); }} /> : null}

              {data.probes.length ? (
                <section className="qk-grid" aria-label="Probes by model" style={{ "--qk-cols": columns.length } as CSSProperties}>
                  <div className="qk-row qk-row--head" aria-hidden="true">
                    <span className="qk-head-probe">Probe</span>
                    {columns.map((key) => (
                      <span key={key} className="qk-head-model">
                        {key}
                      </span>
                    ))}
                  </div>
                  <ul className="qk-list">
                    {data.probes.map((probe) => (
                      <Row key={probe.id} probe={probe} launch={picked} columns={columns} open={openId === probe.id} model={model} onOpen={open} />
                    ))}
                  </ul>
                </section>
              ) : (
                <p className="qk-none-line">No probes are set up yet.</p>
              )}
            </div>
          </>
        )}
      </div>
    </Page>
  );
}
