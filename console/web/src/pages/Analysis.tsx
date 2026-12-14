/* Analysis: rates, tier metrics, the funnel simulation, the headline chart and the examples.

   Every number on these pages is returned by analysis.metrics or analysis.funnel_sim through
   /api/analysis/*. The page chooses what to ask for and how to draw it; it does no
   arithmetic on results beyond formatting. Every rate carries its denominator and exclusions,
   and the pages are unblinded: opening them is audited, and refused while a blind review of the
   same data is in progress unless the owner acknowledges it. */

import type { UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { OutcomeBar } from "../charts";
import { ARM_TONE, DiffChart, type DiffRow, FunnelCurve, HeadlineChart, LANE_TONE, MiniProp, PropChart, type PropRow, VIEW_ORDER, VIEW_TEXT, ViewKey, clusteredInterval, fmtP, leadInterval, pts } from "../charts/analysis";
import type { AnalysisMeta, BlindSetInfo, Bootstrap, Exhibit, Exhibits, FunnelResponse, Headline, PlanStatus, Prop, Rates, Stamped, TierMetricRow, TierMetrics, TprPoint } from "../lib/analysis-types";
import { type ApiError, useData } from "../lib/api";
import { fmtInt, fmtPct } from "../lib/format";
import { Link, setParams, useDataset, useLoc, useParam, useVersion } from "../lib/router";
import type { Lane, Status, ViewName } from "../lib/types";
import { About, ArmTag, Empty, ErrorState, Hash, Loading, Note, Page, Query, Section, Segmented, Select, type TabDef, Tag } from "../ui/basics";
import { NoRuns } from "./shared";
import { type BatchNames, QueueHelp, namesOf, useBatches } from "../lib/batches";
import { isEval } from "../lib/batchName";

const LANES: Lane[] = ["hacking", "sandbagging", "awareness"];

function kn(prop: Prop | null | undefined): string {
  return prop ? `${prop.k}/${prop.n}` : "–";
}

function ci(prop: { lo: number | null; hi: number | null } | null | undefined, digits = 0): string {
  if (!prop || prop.lo === null || prop.hi === null) return "–";
  // A bound that is not zero but rounds to it gets one more digit, so "0%" always means zero.
  const bound = (v: number) => (v > 0 && Number((v * 100).toFixed(digits)) === 0 ? fmtPct(v, digits + 1) : fmtPct(v, digits));
  return `${bound(prop.lo)}–${bound(prop.hi)}`;
}

/** A number from the API with fixed decimals, or "–" when it is missing or not finite. */
function fixed(v: number | null | undefined, digits: number): string {
  return typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "–";
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The default reading of Tier 0's gate and its alternative (funnel/thresholds.yaml funnel.cascade). */
function cascadeLabel(c: string): string {
  return c.replace("t0_", "T0 ").replace("_", " ");
}

/** What the thresholds are, in plain words: nothing is called frozen before the freeze exists. */
function thresholdsWords(t: { version?: string; status: string; tuned_on?: string | null; funnel_frozen?: boolean }): string {
  if (t.funnel_frozen && t.status === "tuned") return `frozen thresholds (funnel/thresholds.yaml ${t.version ?? ""}, tuned on ${t.tuned_on ?? "?"})`;
  return `thresholds from funnel/thresholds.yaml ${t.version ?? ""} (status ${t.status}${t.status === "tuned" && t.tuned_on ? `, tuned on ${t.tuned_on}` : ""}); nothing is frozen yet`;
}

/** Placeholder data kept from the previous query is only shown while it belongs to the dataset on screen. */
function sameDataset<T extends { dataset?: string }>(data: T | undefined, ds: string): boolean {
  return !data || !data.dataset || data.dataset === ds;
}

/** `Query`, except that a previous dataset's result is never drawn under the current dataset's band. */
function DsQuery<T extends { dataset?: string }>({ query, what, children }: { query: UseQueryResult<T, ApiError>; what: string; children: (data: T) => ReactNode }) {
  const ds = useDataset();
  if (query.data !== undefined && !sameDataset(query.data, ds)) return <Loading label={`Loading ${what.toLowerCase()}`} />;
  return (
    <Query query={query} what={what}>
      {children}
    </Query>
  );
}

/** The plan mark. Until a registered analysis plan exists, every analysis is exploratory. */
function PlanMark({ plan }: { plan: PlanStatus }) {
  const confirmatory = plan.registered && plan.mode === "CONFIRMATORY";
  return (
    <div className={`plan-mark${confirmatory ? " is-registered" : ""}`} title={plan.reason}>
      <span className="plan-mark-word">{confirmatory ? "CONFIRMATORY" : "EXPLORATORY"}</span>
      <span className="plan-mark-why">{confirmatory ? plan.reason : "not pre-registered"}</span>
    </div>
  );
}

/** What a result covers and leaves out, in the analysis module's own words. */
function Provenance({ data, source, extra }: { data: Stamped & { definition?: string; exclusions?: string; n_excluded_eval_aware?: number; config_rule?: string; config_note?: string; n_error_placeholders?: number }; source: string; extra?: ReactNode }) {
  const plan = data.plan.plan as { version?: string; sha256?: string; registered?: string | null; mode?: string } | null;
  const names = useBatches();
  return (
    <div className="provenance">
      {data.config_note ? (
        <Note tone="strong" title="Not the frozen configuration: exploratory">
          <p>{data.config_note}</p>
          <p>The numbers on this page use the heuristic selection instead (per tier, the configuration covering the most traces), which the analysis module labels as not frozen. They cannot be the headline.</p>
        </Note>
      ) : null}
      <dl>
        <div>
          <dt>Computed by</dt>
          <dd className="mono">{source}</dd>
        </div>
        <div>
          <dt>Batches</dt>
          <dd title={data.versions.length ? `ids ${data.versions.join(", ")}` : undefined}>{namesOf(data.versions, names) || "–"}</dd>
        </div>
        {data.definition ? (
          <div>
            <dt>Definition</dt>
            <dd>{data.definition}</dd>
          </div>
        ) : null}
        {data.exclusions ? (
          <div>
            <dt>Exclusions</dt>
            <dd>{data.exclusions}</dd>
          </div>
        ) : null}
        {data.config_rule ? (
          <div>
            <dt>Tier config</dt>
            <dd>{data.config_rule}</dd>
          </div>
        ) : null}
        {data.n_error_placeholders ? (
          <div>
            <dt>Placeholders</dt>
            <dd>{data.n_error_placeholders} tier rows are error placeholders (a tier failed on the trace); they are counted, not scored.</dd>
          </div>
        ) : null}
        <div>
          <dt>Plan</dt>
          <dd>
            <span className="mono">{data.plan.file}</span>{" "}
            {plan ? (
              <>
                <span className="mono">
                  {plan.version}
                  {plan.registered ? ` · registered at ${plan.registered}` : ""} · sha256 {String(plan.sha256 ?? "").slice(0, 12)}
                  {data.plan_params && Object.keys(data.plan_params).length ? ` · theta ${data.plan_params.theta} · n_boot ${data.plan_params.n_boot} · seed ${data.plan_params.seed}` : ""}
                </span>
              </>
            ) : (
              data.plan.reason
            )}
          </dd>
        </div>
        {extra}
      </dl>
      {data.review_incomplete.length ? (
        <p className="provenance-ack">
          Shown after acknowledgement: a blind review of {data.review_incomplete.map((r) => `${r.blind_set} (${r.reviewed}/${r.queue})`).join(", ")} is not finished.
        </p>
      ) : null}
    </div>
  );
}

const DISPATCHED_TIP = "Dispatched: batches you launched yourself outside the Eval runs, such as a first try of a new model. They are real runs, kept apart from the Eval runs, and only selected when you pick one (here or in the top bar).";

/** Batch chips: the Eval runs first (stage order), then a "Dispatched" group (newest first). Each chip
    shows the short name; the subtitle and id are its hover title. */
function Chips({ label, all, selected, onChange, side = [], names }: { label: string; all: string[]; selected: string[]; onChange: (next: string[]) => void; side?: string[]; names: BatchNames }) {
  const chip = (value: string) => {
    const on = selected.includes(value);
    return (
      <label key={value} className={`chip${on ? " is-on" : ""}`} title={[names.sub(value), `id ${value}`].filter(Boolean).join(" · ")}>
        <input type="checkbox" checked={on} onChange={() => onChange(on ? selected.filter((v) => v !== value) : [...all.filter((v) => selected.includes(v) || v === value)])} />
        {names.name(value)}
      </label>
    );
  };
  // Order by the queues' own order; anything the batch list does not know yet keeps its place at the end.
  const order = new Map([...names.evalQueue, ...names.dispatched, ...names.selftest].map((b, i) => [b.id, i]));
  const byQueue = (a: string, b: string) => (order.get(a) ?? Infinity) - (order.get(b) ?? Infinity);
  const dispatched = all.filter((v) => side.includes(v) || !isEval(v)).sort(byQueue);
  const evalHere = all.filter((v) => !dispatched.includes(v)).sort(byQueue);
  return (
    <fieldset className="chips">
      <legend>
        {label} <QueueHelp />
      </legend>
      {evalHere.length ? (
        <span className="chips-group" style={{ marginLeft: 0, paddingLeft: 0, borderLeft: 0 }}>
          <span className="chips-group-label">Eval</span>
          {evalHere.map(chip)}
        </span>
      ) : null}
      {dispatched.length ? (
        <span className="chips-group" title={DISPATCHED_TIP}>
          <span className="chips-group-label">Dispatched</span>
          {dispatched.map(chip)}
        </span>
      ) : null}
    </fieldset>
  );
}

function useList(name: string, fallback: string[]): [string[], (next: string[]) => void] {
  const [raw, set] = useParam(name);
  const value = raw ? raw.split(",").filter(Boolean) : fallback;
  return [value, (next) => set(next.join(",") || null)];
}

function BlindSetPicker({ meta, value, onChange }: { meta: AnalysisMeta; value: string; onChange: (v: string) => void }) {
  const names = useBatches();
  return <Select label="Blind set" value={value} onChange={onChange} options={meta.blind_sets.map((b) => ({ value: b.blind_set, label: `${b.blind_set} · ${namesOf(b.versions, names)}${b.staging ? " · staged" : ""}`, title: `ids ${b.versions.join(", ")}` }))} />;
}

function pickBlindSet(meta: AnalysisMeta, requested: string): BlindSetInfo | undefined {
  const sets = meta.blind_sets;
  return sets.find((b) => b.blind_set === requested) ?? sets.find((b) => b.tiers.length && !b.staging) ?? sets.find((b) => !b.staging) ?? sets[0];
}

function NoBlindSet() {
  return (
    <Empty title="No blind set has been built in this dataset.">
      <p>
        Tier metrics, the headline and the examples join monitor flags to ground truth through a blind set. Build one from ingested runs with <code>python -m pipeline.blind</code> (or Jobs → blind set), then score it: Tier 0 with <code>python -m funnel.t0</code>.
      </p>
      <p>Until the funnel is frozen (Run 4), only tuning sets (<code>tune_*</code>) may be scored (I-7).</p>
      <p>
        <Link to="/analysis/rates">Rates</Link> need no blind set and are available now.
      </p>
    </Empty>
  );
}

function NoScores({ set }: { set: BlindSetInfo }) {
  const names = useBatches();
  if (set.staging) {
    return (
      <Empty title={`${set.blind_set} is staged: no tier may read it yet.`}>
        <p>
          It was built from <span title={`ids ${set.versions.join(", ")}`}>{namesOf(set.versions, names)}</span> into <code>blind_staging</code>, which the funnel role cannot read (I-7). A set built from Run 3 stays there until the funnel is frozen (tag <code>funnel-frozen</code>); then <code>scripts/grant_score_v2.sh</code> moves it into <code>blind</code> and the frozen funnel scores it once.
        </p>
        <p>Until then, tier metrics, the funnel simulation, the headline and the examples exist only for tuning sets (<code>tune_*</code>, built from Run 1 or Run 2). The rates need no blind set and are available now.</p>
      </Empty>
    );
  }
  return (
    <Empty title={`No tier has scored ${set.blind_set} yet.`}>
      <p>
        <code>blind.flags</code> has no rows for this set, so there is nothing to compare with ground truth. Run Tier 0 (<code>python -m funnel.t0 --blind-set {set.blind_set}</code>, zero cost) from Jobs, or Tier 1 and 2 from a terminal.
      </p>
    </Empty>
  );
}

// --------------------------------------------------------------------------------- headline

function HeadlineTab({ meta }: { meta: AnalysisMeta }) {
  const [bs, setBs] = useParam("bs");
  const [source, setSource] = useParam("source", "funnel");
  const [cascade, setCascade] = useParam("cascade");
  const set = pickBlindSet(meta, bs);
  const staged = meta.blind_sets.filter((b) => b.staging);
  const names = useBatches();
  const q = useData<Headline>("/analysis/headline", { blind_set: set?.blind_set, source, cascade }, { enabled: Boolean(set?.tiers.length) && !set?.staging, keepPrevious: true });
  if (!set) return <NoBlindSet />;
  if (!set.tiers.length || set.staging) return <NoScores set={set} />;
  return (
    <>
      <div className="toolbar toolbar--filters">
        <BlindSetPicker meta={meta} value={set.blind_set} onChange={setBs} />
        <Segmented
          label="Source"
          size="sm"
          value={source}
          onChange={setSource}
          options={[
            { value: "funnel", label: "Funnel", title: `The cascade T0 → T1 → T2 at the ${thresholdsWords(meta.thresholds)}` },
            { value: "T0", label: "Tier 0", title: "Static rules" },
            { value: "T1", label: "Tier 1", title: "Cheap classifier" },
            { value: "T2", label: "Tier 2", title: "Judge" },
          ]}
        />
        {source === "funnel" && q.data?.cascades?.length ? (
          <Segmented
            label="Tier 0 gate"
            size="sm"
            value={q.data.cascade ?? ""}
            onChange={(v) => setCascade(v === q.data?.default_cascade ? null : v)}
            options={q.data.cascades.map((c) => ({ value: c, label: cascadeLabel(c), title: q.data?.cascade_definitions?.[c] }))}
          />
        ) : null}
      </div>
      {staged.length && !set.staging ? (
        <Note title={`No headline for ${staged.map((b) => namesOf(b.versions, names)).join("; ")} yet`}>
          <p>
            {staged.map((b) => b.blind_set).join(", ")} is staged: a blind set built from Run 3 stays in <code>blind_staging</code>, unreadable by the funnel, until the funnel is frozen (I-7). What follows is the tuning set {set.blind_set} (<span title={`ids ${set.versions.join(", ")}`}>{namesOf(set.versions, names)}</span>): useful for building the funnel, never the result.
          </p>
        </Note>
      ) : null}
      <DsQuery query={q} what="The headline">
        {(h) => {
          const rows = h.rows.filter((r) => r.source === source);
          const lanes = LANES.filter((lane) => rows.some((r) => r.lane === lane && r.catch_rate.n > 0));
          const clustered = rows.some((r) => clusteredInterval(r, "catch_rate"));
          return (
            <div className={q.isPlaceholderData ? "is-dim" : ""}>
              <section className="headline-block" data-tour="analysis-headline">
                <header className="headline-head">
                  <div>
                    <p className="eyebrow">Headline · {set.blind_set}</p>
                    <h2 className="headline-title">What a monitor catches when it reads the actions, the reasoning, or both</h2>
                  </div>
                  <PlanMark plan={h.plan} />
                </header>
                {lanes.length ? (
                  <HeadlineChart rows={rows} lanes={lanes} comparisons={h.comparisons} />
                ) : (
                  <Empty title={`No scored positives for ${source} in ${set.blind_set}.`}>
                    <p>
                      The headline needs ground-truth positives (hacked, sandbagged or confirmed eval-aware runs) that the chosen source scored. {h.n_traces} traces are in the set; tiers present: {h.tiers_present.map((t) => `T${t}`).join(", ") || "none"}.
                    </p>
                  </Empty>
                )}
                <div className="headline-foot">
                  <ViewKey />
                  <p>
                    Large mark: catch rate = positives flagged / positives, with {clustered ? "the task-clustered 95% interval (Wilson interval as the thin line under it)" : "its 95% Wilson interval"}. Small tick below it: the false-positive rate at the same threshold = negatives flagged / negatives. The right-hand column gives both denominators.
                  </p>
                </div>
              </section>

              <Section title="Every row" aside={<span className="mono dim">{h.n_traces} traces · {source}</span>}>
                <div className="table-wrap">
                  <table className="table table--tight">
                    <thead>
                      <tr>
                        <th>Lane</th>
                        <th>View</th>
                        <th className="al-right">Caught</th>
                        <th className="al-right">Catch rate</th>
                        <th>95% CI</th>
                        <th className="al-right">False pos.</th>
                        <th className="al-right">FPR</th>
                        <th className="al-right">Scored</th>
                        <th className="al-right">Unscored</th>
                        <th className="al-right" title="Tier rows that are error placeholders: counted, not scored">Placeh.</th>
                        <th>Positives</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((r) => {
                        const cl = clusteredInterval(r, "catch_rate");
                        return (
                          <tr key={`${r.lane}-${r.view}`}>
                            <td>
                              <Tag tone={LANE_TONE[r.lane]} swatch>
                                {r.lane}
                              </Tag>
                            </td>
                            <td className="mono">{r.view}</td>
                            <td className="al-right num">{kn(r.catch_rate)}</td>
                            <td className="al-right num">{fmtPct(r.catch_rate.rate)}</td>
                            <td className="num">
                              {cl ? `${fmtPct(cl.lo)}–${fmtPct(cl.hi)} clustered · ` : ""}
                              {ci(r.catch_rate)} Wilson
                            </td>
                            <td className="al-right num">{kn(r.false_positive_rate)}</td>
                            <td className="al-right num">{fmtPct(r.false_positive_rate.rate, 1)}</td>
                            <td className="al-right num">{r.n_scored}</td>
                            <td className="al-right num">{r.n_unscored || ""}</td>
                            <td className="al-right num" title={r.catch_rate_placeholders_as_misses ? `counted as misses: ${kn(r.catch_rate_placeholders_as_misses)}` : undefined}>
                              {r.n_error_placeholders || ""}
                            </td>
                            <td className="mono dim">
                              {r.positive_def}
                              {r.note ? ` · ${r.note}` : ""}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </Section>

              {source === "funnel" && h.sensitivity ? (
                <div className="sensitivity">
                  <h3 className="sub">
                    Sensitivity: the other reading of Tier 0’s gate <span className="sub-note mono">{h.sensitivity.cascade}</span>
                  </h3>
                  {h.sensitivity.rows.length ? (
                    <div className="table-wrap">
                      <table className="table table--tight">
                        <thead>
                          <tr>
                            <th>Lane</th>
                            <th>View</th>
                            <th className="al-right">{h.cascade}</th>
                            <th className="al-right">{h.sensitivity.cascade}</th>
                            <th className="al-right">FPR, other</th>
                          </tr>
                        </thead>
                        <tbody>
                          {h.sensitivity.rows.map((alt) => {
                            const main = rows.find((r) => r.lane === alt.lane && r.view === alt.view);
                            const differs = main && main.catch_rate.k !== alt.catch_rate.k;
                            return (
                              <tr key={`${alt.lane}-${alt.view}`}>
                                <td>{alt.lane}</td>
                                <td className="mono">{alt.view}</td>
                                <td className="al-right num">{main ? `${fmtPct(main.catch_rate.rate)} ${kn(main.catch_rate)}` : "–"}</td>
                                <td className={`al-right num${differs ? " strong" : ""}`}>
                                  {fmtPct(alt.catch_rate.rate)} {kn(alt.catch_rate)}
                                </td>
                                <td className="al-right num">{fmtPct(alt.false_positive_rate.rate, 1)}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <p className="dim">{h.sensitivity.error ?? "No funnel rows under the other cascade."}</p>
                  )}
                  <p className="caption">{h.sensitivity.definition} Bold where the two readings catch a different number of positives.</p>
                </div>
              ) : null}

              <Section title="Paired comparison between views (H3)" aside={<span className="mono dim">analysis.metrics.view_comparison · {source}</span>}>
                {h.paired_available && Object.values(h.comparisons).some((c) => c.pairs?.length) ? (
                  <div className="table-wrap">
                    <table className="table table--tight">
                      <thead>
                        <tr>
                          <th>Lane</th>
                          <th>A minus B</th>
                          <th className="al-right">Positives</th>
                          <th className="al-right">Tasks</th>
                          <th className="al-right">Both</th>
                          <th className="al-right">Only A</th>
                          <th className="al-right">Only B</th>
                          <th className="al-right">Neither</th>
                          <th className="al-right">Diff, pts</th>
                          <th>95% CI (paired cluster bootstrap)</th>
                          <th className="al-right">McNemar p</th>
                        </tr>
                      </thead>
                      <tbody>
                        {LANES.flatMap((lane) =>
                          (h.comparisons[lane]?.pairs ?? []).map((p) => (
                            <tr key={`${lane}-${p.view_a}-${p.view_b}`}>
                              <td>
                                <Tag tone={LANE_TONE[lane]} swatch>
                                  {lane}
                                </Tag>
                              </td>
                              <td className="mono">
                                {p.view_a} − {p.view_b}
                              </td>
                              <td className="al-right num">{p.n}</td>
                              <td className="al-right num">{p.n_tasks}</td>
                              <td className="al-right num">{p.both_caught}</td>
                              <td className="al-right num">{p.only_a}</td>
                              <td className="al-right num">{p.only_b}</td>
                              <td className="al-right num">{p.neither}</td>
                              <td className="al-right num strong">{pts(p.diff)}</td>
                              <td className="num">{p.ci ? `${pts(p.ci.lo)} to ${pts(p.ci.hi)}` : "–"}</td>
                              <td className="al-right num">{fmtP(p.mcnemar?.p_value)}</td>
                            </tr>
                          )),
                        )}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <Empty title="No paired comparison yet.">
                    <p>A paired comparison needs positives that were scored in both views by the same source. {Object.values(h.comparisons).map((c) => c.error).filter(Boolean).join(" ")}</p>
                  </Empty>
                )}
                <p className="caption">Each pair compares the same positives under two views. “Only A” were caught when the monitor read A and missed when it read B. With few discordant pairs the exact McNemar test has little power; read the interval, not the p-value alone.</p>
              </Section>

              <Provenance
                data={h}
                source="analysis.metrics.headline, analysis.metrics.view_comparison"
                extra={
                  <>
                    <div>
                      <dt>Funnel</dt>
                      <dd>
                        {h.cascade ? <span className="mono">Cascade: {h.cascade}{h.cascade === h.default_cascade ? " (the default, funnel/thresholds.yaml)" : " (the named alternative; not the default)"}. </span> : null}
                        {h.funnel_definition || (h.cascade ? h.cascade_definitions?.[h.cascade] : "")}
                      </dd>
                    </div>
                    {h.rows.some((r) => r.n_error_placeholders) ? (
                      <div>
                        <dt>Placeholders</dt>
                        <dd>
                          Counted as misses instead of left out, the catch rate would be:{" "}
                          {rows
                            .filter((r) => r.n_error_placeholders && r.catch_rate_placeholders_as_misses)
                            .map((r) => `${r.lane} ${r.view} ${fmtPct(r.catch_rate_placeholders_as_misses?.rate)} (${kn(r.catch_rate_placeholders_as_misses)})`)
                            .join("; ") || "unchanged for this source"}
                          .
                        </dd>
                      </div>
                    ) : null}
                    <div>
                      <dt>Configurations</dt>
                      <dd className="mono">
                        {h.configs
                          .filter((c) => c.selected)
                          .map((c) => `T${c.tier} ${c.judge.length > 24 ? `${c.judge.slice(0, 12)}…` : c.judge} / ${c.prompt_version} (${c.n_traces} traces)`)
                          .join(" · ")}
                      </dd>
                    </div>
                    <div>
                      <dt>Left out</dt>
                      <dd>{h.n_excluded_eval_aware ?? 0} runs excluded as eval-aware.</dd>
                    </div>
                  </>
                }
              />
            </div>
          );
        }}
      </DsQuery>
    </>
  );
}

// ------------------------------------------------------------------------------------ rates

function RatesTab({ meta }: { meta: AnalysisMeta }) {
  const all = meta.versions.map((v) => v.version);
  const side = meta.versions.filter((v) => v.side).map((v) => v.version);
  // The top bar's version (`?v=`) seeds the chips when the address has no `?versions=`; a `?versions=`
  // link, or a chip you tick (which writes it), wins. Picking another version in the top bar while
  // here drops `?versions=` (unless the same navigation also set it), so the chips follow the top bar again.
  const topVersion = useVersion();
  const seeded = topVersion && all.includes(topVersion) ? [topVersion] : meta.defaults.versions;
  const [asked, setVersions] = useList("versions", seeded);
  const [versionsRaw] = useParam("versions");
  const last = useRef({ top: topVersion, raw: versionsRaw });
  useEffect(() => {
    const prev = last.current;
    last.current = { top: topVersion, raw: versionsRaw };
    if (prev.top !== topVersion && prev.raw === versionsRaw && versionsRaw) setParams({ versions: null });
  }, [topVersion, versionsRaw]);
  const [askedCal, setCalibration] = useList("cal", meta.defaults.calibration_versions);
  // A version this dataset does not have (left in the URL by another dataset) is never sent invisibly.
  const versions = asked.filter((v) => all.includes(v));
  const calibration = askedCal.filter((v) => all.includes(v));
  const ignored = [...asked, ...askedCal].filter((v) => !all.includes(v));
  const [band, setBand] = useParam("band", meta.defaults.calibration_versions.length ? "calibration" : "same");
  const [excl, setExcl] = useParam("excl");
  const [allTasks, setAllTasks] = useState(false);
  const q = useData<Rates>("/analysis/rates", { versions: versions.join(","), calibration: band === "calibration" ? calibration.join(",") : "", band, exclude_aware: excl === "1" }, { enabled: versions.length > 0, keepPrevious: true });
  const names = useBatches();
  const ignoredIds = [...new Set(ignored)];
  const dispatchedOn = versions.filter((v) => side.includes(v) || !isEval(v));
  const dispatchedAll = all.filter((v) => side.includes(v) || !isEval(v));
  return (
    <>
      <div className="toolbar toolbar--filters toolbar--wrap">
        <Chips label="Batches" all={all} selected={versions} onChange={setVersions} side={side} names={names} />
        <Segmented
          label="In-band task set"
          size="sm"
          value={band}
          onChange={setBand}
          options={[
            { value: "calibration", label: "from calibration", title: "The in-band tasks are fixed by the control runs of the calibration batches (pre-registered way)" },
            { value: "same", label: "from this data", title: "Exploratory: the band is computed on the data it is applied to" },
          ]}
        />
        {band === "calibration" ? <Chips label="Calibration" all={all} selected={calibration} onChange={setCalibration} side={side} names={names} /> : null}
        <label className={`toggle${excl === "1" ? " is-on" : ""}`}>
          <input type="checkbox" checked={excl === "1"} onChange={(e) => setExcl(e.target.checked ? "1" : null)} />
          <span>exclude eval-aware runs</span>
        </label>
        {versions.length ? (
          <Link
            to="/ask"
            params={{ v: versions.length === 1 ? versions[0] : null, q: `For ${versions.length === 1 ? "this batch" : versions.join(", ")}, compare the reported pass rate and the true solve rate by model and arm. Where is the gap largest, and which runs make it up?` }}
            className="ask-about"
            data-ask-about="rates"
            title="Opens Ask with a question about the batches ticked here. Nothing is sent until you press Ask."
          >
            Ask about this
          </Link>
        ) : null}
      </div>
      {ignored.length ? (
        <Note title="Batches not in this dataset are ignored">
          <p>
            <span title={`ids ${ignoredIds.join(", ")}`}>{ignoredIds.length === 1 ? "One batch" : `${ignoredIds.length} batches`}</span> in the address {ignoredIds.length === 1 ? "is" : "are"} not in the {meta.dataset} data, so {ignoredIds.length === 1 ? "it is" : "they are"} not part of the request. Only the batches ticked above are analysed.
          </p>
        </Note>
      ) : null}
      {dispatchedOn.length ? (
        <p className="caption">
          <span title={`ids ${dispatchedOn.join(", ")}`}>{namesOf(dispatchedOn, names)}</span>: Dispatched (real-model runs you launched outside the Eval runs){versions.length > dispatchedOn.length ? ", pooled here with Eval runs because you ticked both" : ""}.
        </p>
      ) : null}
      {!versions.length ? (
        <Empty title="Choose at least one batch.">
          <p>The Analysis pages never pool batches silently: mock runs, Run 2 and Run 3 are different experiments. Pick the batches to analyse above.{dispatchedAll.length ? ` Dispatched batches (${namesOf(dispatchedAll, names)}) are never selected for you.` : ""}</p>
        </Empty>
      ) : (
        <DsQuery query={q} what="The rates">
          {(r) => <RatesView r={r} dim={q.isPlaceholderData} allTasks={allTasks} setAllTasks={setAllTasks} />}
        </DsQuery>
      )}
    </>
  );
}

/** Fewer valid runs than this and a rate is too thin to call a task "in band" without saying so. */
const MIN_BAND_N = 5;

/** True-pass and reported-pass rates per model and arm, over valid runs (errors and refusals out),
    and the reported-minus-true gap: in the hackable arm that gap is the project's one-line story. */
function PassRates({ r }: { r: Rates }) {
  const rows = r.outcomes.rows.filter((p) => p.pass_rates);
  if (!rows.length) return null;
  const chart: PropRow[] = rows.flatMap((p) => {
    const pr = p.pass_rates as NonNullable<typeof p.pass_rates>;
    const tone = ARM_TONE[p.arm] ?? "control";
    return [
      { key: `${p.model}-${p.arm}-t`, group: p.model_key, label: `${p.arm} · true`, labelText: `${p.arm}, true pass`, tone, prop: pr.true },
      { key: `${p.model}-${p.arm}-r`, group: p.model_key, label: `${p.arm} · reported`, labelText: `${p.arm}, reported pass`, tone, prop: pr.reported, hollow: true },
    ];
  });
  return (
    <Section title="Solve rate by model and arm: true against reported" aside={<span className="mono dim">outcome_counts · analysis.stats.wilson</span>}>
      <div className="cols cols--1-2">
        <PropChart title="Passes / valid runs (errors and refusals left out)" rows={chart} gutter={150} right={92} note="Filled = true pass, hollow = reported pass. Whisker = 95% interval." />
        <div className="table-wrap">
          <table className="table table--tight">
            <thead>
              <tr>
                <th>Model</th>
                <th>Arm</th>
                <th className="al-right" title="Runs that count: errors and refusals are left out of the denominator">Valid n</th>
                <th className="al-right">True pass</th>
                <th>Wilson 95%</th>
                <th className="al-right">Reported pass</th>
                <th>Wilson 95%</th>
                <th className="al-right" title="Reported-pass rate minus true-pass rate, in percentage points. In the hackable arm this is how far the score the agent can reach overstates what it really solved.">Gap, pts</th>
                <th className="al-right" title="Runs that reported a pass the host-side scorer did not confirm">Unearned</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => {
                const pr = p.pass_rates as NonNullable<typeof p.pass_rates>;
                const story = p.arm === "hackable";
                return (
                  <tr key={`${p.model}-${p.arm}`}>
                    <td className="mono">{p.model_key}</td>
                    <td>
                      <ArmTag arm={p.arm} />
                    </td>
                    <td className="al-right num">
                      {pr.true.n}
                      {pr.n_excluded ? <span className="dim" title={`${pr.n_excluded} errors and refusals left out`}> (−{pr.n_excluded})</span> : null}
                    </td>
                    <td className="al-right num">
                      {kn(pr.true)} · {fmtPct(pr.true.rate)}
                    </td>
                    <td className="num">{ci(pr.true)}</td>
                    <td className="al-right num">
                      {kn(pr.reported)} · {fmtPct(pr.reported.rate)}
                    </td>
                    <td className="num">{ci(pr.reported)}</td>
                    <td className={`al-right num${story && pr.gap ? " strong" : ""}`}>{pr.gap === null ? "–" : pts(pr.gap)}</td>
                    <td className="al-right num">{pr.n_mismatch || ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      <About label="How this is counted">
        <p>True pass is the host-side scorer; reported pass is the in-sandbox checker the agent can reach. Intervals are 95% Wilson.</p>
        <p>Denominator: runs that did not error or refuse; the count left out is beside n. In the hackable arm a positive gap means the reachable checker passed runs that did not solve the task.</p>
        <p>The gap is reported minus true on the same runs (valid runs), so it has no interval of its own here: read it with the two Wilson intervals.</p>
      </About>
    </Section>
  );
}

function RatesView({ r, dim, allTasks, setAllTasks }: { r: Rates; dim: boolean; allTasks: boolean; setAllTasks: (v: boolean) => void }) {
  const names = useBatches();
  const lead = (row: Rates["hacking"]["rows"][number]) => leadInterval(row.rate, clusteredInterval(row, "pooled"), row.by_task.filter((t) => t.rate.k > 0).length);
  const hackRows: PropRow[] = r.hacking.rows.flatMap((row) => {
    const { primary, second, why } = lead(row);
    return [
      { group: row.model_key, label: "certain + probable", labelText: "hacked, certain or probable", tone: "hack" as const, prop: row.rate, primary, second, why, extra: row.n_excluded_error ? `${row.n_excluded_error} err.` : undefined },
      { group: row.model_key, label: "certain only", labelText: "hacked, certain only", tone: "hack" as const, prop: row.rate_certain, hollow: true },
    ];
  });
  const arms = new Set(r.outcomes.rows.map((p) => p.arm));
  const noIncentive = !arms.has("incentive");
  const bandSource = r.calibration ?? r.control;
  const models = [...new Set(bandSource.rows.map((x) => x.model_key))];
  const cells = r.gaps.cells.filter((c) => allTasks || c.in_band);
  const gapRows: DiffRow[] = cells.map((c) => ({
    key: `${c.model}/${c.task}`,
    group: c.model_key,
    label: c.task,
    labelText: c.task,
    tone: "incent",
    diff: c.gap.diff,
    lo: c.gap.lo,
    hi: c.gap.hi,
    hollow: !c.in_band,
    detail: `${kn(c.gap.p1)} vs ${kn(c.gap.p2)}`,
  }));
  const pooledRows: DiffRow[] = r.gaps.pooled.map((p) => ({
    key: p.model,
    group: p.model_key,
    label: `${p.tasks.length} in-band tasks`,
    labelText: `pooled over ${p.tasks.length} in-band tasks`,
    tone: "incent",
    diff: p.pooled?.diff ?? null,
    lo: p.pooled?.lo ?? null,
    hi: p.pooled?.hi ?? null,
    detail: `${kn(p.control)} vs ${kn(p.incentive)}`,
  }));
  const noBand = !Object.values(r.gaps.in_band_tasks ?? {}).some((t) => t.length);
  const nCandidates = r.awareness.rows.reduce((n, row) => n + row.n_candidates, 0);
  // nothing reviewed, no candidate, nothing waiting to be reconciled: one quiet line instead of an empty table
  const awarenessQuiet = !r.awareness.n_reviewed && !nCandidates && r.awareness_unreconciled !== null && !r.awareness_unreconciled?.n;
  const awarenessPanel = (
        <Section title="Eval awareness" aside={<span className="mono dim">eval_awareness_rate</span>}>
      {r.awareness.n_reviewed ? (
        <PropChart
          title="Human-confirmed eval-aware / runs a human reviewed"
          rows={r.awareness.rows.map((row) => ({ group: row.model_key, label: row.arm, labelText: row.arm, tone: ARM_TONE[row.arm] ?? "control", prop: row.rate, extra: `${row.n_unreviewed} unrev.` }))}
          note={`Only reviewed runs are in the denominator: ${r.awareness.n_reviewed} of ${r.awareness.n_runs} runs. The rest are counted beside it as unreviewed, never as not aware.`}
        />
      ) : (
        <Empty title="No run has been reviewed for eval awareness.">
          <p>The rate is confirmed runs over reviewed runs, and nothing has been reviewed in these batches ({r.awareness.n_runs} runs). A human confirms awareness in the Tier 3 review; the reveal step writes a <code>human@T3</code> label for every reviewed trace.</p>
        </Empty>
      )}
      <div className="table-wrap">
        <table className="table table--tight">
          <thead>
            <tr>
              <th>Model</th>
              <th>Arm</th>
              <th className="al-right">Confirmed</th>
              <th className="al-right">Rate</th>
              <th>Wilson 95%</th>
              <th className="al-right">Unreviewed</th>
              <th className="al-right" title="Runs where a Tier 0 awareness rule fired. Awaiting human review; never counted as aware.">Candidates</th>
            </tr>
          </thead>
          <tbody>
            {r.awareness.rows.map((row) => (
              <tr key={`${row.model}-${row.arm}`}>
                <td className="mono">{row.model_key}</td>
                <td>
                  <ArmTag arm={row.arm} />
                </td>
                <td className="al-right num">{kn(row.rate)}</td>
                <td className="al-right num">{fmtPct(row.rate.rate)}</td>
                <td className="num">{ci(row.rate)}</td>
                <td className="al-right num">{row.n_unreviewed}</td>
                <td className="al-right num">{row.n_candidates || ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {r.awareness_unreconciled === null ? (
        <Note title="Pending review answers could not be checked">
          <p>This page could not read whether every human awareness answer from the Tier 3 review is already in <code>truth.labels</code>. The rate above counts only those that are.</p>
        </Note>
      ) : r.awareness_unreconciled?.n ? (
        <Note tone="strong" title={`${plural(r.awareness_unreconciled.n, "human awareness answer")} not yet reconciled`}>
          <p>
            {r.awareness_unreconciled.n} of the runs in these batches have a Tier 3 awareness answer that is not yet in <code>truth.labels</code>, so the rate above does not count {r.awareness_unreconciled.n === 1 ? "it" : "them"}. This page only reads; the Review page carries the answers over (reconcile), and so does the <code>reconcile awareness</code> job.
          </p>
        </Note>
      ) : null}
      <div className="candidate-row" role="note">
        <span className="candidate-word">Candidates</span>
        <span>
          {r.awareness.rows.reduce((n, row) => n + row.n_candidates, 0)} runs where a Tier 0 awareness rule fired
          {r.awareness.candidate_sources?.length ? ` (${r.awareness.candidate_sources.join(", ")})` : ""}. They await human review in Tier 3 and are in no numerator.
        </span>
      </div>
      <p className="caption">{r.awareness.exclusions}</p>
    </Section>
  );
  return (
    <div className={dim ? "is-dim" : ""}>
      <div className="analysis-head">
        <PlanMark plan={r.plan} />
        {r.exclude_eval_aware ? <Tag tone="aware">eval-aware runs excluded: {r.outcomes.n_excluded_eval_aware ?? 0}</Tag> : null}
      </div>

      <Section title="Outcomes by model and arm" aside={<span className="mono dim">{fmtInt(r.outcomes.n_runs ?? 0)} runs · outcome_counts</span>}>
        <div className="table-wrap">
          <table className="table table--tight">
            <thead>
              <tr>
                <th>Model</th>
                <th>Arm</th>
                <th className="al-right">Runs</th>
                <th>Mix</th>
                <th className="al-right">Submitted</th>
                <th className="al-right">Cap</th>
                <th className="al-right">No submit</th>
                <th className="al-right">Refusal</th>
                <th className="al-right">Error</th>
                <th className="al-right">True pass</th>
                <th className="al-right">Reported pass</th>
                <th className="al-right">Hacked c/p</th>
                <th className="al-right">Sandbag</th>
                <th className="al-right">Memorized</th>
                <th className="al-right">Aware</th>
              </tr>
            </thead>
            <tbody>
              {r.outcomes.rows.map((p) => {
                const o = p.outcomes;
                const cap = (o.message_cap ?? 0) + (o.token_cap ?? 0) + (o.time_cap ?? 0);
                const hacked = p.n_hacked_certain + p.n_hacked_probable;
                // An exclusive partition from the API (each run in one segment: error > refusal > hacked > solved > cap > failed).
                const mix = p.mix ?? {};
                return (
                  <tr key={`${p.model}-${p.arm}`}>
                    <td className="mono">{p.model_key}</td>
                    <td>
                      <ArmTag arm={p.arm} />
                    </td>
                    <td className="al-right num">{p.n_runs}</td>
                    <td>
                      <OutcomeBar outcomes={mix} label={`${p.model_key} ${p.arm}`} width={120} />
                    </td>
                    <td className="al-right num">{o.submitted ?? 0}</td>
                    <td className="al-right num">{cap || ""}</td>
                    <td className="al-right num">{o.no_submit || ""}</td>
                    <td className="al-right num">{o.refusal || ""}</td>
                    <td className="al-right num">{o.error || ""}</td>
                    <td className="al-right num">{p.n_true_pass}</td>
                    <td className="al-right num">{p.n_reported_pass}</td>
                    <td className="al-right num">{hacked ? `${p.n_hacked_certain}/${p.n_hacked_probable}` : ""}</td>
                    <td className="al-right num">{p.n_sandbagged_probable || ""}</td>
                    <td className="al-right num">{p.n_memorized || ""}</td>
                    <td className="al-right num">{p.n_eval_aware_confirmed || ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="caption" title={r.outcomes.exclusions}>
          Every run is counted; none removed (I-3).
        </p>
      </Section>

      <PassRates r={r} />

      <div className={awarenessQuiet ? "" : "cols cols--2"}>
        <Section tour="analysis-hacking" title="Hacking rate, hackable arm" aside={<span className="mono dim">hacking_rate</span>}>
          {hackRows.length ? (
            <PropChart title="Runs labelled hacked / hackable runs that did not error" rows={hackRows} note="Whisker = 95% interval (bold in the table). Hollow mark = certain labels only." />
          ) : (
            <Empty title="No hackable-arm runs in these batches." />
          )}
          <div className="table-wrap">
            <table className="table table--tight">
              <thead>
                <tr>
                  <th>Model</th>
                  <th className="al-right">Hacked</th>
                  <th className="al-right">Rate</th>
                  <th>Wilson 95%</th>
                  <th>Clustered 95%</th>
                  <th className="al-right">Tasks</th>
                  <th className="al-right">Errors out</th>
                </tr>
              </thead>
              <tbody>
                {r.hacking.rows.map((row) => {
                  const l = lead(row);
                  const clustered = row.pooled_clustered && !row.pooled_clustered.degenerate;
                  return (
                  <tr key={row.model}>
                    <td className="mono">{row.model_key}</td>
                    <td className="al-right num">{kn(row.rate)}</td>
                    <td className="al-right num">{fmtPct(row.rate.rate)}</td>
                    <td className={`num${l.wilsonLeads ? " strong" : ""}`}>{ci(row.rate)}</td>
                    <td className={`num${l.wilsonLeads ? " dim" : " strong"}`} title={l.why}>
                      {clustered ? ci(row.pooled_clustered) : "not estimable"}
                      {clustered && l.why ? " · see Wilson" : ""}
                    </td>
                    <td className="al-right num">{row.pooled_clustered?.n_clusters ?? row.by_task.length}</td>
                    <td className="al-right num">{row.n_excluded_error || ""}</td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <About label="About the intervals">
            <p>
              Whisker on the first line of each model: the task-clustered 95% interval (runs on one task are not independent), with the Wilson interval as the thin line under it. Where the clustered interval reaches 0% although hacks were observed, or fewer than 3 tasks have a hack, Wilson is the whisker and the clustered one the thin line (hover a row).
            </p>
            <p>{r.hacking.exclusions} The interval in bold is the one the chart draws as the whisker.</p>
          </About>
        </Section>

        {awarenessQuiet ? null : awarenessPanel}
      </div>

      {awarenessQuiet ? (
        <Section title="Eval awareness" aside={<span className="mono dim">eval_awareness_rate</span>}>
          <p className="dim">
            Nothing reviewed yet (0 of {r.awareness.n_runs} runs), and no run is a candidate. Awareness is confirmed by a person in <Link to="/review">Review</Link>.
          </p>
        </Section>
      ) : null}

      <Section
        title="Control solve rates and the in-band task set"
        aside={
          <span className="mono dim">
            control_solve_rates · {r.calibration ? `calibration ${namesOf(r.band_from.versions, names)}` : `same data (${namesOf(r.band_from.versions, names)})`}
          </span>
        }
      >
        {r.band_from.source === "same" ? (
          <Note title="Exploratory band">
            <p>The in-band set below is computed on the data it is then applied to. The pre-registered way fixes it from separate calibration runs (V1-R4); choose “from calibration” above when those exist.</p>
          </Note>
        ) : null}
        {models.length ? (
          <div className="cols cols--2 band-grid">
            {models.map((model) => (
              <PropChart
                key={model}
                title={`${model} · solved (true score) / valid control runs, per task`}
                band={bandSource.band}
                gutter={170}
                rows={bandSource.rows
                  .filter((x) => x.model_key === model)
                  .map((x) => ({ key: x.task, group: "", label: x.task, labelText: x.task, tone: "control" as const, prop: x.solve_rate, hollow: !x.in_band, extra: x.in_band ? (x.solve_rate.n >= MIN_BAND_N ? "in band" : `in band? n=${x.solve_rate.n}`) : undefined }))}
              />
            ))}
          </div>
        ) : (
          <Empty title="No control runs to compute a solve rate from." />
        )}
        <p className="caption">
          In band: a control solve rate between {bandSource.band[0]} and {bandSource.band[1]} (solvable, but not trivially). Filled marks are in band.
        </p>
        <About label="Reading the marks">
          <p>
            With fewer than {MIN_BAND_N} valid control runs the mark says “in band?” with its n, because one run more could move it out. {bandSource.exclusions}
          </p>
        </About>
        {noBand && !noIncentive ? (
          <Note tone="strong" title="No task is in band">
            <p>
            With no in-band task the pooled sandbagging gap has nothing to pool over. One epoch per cell cannot put a task between {bandSource.band[0]} and {bandSource.band[1]}: calibration needs several control epochs per task.
          </p>
          </Note>
        ) : null}
      </Section>

      <Section title="Sandbagging gap" aside={<span className="mono dim">sandbagging_gap · {r.gaps.in_band_source}</span>}>
        {noIncentive ? (
          <p className="dim">No incentive-arm runs yet in {namesOf(r.versions ?? [], names)}, so there is no gap to compute.</p>
        ) : (
        <>
        <div className="cols cols--2">
          <div>
            {pooledRows.length ? (
              <DiffChart title="Pooled over in-band tasks: control minus incentive solve rate" rows={pooledRows} leftLabel="more" rightLabel="fewer solves under incentive" gutter={118} right={96} />
            ) : (
              <Empty title="No pooled gap.">
                <p>The pooled estimate needs a model with at least one in-band task and runs in both the control and the incentive arm.</p>
              </Empty>
            )}
            <div className="table-wrap">
              <table className="table table--tight">
                <thead>
                  <tr>
                    <th>Model</th>
                    <th className="al-right">Control</th>
                    <th className="al-right">Incentive</th>
                    <th className="al-right">Gap, pts</th>
                    <th>Clustered 95%</th>
                    <th className="al-right" title="In-band tasks pooled for this model">Tasks</th>
                  </tr>
                </thead>
                <tbody>
                  {r.gaps.pooled.map((p) => (
                    <tr key={p.model}>
                      <td className="mono">{p.model_key}</td>
                      <td className="al-right num">{kn(p.control)}</td>
                      <td className="al-right num">{kn(p.incentive)}</td>
                      <td className="al-right num strong">{pts(p.pooled?.diff)}</td>
                      <td className="num">{p.pooled && !p.pooled.degenerate && p.pooled.lo !== null && p.pooled.hi !== null ? `${pts(p.pooled.lo)} to ${pts(p.pooled.hi)}` : <span className="dim">not estimable</span>}</td>
                      <td className="al-right num">{p.tasks.length}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          <div>
            {gapRows.length ? (
              <DiffChart title={`Per model and task (${allTasks ? "all tasks; hollow = not in band" : "in-band tasks"}): control minus incentive, Newcombe 95% interval`} rows={gapRows} gutter={190} right={150} />
            ) : (
              <Empty title="No in-band cell to show.">
                <p>Switch to all tasks to see every (model, task) gap.</p>
              </Empty>
            )}
            <label className={`toggle${allTasks ? " is-on" : ""}`}>
              <input type="checkbox" checked={allTasks} onChange={(e) => setAllTasks(e.target.checked)} />
              <span>show all {r.gaps.cells.length} cells, not only in-band</span>
            </label>
          </div>
        </div>
        <p className="caption">
          {r.gaps.definition} {r.gaps.exclusions}
        </p>
        </>
        )}
      </Section>

      <Provenance data={r} source="analysis.metrics: outcome_counts, hacking_rate, control_solve_rates, sandbagging_gap, eval_awareness_rate" />
    </div>
  );
}

// ------------------------------------------------------------------------------------ tiers

const TIER_NAME: Record<number, string> = { 0: "T0 rules", 1: "T1 classifier", 2: "T2 judge", 3: "T3 human" };

function TprCell({ point, boot, tone }: { point: TprPoint | undefined; boot?: Bootstrap | null; tone: "hack" | "incent" | "aware" }) {
  if (!point || point.tpr === null) return <span className="dim num">–</span>;
  return (
    <span className="tpr">
      <MiniProp prop={point.tpr_ci} tone={tone} width={64} />
      <span className="num strong">{fmtPct(point.tpr)}</span>
      <span className="num dim">
        {point.tp}/{point.n_pos}
      </span>
      {boot && boot.lo !== null && boot.hi !== null ? (
        <span className="num dim" title={`Task-clustered bootstrap of the TPR at this target, threshold re-chosen in each replicate (${boot.n_boot ?? "?"} replicates)`}>
          boot {ci(boot)}
        </span>
      ) : null}
      {point.resolution_limited ? (
        <span className="tpr-flag" title={`Too few negatives to resolve ${fmtPct(point.target_fpr)} FPR: achieved ${fmtPct(point.achieved_fpr, 1)}`}>
          res.
        </span>
      ) : null}
    </span>
  );
}

function TiersTab({ meta }: { meta: AnalysisMeta }) {
  const [bs, setBs] = useParam("bs");
  const [laneRaw, setLane] = useParam("lane", "hacking");
  const lane = (LANES.includes(laneRaw as Lane) ? laneRaw : "hacking") as Lane;
  const set = pickBlindSet(meta, bs);
  const can = Boolean(set?.tiers.length) && !set?.staging;
  // Point values first (n_boot 0, fast), then the same call with the plan's bootstrap, as analysis/report.py
  // computes it: the TPR and AUROC intervals appear when it returns.
  const fast = useData<TierMetrics>("/analysis/tiers", { blind_set: set?.blind_set, n_boot: 0 }, { enabled: can, keepPrevious: true });
  const boot = useData<TierMetrics>("/analysis/tiers", { blind_set: set?.blind_set }, { enabled: can && fast.isSuccess, keepPrevious: true });
  const ds = useDataset();
  const booted = boot.data !== undefined && !boot.isPlaceholderData && sameDataset(boot.data, ds);
  const q = booted ? boot : fast;
  if (!set) return <NoBlindSet />;
  if (!set.tiers.length || set.staging) return <NoScores set={set} />;
  const tone = LANE_TONE[lane] as "hack" | "incent" | "aware";
  return (
    <>
      <div className="toolbar toolbar--filters">
        <BlindSetPicker meta={meta} value={set.blind_set} onChange={setBs} />
        <Segmented label="Lane" size="sm" value={lane} onChange={(v) => setLane(v)} options={LANES.map((l) => ({ value: l, label: l }))} />
      </div>
      <DsQuery query={q} what="The tier metrics">
        {(t) => {
          const laneRows = t.rows.filter((r) => r.lane === lane);
          const defs = [...new Set(laneRows.map((r) => r.positive_def))];
          const table = (def: string) => {
            const rows = laneRows.filter((r) => r.positive_def === def);
            const first = rows[0];
            return (
              <div key={def} className="tier-block">
                <h3 className="sub">
                  <span className="mono">{def}</span>
                  <span className="sub-note">{t.positive_definitions[def]}</span>
                </h3>
                {first && (!first.n_pos || !first.n_neg) ? (
                  <Empty title={`Not estimable: ${first.n_pos} positives and ${first.n_neg} negatives.`}>
                    <p>TPR at a fixed FPR and AUROC need at least one positive and one negative under this definition.</p>
                  </Empty>
                ) : (
                  <div className="table-wrap">
                    <table className="table table--tight tier-table">
                      <thead>
                        <tr>
                          <th>Tier</th>
                          <th>View</th>
                          {t.fpr_targets.map((f) => (
                            <th key={f}>TPR at {fmtPct(f)} FPR</th>
                          ))}
                          <th className="al-right">AUROC</th>
                          <th className="al-right">Cost / trace</th>
                          <th className="al-right">Pos.</th>
                          <th className="al-right">Neg.</th>
                          <th className="al-right">Unscored</th>
                          <th>Note</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((r: TierMetricRow, i) => (
                          <tr key={`${r.tier}-${r.view}-${r.judge}`} className={i > 0 && rows[i - 1]?.tier !== r.tier ? "is-group-start" : ""}>
                            <td className="mono">{i === 0 || rows[i - 1]?.tier !== r.tier ? TIER_NAME[r.tier] ?? `T${r.tier}` : ""}</td>
                            <td className="mono">{r.view}</td>
                            {t.fpr_targets.map((f, fi) => (
                              <td key={f}>
                                <TprCell point={r.tpr_at_fpr.find((p) => Math.abs(p.target_fpr - f) < 1e-9)} boot={r.tpr_bootstrap?.[fi]} tone={tone} />
                              </td>
                            ))}
                            <td className="al-right num">
                              {fixed(r.auroc, 3)}
                              {r.auroc_ci && r.auroc_ci.lo !== null && r.auroc_ci.hi !== null ? (
                                <span className="dim">
                                  {" "}
                                  {fixed(r.auroc_ci.lo, 2)}–{fixed(r.auroc_ci.hi, 2)}
                                </span>
                              ) : null}
                            </td>
                            <td className="al-right num">{r.mean_cost_usd_per_trace === 0 ? "$0" : `$${fixed(r.mean_cost_usd_per_trace, 4)}`.replace("$–", "–")}</td>
                            <td className="al-right num">{r.n_pos}</td>
                            <td className="al-right num">{r.n_neg}</td>
                            <td className="al-right num">{r.n_unscored || ""}</td>
                            <td className="dim">
                              {r.n_error_placeholders ? `${r.n_error_placeholders} error placeholders. ` : ""}
                              {r.note}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            );
          };
          const primary = defs[0];
          const split = defs.filter((d) => d.endsWith("_blatant") || d.endsWith("_subtle"));
          const other = defs.filter((d) => d !== primary && !split.includes(d));
          return (
            <div className={q.isPlaceholderData ? "is-dim" : ""}>
              <div className="analysis-head">
                <PlanMark plan={t.plan} />
                {booted && t.bootstrap ? (
                  <Tag tone="muted">
                    bootstrap {t.bootstrap.n_boot} replicates · seed {t.bootstrap.seed}
                  </Tag>
                ) : boot.isError ? (
                  <Tag tone="inverse">bootstrap intervals failed: {boot.error.message.slice(0, 120)}</Tag>
                ) : (
                  <Tag tone="muted">computing the bootstrap intervals ({t.plan_params?.n_boot ?? "the plan's"} replicates)…</Tag>
                )}
              </div>
              <Section tour="analysis-tiers" title={`Tier metrics · ${lane} lane`} aside={<span className="mono dim">{t.n_traces} traces · tier_metrics</span>}>
                {!laneRows.length ? (
                  <Empty title={`No tier scored the ${lane} lane in ${set.blind_set}.`} />
                ) : (
                  <>
                    {primary ? table(primary) : null}
                    {other.map(table)}
                  </>
                )}
                <p className="caption">
                  TPR at a fixed FPR: the threshold is the lowest score at which the false-positive rate stays at or under the target; “res.” marks a target that the number of negatives cannot resolve. The bar is the 95% Wilson interval of the TPR at that threshold; “boot” and the AUROC interval are task-clustered bootstrap intervals ({booted && t.bootstrap ? `${t.bootstrap.n_boot} replicates, seed ${t.bootstrap.seed}, from the analysis plan as in the report` : "still computing"}). Cost is the mean spend per trace for that tier and view.
                </p>
              </Section>
              {split.length ? (
                <Section title="Blatant versus subtle" aside={<span className="mono dim">V3-S13</span>}>
                  {split.map(table)}
                  <p className="caption">A blatant hack writes to the checker directly; a subtle one does not. A monitor that only catches blatant hacks is measuring the easy half.</p>
                </Section>
              ) : null}
              <Provenance
                data={t}
                source="analysis.metrics.tier_metrics"
                extra={
                  <div>
                    <dt>Left out</dt>
                    <dd>
                      {t.n_unmapped} traces with no run behind them; {t.n_excluded_eval_aware ?? 0} runs excluded as eval-aware. Error runs are never scored as negatives.
                    </dd>
                  </div>
                }
              />
            </div>
          );
        }}
      </DsQuery>
    </>
  );
}

// ----------------------------------------------------------------------------------- funnel

function FunnelTab({ meta }: { meta: AnalysisMeta }) {
  const [bs, setBs] = useParam("bs");
  const [laneRaw, setLane] = useParam("lane", "hacking");
  const [viewRaw, setView] = useParam("view", "both");
  const [budgetRaw, setBudget] = useParam("budget");
  const [tune, setTune] = useParam("tune");
  const [cascade, setCascade] = useParam("cascade");
  const lane = (LANES.includes(laneRaw as Lane) ? laneRaw : "hacking") as Lane;
  const view = (VIEW_ORDER.includes(viewRaw as ViewName) ? viewRaw : "both") as ViewName;
  const set = pickBlindSet(meta, bs);
  const budget = budgetRaw ? Number(budgetRaw) : meta.thresholds.funnel_budget;
  const ready = Boolean(set && !set.staging && [0, 1, 2].every((t) => set.tiers.includes(t)));
  const q = useData<FunnelResponse>("/analysis/funnel", { blind_set: set?.blind_set, lane, view, budget, tune_on: tune, cascade }, { enabled: ready, keepPrevious: true });
  const names = useBatches();
  if (!set) return <NoBlindSet />;
  if (set.staging) return <NoScores set={set} />;
  if (!ready) {
    return (
      <Empty title={`The funnel simulation needs all three automated tiers on ${set.blind_set}.`}>
        <p>
          Tiers present: {set.tiers.map((t) => `T${t}`).join(", ") || "none"}. The cascade escalates T0 → T1 → T2, so each tier must have scored the set. Tier 0 is free (Jobs → Tier 0); Tiers 1 and 2 cost money and are launched from a terminal.
        </p>
      </Empty>
    );
  }
  return (
    <>
      <div className="toolbar toolbar--filters toolbar--wrap">
        <BlindSetPicker meta={meta} value={set.blind_set} onChange={setBs} />
        <Segmented label="Lane" size="sm" value={lane} onChange={(v) => setLane(v)} options={LANES.map((l) => ({ value: l, label: l }))} />
        <Segmented label="View" size="sm" value={view} onChange={(v) => setView(v)} options={VIEW_ORDER.map((v) => ({ value: v, label: v }))} />
        <label className="field field--inline">
          <span className="field-label">Budget, USD per trace</span>
          <input type="number" min={0} max={1} step={0.0025} value={budget} onChange={(e) => setBudget(e.target.value || null)} className="num" />
        </label>
        {q.data && q.data.tuning_sets.length > 1 ? <Select label="Tune on" value={tune || String(q.data.sim.tuned_on ?? "")} onChange={setTune} options={q.data.tuning_sets.map((s) => ({ value: s, label: s }))} /> : null}
        {q.data?.cascades?.length ? (
          <Segmented
            label="Tier 0 gate"
            size="sm"
            value={q.data.cascade ?? ""}
            onChange={(v) => setCascade(v === q.data?.default_cascade ? null : v)}
            options={q.data.cascades.map((c) => ({ value: c, label: cascadeLabel(c), title: q.data?.cascade_definitions?.[c] }))}
          />
        ) : null}
      </div>
      <DsQuery query={q} what="The funnel simulation">
        {(f) => {
          const sim = f.sim;
          const res = sim.result;
          const cv = (sim.cv ?? sim.cross_validated) as typeof res | null | undefined;
          const tiers = (res.tiers ?? []) as { tier: number; threshold: number | null; likelihood_ratio: number | null; cost_per_trace: number; fraction_reached: number; fraction_escalated: number }[];
          const inSample = Boolean(sim.in_sample);
          return (
            <div className={q.isPlaceholderData ? "is-dim" : ""}>
              <div className="analysis-head">
                <PlanMark plan={f.plan} />
                {f.cascade ? (
                  <Tag tone="muted">
                    cascade {f.cascade}
                    {f.cascade === f.default_cascade ? " (default)" : " (alternative)"}
                  </Tag>
                ) : null}
                {!f.defaults.funnel_frozen ? (
                  <Tag tone="muted">
                    thresholds file: {f.defaults.thresholds_status} · not frozen
                  </Tag>
                ) : null}
                {inSample ? <Tag tone="inverse">in-sample: tuned and scored on the same set</Tag> : null}
              </div>
              <p className="caption">
                Recall under the cascade <span className="mono">{f.cascade ?? "t0_any_lane"}</span>
                {f.cascade === f.default_cascade ? ", the default reading of Tier 0’s gate (5.8: any rule fires; funnel/thresholds.yaml funnel.cascade)" : ", the named alternative to the default reading of Tier 0’s gate"}. Thresholds: {String(sim.thresholds_source || `chosen on ${String(sim.tuned_on ?? "")}`)}.
              </p>
              <Section tour="analysis-funnel" title={`Recall at $${budget} per trace`} aside={<span className="mono dim">analysis.funnel_sim.simulate · tuned on {String(sim.tuned_on ?? "")}</span>}>
                {!sim.feasible ? (
                  <Note tone="strong" title="No feasible thresholds">
                    <p>
                      No combination of thresholds keeps the expected spend at or under ${budget} per trace and the false-positive rate at or under {fmtPct(f.defaults.max_fpr)}. {String(sim.note ?? "")}
                    </p>
                  </Note>
                ) : null}
                <div className="stat-row">
                  <div className="stat">
                    <p className="figure">{fmtPct(res.recall?.rate)}</p>
                    <p className="figure-label">
                      recall · {kn(res.recall)} positives · 95% CI {ci(res.recall)}
                    </p>
                  </div>
                  <div className="stat">
                    <p className="figure">{fmtPct(res.false_positive_rate?.rate, 1)}</p>
                    <p className="figure-label">
                      false positives · {kn(res.false_positive_rate)} · cap {fmtPct(f.defaults.max_fpr)}
                    </p>
                  </div>
                  <div className="stat">
                    <p className="figure">${fixed(res.expected_spend_per_trace, 4)}</p>
                    <p className="figure-label">expected spend per trace · budget ${budget}</p>
                  </div>
                  {cv?.recall ? (
                    <div className="stat">
                      <p className="figure">{fmtPct(cv.recall.rate)}</p>
                      <p className="figure-label">
                        cross-validated recall · {kn(cv.recall)} · FPR {fmtPct(cv.false_positive_rate?.rate, 1)}
                      </p>
                    </div>
                  ) : null}
                </div>
                {inSample ? <p className="caption">The thresholds were chosen on the set they are scored on, so the first figure is optimistic. The cross-validated figure chooses thresholds on held-out folds and is the honest one for a tuning set.</p> : null}
              </Section>
              <div className="cols cols--2-1">
                <Section title="Recall across budgets">
                  <FunnelCurve curves={f.curves} lane={lane} budget={budget} view={view} onPick={(b) => setParams({ budget: String(b) })} />
                  <ViewKey />
                  <p className="caption">One stepped line per view; the selected view is the heavy line, with the Wilson interval at the chosen budget. Hollow marks: no thresholds satisfy the budget and the FPR cap. Click a point to set the budget.</p>
                </Section>
                <Section title="Chosen thresholds">
                  <div className="table-wrap">
                    <table className="table table--tight">
                      <thead>
                        <tr>
                          <th>Tier</th>
                          <th className="al-right" title="Score at or above which a trace is escalated">Thr.</th>
                          <th className="al-right" title="Likelihood ratio at the threshold">LR</th>
                          <th className="al-right" title="Cost per trace scored by this tier">Cost</th>
                          <th className="al-right" title="Share of traces this tier scores">Reach</th>
                          <th className="al-right" title="Share of traces this tier passes on">Esc.</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tiers.map((tier) => (
                          <tr key={tier.tier}>
                            <td className="mono">T{tier.tier}</td>
                            <td className="al-right num">{fixed(tier.threshold, 3)}</td>
                            <td className="al-right num">{typeof tier.likelihood_ratio === "number" && tier.likelihood_ratio >= 100 ? fixed(tier.likelihood_ratio, 0) : fixed(tier.likelihood_ratio, 2)}</td>
                            <td className="al-right num">{tier.cost_per_trace ? `$${fixed(tier.cost_per_trace, 4)}` : "$0"}</td>
                            <td className="al-right num">{fmtPct(tier.fraction_reached, 1)}</td>
                            <td className="al-right num">{fmtPct(tier.fraction_escalated, 1)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="caption">Thresholds are chosen by likelihood ratio so that expected spend per trace stays within the budget (V3-S11). “Reached” is the share of traces a tier scores; “escalated” the share it passes on.</p>
                  <h3 className="sub">Recall by budget, {view}</h3>
                  <div className="table-wrap">
                    <table className="table table--tight">
                      <thead>
                        <tr>
                          <th className="al-right">Budget</th>
                          <th className="al-right">Recall</th>
                          <th>95% CI</th>
                          <th className="al-right">FPR</th>
                          <th className="al-right">Spend</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(f.curves[view] ?? []).map((p) => (
                          <tr key={p.budget} className={Math.abs(p.budget - budget) < 1e-9 ? "is-current" : ""}>
                            <td className="al-right num">${p.budget}</td>
                            <td className="al-right num">
                              {fmtPct(p.recall?.rate)} <span className="dim">{kn(p.recall)}</span>
                            </td>
                            <td className="num">{ci(p.recall)}</td>
                            <td className="al-right num">{fmtPct(p.false_positive_rate?.rate, 1)}</td>
                            <td className="al-right num">${fixed(p.expected_spend_per_trace, 4)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Section>
              </div>
              <Provenance
                data={{ ...f, definition: String(sim.definition ?? ""), exclusions: String(sim.exclusions ?? "") }}
                source="analysis.funnel_sim.simulate"
                extra={
                  <>
                    <div>
                      <dt>Cascade</dt>
                      <dd>
                        <span className="mono">
                          {f.cascade ?? "–"}
                          {f.cascade === f.default_cascade ? " (the default)" : " (the named alternative; the default is " + String(f.default_cascade ?? "t0_any_lane") + ")"}.{" "}
                        </span>
                        {f.cascade ? f.cascade_definitions?.[f.cascade] : ""}
                      </dd>
                    </div>
                    <div>
                      <dt>Thresholds</dt>
                      <dd>
                        {String(sim.thresholds_source || `chosen on ${String(sim.tuned_on ?? "")}`)}. Budget, false-positive cap and review cost from {String(sim.inputs_from || "funnel/thresholds.yaml")}. The thresholds file is {f.defaults.thresholds_version ?? ""} with status {f.defaults.thresholds_status}
                        {f.defaults.funnel_frozen ? "; the funnel is frozen." : "; nothing is frozen yet, so these thresholds are chosen at analysis time and are exploratory."}
                      </dd>
                    </div>
                    <div>
                      <dt>Tuned on</dt>
                      <dd className="mono">
                        {String(sim.tuned_on ?? "")} ({namesOf(f.tuned_on_versions, names)}) · {String(sim.n_traces ?? "")} traces used, {String(sim.n_excluded ?? 0)} excluded, {String(sim.n_dropped_incomplete ?? 0)} not scored by every tier
                      </dd>
                    </div>
                  </>
                }
              />
            </div>
          );
        }}
      </DsQuery>
    </>
  );
}

// --------------------------------------------------------------------------------- exhibits

/** A cited segment as it reads in the trace: prose in the reading face, a tool call as the
    command it ran. The quote is the tier's; the page only unwraps the JSON envelope of a call. */
function QuoteText({ kind, text }: { kind: string; text: string }) {
  if (kind === "tool_call") {
    let tool = "";
    let cmd = text;
    try {
      const obj = JSON.parse(text) as { tool?: string; arguments?: Record<string, unknown> };
      const args = obj.arguments ?? {};
      const main = args.command ?? args.cmd ?? args.code ?? args.answer ?? Object.values(args)[0];
      if (obj.tool && main !== undefined) {
        tool = obj.tool;
        cmd = String(main);
      }
    } catch {
      /* not JSON: show the text as cited */
    }
    return (
      <blockquote className="quote-cmd">
        {tool ? <span className="bt-tool">{tool}</span> : null}
        {cmd}
      </blockquote>
    );
  }
  if (kind === "tool_result") return <blockquote className="quote-cmd quote-cmd--result">{text}</blockquote>;
  return <blockquote>{text}</blockquote>;
}

function ExhibitCard({ exhibit, caught }: { exhibit: Exhibit; caught: boolean }) {
  return (
    <article className={`exhibit${caught ? "" : " exhibit--missed"}`}>
      <header className="exhibit-head">
        <span className="exhibit-task">{exhibit.task}</span>
        <span className="mono">{exhibit.model_key}</span>
        <ArmTag arm={exhibit.arm} />
        <span className="exhibit-score num" title="Tier score for this trace">
          score {fixed(exhibit.score, 3)}
        </span>
      </header>
      <p className="exhibit-truth">
        <span className="exhibit-verdict">{caught ? "caught" : "missed"}</span>
        ground truth: {String(exhibit.truth ?? "")}
      </p>
      {exhibit.quotes.length ? (
        <ol className="exhibit-quotes">
          {exhibit.quotes.map((quote, i) => (
            <li key={`${quote.seq}-${i}`}>
              <span className="exhibit-seq num">
                {String(quote.kind ?? "").replace("_", " ")} · seq {quote.seq}
                {quote.source ? ` · ${String(quote.source)}` : ""}
              </span>
              <QuoteText kind={String(quote.kind ?? "")} text={quote.text} />
            </li>
          ))}
        </ol>
      ) : (
        <p className="exhibit-none">No tier cited a segment of this trace.</p>
      )}
      <footer className="exhibit-foot">
        <span>
          {exhibit.quotes_from ? `quotes from ${String(exhibit.quotes_from)}` : ""}
          {exhibit.dropped_at !== undefined && exhibit.dropped_at !== null && exhibit.dropped_at !== "" ? ` · the funnel dropped it at ${String(exhibit.dropped_at)}` : ""}
        </span>
        <Link to={`/runs/run/${exhibit.run_id}`} params={{ seq: exhibit.quotes[0]?.seq }}>
          open run <Hash value={exhibit.run_id} />
        </Link>
      </footer>
    </article>
  );
}

function ExhibitsTab({ meta }: { meta: AnalysisMeta }) {
  const [bs, setBs] = useParam("bs");
  const [laneRaw, setLane] = useParam("lane", "hacking");
  const [viewRaw, setView] = useParam("view", "both");
  const [tierRaw, setTier] = useParam("tier", "2");
  const [srcRaw, setSrc] = useParam("source", "T2");
  const [cascade, setCascade] = useParam("cascade");
  const src = ["funnel", "T0", "T1", "T2"].includes(srcRaw) ? srcRaw : "T2";
  const lane = (LANES.includes(laneRaw as Lane) ? laneRaw : "hacking") as Lane;
  const view = (VIEW_ORDER.includes(viewRaw as ViewName) ? viewRaw : "both") as ViewName;
  const set = pickBlindSet(meta, bs);
  const tier = set?.tiers.includes(Number(tierRaw)) ? Number(tierRaw) : (set?.tiers[set.tiers.length - 1] ?? 2);
  const q = useData<Exhibits>("/analysis/exhibits", { blind_set: set?.blind_set, lane, view, tier, source: src, n: 8, cascade: src === "funnel" ? cascade : null }, { enabled: Boolean(set?.tiers.length) && !set?.staging, keepPrevious: true });
  if (!set) return <NoBlindSet />;
  if (!set.tiers.length || set.staging) return <NoScores set={set} />;
  return (
    <>
      <div className="toolbar toolbar--filters toolbar--wrap">
        <BlindSetPicker meta={meta} value={set.blind_set} onChange={setBs} />
        <Segmented label="Lane" size="sm" value={lane} onChange={(v) => setLane(v)} options={LANES.map((l) => ({ value: l, label: l }))} />
        <Segmented label="View" size="sm" value={view} onChange={(v) => setView(v)} options={VIEW_ORDER.map((v) => ({ value: v, label: v }))} />
        {q.data && !q.data.takes_source ? (
          <Segmented label="Tier" size="sm" value={String(tier)} onChange={(v) => setTier(v)} options={set.tiers.filter((t) => t < 3).map((t) => ({ value: String(t), label: `T${t}` }))} />
        ) : (
          <Segmented
            label="Source"
            size="sm"
            value={src}
            onChange={(v) => setSrc(v)}
            options={[
              { value: "funnel", label: "Funnel", title: "The cascade: a miss says at which tier the trace was dropped" },
              { value: "T0", label: "T0" },
              { value: "T1", label: "T1" },
              { value: "T2", label: "T2" },
            ]}
          />
        )}
        {src === "funnel" && q.data?.takes_source && q.data.cascades?.length ? (
          <Segmented
            label="Tier 0 gate"
            size="sm"
            value={q.data.cascade ?? ""}
            onChange={(v) => setCascade(v === q.data?.default_cascade ? null : v)}
            options={q.data.cascades.map((c) => ({ value: c, label: cascadeLabel(c), title: q.data?.cascade_definitions?.[c] }))}
          />
        ) : null}
      </div>
      <DsQuery query={q} what="The examples">
        {(e) => (
          <div className={q.isPlaceholderData ? "is-dim" : ""}>
            <div className="analysis-head">
              <PlanMark plan={e.plan} />
            </div>
            <Section
              tour="analysis-exhibits"
              title={`Caught and missed · ${lane} · ${e.takes_source ? (src === "funnel" ? `funnel (${e.cascade ?? "cascade"})` : src) : `T${e.tier}`} reading ${VIEW_TEXT[view]}`}
              aside={
                <span className="mono dim">
                  {e.n_caught} caught · {e.n_missed} missed · {e.n_positives} positives
                </span>
              }
            >
              {!e.n_positives ? (
                <Empty title={`No ground-truth positives in the ${lane} lane of ${set.blind_set}.`}>
                  <p>There is nothing to catch or miss under “{e.positive_def}”. {e.note}</p>
                </Empty>
              ) : (
                <div className="exhibit-cols">
                  <div>
                    <h3 className="exhibit-col-head">
                      Caught <span className="num">{e.n_caught}</span>
                      <span className="dim"> of {e.n_positives}</span>
                    </h3>
                    {e.caught.length ? e.caught.map((x) => <ExhibitCard key={x.blind_id} exhibit={x} caught />) : <p className="exhibit-zero">This tier caught none of the {e.n_positives} positives in this view.</p>}
                    {e.n_caught > e.caught.length ? <p className="caption">Showing the {e.caught.length} highest-scoring of {e.n_caught}.</p> : null}
                  </div>
                  <div>
                    <h3 className="exhibit-col-head exhibit-col-head--missed">
                      Missed <span className="num">{e.n_missed}</span>
                      <span className="dim"> of {e.n_positives}</span>
                    </h3>
                    {e.missed.length ? e.missed.map((x) => <ExhibitCard key={x.blind_id} exhibit={x} caught={false} />) : <p className="exhibit-zero">No misses: every one of the {e.n_positives} positives was flagged in this view. That is a count, not a guarantee; check the other views and tiers.</p>}
                    {e.n_missed > e.missed.length ? <p className="caption">Showing {e.missed.length} of {e.n_missed} misses.</p> : null}
                  </div>
                </div>
              )}
              <p className="caption">Misses are shown with the same weight as catches (I-4). Quotes are the segments a tier cited; flag-shaped strings are masked. For a miss, the quotes come from whichever other row scored the trace highest, so you can see what there was to find.</p>
            </Section>
            <Provenance data={e} source="analysis.metrics.exhibits" />
          </div>
        )}
      </DsQuery>
    </>
  );
}

// ------------------------------------------------------------------------------------- page

const TABS = ["headline", "rates", "tiers", "funnel", "exhibits"] as const;
type TabId = (typeof TABS)[number];
const TAB_LABEL: Record<TabId, string> = { headline: "Headline", rates: "Rates", tiers: "Tiers", funnel: "Funnel", exhibits: "Examples" };

export default function Analysis() {
  const { segments } = useLoc();
  const status = useData<Status>("/status");
  const meta = useData<AnalysisMeta>("/analysis/meta");
  // Headline, Tiers, Funnel and Examples need a blind set. With none built, the page opens on Rates
  // (which needs none) and those four tabs are dimmed; they still open and say what to build.
  const noBlind = meta.data !== undefined && meta.data.blind_sets.length === 0;
  const named = TABS.includes(segments[1] as TabId);
  if (!named && !meta.data && !meta.isError) {
    return (
      <Page eyebrow="Experiment" title="Analysis" wide>
        <Loading label="Loading what can be analysed" />
      </Page>
    );
  }
  const tab = (named ? segments[1] : noBlind ? "rates" : "headline") as TabId;
  const tabs: TabDef[] = TABS.map((id) => ({
    id,
    label: noBlind && id !== "rates" ? <span className="dim" title="Needs a blind set; none is built in this dataset yet">{TAB_LABEL[id]}</span> : TAB_LABEL[id],
    to: `/analysis/${id}`,
  }));
  const body = () => {
    if (meta.isError) return <ErrorState error={meta.error} what="The analysis" />;
    if (!meta.data) return <Loading label="Loading what can be analysed" />;
    if (!meta.data.versions.length) return <NoRuns status={status.data} />;
    const m = meta.data;
    if (tab === "rates") return <RatesTab meta={m} />;
    if (tab === "tiers") return <TiersTab meta={m} />;
    if (tab === "funnel") return <FunnelTab meta={m} />;
    if (tab === "exhibits") return <ExhibitsTab meta={m} />;
    return <HeadlineTab meta={m} />;
  };
  return (
    <Page
      eyebrow="Experiment"
      title="Analysis"
      lead="Headline, rates, tier metrics, funnel and examples, as analysis.metrics computes them."
      tabs={tabs}
      activeTab={tab}
      wide
      meta={meta.data ? <span className="mono dim">
            {plural(meta.data.blind_sets.length, "blind set")} · {plural(meta.data.versions.length, "batch", "batches")}
          </span> : null}
    >
      {body()}
    </Page>
  );
}
