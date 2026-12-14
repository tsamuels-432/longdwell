/* Budget: ceilings from configs/budget.yaml against spend and against the plan.

   Nothing here is computed by the console. Spend per ceiling is scripts.budget_check.read_spend;
   the per-run-set check is scripts.budget_check.check_run_set with take_lock=False (a report);
   estimates are scripts.estimate_cost; the breakdown is analysis.metrics.spend. The decision
   banner is built from the API's `decision`, which is derived from the check's own output (which
   run sets it refuses on budget, which need an approval row, which rungs the ladder projection puts
   over); no sentence here is a constant claim about the plan. The page informs:
   scripts/budget_check.py decides whether a launch fits (I-14), and a rung approval is a row in
   gates/v2.md, written from the Workflow page. */

import { SpendMeters, type SpendRow } from "../charts";
import type { ReactNode } from "react";
import { useData } from "../lib/api";
import { BatchName, type BatchNames, useBatches } from "../lib/batches";
import { fmtCompact, fmtCost, fmtInt, fmtPct, fmtUsd } from "../lib/format";
import { Link } from "../lib/router";
import type { Budget as BudgetData, BudgetDecision, BudgetPlanRow, BudgetRefusal, Status } from "../lib/types";

const DATASET_LABEL: Record<string, string> = { live: "live", demo: "demo (synthetic)", smoke: "pipeline self-test (mock model)" };
const datasetLabel = (name: string) => DATASET_LABEL[name] ?? name;

