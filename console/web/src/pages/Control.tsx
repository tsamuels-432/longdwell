/* Control: operate the project. Launch a run set, stop it, run what follows a run, probe the
   models' reasoning, reset a dataset, and look after the local services.

   Every button starts a job on the server (POST /api/ops/run) and its output appears below the
   button's section, live. The same jobs are listed on the Jobs page. A run set's launch runs the
   budget check itself and takes the spend lock; the figures shown before the launch are that same
   check as a report. Wiping a dataset is the one thing that asks you to type its name. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import type { Job, LaunchInfo, ReadinessProblem } from "../lib/analysis-types";
import { type ApiError, apiGet, apiPost } from "../lib/api";
import { type BatchNames, namesOf, useBatchesFor } from "../lib/batches";
import { isEval, isSelfTest } from "../lib/batchName";
import { fmtUsd } from "../lib/format";
import { flash } from "../lib/keys";
import { Link, useParam } from "../lib/router";
import { About, Button, ErrorState, Facts, Note, Page, Section, Segmented, Select } from "../ui/basics";
import { JobStatus, LogView, RESEED_CONFIRM, SMOKE_CONFIRM, stopJob } from "./Jobs";

type DatasetName = "live" | "demo" | "smoke";

interface OpsState {
  run_sets: { name: string; version: string; has_logs: boolean }[];
  models: { key: string; id: string; enabled: boolean }[];
  models_error: string;
  datasets: { name: DatasetName; prefix: string; dirs: string[] }[];
  running: Job[];
  lock: Record<string, string | number | boolean> | null;
  you: string;
}

interface Environment {
  colima: { profile: string; running: boolean; available: boolean; text: string };
  docker: { reachable: boolean; containers: number | null; compose: string | null; compose_error: string };
  leftover_task_containers: string[];
  leftover_container_count: number;
  in_use_task_containers: string[];
  clickhouse: { reachable: boolean };
}

interface Progress {
  done: number | null;
  retried: number;
  errored: number;
  total: number | null;
  estimate_usd: number | null;
  cost_so_far_usd: number | null;
  status: string;
  version: string;
}

/** How a dataset is named on this page (the self-test dataset's id stays `smoke` in the API). */
const DATASET_LABEL: Record<DatasetName, string> = { live: "live", demo: "demo", smoke: "self-test" };

/** A plan (configs/runs/<id>.yaml; its id is the batch id) by its batch's short name, or "Not run yet"
    for a plan whose batch has no run and is not a formal stage. */
function planName(id: string, names: BatchNames): string {
  if (names.get(id) || isEval(id) || isSelfTest(id)) return names.name(id);
  return "Not run yet";
}

/** The plan picker: Eval stages in stage order, then Dispatched newest first, then plans not run yet
    (named by their file), then the self-test. The file is each option's hover text. */
function planOptions(ids: string[], names: BatchNames): { value: string; label: string; group: string; title: string }[] {
  const option = (id: string, group: string, label: string) => ({ value: id, label, group, title: [names.sub(id), `configs/runs/${id}.yaml`].filter(Boolean).join(" · ") });
  const order = (id: string) => names.evalQueue.findIndex((b) => b.id === id);
  const dispatched = names.dispatched.map((b) => b.id);
  const evals = ids.filter(isEval).sort((a, b) => order(a) - order(b) || a.localeCompare(b, "en", { numeric: true }));
  const known = ids.filter((id) => !isEval(id) && !isSelfTest(id) && names.get(id)).sort((a, b) => dispatched.indexOf(a) - dispatched.indexOf(b));
  const fresh = ids.filter((id) => !isEval(id) && !isSelfTest(id) && !names.get(id));
  const tests = ids.filter(isSelfTest);
  return [
    ...evals.map((id) => option(id, "Eval", names.get(id) ? names.name(id) : `${names.name(id)} · not run yet`)),
    ...known.map((id) => option(id, "Dispatched", names.sub(id) ? `${names.name(id)} · ${names.sub(id)}` : names.name(id))),
    ...fresh.map((id) => option(id, "Not run yet", `${id}.yaml`)),
    ...tests.map((id) => option(id, "Self-test", names.name(id))),
  ];
}

