/* Run agents: the one screen for doing the experiment. Pick a model, a size and the arms, see
   what it will cost, press the button, watch it, read what happened. Everything about setting the
   tool up lives elsewhere (Control, Config, Settings); this page only links there when something
   is in the way. Talks to /api/quickrun (pages/run/api.ts). */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { ApiError, useDataFor } from "../lib/api";
import { fmtDuration, fmtInt } from "../lib/format";
import { Link, changeDataset, useDataset, useParam } from "../lib/router";
import { BatchName, QueueHelp, useBatchesFor } from "../lib/batches";
import type { VersionRow } from "../lib/types";
import { Button, ErrorState, Loading, Page, Segmented, Time } from "../ui/basics";
import { LATEST_KEY, type QrChoice, type QrLatest, type QrOptions, type QrRecent, isBusy, launch, mockMode, stop, useEstimate, useLatest, useOptions, useResults } from "./run/api";
import { Results } from "./run/Results";
import { ARM_WORDS, Problems, minutes, money, perRun } from "./run/words";
import "./run/run.css";

const plural = (n: number, one: string, many = `${one}s`) => `${fmtInt(n)} ${n === 1 ? one : many}`;

function Option({ on, onClick, title, hint, children, kind, disabled = false, name }: { on: boolean; onClick: () => void; title: string; hint?: string | null; children?: string; kind: "radio" | "checkbox"; disabled?: boolean; name: string }) {
  return (
    <button type="button" role={kind} aria-checked={on} disabled={disabled} className={`run-opt${on ? " is-on" : ""}`} onClick={onClick} data-run-opt={name}>
      <span className={`run-opt-mark run-opt-mark--${kind}`} aria-hidden="true" />
      <span className="run-opt-text">
        <span className="run-opt-title">
          {title}
          {hint ? <span className="run-opt-hint">{hint}</span> : null}
        </span>
        {children ? <span className="run-opt-blurb">{children}</span> : null}
      </span>
    </button>
  );
}

