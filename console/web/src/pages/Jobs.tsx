/* Jobs: start a zero-spend command from the server's list and follow it.

   The list of kinds comes from the server (console/api/jobs.py). Parameters are chosen from
   enumerations the server computed; nothing typed here reaches a shell. Paid launches, resets and the
   local services are on the Control page, which reuses the log view exported from here.

   Job output can carry ground truth (labeler counts, check_run_set per-run lines, test output). While
   a Tier 3 review covers the data a job ran on, the API withholds its output (`output_withheld`)
   unless this browser has acknowledged the review (QC R-S-01); status, scope and timing stay. A blind
   set's seed is never shown: the server draws a random one unless one is typed (QC S-05). */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Job, JobKind } from "../lib/analysis-types";
import { grantAck, hasAnyAck } from "../lib/ack";
import { type ApiError, type IncompleteReview, apiGet, apiPost, useProject } from "../lib/api";
import { fmtDuration, fmtTime } from "../lib/format";
import { copyText, flash } from "../lib/keys";
import { Link, href, navigate, useDataset, useLoc } from "../lib/router";
import { Button, Empty, ErrorState, Hash, Icon, Note, Page, Query, Section, Select, Time } from "../ui/basics";

/** Why a job's output is not shown (console/api/jobs.py::output_guard). */
interface Withheld {
  reason: string;
  sets: IncompleteReview[];
  datasets: string[];
}
type JobView = Job & { output_withheld?: Withheld | null };

/** The acknowledgement travels with job reads; the server checks it per dataset the job ran on. */
const ackParam = () => ({ ack: hasAnyAck() });

function WithheldNote({ withheld, onAck }: { withheld: Withheld; onAck: () => void }) {
  const [busy, setBusy] = useState(false);
  const datasets = withheld.datasets.filter((d): d is "live" | "demo" | "smoke" => ["live", "demo", "smoke"].includes(d));
  return (
    <Note tone="strong" title="Output withheld: a blind review of this data is in progress">
      <p>
        {withheld.sets.length
          ? `This job can print ground truth (arm, model, labels) for data that the unfinished Tier 3 review of ${withheld.sets.map((s) => `${s.blind_set} (${s.reviewed} of ${s.queue})`).join(", ")} covers.`
          : withheld.reason}{" "}
        Its status, scope and timing are shown; its output is not, unless you acknowledge the review (recorded in ops.audit_log, for this browser only).
      </p>
      {datasets.length ? (
        <p>
          <Button
            size="sm"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              void Promise.all(datasets.map((d) => grantAck(d))).then((failures) => {
                setBusy(false);
                if (failures.every((f) => f === null)) onAck();
              });
            }}
          >
            I understand: show the output
          </Button>
        </p>
      ) : null}
    </Note>
  );
}

/** `interrupted`: the console restarted while the job ran, so its outcome is unknown (console/api/jobs.py). */
type JobStatusName = Job["status"];
const STATUS_WORD: Record<JobStatusName, string> = { running: "running", passed: "passed", failed: "FAILED", cancelled: "stopped", stopped: "stopped", error: "could not start", interrupted: "interrupted (outcome unknown)" };
const STATUS_ICON: Record<JobStatusName, "check" | "x" | "minus" | "question"> = { running: "minus", passed: "check", failed: "x", cancelled: "minus", stopped: "minus", error: "x", interrupted: "question" };

function statusWord(status: string): string {
  return STATUS_WORD[status as JobStatusName] ?? status;
}

/** One wording on Jobs and Control for the two resets that replace data. */
export const RESEED_CONFIRM = "Drops and recreates every demo_* database (including the demo job history and any Tier 3 labels written there), then reruns the pipeline over new synthetic data.";
export const SMOKE_CONFIRM = "Moves the last pipeline self-test's logs and run records to data/trash, then runs the mock harness in Docker again (zero spend).";

/** Jobs that drop, recreate or change data ask once more before they start. */
const DESTRUCTIVE: Record<string, string> = {
  "demo:seed": RESEED_CONFIRM,
  "ch:apply": "Re-applies the schema and the role grants to the chosen dataset as the ClickHouse admin.",
  smoke: SMOKE_CONFIRM,
};
const WRITES_DATA = new Set(["ingest", "evidence", "labeler", "blind", "funnel:t0", "awareness", "reconcile"]);

