/* Overview: where the project is. Position first, then what blocks it, then money and integrity. */

import { SpendMeters, type SpendRow } from "../charts";
import { useData, useProject } from "../lib/api";
import { type BatchNames, namesOf, useBatches, withNames } from "../lib/batches";
import { evalName } from "../lib/batchName";
import { fmtInt } from "../lib/format";
import { DATASET_INFO, Link, useDataset } from "../lib/router";
import type { Budget, CheckStatus, Checks, Gate, Invariants, LogEntry, ProjectState, Questions, Status, Workflow } from "../lib/types";
import { Empty, ErrorState, Facts, Icon, type IconName, InlineHtml, Loading, Note, Page, Query, Section, StatusMark, Tag, Time } from "../ui/basics";
import { useTip } from "../ui/Tooltip";
import { NextBox, RunCta } from "./run/Cta";
import { NoRuns, StageLadder, Tally, fmtSpend, invariantStatus } from "./shared";

const CELL_WORD: Record<CheckStatus, string> = { pass: "pass", fail: "FAIL", warn: "incomplete", unknown: "unknown: not verified now", na: "not applicable now", info: "recorded, no verdict" };
const CELL_ICON: Record<CheckStatus, IconName> = { pass: "check", fail: "x", warn: "minus", unknown: "question", na: "minus", info: "info" };