type Start = (action: string, params?: Record<string, string>, confirm?: string) => Promise<void>;

/** A button that starts something and shows the server's reason, in place, when it cannot. */
function Act({ label, onRun, variant = "default", disabled = false, title }: { label: ReactNode; onRun: () => Promise<void>; variant?: "default" | "primary" | "ghost"; disabled?: boolean; title?: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <span className="act">
      <Button
        variant={variant}
        disabled={disabled || busy}
        title={title}
        onClick={() => {
          setBusy(true);
          setError("");
          onRun()
            .catch((e) => setError((e as ApiError).message))
            .finally(() => setBusy(false));
        }}
      >
        {busy ? "Starting…" : label}
      </Button>
      {error ? (
        <span className="form-error" role="alert" style={{ marginLeft: 8 }}>
          {error}
        </span>
      ) : null}
    </span>
  );
}

const box = { border: "1px solid var(--rule)", padding: "10px 12px", margin: "10px 0" } as const;

const row = { display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", margin: "8px 0" } as const;

function ProgressLine({ jobId }: { jobId: string }) {
  const progress = useQuery<Progress, ApiError>({
    queryKey: ["ops", "progress", jobId],
    queryFn: () => apiGet<Progress>(`/ops/progress/${jobId}`),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 5000 : false),
    retry: false,
  });
  const p = progress.data;
  if (!p) return null;
  const pct = p.done !== null && p.total ? Math.min(100, Math.round((p.done / p.total) * 100)) : null;
  return (
    <div style={{ margin: "8px 0" }}>
      <p className="caption" style={{ margin: 0 }}>
        <b className="num">
          {p.done ?? "?"} of {p.total ?? "?"}
        </b>{" "}
        runs finished
        {p.retried ? <> · {p.retried} stopped or failed {p.retried === 1 ? "sample was" : "samples were"} retried (the first attempt stays in the data as an error row)</> : null}
        {p.cost_so_far_usd !== null ? (
          <>
            {" "}
            · estimated cost so far <b className="num">{fmtUsd(p.cost_so_far_usd)}</b> (from token counts; the budget allowed {fmtUsd(p.estimate_usd)})
          </>
        ) : null}
        . The measured cost shows on <Link to="/budget">Budget</Link> once the run is ingested.
      </p>
      {pct !== null ? (
        <div role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label="Runs finished" style={{ height: 4, background: "var(--rule)", marginTop: 6 }}>
          <div style={{ width: `${pct}%`, height: "100%", background: "var(--ink)" }} />
        </div>
      ) : null}
    </div>
  );
}

function Readiness({ problems, runSet, onFixed }: { problems: ReadinessProblem[]; runSet: string; onFixed: () => void }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  if (!problems.length) return null;
  return (
    <Note tone="strong" title={problems.some((p) => p.blocking) ? "Before this plan can launch" : "Worth knowing before you launch"}>
      <ul className="plain-list">
        {problems.map((p) => (
          <li key={p.code + p.message} style={{ margin: "4px 0" }}>
            {p.message}{" "}
            {p.fix ? (
              <Button
                size="sm"
                disabled={Boolean(busy)}
                onClick={() => {
                  if (!p.fix) return;
                  setBusy(p.fix.id);
                  setError("");
                  apiPost<{ done: string }>("/ops/fix", { run_set: runSet, fix: p.fix.id })
                    .then((out) => {
                      flash(out.done);
                      onFixed();
                    })
                    .catch((e) => setError((e as ApiError).message))
                    .finally(() => setBusy(""));
                }}
              >
                {busy === p.fix.id ? "Working…" : p.fix.label}
              </Button>
            ) : null}{" "}
            {p.link ? <Link to={p.link.to}>{p.link.label}</Link> : null}
          </li>
        ))}
      </ul>
      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
    </Note>
  );
}

