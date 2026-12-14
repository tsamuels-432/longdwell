/* Pieces shared by more than one page. */

import type { ReactNode } from "react";
import { fmtUsd } from "../lib/format";
import { Link, useDataset } from "../lib/router";
import type { Check, CheckStatus, Checks, GateProgress, Stage, Status, VersionRow } from "../lib/types";
import { Empty, Kbd } from "../ui/basics";
import { evalName } from "../lib/batchName";

/** Gate items as a tally: one small square per item, filled when ticked. */
export function Tally({ progress }: { progress: GateProgress | null }) {
  if (!progress) return <span className="mono dim">–</span>;
  return (
    <span className="tally" role="img" aria-label={`${progress.ticked} of ${progress.total} gate items ticked`}>
      {Array.from({ length: progress.total }, (_, i) => (
        <i key={i} className={i < progress.ticked ? "is-on" : ""} />
      ))}
    </span>
  );
}

export function ceilingText(stage: Stage): string {
  const values = stage.ceilings.map((c) => c.usd).filter((v): v is number => v !== null);
  if (!values.length) return "no spend";
  if (values.length === 1) return values[0] === 0 ? "$0" : fmtUsd(values[0], 0);
  return `${fmtUsd(values[0], 0)} to ${fmtUsd(values[values.length - 1], 0)}`;
}

const STATUS_TEXT: Record<Stage["status"], string> = { signed: "signed", current: "current", upcoming: "not started", open: "gate open" };

/** The stage ladder, Stage 0 to v5. */
export function StageLadder({ stages, selected, compact = false }: { stages: Stage[]; selected?: string; compact?: boolean }) {
  return (
    <ol className={`ladder${compact ? " ladder--compact" : ""}`} aria-label="Staged workflow">
      {stages.map((stage) => (
        <li key={stage.id} className={`ladder-step is-${stage.status}${stage.id === selected ? " is-selected" : ""}`}>
          <Link to={`/workflow/gates/${stage.gate}`} className="ladder-link" aria-current={stage.status === "current" ? "step" : undefined}>
            <span className="ladder-id">
              <span className="ladder-label" title={evalName(stage.id) ? `id ${stage.id}` : undefined}>
                {evalName(stage.id) ?? stage.label}
              </span>
              <span className="ladder-status">{STATUS_TEXT[stage.status]}</span>
            </span>
            <span className="ladder-name">{stage.name}</span>
            <span className="ladder-meta">
              <span className="num">{ceilingText(stage)}</span>
              {stage.progress ? (
                <span className="num">
                  {stage.progress.ticked}/{stage.progress.total}
                </span>
              ) : null}
            </span>
            <Tally progress={stage.progress} />
          </Link>
        </li>
      ))}
    </ol>
  );
}

/** What to say where data would be when the selected dataset has no runs. */
export function NoRuns({ status, children }: { status: Status | undefined; children?: ReactNode }) {
  const dataset = useDataset();
  if (dataset === "smoke") {
    return (
      <Empty title="The pipeline self-test data is empty.">
        <p>
          Fill it with a mock run of the self-built draft task through the real harness: Control → Rerun the self-test (zero spend, needs Docker).
        </p>
      </Empty>
    );
  }
  if (dataset === "demo") {
    return (
      <Empty title="The demo dataset is empty.">
        <p>
          Fill it with synthetic runs: <code>make demo</code>
        </p>
      </Empty>
    );
  }
  const stage = status?.project.stage_id ?? "s0";
  const sentence = stage === "s0" || stage === "v0" ? "Run 1 has not been started." : `No run has been ingested for ${evalName(stage) ?? "this stage"} yet.`;
  return (
    <Empty title={`No runs yet. ${sentence}`}>
      <p>
        The live dataset holds only real runs, and there are none. <code>raw.runs</code> has 0 rows.
      </p>
      <p>
        To see the instrument with synthetic data, switch the dataset to <Link to="" params={{ ds: "demo" }}>DEMO</Link> (top left), or press <Kbd>⌘K</Kbd> and type “demo”.
      </p>
      {children}
    </Empty>
  );
}

/** The version a page should show: the one in the URL, else the newest with runs. */
export function pickVersion(versions: VersionRow[], requested: string): string {
  if (requested && versions.some((v) => v.version === requested)) return requested;
  const real = versions.filter((v) => v.planned !== null);
  const pool = real.length ? real : versions;
  return pool.length ? (pool[pool.length - 1] as VersionRow).version : "";
}

/** The ranking of live-check statuses, worst first. `unknown` (could not be decided) outranks `pass`,
    so an invariant with an undecided check never reads as verified. The API sends the same order
    (`/integrity/checks` `status_order`, `routers/integrity.py::STATUS_ORDER`) and the per-invariant
    result (`by_invariant`); this is only the fallback for an older API. */
export const STATUS_ORDER: CheckStatus[] = ["fail", "warn", "unknown", "pass", "na", "info"];

export function worstStatus(checks: Check[]): CheckStatus | null {
  for (const status of STATUS_ORDER) if (checks.some((c) => c.status === status)) return status;
  return null;
}

/** One status per invariant, from one source: the API's `by_invariant`, else the same ranking here.
    Overview and Integrity both read this, so they cannot disagree. */
export function invariantStatus(checks: Checks | undefined, id: string): CheckStatus | null {
  if (!checks) return null;
  if (checks.by_invariant) return checks.by_invariant[id] ?? null;
  return worstStatus(checks.checks.filter((c) => c.invariants.includes(id)));
}

/** A dollar figure that never hides a small spend: under a cent it gets six decimals ($0.000555). */
export function fmtSpend(value: number | null | undefined): string {
  return value !== null && value !== undefined && value > 0 && value < 0.01 ? fmtUsd(value, 6) : fmtUsd(value);
}