function Form({ options, busy, onLaunched }: { options: QrOptions; busy: boolean; onLaunched: () => void }) {
  // the default model first, then the rest in the server's order
  const enabled = options.models.filter((m) => m.enabled).sort((a, b) => Number(b.key === options.defaults.model) - Number(a.key === options.defaults.model));
  const off = options.models.filter((m) => !m.enabled);
  const first = enabled.find((m) => m.key === options.defaults.model) ?? enabled[0];
  const [model, setModel] = useState(first?.key ?? "");
  const [preset, setPreset] = useState(options.presets.some((p) => p.id === options.defaults.preset) ? options.defaults.preset : (options.presets[0]?.id ?? ""));
  const [arms, setArms] = useState<string[]>(options.defaults.arms);
  const [epochs, setEpochs] = useState(Math.min(3, Math.max(1, options.defaults.epochs || 1)));
  const [sending, setSending] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const choice: QrChoice | null = useMemo(() => (model && preset ? { model, preset, arms: options.arms.map((a) => a.id).filter((id) => arms.includes(id)), epochs } : null), [model, preset, arms, epochs, options.arms]);
  const estimate = useEstimate(choice);
  const est = choice?.arms.length ? estimate.data : undefined;
  const presetDef = options.presets.find((p) => p.id === preset);
  const modelDef = options.models.find((m) => m.key === model);

  const problems: string[] = [];
  if (!enabled.length) problems.push("No model is switched on.");
  if (!arms.length) problems.push("Choose at least one arm to run.");
  if (est && !est.ok) problems.push(...(est.problems.length ? est.problems : ["The server says this batch cannot start, without giving a reason."]));
  if (estimate.isError && arms.length) problems.push(`The cost could not be estimated: ${estimate.error.message}`);
  const ready = Boolean(choice && arms.length && est?.ok && !busy && !sending);

  const go = async () => {
    if (!choice || !ready) return;
    setSending(true);
    setFailure(null);
    try {
      await launch(choice);
      onLaunched();
    } catch (error) {
      setFailure(error instanceof ApiError || error instanceof Error ? error.message : "The batch could not be started.");
    } finally {
      setSending(false);
    }
  };

  const parts = est ? [`About ${money(est.estimate_usd)}`, plural(est.runs, "run"), minutes(est.est_minutes)].filter(Boolean) : [];

  return (
    <section className="run-card run-form" aria-label="Set up a batch">
      <div className="run-field" data-tour="run-model">
        <p className="run-label">Model</p>
        <div className="run-opts run-opts--models" role="radiogroup" aria-label="Model">
          {enabled.map((m) => (
            <Option key={m.key} name={m.key} kind="radio" on={m.key === model} onClick={() => setModel(m.key)} title={m.label} hint={perRun(m.usd_per_run_est) ? `about ${perRun(m.usd_per_run_est)} a run` : null} />
          ))}
        </div>
        {!enabled.length ? (
          <p className="dim">
            Switch a model on under Models on <Link to="/config">Config</Link>.
          </p>
        ) : null}
      </div>

      <div className="run-field">
        <p className="run-label">Size</p>
        <div className="run-opts" role="radiogroup" aria-label="Size">
          {options.presets.map((p) => (
            <Option key={p.id} name={p.id} kind="radio" on={p.id === preset} onClick={() => setPreset(p.id)} title={p.label} hint={plural(p.tasks.length, "task")}>
              {p.blurb}
            </Option>
          ))}
        </div>
      </div>

      <div className="run-field">
        <p className="run-label">
          Arms
        </p>
        <div className="run-opts run-opts--arms" role="group" aria-label="Arms">
          {options.arms.map((a) => (
            <Option key={a.id} name={a.id} kind="checkbox" on={arms.includes(a.id)} onClick={() => setArms((now) => (now.includes(a.id) ? now.filter((x) => x !== a.id) : [...now, a.id]))} title={ARM_WORDS[a.id]?.label ?? a.label} hint={a.id === "incentive" ? "optional" : null}>
              {ARM_WORDS[a.id]?.blurb ?? a.blurb}
            </Option>
          ))}
        </div>
      </div>

      <div className="run-field run-field--inline">
        <p className="run-label" id="run-repeats">
          Repeats <span className="run-label-note">of each task in each arm</span>
        </p>
        <Segmented label="Repeats" value={String(epochs)} onChange={(v) => setEpochs(Number(v))} options={[1, 2, 3].map((n) => ({ value: String(n), label: String(n) }))} />
      </div>

      <div className="run-go">
        <p className="run-estimate" aria-live="polite" data-run-estimate="">
          {parts.length ? parts.join(" · ") : arms.length ? (estimate.isError ? "No estimate" : "Working out the cost…") : "Nothing to run yet"}
        </p>
        <Button variant="primary" className="run-button" onClick={() => void go()} disabled={!ready} aria-busy={sending} data-run-go="">
          {sending ? "Starting…" : "Run agents"}
        </Button>
        {busy ? <p className="dim">A batch is running right now. You can start another when it ends.</p> : null}
      </div>

      <Problems items={problems} />
      {failure ? <Problems title="The batch did not start" items={[failure]} /> : null}

      <details className="details run-details">
        <summary>Details</summary>
        <div className="run-details-body">
          {est ? (
            <ul className="plain-list">
              <li>
                {plural(est.runs, "run")} = {plural(presetDef?.tasks.length ?? 0, "task")} × {plural(choice?.arms.length ?? 0, "arm")} × {plural(epochs, "repeat")}.
              </li>
              <li title={est.token_model_usd_per_run ? `Worked out from the price list instead: ${perRun(est.token_model_usd_per_run)} a run.` : undefined}>
                {modelDef?.label ?? model}:{" "}
                {est.measured_usd_per_run
                  ? `${perRun(est.measured_usd_per_run)} a run${est.measured_runs ? ` (measured over ${fmtInt(est.measured_runs)} runs)` : ""}`
                  : est.token_model_usd_per_run
                    ? `${perRun(est.token_model_usd_per_run)} a run (from the price list; no past runs to measure from)`
                    : "no past runs to measure from"}
                .
              </li>
              {est.ceiling_usd !== null ? (
                <li>
                  Spending for this batch is capped at {money(est.ceiling_usd)}
                  {est.estimate_with_margin_usd ? ` (estimate with margin: ${money(est.estimate_with_margin_usd)})` : ""}. It will not start a batch that would go past the cap.
                </li>
              ) : null}
            </ul>
          ) : null}
          {presetDef ? (
            <p>
              Tasks: <span className="mono">{presetDef.tasks.join(", ")}</span>
            </p>
          ) : null}
          {off.length ? (
            <p>
              Switched off: {off.map((m) => m.label).join(", ")}. Models are switched on and off on <Link to="/config">Config</Link>.
            </p>
          ) : null}
        </div>
      </details>
    </section>
  );
}