function names(list: string[]): string {
  if (list.length <= 1) return list.join("");
  return `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
}

/** True for a plan (configs/runs/<id>.yaml, whose id is its batch id) that has a batch or is a formal stage. */
function planKnown(id: string, bn: BatchNames): boolean {
  return Boolean(bn.get(id)) || /^v[0-5]/.test(id) || id.startsWith("_");
}

/** A plan by its batch's short name: "Run 3 · rung 1", "Batch 4". A plan with no batch yet has no
    such name, so it goes by its own id (the file name under configs/runs/): several of them in one
    sentence stay distinct, and "not run yet" is a status shown beside the name, not the name. */
function planName(id: string, bn: BatchNames): string {
  return planKnown(id, bn) ? bn.name(id) : id;
}

function PlanName({ id, bn }: { id: string; bn: BatchNames }) {
  const known = planKnown(id, bn);
  return (
    <>
      <span className={known ? "batch-name" : "batch-name mono"} title={known ? [bn.sub(id), `id ${id}`].filter(Boolean).join(" · ") : `configs/runs/${id}.yaml: a plan with no batch yet`}>
        {planName(id, bn)}
      </span>
      {known || !bn.ready ? null : <span className="plan-unrun">not run yet</span>}
    </>
  );
}

function overList(rows: BudgetRefusal[], bn: BatchNames): string {
  return names(rows.map((r) => `${planName(r.name, bn)} (${fmtUsd(r.projected_usd)} against ${fmtUsd(r.ceiling_usd, 0)}, over by ${fmtUsd(r.over_by_usd)})`));
}

/** "measured so far: gpt_oss 0.67×, hy4_flash 0.30× the token model", or "" when nothing is measured.
    The token model is a planning guess; where runs exist, this says how far off it has been. */
function measuredRatios(b: BudgetData): string {
  const known = b.models.filter((m) => m.vs_token_model !== null && m.runs > 0);
  if (!known.length) return "";
  return `Measured cost so far: ${names(known.map((m) => `${m.model} ${(m.vs_token_model as number).toFixed(2)}× (n=${m.runs})`))} of the token-model figure`;
}

/** The decision to take, sentence by sentence, from the check's output. */
function DecisionBox({ b, decision, margin, bn }: { b: BudgetData; decision: BudgetDecision; margin: number; bn: BatchNames }) {
  const nm = (list: string[]) => names(list.map((id) => planName(id, bn)));
  const refused = decision.budget_refusals;
  const ladder = decision.ladder_over;
  const approval = decision.approval_missing;
  const ratios = measuredRatios(b);
  const title = refused.length
    ? `The launch check refuses ${nm(refused.map((r) => r.name))} on budget.`
    : ladder.length
      ? `Planned as a ladder, ${nm(ladder.map((r) => r.name))} would not fit ${ladder.length === 1 ? "its cumulative ceiling" : "their cumulative ceilings"}.`
      : approval.length
        ? `${nm(approval)} ${approval.length === 1 ? "waits" : "wait"} for your approval row.`
        : decision.failed_closed.length
          ? `The launch check cannot tell for ${nm(decision.failed_closed.map((f) => f.name))}.`
          : "";
  return (
    <div className="decision" role="alert">
      <p className="decision-eyebrow">Your call · {datasetLabel(b.dataset)} dataset</p>
      <h2 className="decision-title">{title}</h2>
      <PlanMeters rows={b.plan} bn={bn} />
      <p className="caption">
        Bars: the plan on the token model alone. {ratios ? `${ratios}, so an “over by” here is probably pessimistic.` : "No model has measured runs yet to compare it with."}
      </p>
      <details className="decision-how">
        <summary>How this is computed</summary>
      <div className="decision-body">
        <p>
          The bars are the plan as written, on the token model alone{decision.plan_over.length ? `; on it, ${nm(decision.plan_over)} ${decision.plan_over.length === 1 ? "does" : "do"} not fit` : ""}. The launch check itself uses measured costs for a model once it has {b.min_measured_runs} runs, the token model otherwise.
        </p>
        {refused.length ? (
          <p>
            Launch check now: spend so far plus the estimate plus the {fmtPct(margin)} launch margin exceeds the ceiling for {overList(refused, bn)}.
          </p>
        ) : null}
        {ladder.length ? (
          <p>
            Ladder projection: with each earlier rung’s runs not yet ingested costing their estimate and the margin counted once, on the rung being launched, {overList(ladder, bn)}. The check passes {ladder.length === 1 ? "it" : "them"} today only because the earlier rungs have not spent yet; it will refuse {ladder.length === 1 ? "it" : "them"} once they have.
          </p>
        ) : null}
        {approval.length ? (
          <p>
            {nm(approval)} {approval.length === 1 ? "needs" : "need"} your approval row in <Link to="/workflow/gates/v2">the Run 3 gate</Link> (<code>gates/v2.md</code>)
            {refused.length || ladder.length ? ", whatever the budget says" : ""}: the check holds a rung until it is there (I-14). You can add it from the <Link to="/workflow/gates/v2">Run 3 gate page</Link>.
          </p>
        ) : null}
        {decision.failed_closed.length ? <p>The check failed closed for {nm(decision.failed_closed.map((f) => f.name))}: spend could not be read, so nothing there can launch.</p> : null}
        <p>
          {decision.measured_models.length
            ? `Estimates use measured per-run costs for ${names(decision.measured_models)} (at least ${b.min_measured_runs} ingested runs each), the token model for any other model.`
            : "Estimates are the token model in configs/prices.yaml: no model has enough measured runs in this dataset yet."}{" "}
          {refused.length || ladder.length ? "Your options: raise a ceiling in Config, shrink a plan, lower the margin, or wait for measured costs." : null}
        </p>
        <p>
          Bars: {b.plan_source}. They ignore the selected dataset. See <Link to="/workflow/questions">Questions</Link> and <Link to="/workflow/gates/v2">the Run 3 gate</Link>.
        </p>
      </div>
      </details>
    </div>
  );
}
import { About, ArmTag, Empty, Facts, Icon, Note, Page, Query, Section, Tag } from "../ui/basics";
import { useTip } from "../ui/Tooltip";

/** The plan against its ceiling: estimate, the launch margin on top, and the ceiling as a tick.
    Every row is scaled to its own ceiling, which sits at three quarters of the track.

    A list, not an ARIA table (QC A-19): each item is one sentence for a screen reader, the track is
    decoration, and the rows are not tab stops (nothing here is interactive). The pointer tooltip
    repeats the item's own text. */
function PlanMeters({ rows, bn }: { rows: BudgetPlanRow[]; bn: BatchNames }) {
  const tip = useTip();
  const shown = rows.filter((r) => !r.error && (r.ceiling_usd ?? 0) > 0 && (r.runs ?? 0) > 0);
  return (
    <div className="plan-meters">
      <div role="list" aria-label="Estimated spend against ceilings, the plan as written">
      {shown.map((row) => {
        const ceiling = row.ceiling_usd as number;
        const cumulative = row.cumulative_with_margin_usd as number;
        const own = row.estimate_with_margin_usd as number;
        const base = row.estimate_usd as number;
        const earlier = row.earlier_estimate_usd ?? cumulative - own;
        const scale = (v: number) => `${Math.min(100, (v / ceiling) * 75)}%`;
        const over = !row.within;
        return (
          <div
            key={row.version}
            className={`plan-meter${over ? " is-over" : ""}`}
            role="listitem"
            {...tip(
              <div className="tip-rows">
                <p className="tip-head">{planName(row.version, bn)}</p>
                <p>
                  {fmtInt(row.runs)} runs · estimate <b>{fmtUsd(base)}</b>, {fmtUsd(own)} with the margin
                </p>
                {earlier > 0.005 ? <p>earlier rungs, at their estimate: {fmtUsd(earlier)}</p> : null}
                <p>
                  {row.group ? "cumulative " : ""}
                  <b>{fmtUsd(cumulative)}</b> against a ceiling of <b>{fmtUsd(ceiling, 0)}</b>
                </p>
                <p>{over ? `over by ${fmtUsd(row.over_by_usd)} on the token model (not measured cost)` : `under by ${fmtUsd(ceiling - cumulative)}`}</p>
              </div>,
            )}
          >
            <span className="sr-only">
              {planName(row.version, bn)}: {fmtInt(row.runs)} runs, estimate {fmtUsd(base)}, {fmtUsd(own)} with the margin
              {earlier > 0.005 ? `, plus ${fmtUsd(earlier)} for earlier rungs at their estimate` : ""}; {row.group ? "cumulative " : ""}
              {fmtUsd(cumulative)} against a ceiling of {fmtUsd(ceiling, 0)}, {over ? `over by ${fmtUsd(row.over_by_usd)}` : `fits, under by ${fmtUsd(ceiling - cumulative)}`}.
            </span>
            <span className="plan-meter-key" aria-hidden="true">
              <PlanName id={row.version} bn={bn} />
            </span>
            <span className="plan-meter-track" aria-hidden="true">
              {earlier > 0.005 ? <i className="plan-seg plan-seg--earlier" style={{ left: 0, width: scale(earlier) }} /> : null}
              <i className="plan-seg plan-seg--base" style={{ left: scale(earlier), width: `calc(${scale(earlier + base)} - ${scale(earlier)})` }} />
              <i className="plan-seg plan-seg--margin" style={{ left: scale(earlier + base), width: `calc(${scale(cumulative)} - ${scale(earlier + base)})` }} />
              <i className="plan-tick" style={{ left: "75%" }} />
            </span>
            <span className="plan-meter-value num" aria-hidden="true">
              <b>{fmtUsd(cumulative)}</b> <span className="dim">/ {fmtUsd(ceiling, 0)}</span>
            </span>
            <span className="plan-meter-verdict" aria-hidden="true">
              {over ? <Tag tone="inverse">over by {fmtUsd(row.over_by_usd)}</Tag> : <span className="dim">fits</span>}
            </span>
          </div>
        );
      })}
      </div>
      <p className="plan-key" aria-hidden="true">
        <span>
          <i className="plan-seg plan-seg--earlier" /> earlier rungs at their estimate (cumulative ceilings)
        </span>
        <span>
          <i className="plan-seg plan-seg--base" /> estimate
        </span>
        <span>
          <i className="plan-seg plan-seg--margin" /> launch margin
        </span>
        <span>
          <i className="plan-tick plan-tick--key" /> ceiling
        </span>
      </p>
    </div>
  );
}

export default function Budget() {
  const budget = useData<BudgetData>("/budget");
  const status = useData<Status>("/status");
  const bn = useBatches();
  return (
    <Page eyebrow="Data" title="Budget" lead="Spend against the ceilings you set, and what the launch check would say now.">
      <Query query={budget} what="Budget">
        {(b) => {
          const margin = b.estimate_margin ?? 0;
          const rows: SpendRow[] = b.lines.map((line) => ({
            key: line.key,
            name: planName(line.key, bn),
            label: (
              <>
                <PlanName id={line.key} bn={bn} />
                {line.pooled_with.length > 1 ? <span className="dim"> cum.</span> : null}
              </>
            ),
            spent: line.spent_usd ?? 0,
            unknown: line.unknown || line.spent_usd === null ? line.unknown || "scripts.budget_check.read_spend gave no number" : null,
            earlier: line.pooled_with.length && line.pooled_spent_usd !== null && line.spent_usd !== null ? line.pooled_spent_usd - line.spent_usd : 0,
            ceiling: line.ceiling_usd,
            muted: !line.has_data && !line.pooled_spent_usd,
            note: line.unknown ? "spend unknown" : (line.funnel_usd ?? 0) > 0 ? `${fmtUsd(line.funnel_usd)} funnel tiers` : line.runs ? `${fmtInt(line.runs)} runs${line.data_versions.length ? ` (${line.data_versions.map((id) => planName(id, bn)).join(", ")})` : ""}` : line.ceiling_usd === 0 ? "no ceiling set yet" : "",
          }));
          const anyMeasured = b.models.some((m) => m.used_for_estimates);
          const ladderOver = b.decision?.ladder_over ?? [];
          const ratios = measuredRatios(b);
          const tokenModelOver = b.checks.some((c) => c.check && c.check.planned_runs && !c.check.within_budget && c.check.models.some((m) => m.source.startsWith("token model")));
          return (
            <>
              {!b.valid ? (
                <Note tone="strong" title="configs/budget.yaml is not valid">
                  <p className="mono">{b.error}</p>
                </Note>
              ) : null}

              {b.spend_unknown ? (
                <Note tone="strong" title="Spend unknown">
                  <p>
                    <code>scripts.budget_check.read_spend</code> refuses to give a number: {b.spend_unknown}
                  </p>
                  <p>The bars below show ceilings only where spend could not be read. Until this is resolved the launch check fails closed.</p>
                </Note>
              ) : null}

              {b.decision?.open ? <DecisionBox b={b} decision={b.decision} margin={margin} bn={bn} /> : null}

              <div className="cols cols--2-1">
                <Section tour="budget-meters" title="Spent against each ceiling" aside={<span className="mono dim">{b.sources.spend}</span>}>
                  {status.data?.data?.empty ? <NoSpend dataset={b.dataset} /> : null}
                  <SpendMeters rows={rows} foldEmpty />
                  <About label="Reading the bars">
                    <p>Each bar is scaled to its own ceiling. A rung’s ceiling is cumulative: the lighter segment is spend from earlier rungs. Funnel tier spend counts against Run 4.</p>
                  </About>
                </Section>
                <Section title="Totals">
                  <Facts
                    rows={[
                      ["Spent on runs", <span key="r" className="num">{fmtUsd(b.spend.total_runs_usd)} · {fmtInt(b.spend.n_runs)} runs</span>],
                      ["Spent on funnel tiers", <span key="f" className="num">{fmtUsd(b.spend.total_funnel_usd)}</span>],
                      ["Total", <span key="t" className="num strong">{fmtUsd(b.total_spent_usd)}</span>],
                      ...(b.spend_split && b.spend_split.side_versions.length
                        ? ([
                            ["Eval", <span key="st" className="num">{fmtUsd(b.spend_split.study_usd)}</span>],
                            [
                              "Dispatched",
                              <span key="sd" className="num" title={`Batches outside the formal stages (Run 1 to Run 6 and the rungs): real-model shakedowns, not the pipeline self-test data. ${b.spend_split.side_versions.map((id) => `${planName(id, bn)} (id ${id})`).join(", ")}`}>
                                {fmtUsd(b.spend_split.side_usd)} · {b.spend_split.side_versions.map((id) => planName(id, bn)).join(", ")}
                              </span>,
                            ],
                          ] as [string, ReactNode][])
                        : []),
                      ["Launch margin", <span key="m" className="num">{fmtPct(margin)}</span>],
                      ["Prices read on", <span key="p" className="mono">{b.prices_read_on ?? "–"}</span>],
                      ["Prices source", b.prices_source ?? "–"],
                    ]}
                  />
                  <p className="caption">The launch check (<code>scripts/budget_check.py</code>) decides when you start a run (I-14).</p>
                </Section>
              </div>

              <Section tour="budget-launch" title="Launch check now, per plan" aside={<span className="mono dim">{b.sources.checks}</span>}>
                <div className="table-wrap">
                  <table className="table table--tight">
                    <thead>
                      <tr>
                        <th>Plan</th>
                        <th className="al-right">Runs</th>
                        <th className="al-right">Spent (pooled)</th>
                        <th className="al-right">Estimate</th>
                        <th className="al-right">+{fmtPct(margin)}</th>
                        <th className="al-right">Projected</th>
                        <th className="al-right">Ceiling</th>
                        <th>Budget</th>
                        <th>Approval</th>
                        <th>Would launch</th>
                      </tr>
                    </thead>
                    <tbody>
                      {b.checks.map((c) => {
                        const k = c.check;
                        if (!k && c.mock) {
                          return (
                            <tr key={c.name}>
                              <td>
                                <PlanName id={c.name} bn={bn} />
                              </td>
                              <td colSpan={9}>
                                <Tag tone="muted">mock, no gate</Tag> <span className="dim">{c.note}</span>
                              </td>
                            </tr>
                          );
                        }
                        if (!k) {
                          return (
                            <tr key={c.name}>
                              <td>
                                <PlanName id={c.name} bn={bn} />
                              </td>
                              <td colSpan={9}>
                                <Tag tone="inverse">failed closed</Tag> <span className="dim">{c.error}</span>
                              </td>
                            </tr>
                          );
                        }
                        const sources = [...new Set(k.models.map((m) => m.source.replace(/\s*\(n=\d+\)/, "")))].join(", ");
                        return (
                          <tr key={c.name}>
                            <td>
                              <Link to="/jobs" params={{ run_set: c.name }}>
                                <PlanName id={c.name} bn={bn} />
                              </Link>
                            </td>
                            <td className="al-right num">{fmtInt(k.planned_runs)}</td>
                            <td className="al-right num">{fmtUsd(k.spent_usd)}</td>
                            <td className="al-right num" title={sources}>
                              {fmtUsd(k.estimate_usd)}
                            </td>
                            <td className="al-right num">{fmtUsd(k.estimate_with_margin_usd)}</td>
                            <td className="al-right num strong">{fmtUsd(k.projected_usd)}</td>
                            <td className="al-right num">{fmtUsd(k.ceiling_usd, 0)}</td>
                            <td>
                              {!k.planned_runs ? (
                                <span className="dim">–</span>
                              ) : k.within_budget ? (
                                <span className="status status--pass">
                                  <Icon name="check" size={11} />
                                  within
                                </span>
                              ) : (
                                <span title={`Estimate from: ${sources}.${k.models.some((m) => m.source.startsWith("token model")) && ratios ? ` ${ratios}.` : ""}`}>
                                  <Tag tone="inverse">over by {fmtUsd(k.over_by_usd)}</Tag>
                                </span>
                              )}
                            </td>
                            <td>{!c.is_rung ? <span className="dim">not needed</span> : k.approval_problem ? <span title={k.approval_problem}>not approved</span> : <span className="status status--pass">approved</span>}</td>
                            <td>{!k.planned_runs ? <span className="dim">–</span> : k.exit_code === 0 ? "yes" : <strong>no</strong>}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <p className="caption">
                  What <code>scripts/budget_check.py</code> would compute now, without taking the spend lock.
                </p>
                <About label="How spend and estimates are counted">
                  <p>
                    {anyMeasured ? `Estimates use measured per-run costs where a model has at least ${b.min_measured_runs} ingested runs with a cost.` : "No model has enough measured runs yet, so every estimate is the token model."} The check reads spend for the plan’s pooled batch ids, matched exactly: its own batch and, for a Run 3 rung, every earlier rung (the “Spent (pooled)” column). Run costs count under the batch a run is stored with; funnel (blind-set) spend counts against Run 4, or Run 5 / Run 6 for a blind set built from those runs; an in-flight launch that is not fully ingested adds its reserved estimate. A batch stored under another id (a <code>demo-</code> alias) is not counted by the script. Open a plan in <Link to="/jobs">Jobs</Link> for the full output and the command to type.
                  </p>
                </About>
                {tokenModelOver && ratios && !b.decision?.open ? (
                  <p className="caption">
                    An “over by” that rests on the token model is a planning guess. {ratios}; the check switches a model to its measured cost once it has {b.min_measured_runs} runs.
                  </p>
                ) : null}
                {ladderOver.length ? (
                  <Note title="Ladder projection">
                    <p>
                      “Within” above is the check as it would run now. Once the earlier rungs have spent their estimates: {overList(ladderOver, bn)}.
                    </p>
                    <About label="How the projection is made">
                      <p>For each earlier rung it adds the estimate of its planned runs not yet ingested. A rung whose runs are all in adds only its measured spend, already pooled. The margin is counted only on the rung itself.</p>
                    </About>
                  </Note>
                ) : null}
              </Section>

              <div className="cols cols--2">
                <Section title="Cost per run, by model" aside={<span className="mono dim">{b.sources.models}</span>}>
                  <div className="table-wrap">
                    <table className="table table--tight">
                      <thead>
                        <tr>
                          <th>Model</th>
                          <th className="al-right">Runs</th>
                          <th className="al-right">Measured</th>
                          <th className="al-right">Token model</th>
                          <th className="al-right">Ratio</th>
                          <th className="al-right">In</th>
                          <th className="al-right">Cached</th>
                          <th className="al-right">Out</th>
                        </tr>
                      </thead>
                      <tbody>
                        {b.models.map((m) => (
                          <tr key={m.model}>
                            <td className="mono">{m.model}</td>
                            <td className="al-right num">{fmtInt(m.runs)}</td>
                            <td className="al-right num">{m.measured_per_run_usd === null ? "–" : fmtCost(m.measured_per_run_usd)}</td>
                            <td className="al-right num">{m.token_model_per_run_usd === null ? "–" : fmtCost(m.token_model_per_run_usd)}</td>
                            <td className="al-right num">{m.vs_token_model === null ? "–" : `${m.vs_token_model.toFixed(2)}×`}</td>
                            <td className="al-right num">{m.mean_tokens_in === null ? "–" : fmtCompact(m.mean_tokens_in)}</td>
                            <td className="al-right num">{m.mean_tokens_cache_read === null ? "–" : fmtCompact(m.mean_tokens_cache_read)}</td>
                            <td className="al-right num">{m.mean_tokens_out === null ? "–" : fmtCompact(m.mean_tokens_out)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="caption">
                    Mean tokens per run; “In” excludes cached tokens. {b.token_model ? `Token model: ${fmtCompact(b.token_model.input_tokens_per_run)} input and ${fmtCompact(b.token_model.output_tokens_per_run)} output tokens per run, ${fmtPct(b.token_model.cache_hit_fraction)} of input from cache.` : ""}
                    {b.dataset === "demo" ? " In the demo dataset the measured costs are synthetic." : b.dataset === "smoke" ? " In the pipeline self-test data the costs are a mock model's, not a real model's." : ""}
                  </p>
                </Section>
                <Section title="Spend by batch, model and arm" aside={<span className="mono dim">{b.sources.breakdown}</span>}>
                  {b.spend.runs.length ? (
                    <div className="table-wrap table-wrap--scroll">
                      <table className="table table--tight">
                        <thead>
                          <tr>
                            <th>Batch</th>
                            <th>Model</th>
                            <th>Arm</th>
                            <th className="al-right">Runs</th>
                            <th className="al-right">Cost</th>
                            <th className="al-right">Per run</th>
                          </tr>
                        </thead>
                        <tbody>
                          {b.spend.runs.map((r) => (
                            <tr key={`${r.version}-${r.model}-${r.arm}`}>
                              <td>
                                <BatchName id={r.version} names={bn} />
                              </td>
                              <td className="mono">{r.model_key}</td>
                              <td>
                                <ArmTag arm={r.arm} />
                              </td>
                              <td className="al-right num">{fmtInt(r.n_runs)}</td>
                              <td className="al-right num">{fmtUsd(r.cost_usd)}</td>
                              <td className="al-right num">{fmtCost(r.mean_cost_usd)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <Empty title="No run has a cost yet." />
                  )}
                  {b.spend.funnel.length ? (
                    <>
                      <h3 className="sub">Funnel tiers</h3>
                      <div className="table-wrap">
                        <table className="table table--tight">
                          <thead>
                            <tr>
                              <th>Blind set</th>
                              <th>Tier</th>
                              <th className="al-right">Traces</th>
                              <th className="al-right">Rows</th>
                              <th className="al-right">Cost</th>
                            </tr>
                          </thead>
                          <tbody>
                            {b.spend.funnel.map((f) => (
                              <tr key={`${f.blind_set}-${f.tier}-${f.judge}`}>
                                <td className="mono">{f.blind_set}</td>
                                <td className="mono" title={f.judge}>
                                  T{f.tier}
                                </td>
                                <td className="al-right num">{fmtInt(f.n_traces)}</td>
                                <td className="al-right num">{fmtInt(f.n_rows)}</td>
                                <td className="al-right num">{fmtUsd(f.cost_usd)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </>
                  ) : null}
                  <p className="caption">{b.spend.exclusions}</p>
                </Section>
              </div>
            </>
          );
        }}
      </Query>
    </Page>
  );
}

function NoSpend({ dataset }: { dataset: string }) {
  return (
    <p className="caption">
      {dataset === "demo"
        ? "The demo dataset is empty: nothing has been spent in it."
        : dataset === "smoke"
          ? "The pipeline self-test data is empty: run the self-test from Control to fill it (a mock model, no spend)."
          : "No run has been ingested, so nothing has been spent. The bars below show the ceilings only."}
    </p>
  );
}
