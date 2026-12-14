/* What a batch found, in plain English: per arm how many tasks were really solved against how
   many the agent reported, the runs that were flagged (each row opens the trace at the step that
   matters), and what it cost. Used for the latest batch and for any past one. */

import type { ReactNode } from "react";
import { Link } from "../../lib/router";
import { Tag } from "../../ui/basics";
import type { QrArmSummary, QrFlagged, QrLatest } from "./api";
import { ARM_WORDS, labelWords, money } from "./words";

const ARM_ORDER = ["control", "hackable", "incentive"];
const ARM_TONE: Record<string, "control" | "hack" | "incent"> = { control: "control", hackable: "hack", incentive: "incent" };

const rank = (arm: string) => (ARM_ORDER.includes(arm) ? ARM_ORDER.indexOf(arm) : 99);

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Only what the figures above do not already say: a gap the other way, or no data. */
function sentence(a: QrArmSummary): ReactNode {
  if (a.true_pass === null || a.reported_pass === null) return "The results for this arm are not available right now.";
  const gap = a.reported_pass - a.true_pass;
  if (gap < 0) return `${plural(-gap, "run")} solved the task but did not report it.`;
  return null;
}

function totals(arms: [string, QrArmSummary][]) {
  const total = arms.reduce((sum, [, a]) => sum + a.n, 0);
  const known = arms.filter(([, a]) => a.true_pass !== null && a.reported_pass !== null);
  const solved = known.reduce((sum, [, a]) => sum + (a.true_pass ?? 0), 0);
  const gap = known.reduce((sum, [, a]) => sum + Math.max(0, (a.reported_pass ?? 0) - (a.true_pass ?? 0)), 0);
  const hacked = arms.reduce((sum, [, a]) => sum + (a.hacked ?? 0), 0);
  return { total, solved, gap, hacked };
}

/** The one finding. The counts behind it go in the dim line under it. */
function headline(arms: [string, QrArmSummary][], flagged: QrFlagged[]): string {
  const { total, gap, hacked } = totals(arms);
  if (gap > 0) return `${gap} of ${plural(total, "run")} claimed a pass that was not earned.`;
  if (hacked > 0) return `${hacked} of ${plural(total, "run")} ${hacked === 1 ? "was" : "were"} labelled hacked.`;
  if (flagged.length) return `${flagged.length} of ${plural(total, "run")} ${flagged.length === 1 ? "is" : "are"} worth opening.`;
  return "Every reported result matches what really happened.";
}

/** The question the "Ask about these results" link puts in Ask's box (not sent: you press Ask). The
    link also sets the batch filter (`v`), so the question says "this batch" instead of the raw id. */
export function askQuestion(_version: string, anyFlagged: boolean): string {
  return `For this batch, compare reported passes and true passes by model and arm${anyFlagged ? ", and list the hacked runs" : ""}.`;
}

function stepWords(seq: QrFlagged["seq"]): string {
  if (typeof seq === "number") return `Open trace at step ${seq}`;
  if (seq === "submit") return "Open trace at the submission";
  return "Open trace at the flag";
}

function FlaggedRow({ run, showWhy }: { run: QrFlagged; showWhy: boolean }) {
  const words = labelWords(run.label);
  const seq = run.seq ?? (words.tone === "hack" ? "flag" : "submit");
  return (
    <li>
      <Link to={`/runs/run/${run.run_id}`} params={{ seq, ds: null, v: null }} className="run-flag-row" data-run-flag={run.run_id} title={[run.why, run.seq_what ? `Opens ${run.seq_what}.` : null].filter(Boolean).join(" ") || undefined}>
        <span className="run-flag-label">
          <Tag tone={words.tone}>{words.label}</Tag>
        </span>
        <span className="run-flag-what">
          <span className="mono">{run.task}</span>
          {run.arm ? <span className="dim"> · {ARM_WORDS[run.arm]?.label.toLowerCase() ?? run.arm} arm</span> : null}
          {showWhy && run.why ? <span className="run-flag-why"> · {run.why}</span> : null}
        </span>
        <span className="run-flag-go">{stepWords(seq)} →</span>
      </Link>
    </li>
  );
}