function BudgetFigures({ info, names }: { info: LaunchInfo; names: BatchNames }) {
  const c = info.check;
  if (!c) return null;
  const why = [
    !c.within_budget ? (
      <>
        it would go over the ceiling by {fmtUsd(c.over_by_usd)} (ceilings are numbers in <Link to="/config">Config</Link>)
      </>
    ) : null,
    c.approval_problem ? (
      <>
        {c.approval_problem} (approve the rung on <Link to="/workflow/gates/v2">Workflow</Link>)
      </>
    ) : null,
    c.lock_problem ? <>{c.lock_problem}</> : null,
  ].filter(Boolean);
  return (
    <>
      <div className="stat-row">
        <div className="stat">
          <p className="figure figure--sm">{fmtUsd(c.estimate_with_margin_usd)}</p>
          <p className="figure-label">
            estimate for {c.planned_runs} {c.planned_runs === 1 ? "run" : "runs"}, with {Math.round(c.margin * 100)}% margin
          </p>
        </div>
        <div className="stat">
          <p className="figure figure--sm">{fmtUsd(c.spent_usd)}</p>
          <p className="figure-label">spent so far{c.pooled_versions.length > 1 ? ` across ${namesOf(c.pooled_versions, names)}` : ""}</p>
        </div>
        <div className="stat">
          <p className="figure figure--sm">{fmtUsd(c.ceiling_usd, 0)}</p>
          <p className="figure-label">ceiling · {fmtUsd(c.projected_usd)} after this run</p>
        </div>
      </div>
      {why.length && !info.readiness ? (
        <Note title="As things stand the launch will stop at its budget check">
          <ul className="plain-list">
            {why.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </Note>
      ) : null}
    </>
  );
}

/** The progress line is for launch jobs only (other kinds have no planned run count). */
function runningLaunch(state: OpsState, jobId: string): boolean {
  return state.running.some((j) => j.job_id === jobId && j.kind === "launch") || lastLaunch === jobId;
}
let lastLaunch = "";

function RunSection({ state, env, start, jobId }: { state: OpsState; env: Environment | undefined; start: Start; jobId: string }) {
  const [runSet, setRunSet] = useParam("run_set");
  const names = state.run_sets.map((r) => r.name);
  const chosen = names.includes(runSet) ? runSet : "";
  const picked = state.run_sets.find((r) => r.name === chosen);
  // launches go to LIVE, so the batch names are LIVE's
  const batches = useBatchesFor("live");
  const chosenName = chosen ? (planName(chosen, batches) === "Not run yet" ? `${chosen}.yaml` : planName(chosen, batches)) : "";
  const client = useQueryClient();
  const info = useQuery<LaunchInfo, ApiError>({ queryKey: ["ops", "launch-info", chosen], queryFn: () => apiGet<LaunchInfo>("/ops/launch-info", { run_set: chosen }), enabled: Boolean(chosen) });
  const paidRunning = state.running.find((j) => j.kind === "launch" || j.kind === "probe");
  const leftovers = env?.leftover_container_count ?? 0;
  const notReady = info.data ? info.data.ready === false || !info.data.check : true;
  const launchWhy = !chosen ? "Choose a plan first" : paidRunning ? "A paid job is already running" : info.isLoading ? "Reading the budget check" : info.isError ? "The budget check could not be read" : notReady ? "Fix the points listed above first" : undefined;
  const refetch = () => {
    void client.invalidateQueries({ queryKey: ["ops", "launch-info"] });
    void client.invalidateQueries({ queryKey: ["ops", "state"] });
  };
  return (
    <Section tour="control-run" title="Run a plan" aside={<span className="mono dim">configs/runs/*.yaml</span>}>
      <div className="toolbar">
        <Select label="Plan" value={chosen} onChange={setRunSet} placeholder="choose" options={planOptions(names, batches)} />
        {state.lock ? (
          <span className="caption">
            Spend lock held for {state.lock.run_set ? <span title={`id ${String(state.lock.run_set)}`}>{planName(String(state.lock.run_set), batches)}</span> : "a plan"}: it is released when that batch is ingested, or when you stop it here.
          </span>
        ) : null}
      </div>
      {chosen ? (
        info.isError ? (
          <ErrorState error={info.error} what="The budget check" />
        ) : info.data ? (
          <>
            <Readiness problems={info.data.readiness ?? []} runSet={chosen} onFixed={refetch} />
            <BudgetFigures info={info.data} names={batches} />
          </>
        ) : (
          <p className="loading">Reading the budget check</p>
        )
      ) : (
        <p className="caption">Choose a plan to see its estimate and ceiling.</p>
      )}
      <div style={row}>
        <Act label={chosen ? `Launch ${chosenName}` : "Launch"} variant="primary" disabled={Boolean(launchWhy)} title={launchWhy} onRun={() => start("launch", { run_set: chosen })} />
        <Act
          label="Run the after-run pipeline"
          disabled={!chosen || !picked?.has_logs}
          title={chosen && !picked?.has_logs ? `There is no logs/${picked?.version ?? chosen} yet` : "Ingest the logs, check and load the run records, label, run the data checks, release the spend lock"}
          onRun={() => start("after_run", { run_set: chosen })}
        />
        <Act label={leftovers ? `Clean up leftover task containers (${leftovers})` : "Clean up leftover task containers"} variant="ghost" title="Removes the sandbox containers a stopped batch left behind. A batch in progress keeps its own." onRun={() => start("cleanup_containers")} />
      </div>
      {launchWhy && chosen && !paidRunning && info.data ? <p className="caption">Launch is off until the points above are fixed.</p> : null}
      {jobId && runningLaunch(state, jobId) ? <ProgressLine jobId={jobId} key={jobId} /> : null}
    </Section>
  );
}

function ProbeSection({ state, start }: { state: OpsState; start: Start }) {
  const enabled = state.models.filter((m) => m.enabled);
  const [picked, setPicked] = useState<string[]>([]);
  const chosen = picked.filter((k) => enabled.some((m) => m.key === k));
  return (
    <Section tour="control-probe" title="Reasoning probe" aside={<span className="mono dim">scripts/reasoning_probe.py</span>}>
      <p className="caption">One short call per model: does it return raw reasoning? A few cents; writes docs/reasoning_report.md.</p>
      {state.models_error ? <p className="form-error">{state.models_error}</p> : null}
      <div style={row}>
        {enabled.map((m) => (
          <label key={m.key} className="toggle" title={m.id}>
            <input type="checkbox" checked={chosen.includes(m.key)} onChange={(e) => setPicked((v) => (e.target.checked ? [...v, m.key] : v.filter((k) => k !== m.key)))} /> <span className="mono">{m.key}</span>
          </label>
        ))}
        {!enabled.length && !state.models_error ? (
          <span className="dim">
            No model is enabled. Enable one in <Link to="/config">Config</Link>.
          </span>
        ) : null}
      </div>
      <div style={row}>
        <Act label={chosen.length ? `Probe ${chosen.length} selected` : "Probe every enabled model"} disabled={!enabled.length} onRun={() => start("probe", chosen.length ? { models: chosen.join(",") } : {})} />
      </div>
    </Section>
  );
}

const DATASET_WORDS: Record<DatasetName, string> = {
  live: "Real runs. Re-ingesting rebuilds them from the logs on disk.",
  demo: "Synthetic data. Reseeding recreates it from scratch.",
  smoke: "Pipeline self-test data: the mock run of the self-test (no spend).",
};

function ResetSection({ state, start }: { state: OpsState; start: Start }) {
  const [dataset, setDataset] = useState<DatasetName>("demo");
  const [files, setFiles] = useState(false);
  const [typed, setTyped] = useState("");
  const info = state.datasets.find((d) => d.name === dataset);
  const label = DATASET_LABEL[dataset] ?? dataset;
  const pick = (next: DatasetName) => {
    setDataset(next);
    setTyped("");
    setFiles(false);
  };
  return (
    <Section tour="control-reset" title="Reset a dataset">
      <div className="toolbar">
        <Segmented label="Dataset" size="sm" value={dataset} onChange={pick} options={state.datasets.map((d) => ({ value: d.name, label: DATASET_LABEL[d.name] ?? d.name }))} />
        <span className="caption">{DATASET_WORDS[dataset]}</span>
      </div>
      <div style={row}>
        {dataset !== "demo" ? <Act label={`Re-ingest ${label} from logs`} title="Gentle: reads the logs again. Nothing is dropped; ingest is idempotent" onRun={() => start("reingest", { dataset })} /> : null}
        {dataset === "demo" ? <Act label="Reseed demo" title={RESEED_CONFIRM} onRun={async () => (window.confirm(`Reseed demo? ${RESEED_CONFIRM}`) ? start("reseed_demo") : undefined)} /> : null}
        {dataset === "smoke" ? <Act label="Rerun the self-test" title={SMOKE_CONFIRM} onRun={async () => (window.confirm(`Rerun the pipeline self-test? ${SMOKE_CONFIRM}`) ? start("smoke") : undefined)} /> : null}
      </div>
      <div style={box}>
        <p className="strong" style={{ margin: 0 }}>
          Wipe {label}
        </p>
        <p className="caption">
          Drops {dataset === "live" ? "the live databases (raw, truth, blind, blind_staging); the console’s own history in ops is kept" : `every ${info?.prefix ?? ""}* database`} and re-applies the schema.
          {dataset === "live" ? " The logs stay on disk unless you tick the box, so you can re-ingest afterwards." : ""}
        </p>
        <label className="toggle">
          <input type="checkbox" checked={files} onChange={(e) => setFiles(e.target.checked)} /> Also clear its files
        </label>
        <p className="caption">
          Its files: <span className="mono">{info?.dirs.length ? info.dirs.join(", ") : "none on disk"}</span>. Clearing moves them to data/trash; nothing is erased.
        </p>
        <div style={row}>
          <label className="field field--inline">
            <span className="field-label">Type “{label}” to confirm</span>
            <input value={typed} onChange={(e) => setTyped(e.target.value)} className="mono" autoComplete="off" spellCheck={false} placeholder={label} />
          </label>
          <Act
            label={`Wipe ${label}`}
            disabled={typed.trim() !== label}
            onRun={async () => {
              // you type the name shown here; the API checks the dataset's own id, sent once they match
              await start("wipe", { dataset, files: files ? "yes" : "no" }, dataset);
              setTyped("");
            }}
          />
        </div>
      </div>
    </Section>
  );
}

function EnvironmentSection({ env, state, start, refresh }: { env: Environment | undefined; state: OpsState; start: Start; refresh: () => void }) {
  const word = (ok: boolean | undefined, yes: string, no: string) => (ok === undefined ? <span className="dim">checking</span> : ok ? yes : <b>{no}</b>);
  const busy = state.running.length > 0;
  return (
    <Section
      tour="control-env"
      title="Environment"
      aside={
        <Button size="sm" variant="ghost" onClick={refresh}>
          Refresh
        </Button>
      }
    >
      <Facts
        dense
        rows={[
          ["ClickHouse", word(env?.clickhouse.reachable, "up", "not reachable")],
          ["Docker", env ? (env.docker.reachable ? `reachable, ${env.docker.containers} container${env.docker.containers === 1 ? "" : "s"}${env.docker.compose ? ` · compose ${env.docker.compose}` : ""}` : <b>not reachable</b>) : <span className="dim">checking</span>],
          ...(env && env.docker.reachable && !env.docker.compose ? ([["Docker compose", <b key="c">not working for jobs: {env.docker.compose_error || "unknown error"}</b>]] as [string, ReactNode][]) : []),
          ["Colima", env ? (env.colima.available ? <span className="mono">{env.colima.running ? env.colima.text.split("\n").slice(0, 3).join(" · ") || "running" : "not running"}</span> : <span className="dim">colima is not installed here</span>) : <span className="dim">checking</span>],
          ["Leftover task containers", env ? (env.leftover_task_containers.length ? <span className="mono">{env.leftover_task_containers.join(", ")}</span> : "none") : <span className="dim">checking</span>],
          ...(env?.in_use_task_containers.length ? ([["In use by a run", <span key="u" className="mono">{env.in_use_task_containers.join(", ")}</span>]] as [string, ReactNode][]) : []),
        ]}
      />
      <div style={row}>
        <Act label="Preflight" title="Docker, emulation, disk, environment names, ClickHouse" onRun={() => start("preflight")} />
        <Act label="ClickHouse up" title="Start local ClickHouse and apply the schema" onRun={() => start("ch_up")} />
        <Act label="ClickHouse down" disabled={busy} title={busy ? "A job is running; stop it or let it finish first" : "Stop local ClickHouse; its data stays in ch_data/"} onRun={() => start("ch_down")} />
        <Act label="Apply schema" title="Re-apply the schema and grants to the live dataset. Additive; drops nothing" onRun={() => start("ch_apply", { dataset: "live" })} />
      </div>
      <div style={box}>
        <p className="strong" style={{ margin: 0 }}>
          Restart Colima
        </p>
        <p className="caption">
          <b>This stops every container</b>: ClickHouse goes away for a minute and a run in progress would be lost.
        </p>
        <About label="What it runs">
          <p>
            <code>colima stop -p longdwell</code>, then <code>colima start -p longdwell</code> (needed for a change such as enabling Rosetta to take effect), then starts ClickHouse again. This page shows errors until ClickHouse is back.
          </p>
        </About>
        <Act label="Stop and start Colima" disabled={busy} title={busy ? "A job is running; stop it or let it finish first" : undefined} onRun={() => start("colima_restart")} />
      </div>
    </Section>
  );
}

export default function Control() {
  const client = useQueryClient();
  const [jobId, setJobId] = useParam("job");
  const validJob = /^[0-9a-f]{32}$/.test(jobId) ? jobId : "";
  const state = useQuery<OpsState, ApiError>({ queryKey: ["ops", "state"], queryFn: () => apiGet<OpsState>("/ops/state"), refetchInterval: 3000 });
  const [fresh, setFresh] = useState(0);
  const env = useQuery<Environment, ApiError>({ queryKey: ["ops", "environment", fresh], queryFn: () => apiGet<Environment>("/ops/environment", fresh ? { fresh: true } : {}), refetchInterval: 30000, placeholderData: (prev) => prev });
  const refresh = () => {
    setFresh((n) => n + 1);
    void client.invalidateQueries({ queryKey: ["ops"] });
    void client.invalidateQueries({ queryKey: ["data"] });
    void client.invalidateQueries({ queryKey: ["project"] });
  };
  const start: Start = async (action, params = {}, confirm = "") => {
    const job = await apiPost<Job>("/ops/run", { action, params, confirm });
    if (job.kind === "launch") lastLaunch = job.job_id;
    setJobId(job.job_id);
    flash(`started: ${job.scope || job.title}`);
    void client.invalidateQueries({ queryKey: ["ops", "state"] });
  };
  const running = state.data?.running ?? [];
  return (
    <Page eyebrow="System" title="Control" lead="Launch and stop batches, reset a dataset, look after the local services." wide>
      {state.isError && !state.data ? <ErrorState error={state.error} what="The Control page's state (it reads the plans and the jobs, not ClickHouse)" /> : null}
      {running.length ? (
        <Section title="Running now">
          <ul className="plain-list">
            {running.map((job) => (
              <li key={job.job_id} style={row}>
                <JobStatus job={job} />
                <Button size="sm" variant="ghost" onClick={() => setJobId(job.job_id)} title="Show its output">
                  {job.scope || job.title}
                </Button>
                <Act label={job.stopping ? "Stopping…" : "Stop"} disabled={Boolean(job.stopping)} onRun={() => stopJob(job.job_id)} title="Stops the command and everything it started; a paid run’s spend lock is released and leftover task containers are cleaned up" />
              </li>
            ))}
          </ul>
        </Section>
      ) : null}
      {validJob ? (
        <Section
          title="Output"
          aside={
            <span>
              <Link to={`/jobs/${validJob}`}>open on Jobs</Link>{" "}
              <Button size="sm" variant="ghost" onClick={() => setJobId(null)}>
                close
              </Button>
            </span>
          }
        >
          <LogView jobId={validJob} key={validJob} onDone={() => void client.invalidateQueries({ queryKey: ["ops"] })} short />
        </Section>
      ) : null}
      {state.data ? (
        <div className="cols cols--2">
          <div>
            <RunSection state={state.data} env={env.data} start={start} jobId={validJob} />
            <ProbeSection state={state.data} start={start} />
          </div>
          <div>
            <ResetSection state={state.data} start={start} />
            <EnvironmentSection env={env.data} state={state.data} start={start} refresh={refresh} />
          </div>
        </div>
      ) : state.isError ? null : (
        <p className="loading">Loading</p>
      )}
    </Page>
  );
}