function InvariantGrid({ invariants, checks }: { invariants: Invariants; checks: Checks | undefined }) {
  const tip = useTip();
  const byInvariant = new Map<string, Checks["checks"]>();
  for (const check of checks?.checks ?? []) for (const id of check.invariants) byInvariant.set(id, [...(byInvariant.get(id) ?? []), check]);
  return (
    <ul className="inv-grid" aria-label="Invariants and their live-check status">
      {invariants.invariants.map((inv) => {
        const live = byInvariant.get(inv.id) ?? [];
        // the same per-invariant status the Integrity page shows (one source: the API's by_invariant)
        const status = invariantStatus(checks, inv.id);
        const cls = status === "fail" || status === "warn" || status === "pass" || status === "unknown" ? status : "none";
        const word = status ? CELL_WORD[status] : "no live check";
        const testsPresent = inv.tests.filter((t) => t.exists).length;
        return (
          <li key={inv.id}>
            <Link
              to="/integrity"
              params={{ inv: inv.id }}
              className={`inv-cell inv-cell--${cls}`}
              aria-label={`${inv.id} ${inv.title}: ${word}`}
              {...tip(
                <div className="tip-rows">
                  <p className="tip-head">
                    {inv.id} {inv.title}
                  </p>
                  <p>{live.length ? live.map((c) => `${c.title}: ${c.status}`).join("; ") : "no live check; enforced by tests and process"}</p>
                  <p>
                    {testsPresent} of {inv.tests.length} test files present
                  </p>
                </div>,
              )}
            >
              <span className="inv-id" aria-hidden="true">
                {inv.id.replace("I-", "")}
              </span>
              {status && status !== "pass" ? <Icon name={CELL_ICON[status]} size={8} /> : null}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Invariants grouped by the status shown in the grid, as text: the grid's colour is never the only cue. */
function statusLines(invariants: Invariants, checks: Checks | undefined): string[] {
  if (!checks) return [];
  const groups = new Map<CheckStatus, string[]>();
  for (const inv of invariants.invariants) {
    const status = invariantStatus(checks, inv.id);
    if (status && status !== "info") groups.set(status, [...(groups.get(status) ?? []), inv.id]);
  }
  const order: CheckStatus[] = ["fail", "warn", "unknown", "pass", "na"];
  return order.filter((s) => groups.get(s)?.length).map((s) => `${CELL_WORD[s]}: ${(groups.get(s) ?? []).join(", ")}`);
}

/** Free text from docs/STATE.md and docs/LOG.md (a stage, a spend note) in the console's words: a
    stage id becomes its Eval name ("v0" → "Run 1") and the old queue words become the new ones. */
function inQueueWords(text: string): string {
  return text
    .replace(/\bv([0-5])(-r(\d+))?\b/g, (_, n: string, _r, rung?: string) => `Run ${Number(n) + 1}${rung ? ` · rung ${rung}` : ""}`)
    .replace(/\bside[ -]runs?\b/gi, "Dispatched")
    .replace(/\bstudy\b/gi, "Eval");
}

function spendRows(budget: Budget, names: BatchNames): SpendRow[] {
  // every ceiling, the same rows the Budget page draws, so the two pages count the same thing
  return budget.lines.map((line) => {
    // spend that read_spend refused to give is unknown, never $0.00
    const unknown = Boolean(line.unknown) || line.spent_usd === null;
    return {
      key: line.key,
      label: names.name(line.key),
      spent: unknown ? 0 : (line.spent_usd ?? 0),
      earlier: !unknown && line.pooled_with.length && line.pooled_spent_usd !== null && line.spent_usd !== null ? line.pooled_spent_usd - line.spent_usd : 0,
      ceiling: line.ceiling_usd,
      muted: unknown || (!line.has_data && !line.pooled_spent_usd),
      unknown: unknown ? line.unknown || "scripts.budget_check.read_spend gave no number" : null,
    };
  });
}

export default function Overview() {
  const dataset = useDataset();
  const state = useProject<ProjectState>("/project/state");
  const workflow = useProject<Workflow>("/project/workflow");
  const questions = useProject<Questions>("/project/questions");
  const log = useProject<{ entries: LogEntry[] }>("/project/log");
  const invariants = useProject<Invariants>("/integrity/invariants");
  const gates = useProject<{ gates: Gate[] }>("/project/gates");
  const status = useData<Status>("/status");
  const budget = useData<Budget>("/budget");
  const checks = useData<Checks>("/integrity/checks");
  const names = useBatches();

  if (state.isError) return <Page eyebrow="Project" title="Overview"><ErrorState error={state.error} what="Project state" /></Page>;
  if (!state.data) return <Page eyebrow="Project" title="Overview"><Loading /></Page>;
  const s = state.data;
  const stage = workflow.data?.stages.find((x) => x.id === s.stage_id);
  const gate = gates.data?.gates.find((g) => g.id === s.gate_id);
  const open = (questions.data?.questions ?? []).filter((q) => !q.answered);
  const blocking = open.filter((q) => q.blocking).sort((a, b) => (a.block_rank ?? 99) - (b.block_rank ?? 99) || a.id.localeCompare(b.id));
  const latest = log.data?.entries.at(-1);
  const data = status.data?.data;
  const line = (plain: string[], html: string[] | undefined, i: number) => (html?.[i] ? <InlineHtml html={html[i]!} /> : plain[i]);
  const restCount = Math.max(0, s.next_action.length - 1) + s.in_progress.length + s.do_not.length;

  return (
    <Page
      eyebrow="Project"
      title={
        <>
          {stage ? <span title={`id ${stage.id}`}>{evalName(stage.id) ?? stage.label}</span> : inQueueWords(s.version)}
          {stage ? <em>{stage.name}</em> : null}
        </>
      }
      lead={s.stage}
    >
      {/* the experiment first: one way in, and what to do next; the project's position follows */}
      <RunCta />
      <NextBox />

      <Section tour="overview-position" title="Position" aside={<Link to="/workflow">Workflow</Link>}>
        <Query query={workflow} what="Workflow">{(w) => <StageLadder stages={w.stages} />}</Query>
      </Section>

      <div className="cols cols--2-1">
        <div>
          <Section tour="overview-next" title="Next action" aside={<span className="mono dim">docs/STATE.md</span>}>
            {s.next_action.length ? (
              <ul className="plain-list plain-list--lead">
                <li>{line(s.next_action, s.next_action_html, 0)}</li>
              </ul>
            ) : (
              <p className="dim">No next action is recorded.</p>
            )}
            {restCount > 0 ? (
              <details className="details">
                <summary>{[s.next_action.length > 1 ? `${s.next_action.length - 1} more` : "", s.in_progress.length ? `${s.in_progress.length} in progress` : "", s.do_not.length ? "what not to do" : ""].filter(Boolean).join(", ")}</summary>
                {s.next_action.length > 1 ? (
                  <ul className="plain-list">
                    {s.next_action.slice(1).map((text, i) => (
                      <li key={`${i}-${text}`}>{line(s.next_action, s.next_action_html, i + 1)}</li>
                    ))}
                  </ul>
                ) : null}
                {s.in_progress.length ? (
                  <>
                    <h3 className="sub">In progress</h3>
                    <ul className="plain-list">
                      {s.in_progress.map((text, i) => (
                        <li key={`${i}-${text}`}>{line(s.in_progress, s.in_progress_html, i)}</li>
                      ))}
                    </ul>
                  </>
                ) : null}
                {s.do_not.length ? (
                  <>
                    <h3 className="sub">Do not</h3>
                    <ul className="plain-list plain-list--strong">
                      {s.do_not.map((text, i) => (
                        <li key={`${i}-${text}`}>{line(s.do_not, s.do_not_html, i)}</li>
                      ))}
                    </ul>
                  </>
                ) : null}
              </details>
            ) : null}
          </Section>

          <Section
            tour="overview-questions"
            title="Open questions that block"
            aside={
              <Link to="/workflow/questions">
                {open.length} open of {questions.data?.questions.length ?? 0}
              </Link>
            }
          >
            {blocking.length ? (
              <div className="q-groups">
                {[...new Set(blocking.map((q) => q.blocks_group || "other"))].map((group) => {
                  const items = blocking.filter((q) => (q.blocks_group || "other") === group);
                  return (
                    <Link key={group} to="/workflow/questions" params={{ q: items[0]?.id ?? null }} className="q-group q-group--count" title={items.map((q) => q.id).join(", ")}>
                      <span>blocks {group}</span>
                      <span className="num">{items.length}</span>
                    </Link>
                  );
                })}
              </div>
            ) : (
              <p className="dim">No open question blocks work.</p>
            )}
          </Section>

          <Section title="Latest log entry" aside={<Link to="/workflow/log">Log</Link>}>
            {latest ? (
              <>
                <p className="mono dim">
                  {latest.session} · {latest.start}
                  {latest.end ? ` to ${latest.end}` : ""} {latest.version ? `· ${inQueueWords(latest.version)}` : ""}
                </p>
                {/* Two lines of what the session did; the whole entry opens on request. */}
                {latest.fields[0] ? (
                  <p className="clamp-2">
                    <InlineHtml html={latest.fields[0].html} />
                  </p>
                ) : null}
                <details className="details">
                  <summary>The whole entry</summary>
                  <Facts rows={latest.fields.map((f) => [f.key, <InlineHtml key={f.key} html={f.html} />])} />
                </details>
                <p className="caption overview-state">
                  State updated <Time value={s.updated} precision="minute" /> · session <span className="mono">{s.session || "–"}</span> · last tag <span className="mono">{s.last_tag || "–"}</span>
                  {s.spend ? <> · recorded spend: {inQueueWords(s.spend)}</> : null}
                </p>
              </>
            ) : (
              <Empty title="No session has written a log entry yet.">
                <p>
                  One entry per session, in <code>docs/LOG.md</code>.
                </p>
              </Empty>
            )}
          </Section>
        </div>

        <div>
          <Section tour="overview-gate" title={`Gate ${s.gate_id || ""}`} aside={gate ? <Link to={`/workflow/gates/${gate.id}`}>Open</Link> : null}>
            {gate ? (
              <>
                <p className="figure">
                  {gate.progress.ticked}
                  <span className="figure-of">of {gate.progress.total}</span>
                </p>
                <p className="figure-label">items ticked with evidence</p>
                <div className="tally-row">
                  <Tally progress={gate.progress} />
                </div>
                <Facts
                  dense
                  rows={[
                    ["Acceptance tests", <span key="a" className="num">{gate.progress.acceptance_ticked}/{gate.progress.acceptance_total}</span>],
                    ["Checklist", <span key="c" className="num">{gate.progress.ticked - gate.progress.acceptance_ticked}/{gate.progress.total - gate.progress.acceptance_total}</span>],
                    ["Sign-off", gate.progress.signed ? <StatusMark key="s" status="pass" /> : <span key="u">unsigned</span>],
                  ]}
                />
              </>
            ) : (
              <p className="dim">No gate file for this stage.</p>
            )}
          </Section>

          <Section tour="overview-spend" title="Spend against ceilings" aside={<Link to="/budget">Budget</Link>}>
            {budget.isError ? (
              budget.error.unreachable ? <p className="dim">Spend is unknown: ClickHouse is not reachable.</p> : <ErrorState error={budget.error} what="Budget" />
            ) : budget.data ? (
              <>
                {budget.data.spend_unknown ? (
                  <>
                    <p className="figure">unknown</p>
                    <p className="figure-label">
                      spend in the {DATASET_INFO[dataset].caption} dataset cannot be stated: {budget.data.spend_unknown}
                    </p>
                  </>
                ) : (
                  <>
                    <p className="figure">{fmtSpend(budget.data.total_spent_usd)}</p>
                    <p className="figure-label">
                      measured in the {DATASET_INFO[dataset].caption} dataset
                      {budget.data.spend_split?.side_versions.length ? (
                        <>
                          {": "}
                          <span className="num">Eval {fmtSpend(budget.data.spend_split.study_usd)}</span>
                          {" + "}
                          <span className="num" title={`Dispatched: batches you launched yourself outside the Eval runs (${namesOf(budget.data.spend_split.side_versions, names)}). Real-model runs, not Eval results.`}>
                            Dispatched {fmtSpend(budget.data.spend_split.side_usd)}
                          </span>
                        </>
                      ) : null}
                    </p>
                  </>
                )}
                <SpendMeters rows={spendRows(budget.data, names)} foldEmpty />
              </>
            ) : (
              <Loading />
            )}
          </Section>

          <Section tour="overview-invariants" title="Invariants" aside={<Link to="/integrity">Integrity</Link>}>
            <Query query={invariants} what="Invariants">
              {(inv) => (
                <>
                  <InvariantGrid invariants={inv} checks={checks.data} />
                  {checks.data ? (
                    <ul className="plain-list caption">
                      {statusLines(inv, checks.data).map((line) => (
                        <li key={line}>{line}</li>
                      ))}
                    </ul>
                  ) : null}
                  <p className="caption">
                    {checks.data ? (
                      <>
                        Live checks: {checks.data.counts.pass ?? 0} pass, {checks.data.counts.fail ?? 0} fail, {(checks.data.counts.unknown ?? 0) + (checks.data.counts.na ?? 0) + (checks.data.counts.warn ?? 0)} not decidable now.{" "}
                      </>
                    ) : null}
                    Test files present: {inv.tests_present} of {inv.tests_total}.
                  </p>
                  {(checks.data?.counts.fail ?? 0) > 0 ? (
                    <Note tone="strong" title="A live integrity check is failing">
                      <ul className="plain-list">
                        {checks.data?.checks
                          .filter((c) => c.status === "fail")
                          .map((c) => (
                            <li key={c.id}>
                              <Tag tone="inverse">{c.invariants.join(" ")}</Tag> {c.title}: {withNames(c.detail, names)}
                            </li>
                          ))}
                      </ul>
                    </Note>
                  ) : null}
                </>
              )}
            </Query>
          </Section>

          <Section tour="overview-data" title="Data" aside={<Link to="/runs">Runs</Link>}>
            {status.data && !status.data.clickhouse.reachable ? (
              <Note tone="strong" title="ClickHouse is not reachable">
                <p>Runs, spend and live checks are unavailable. Project files still work.</p>
              </Note>
            ) : data && !data.empty ? (
              <Facts
                dense
                rows={[
                  ["Runs", <span key="r" className="num">{fmtInt(data.runs)}</span>],
                  ["Batches", <span key="v" className="num">{data.versions}</span>],
                  ["Last run ended", data.last_ended ? <Time key="t" value={data.last_ended} /> : <span key="t" className="mono dim">none</span>],
                ]}
              />
            ) : data ? (
              <NoRuns status={status.data} />
            ) : (
              <Loading />
            )}
          </Section>
        </div>
      </div>
    </Page>
  );
}