function confirmText(kind: JobKind, values: Record<string, string>): string | null {
  if (DESTRUCTIVE[kind.id]) return DESTRUCTIVE[kind.id] ?? null;
  const dataset = values.dataset ?? (kind.params.some((p) => p.name === "dataset") ? "" : "live");
  if (WRITES_DATA.has(kind.id) && (dataset === "live" || dataset === "")) return "Writes to the LIVE dataset (real runs).";
  return null;
}

export function seconds(job: Job): number | null {
  if (!job.started) return null;
  const utc = (value: string) => Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value.replace(" ", "T")}Z`);
  const end = job.ended ? utc(job.ended) : Date.now();
  const start = utc(job.started);
  return Number.isFinite(end - start) ? Math.max(0, (end - start) / 1000) : null;
}

export function JobStatus({ job }: { job: Job }) {
  return (
    <span className={`job-status job-status--${job.status}`}>
      {job.status === "running" ? <i className="job-spin" aria-hidden="true" /> : <Icon name={STATUS_ICON[job.status as JobStatusName] ?? "x"} size={11} />}
      {job.status === "running" && job.stopping ? "stopping…" : statusWord(job.status)}
      {job.exit_code !== null && job.exit_code !== undefined && job.status !== "passed" ? <span className="dim"> exit {job.exit_code}</span> : null}
    </span>
  );
}

/** Follow one job: poll for new lines while it runs. */
function useJob(jobId: string, onDone?: () => void, generation = 0): { job: JobView | null; lines: string[]; error: ApiError | null; retrying: boolean } {
  const [job, setJob] = useState<JobView | null>(null);
  const [lines, setLines] = useState<string[]>([]);
  const [error, setError] = useState<ApiError | null>(null);
  const [retrying, setRetrying] = useState(false);
  const client = useQueryClient();
  useEffect(() => {
    setJob(null);
    setLines([]);
    setError(null);
    setRetrying(false);
    if (!jobId) return;
    let stop = false;
    let offset = 0;
    let timer = 0;
    let failures = 0;
    const tick = async () => {
      try {
        const next = await apiGet<JobView>(`/jobs/${jobId}`, { offset, ...ackParam() });
        if (stop) return;
        failures = 0;
        setRetrying(false);
        const got = next.lines ?? [];
        if (got.length) {
          offset = (next.offset ?? offset) + got.length;
          // keep the head (the plan and the budget check) when a long log is trimmed
          setLines((prev) => {
            const all = [...prev, ...got];
            return all.length > 20000 ? [...all.slice(0, 200), "[console] … earlier lines trimmed in this view", ...all.slice(-19800)] : all;
          });
        }
        setJob(next);
        if (next.status === "running") timer = window.setTimeout(tick, 700);
        else {
          onDone?.();
          void client.invalidateQueries({ queryKey: ["data"], predicate: (q) => ["/status", "/integrity/checks"].includes(String(q.queryKey[2])) });
        }
      } catch (e) {
        if (stop) return;
        const err = e as ApiError;
        // A transient failure (API restarting, network) does not stop following a running job: retry
        // with backoff and keep the lines already received. A job that does not exist is an error.
        failures += 1;
        if (err.status === 404 || failures > 8) setError(err);
        else {
          setRetrying(true);
          timer = window.setTimeout(tick, Math.min(10_000, 700 * 2 ** failures));
        }
      }
    };
    void tick();
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
    // onDone only nudges the history; a new function identity must not restart the poll
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, client, generation]);
  return { job, lines, error, retrying };
}

/** Ask the server to stop a job and say what happens next. */
export async function stopJob(jobId: string): Promise<void> {
  try {
    const out = await apiPost<Job>(`/ops/stop/${jobId}`, {});
    flash(out.message ?? "stopping");
  } catch (e) {
    flash((e as ApiError).message);
  }
}

export function LogView({ jobId, onDone, short = false }: { jobId: string; onDone: () => void; short?: boolean }) {
  const [generation, setGeneration] = useState(0);
  const { job, lines, error, retrying } = useJob(jobId, onDone, generation);
  const box = useRef<HTMLPreElement>(null);
  const pinned = useRef(true);
  useEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [lines]);
  if (error) return <ErrorState error={error} what="This job" />;
  if (!job) return <p className="loading">Loading the job</p>;
  const elapsed = seconds(job);
  return (
    <div className="job-log">
      <header className="job-log-head">
        <div>
          <p className="job-cmd mono">$ {job.argv.join(" ")}</p>
          <p className="job-meta">
            <JobStatus job={job} />
            <span className="dim">
              {" "}
              · {job.scope || job.title} · started <Time value={job.started} /> · {elapsed === null ? "–" : fmtDuration(elapsed)}
            </span>
          </p>
          {job.summary ? <p className="job-summary mono">{job.summary}</p> : null}
          {job.output_withheld ? <WithheldNote withheld={job.output_withheld} onAck={() => setGeneration((g) => g + 1)} /> : null}
          {retrying ? (
            <p className="job-summary mono" role="status">
              lost contact with the console API; retrying (the job keeps running)
            </p>
          ) : null}
        </div>
        <div className="job-log-actions">
          {job.status === "running" ? (
            <Button size="sm" disabled={Boolean(job.stopping)} onClick={() => void stopJob(job.job_id)} title="Stops the command and everything it started; leftover task containers are cleaned up after">
              {job.stopping ? "Stopping…" : "Stop"}
            </Button>
          ) : null}
          <Button size="sm" variant="ghost" onClick={() => void copyText(lines.join("\n"), "log copied")}>
            Copy log
          </Button>
        </div>
      </header>
      <pre
        className="job-out"
        style={short ? { maxHeight: 300 } : undefined}
        ref={box}
        tabIndex={0}
        onScroll={(e) => {
          const el = e.currentTarget;
          pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
      >
        {job.output_withheld ? "(output withheld while the review is in progress)" : lines.length ? lines.join("\n") : job.status === "running" ? "waiting for output…" : "(no output)"}
      </pre>
    </div>
  );
}


/** [first sentence, the rest]. The rest is empty for a one-sentence description. */
function firstSentence(text: string): [string, string] {
  const m = /^(.+?[.!?])\s+(?=[A-Z(“"])([\s\S]+)$/.exec(text.trim());
  return m ? [m[1] ?? text, m[2] ?? ""] : [text, ""];
}

function KindRow({ kind, running, onStart }: { kind: JobKind; running: boolean; onStart: (params: Record<string, string>) => Promise<void> }) {
  const dataset = useDataset();
  const initial = useMemo(() => {
    const out: Record<string, string> = {};
    for (const p of kind.params) {
      if (p.name === "dataset" && p.choices?.includes(dataset)) out[p.name] = dataset;
      else out[p.name] = p.default || (p.choices?.length === 1 ? (p.choices[0] as string) : "");
    }
    return out;
  }, [kind, dataset]);
  const [values, setValues] = useState(initial);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  // One sentence says what the job is; the rest of its description opens on "more" (and with the confirm step).
  const [more, setMore] = useState(false);
  const [first, rest] = firstSentence(kind.description);
  // FA11Y-02: the confirm step takes focus when it opens (its first action), and Cancel or Escape hands
  // focus back to "Run…". The Run button uses aria-disabled while confirming or busy, never `disabled`,
  // so focus is never dropped to <body>.
  const runButton = useRef<HTMLButtonElement>(null);
  const confirmFirst = useRef<HTMLButtonElement>(null);
  const confirmId = `job-confirm-${kind.id}`;
  useEffect(() => setValues(initial), [initial]);
  useEffect(() => setConfirming(false), [values]);
  useEffect(() => {
    if (confirming) confirmFirst.current?.focus();
  }, [confirming]);
  const cancelConfirm = () => {
    setConfirming(false);
    runButton.current?.focus();
  };
  const missing = kind.params.filter((p) => p.required && !values[p.name]);
  // empty choices because ClickHouse could not be read is "unknown", not "none exists"
  const params = kind.params;
  const unreadable = params.find((p) => p.choices && p.choices.length === 0 && p.unreadable);
  const impossible = params.find((p) => p.choices && p.choices.length === 0);
  const warning = confirmText(kind, values);
  const start = async () => {
    const fromConfirm = confirming;
    setConfirming(false);
    setBusy(true);
    // the confirm block goes away with its focused button: keep focus on "Run…" (aria-disabled while busy)
    if (fromConfirm) runButton.current?.focus();
    setError("");
    try {
      await onStart(values);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <li className="job-kind">
      <div className="job-kind-main">
        <p className="job-kind-title">{kind.title}</p>
        <p className="job-kind-desc" title={rest ? kind.description : undefined}>
          {rest && !more && !confirming ? (
            <>
              {first}{" "}
              <button type="button" className="linkish" aria-expanded={false} aria-label={`More about ${kind.title}`} onClick={() => setMore(true)}>
                more
              </button>
            </>
          ) : (
            kind.description
          )}
        </p>
        {unreadable ? (
          <p className="job-kind-why" title={unreadable.unreadable ?? undefined}>
            Cannot list the {unreadable.label.toLowerCase()} choices: ClickHouse is not reachable. Whether any exist is unknown.
          </p>
        ) : impossible ? (
          <p className="job-kind-why">Nothing to run on: no {impossible.label.toLowerCase()} exists yet.</p>
        ) : null}
        {confirming && warning ? (
          <div
            id={confirmId}
            className="job-confirm"
            role="group"
            aria-labelledby={`${confirmId}-title`}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                cancelConfirm();
              }
            }}
          >
            <p>
              <b id={`${confirmId}-title`}>Run {kind.title}?</b> <span id={`${confirmId}-why`}>{warning}</span>
            </p>
            <p>
              {/* a plain <button> with the Button classes: ui/basics Button does not forward a ref */}
              <button ref={confirmFirst} type="button" className="btn btn--primary btn--sm" aria-describedby={`${confirmId}-why`} onClick={() => void start()}>
                Yes, run {kind.title}
              </button>{" "}
              <Button size="sm" variant="ghost" onClick={cancelConfirm}>
                Cancel
              </Button>
            </p>
          </div>
        ) : null}
        {error ? <p className="job-kind-error">{error}</p> : null}
      </div>
      <div className="job-kind-params">
        {kind.params.map((p) =>
          p.choices ? (
            <Select key={p.name} label={p.label} value={values[p.name] ?? ""} onChange={(v) => setValues((s) => ({ ...s, [p.name]: v }))} placeholder={p.choices.length ? "choose" : p.unreadable ? "cannot read" : "none"} options={p.choices.map((c) => ({ value: c, label: c }))} disabled={!p.choices.length} />
          ) : (
            <label key={p.name} className="field field--inline" title={p.help}>
              <span className="field-label">{p.label}</span>
              <input
                value={values[p.name] ?? ""}
                onChange={(e) => setValues((s) => ({ ...s, [p.name]: e.target.value }))}
                pattern={p.pattern ?? undefined}
                placeholder={p.name === "seed" ? "random" : undefined}
                autoComplete="off"
                spellCheck={false}
                className="mono"
              />
            </label>
          ),
        )}
        <button
          ref={runButton}
          type="button"
          className="btn btn--default btn--sm"
          // `disabled` only when nothing can be run; while confirming, busy or running the button keeps focus (aria-disabled)
          disabled={missing.length > 0 || Boolean(impossible)}
          aria-disabled={busy || running || confirming || undefined}
          aria-busy={busy || undefined}
          style={(running || confirming) && !busy ? { cursor: "not-allowed" } : undefined}
          aria-controls={confirming ? confirmId : undefined}
          onClick={() => {
            if (busy || running) return;
            if (confirming) {
              confirmFirst.current?.focus();
              return;
            }
            if (warning) setConfirming(true);
            else void start();
          }}
          title={running ? "A job of this kind is already running" : warning ? `Asks to confirm: ${warning}` : undefined}
        >
          {running ? "Running…" : warning ? "Run…" : "Run"}
        </button>
      </div>
    </li>
  );
}

function LaunchPanel() {
  return (
    <Section title="Launching a batch">
      <p className="lead-text">
        Plans, the reasoning probe, resets and the local services are on <Link to="/control">Control</Link>: it shows the estimate against the ceiling, launches a batch with one button and can stop it. Their output appears in the history above like any other job.
      </p>
    </Section>
  );
}

export default function Jobs() {
  const { segments } = useLoc();
  const jobId = /^[0-9a-f]{32}$/.test(segments[1] ?? "") ? (segments[1] as string) : "";
  const client = useQueryClient();
  const kinds = useProject<{ kinds: JobKind[] }>("/jobs/kinds");
  const [history, setHistory] = useState<JobView[] | null>(null);
  const [historyError, setHistoryError] = useState<ApiError | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let stop = false;
    apiGet<{ jobs: JobView[] }>("/jobs", ackParam())
      .then((out) => {
        if (!stop) {
          setHistory(out.jobs);
          setHistoryError(null);
        }
      })
      .catch((e) => {
        if (!stop) setHistoryError(e as ApiError);
      });
    const timer = window.setTimeout(() => setTick((t) => t + 1), history?.some((j) => j.status === "running") ? 1500 : 8000);
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick, jobId]);

  const running = new Set((history ?? []).filter((j) => j.status === "running").map((j) => j.kind));
  const start = async (kind: string, params: Record<string, string>) => {
    const job = await apiPost<Job>("/jobs", { kind, params });
    setTick((t) => t + 1);
    void client.invalidateQueries({ queryKey: ["project", "/jobs/kinds"] });
    navigate(href(`/jobs/${job.job_id}`));
  };
  const groups = [...new Set((kinds.data?.kinds ?? []).map((k) => k.group))];
  const lastTest = (history ?? []).find((j) => j.kind.startsWith("test:") && j.status !== "running");

  return (
    <Page
      eyebrow="System"
      title="Jobs"
      lead="Tests, pipeline steps and checks. Zero spend."
      meta={
        lastTest ? (
          <span className="mono dim">
            last test: {lastTest.scope} · {statusWord(lastTest.status)}
          </span>
        ) : (
          <span className="mono dim">no test job has been run from the console</span>
        )
      }
      wide
    >
      {jobId ? (
        <Section title="Output" aside={<Link to="/jobs">close</Link>}>
          <LogView jobId={jobId} key={jobId} onDone={() => setTick((t) => t + 1)} />
        </Section>
      ) : null}

      <div className="cols cols--1-2 jobs-cols">
        <div>
          <Section tour="jobs-run" title="Run">
            <Query query={kinds} what="The job list">
              {(k) => (
                <>
                  {groups.map((group) => (
                    <div key={group} className="job-group">
                      <h3 className="sub">{group}</h3>
                      <ul className="job-kinds">
                        {k.kinds
                          .filter((kind) => kind.group === group)
                          .map((kind) => (
                            <KindRow key={kind.id} kind={kind} running={running.has(kind.id)} onStart={(params) => start(kind.id, params)} />
                          ))}
                      </ul>
                    </div>
                  ))}
                </>
              )}
            </Query>
          </Section>
        </div>
        <div>
          <Section tour="jobs-history" title="History" aside={<span className="mono dim">ops.jobs</span>}>
            {historyError ? <ErrorState error={historyError} what="The job history" /> : null}
            {history && !history.length ? (
              <Empty title="No job has been run from the console.">
                <p>Run the fast tests on the left.</p>
              </Empty>
            ) : null}
            {history?.length ? (
              <div className="table-wrap">
                <table className="table table--tight job-history">
                  <thead>
                    <tr>
                      <th>Started</th>
                      <th>Job</th>
                      <th>Status</th>
                      <th>Summary</th>
                      <th className="al-right">Wall</th>
                      <th>Id</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.map((job) => {
                      const s = seconds(job);
                      return (
                        <tr key={job.job_id} className={job.job_id === jobId ? "is-current" : ""} onClick={() => navigate(href(`/jobs/${job.job_id}`))}>
                          <td className="num">{fmtTime(job.started, "second")}</td>
                          <td style={{ minWidth: 180 }}>
                            <Link to={`/jobs/${job.job_id}`}>{job.scope || job.title}</Link>
                          </td>
                          <td>
                            <JobStatus job={job} />
                          </td>
                          <td className="mono dim job-history-summary">{job.output_withheld ? (job.summary ? `${job.summary} · output withheld` : "output withheld (review in progress)") : job.summary}</td>
                          <td className="al-right num">{s === null ? "–" : fmtDuration(s)}</td>
                          <td>
                            <Hash value={job.job_id} label="job id" />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : null}
          </Section>
          <LaunchPanel />
        </div>
      </div>
    </Page>
  );
}