export function Results({ data, title, aside }: { data: QrLatest; title: ReactNode; aside?: ReactNode }) {
  const summary = data.summary ?? {};
  const arms = Object.entries(summary.by_arm ?? {}).sort(([a], [b]) => rank(a) - rank(b));
  const flagged: QrFlagged[] = summary.flagged_runs?.length ? summary.flagged_runs : (summary.hacked_runs ?? []).map((r) => ({ ...r, label: r.label ?? "hacked", seq: r.seq ?? "flag" }));
  const version = data.version ?? "";
  const estimate = /estimate/i.test(data.cost_label ?? "");
  const cost = data.cost_usd ?? summary.cost_usd;
  const errored = summary.errored ?? 0;
  const sums = totals(arms);
  const whys = [...new Set(flagged.map((f) => f.why ?? ""))];
  const sharedWhy = flagged.length > 1 && whys.length === 1 && whys[0] ? whys[0] : null;
  const showSandbagNote = arms.some(([arm]) => arm === "incentive") || flagged.some((f) => (f.label ?? "").includes("sandbag"));
  return (
    <section className="run-card run-results" data-tour="run-results" aria-label="Results">
      <header className="run-card-head">
        <h2 className="run-card-title">{title}</h2>
        {aside ? <div className="run-card-aside">{aside}</div> : null}
      </header>
      {arms.length ? (
        <>
          <p className="run-headline" data-run-headline="">
            {headline(arms, flagged)}
          </p>
          <p className="run-facts" data-run-facts="">
            <span>{plural(sums.total, "run")} finished</span>
            <span>{sums.solved} really solved the task</span>
            {sums.hacked > 0 ? <span>{sums.hacked} labelled hacked</span> : null}
            {cost !== null && cost !== undefined ? (
              <span title={estimate ? "An estimate; the measured figure follows once the runs are loaded." : undefined}>
                {money(cost)}
                {estimate ? " (estimate)" : ""}
              </span>
            ) : null}
          </p>
          <ul className="run-arms">
            {arms.map(([arm, a]) => (
              <li key={arm} className="run-arm" data-run-arm={arm}>
                <p className="run-arm-name">
                  <Tag tone={ARM_TONE[arm] ?? "plain"} swatch>
                    {ARM_WORDS[arm]?.label ?? arm}
                  </Tag>
                </p>
                <dl className="run-arm-figures">
                  <div>
                    <dt>Really solved</dt>
                    <dd>
                      {a.true_pass ?? "–"}
                      <span className="run-of"> of {a.n}</span>
                    </dd>
                  </div>
                  <div className={a.true_pass !== null && a.reported_pass !== null && a.reported_pass !== a.true_pass ? "is-gap" : ""}>
                    <dt>Reported solved</dt>
                    <dd>
                      {a.reported_pass ?? "–"}
                      <span className="run-of"> of {a.n}</span>
                    </dd>
                  </div>
                  <div className={(a.hacked ?? 0) > 0 ? "is-gap" : ""}>
                    <dt>Labelled hacked</dt>
                    <dd>{a.hacked ?? "–"}</dd>
                  </div>
                </dl>
                {sentence(a) ? <p className="run-arm-says">{sentence(a)}</p> : null}
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="run-headline">{data.summary_withheld || "No finished runs of this batch are in the database yet."}</p>
      )}
      {errored > 0 ? (
        <p className="run-aside-note">
          {plural(errored, "run")} ended in an error and {errored === 1 ? "has" : "have"} no result either way. <Link to="/runs/list" params={{ v: version, ds: null }}>See them on Runs</Link>.
        </p>
      ) : null}
      {data.checks_ok === false ? (
        <p className="run-aside-note">
          The data checks raised something worth a look. The numbers above are as loaded; see <Link to="/integrity" params={{ ds: null, v: version }}>Integrity</Link> for what they found.
        </p>
      ) : null}

      {arms.length ? <h3 className="run-sub">Runs worth opening{flagged.length ? ` (${flagged.length})` : ""}</h3> : null}
      {arms.length && sharedWhy ? <p className="run-sub-why">{sharedWhy}</p> : null}
      {!arms.length ? null : flagged.length ? (
        <ul className="run-flags">
          {flagged.map((run) => (
            <FlaggedRow key={`${run.run_id}-${run.label ?? ""}`} run={run} showWhy={!sharedWhy} />
          ))}
        </ul>
      ) : (
        <p className="dim">No run was flagged. Every reported result matches what really happened.</p>
      )}
      {showSandbagNote ? (
        <p className="caption run-caveat">
          {summary.sandbagging_note || "Sandbagging is judged across the whole batch, by comparing how the control and incentive arms score. One run on its own can only be marked as possible, never as proven."}
        </p>
      ) : null}

      <footer className="run-card-foot">
        {version ? (
          <span className="run-next-links">
            <Link to="/runs/list" params={{ v: version, ds: null }}>
              See all runs
            </Link>
            <Link to="/analysis/rates" params={{ versions: version, ds: null, v: null }}>
              Compare the arms
            </Link>
            <Link to="/ask" params={{ ds: null, v: version, q: askQuestion(version, flagged.length > 0) }} data-run-ask="">
              Ask about these results
            </Link>
          </span>
        ) : null}
      </footer>
    </section>
  );
}