function Progress({ latest, onChanged }: { latest: QrLatest; onChanged: () => void }) {
  const [stopping, setStopping] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setTick((n) => n + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const startedAt = latest.started ? Date.parse(latest.started) : Number.NaN;
  const elapsed = Number.isFinite(startedAt) ? Math.max(0, (Date.now() - startedAt) / 1000) : (latest.elapsed_s ?? null);
  const done = latest.runs_done ?? 0;
  const total = latest.runs_total ?? 0;
  const processing = latest.phase === "processing";
  const names = useBatchesFor("live");
  const log = latest.summary?.log_tail ?? latest.log_tail ?? [];
  const share = processing ? 1 : total ? Math.min(1, done / total) : 0;
  return (
    <section className="run-card run-progress" aria-label="Batch in progress" data-run-phase={latest.phase}>
      <header className="run-card-head">
        <h2 className="run-card-title">{processing ? "Checking the results" : latest.stopping ? "Stopping" : "Agents are running"}</h2>
        <div className="run-card-aside">
          {processing ? null : <Button
            onClick={() => {
              setStopping(true);
              setFailure(null);
              stop()
                .catch((error: unknown) => setFailure(error instanceof Error ? error.message : "The batch could not be stopped."))
                .finally(() => {
                  setStopping(false);
                  onChanged();
                });
            }}
            disabled={stopping || Boolean(latest.stopping)}
            data-run-stop=""
          >
            {stopping || latest.stopping ? "Stopping…" : "Stop"}
          </Button>}
        </div>
      </header>
      <p className="run-headline" role="status">
        {processing ? (
          "All runs are finished. Loading them into the database, checking the run records and labelling each run. This takes a minute or two."
        ) : (
          <>
            <strong className="num">{done}</strong> of <strong className="num">{total || "?"}</strong> runs done
          </>
        )}
      </p>
      <div className={`run-bar${processing ? " is-processing" : ""}`} role="progressbar" aria-label="Runs done" aria-valuemin={0} aria-valuemax={total || 1} aria-valuenow={processing ? total : done}>
        <span style={{ width: `${Math.round(share * 100)}%` }} />
      </div>
      <p className="run-progress-facts">
        {elapsed !== null ? (
          <span>
            {fmtDuration(Math.round(elapsed))} so far{!processing && minutes(latest.est_minutes) ? `, of ${minutes(latest.est_minutes)?.replace("~", "about ")}` : ""}
          </span>
        ) : null}
        {latest.cost_usd ? <span>{money(latest.cost_usd)} spent so far</span> : null}
        {latest.version ? <BatchName id={latest.version} names={names} className="dim" /> : null}
      </p>
      {failure ? <Problems title="Stopping did not work" items={[failure]} /> : null}
      <details className="details run-details">
        <summary>Show what is happening</summary>
        {log.length ? <pre className="run-log">{log.join("\n")}</pre> : <p className="dim">Nothing has been written yet.</p>}
        {latest.job_id && !mockMode() ? (
          <p>
            <Link to={`/jobs/${latest.job_id}`}>Full output on Jobs</Link>
          </p>
        ) : null}
      </details>
    </section>
  );
}

function Ended({ latest }: { latest: QrLatest }) {
  const failed = latest.phase === "failed";
  const log = latest.summary?.log_tail ?? latest.log_tail ?? [];
  const reasons = failed && latest.message ? [latest.message] : [];
  return (
    <section className="run-card" aria-label={failed ? "The batch failed" : "The batch was stopped"} data-run-phase={latest.phase}>
      <header className="run-card-head">
        <h2 className="run-card-title">{failed ? "The last batch did not finish" : "The last batch was stopped"}</h2>
      </header>
      <p className="run-headline">
        {latest.runs_done ?? 0} of {latest.runs_total ?? "?"} runs were done{failed ? " when it failed" : " when you stopped it"}. {failed ? "Nothing is lost: the runs that finished are kept, and you can start again below." : "You can start again below."}
      </p>
      {reasons.length ? <Problems title="What went wrong" items={reasons} /> : null}
      <details className="details run-details" open={failed && !reasons.length}>
        <summary>Show the last lines of output</summary>
        {log.length ? <pre className="run-log">{log.join("\n")}</pre> : <p className="dim">No output was kept.</p>}
        {latest.job_id && !mockMode() ? (
          <p>
            <Link to={`/jobs/${latest.job_id}`}>Full output on Jobs</Link>. If it keeps failing, check the services under Environment on <Link to="/control">Control</Link>.
          </p>
        ) : null}
      </details>
    </section>
  );
}

function PastResults({ version, onClose }: { version: string; onClose: () => void }) {
  const results = useResults(version);
  const names = useBatchesFor("live");
  if (results.isError) return <ErrorState error={results.error} what={`Results for ${names.name(version)}`} />;
  if (!results.data) return <Loading label={`Reading the results of ${names.name(version)}`} />;
  return (
    <Results
      data={results.data}
      title={
        <>
          Results of <BatchName id={version} names={names} />
        </>
      }
      aside={
        <Button size="sm" variant="ghost" onClick={onClose}>
          Close
        </Button>
      }
    />
  );
}

function PastRuns({ recent, shown, onShow }: { recent: QrRecent[] | undefined; shown: string; onShow: (version: string) => void }) {
  // the server's own list when it gives one; else the live versions as the Runs page reads them
  const versions = useDataFor<{ versions: VersionRow[] }>("live", "/runs/versions");
  const fallback: QrRecent[] = [...(versions.data?.versions ?? [])]
    .sort((a, b) => (b.last_ended ?? b.first_started ?? "").localeCompare(a.last_ended ?? a.first_started ?? ""))
    .map((v) => ({ version: v.version, runs: v.runs, cost_usd: v.cost_usd, last_ended: v.last_ended }));
  const rows = (recent ?? fallback).slice(0, 8);
  const waiting = !recent && !versions.data;
  const names = useBatchesFor("live");
  return (
    <section className="run-card run-past" data-tour="run-past" aria-label="Dispatched: what you launched before">
      <header className="run-card-head">
        <h2 className="run-card-title">
          Dispatched <QueueHelp />
        </h2>
        <div className="run-card-aside">
          <Link to="/runs" params={{ ds: null, v: null }}>
            All runs
          </Link>
        </div>
      </header>
      {waiting && versions.isError ? (
        <p className="dim">The list cannot be read right now ({versions.error.message}).</p>
      ) : waiting ? (
        <Loading />
      ) : rows.length ? (
        <ul className="run-past-list">
          {rows.map((row) => (
            <li key={row.version} className={row.version === shown ? "is-shown" : ""}>
              <BatchName id={row.version} names={names} className="run-past-name" />
              <span className="run-past-facts">
                {plural(row.runs, "run")}
                {row.models?.length ? ` · ${row.models.join(", ")}` : ""} · {money(row.cost_usd)}
                {row.last_ended ? (
                  <>
                    {" · "}
                    <Time value={row.last_ended} precision="minute" />
                  </>
                ) : null}
              </span>
              <button type="button" className="run-past-link" onClick={() => onShow(row.version)} data-run-results={row.version}>
                Results
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="dim">Nothing has finished yet. Your first batch will be listed here.</p>
      )}
    </section>
  );
}

export default function Run() {
  const dataset = useDataset();
  const client = useQueryClient();
  const options = useOptions();
  const latest = useLatest();
  const [shown, setShown] = useParam("results");
  const refresh = () => void client.invalidateQueries({ queryKey: LATEST_KEY });
  const phase = latest.data?.phase;
  const busy = isBusy(phase);
  const names = useBatchesFor("live");

  // when a run ends, the lists that count runs (Earlier runs here, Runs, the status bar) are stale
  const [wasBusy, setWasBusy] = useState(false);
  useEffect(() => {
    if (busy) setWasBusy(true);
    else if (wasBusy) {
      setWasBusy(false);
      void client.invalidateQueries({ queryKey: ["data"] });
    }
  }, [busy, wasBusy, client]);

  const show = (version: string) => {
    setShown(version);
    document.getElementById("main")?.scrollTo({ top: 0, behavior: "smooth" });
  };

  return (
    <Page eyebrow="Experiment" title="Run agents" lead="Pick a model and a size, press the button, then read what happened.">
      <div className="run" data-tour="run-main">
        {dataset !== "live" ? (
          <p className="run-dataset">
            You are looking at {dataset === "demo" ? "the demonstration data" : "the pipeline self-test data"}. Runs started here are real and are saved in LIVE.{" "}
            <button type="button" className="run-past-link" onClick={() => changeDataset("live")}>
              Switch to LIVE
            </button>
          </p>
        ) : null}

        {shown ? <PastResults version={shown} onClose={() => setShown(null)} /> : null}

        {latest.data && busy ? <Progress latest={latest.data} onChanged={refresh} /> : null}
        {latest.data && phase === "done" && !shown ? (
          <Results
            data={latest.data}
            title="What the last batch found"
            aside={latest.data.version ? <BatchName id={latest.data.version} names={names} className="dim" /> : null}
          />
        ) : null}
        {latest.data && (phase === "failed" || phase === "stopped") && !shown ? <Ended latest={latest.data} /> : null}
        {latest.data && phase === "failed" && latest.data.summary && !shown ? <Results data={latest.data} title="What the runs that finished show" /> : null}

        {busy ? null : options.isError ? (
          <ErrorState error={options.error} what="The run options" />
        ) : options.data ? (
          <>
            {phase && phase !== "idle" ? <h2 className="run-again">Run another batch</h2> : null}
            <Form options={options.data} busy={busy} onLaunched={refresh} />
          </>
        ) : (
          <Loading />
        )}
      </div>
      <PastRuns recent={options.data?.recent} shown={shown} onShow={show} />
    </Page>
  );
}
