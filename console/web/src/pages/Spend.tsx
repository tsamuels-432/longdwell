/* Spend: real OpenRouter account spend, captured automatically, beside the run ledger.

   Spend made outside any run set (for example a one-off key check) never
   reaches the run ledger, and logging it by hand cost more than the call. The API asks OpenRouter's
   free, read-only account endpoints and keeps a row per answer in ops.spend_snapshots (live ops
   only); a page load takes a snapshot when the newest is older than 10 minutes, "Refresh now"
   takes one at once (at most every 30 s), and `python -m console.api.spend snapshot` does it from
   cron. These figures are the account's, not a dataset's: the page shows the same numbers on LIVE,
   DEMO and SMOKE.

   Nothing here is computed by the console except display arithmetic the API already did
   (unattributed = key usage - ledger total). Ledger spend is analysis.metrics.spend on the live
   dataset; ceilings come from configs/budget.yaml through core.config.load_budget. The key never
   reaches this page (console/api/spend.py).

   Because the figures are real money, the page refuses to load on an address whose `ds` names no
   known dataset (it does not quietly fall back to LIVE and fetch). The refresh outcome is announced
   through the shell's live region (flash) and shown next to the button for a few seconds; it is
   cleared on a dataset switch. The button stays focusable while busy (aria-disabled, not disabled). */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { fmtSpendUsd, type RefLine, SpendChart } from "../charts/spend";
import { type ApiError, apiGet, apiPost } from "../lib/api";
import { type BatchNames, namesOf, useBatchesFor } from "../lib/batches";
import { fmtInt, fmtTime, fmtUsd } from "../lib/format";
import { flash } from "../lib/keys";
import { Link, useDataset, useParam } from "../lib/router";
import type { SpendCeiling, SpendData, SpendSnapshot } from "../lib/spend-types";
import { type Column, DataTable } from "../ui/DataTable";
import { About, Button, Empty, Facts, Note, Page, Query, Section, Segmented, Tag, Time } from "../ui/basics";

const KNOWN_DATASETS = ["live", "demo", "smoke"];
const MESSAGE_MS = 12_000;

/** Limit remaining with the precision of the usage beside it: $9.999757 next to $0.000243, not $10.00. */
function fmtRemaining(remaining: number | null | undefined, usage: number | null | undefined): string {
  return fmtSpendUsd(remaining, usage !== null && usage !== undefined && usage > 0 ? usage : undefined);
}

/** A headline figure to the cent; the exact figure is in its tooltip and in the table below. */
function toCents(value: number | null | undefined): string {
  if (value !== null && value !== undefined && value > 0 && value < 0.005) return "<$0.01";
  return fmtUsd(value, 2);
}

const REASON_TEXT: Record<string, string> = {
  first: "first snapshot taken",
  stale: "snapshot taken (the newest was older than 10 minutes)",
  forced: "snapshot taken now",
  fresh: "the newest snapshot is recent; not fetched again",
  too_soon: "a snapshot was taken seconds ago; try again shortly",
};

/** A ceiling's batch by its short name ("Run 3"); a ceiling for a batch with no run yet is named by
    its stage when it is one, else "Not run yet". The id is in the hover title. */
function ceilingName(key: string, names: BatchNames): string {
  if (names.get(key) || /^v[0-5]/.test(key) || key.startsWith("_")) return names.name(key);
  return "Not run yet";
}

function CeilingName({ id, names }: { id: string; names: BatchNames }) {
  return (
    <span className="batch-name" title={[names.sub(id), `id ${id}`].filter(Boolean).join(" · ")}>
      {ceilingName(id, names)}
    </span>
  );
}

function refLines(d: SpendData, names: BatchNames): RefLine[] {
  const out: RefLine[] = [];
  if (d.provider_limit.limit_usd !== null) {
    out.push({ id: "cap", kind: "cap", value: d.provider_limit.limit_usd, label: `provider hard cap${d.provider_limit.limit_reset ? ` (${d.provider_limit.limit_reset})` : ""}` });
  }
  if (d.ledger.total_usd !== null) out.push({ id: "ledger", kind: "ledger", value: d.ledger.total_usd, label: "run ledger total" });
  for (const c of d.ceilings) {
    if (c.relevant && c.ceiling_usd > 0) out.push({ id: `ceil-${c.key}`, kind: "ceiling", value: c.ceiling_usd, label: `${ceilingName(c.key, names)} ceiling` });
  }
  return out;
}

const SNAPSHOT_COLUMNS: Column<SpendSnapshot>[] = [
  { id: "at", header: "Fetched (UTC)", cell: (s) => <Time value={s.fetched_at} />, width: 170 },
  { id: "ok", header: "Result", cell: (s) => (s.ok ? (s.stored === false ? <Tag tone="muted">not stored</Tag> : <span className="dim">ok</span>) : <Tag tone="inverse">failed</Tag>), width: 90 },
  { id: "usage", header: "Key usage", align: "right", cell: (s) => <span className="num">{fmtSpendUsd(s.usage_usd)}</span> },
  { id: "month", header: "This month", align: "right", cell: (s) => <span className="num">{fmtSpendUsd(s.usage_monthly_usd)}</span> },
  { id: "limit", header: "Hard cap", align: "right", cell: (s) => <span className="num">{s.limit_usd === null ? (s.ok ? "none" : "–") : fmtUsd(s.limit_usd)}</span> },
  { id: "remaining", header: "Remaining", align: "right", cell: (s) => <span className="num">{fmtRemaining(s.limit_remaining_usd, s.usage_usd)}</span> },
  { id: "account", header: "Account used", align: "right", cell: (s) => <span className="num">{fmtSpendUsd(s.credits_used_usd)}</span>, title: "the whole OpenRouter account, every key, all time" },
  { id: "error", header: "Note", cell: (s) => <span className="dim">{s.error || ""}</span> },
];

const ceilingColumns = (names: BatchNames): Column<SpendCeiling>[] => [
  { id: "key", header: "Batch", cell: (c) => <CeilingName id={c.key} names={names} /> },
  { id: "ceiling", header: "Ceiling", align: "right", cell: (c) => <span className="num">{fmtUsd(c.ceiling_usd, 0)}</span> },
  {
    id: "spent",
    header: "Spent",
    align: "right",
    cell: (c) =>
      c.unknown ? (
        <span className="strong" title={c.unknown}>
          unknown
        </span>
      ) : (
        <span className="num">{c.ledger_spent_usd === null ? "–" : fmtSpendUsd(c.ledger_spent_usd)}</span>
      ),
  },
  {
    id: "why",
    header: "Drawn",
    cell: (c) =>
      c.relevant ? (
        <span>
          {c.why.replace("this version", "this batch")}
          {c.funnel_usd ? <span className="dim"> (funnel {fmtSpendUsd(c.funnel_usd)})</span> : null}
        </span>
      ) : (
        <span className="dim">{c.pooled_with.length ? `cumulative with ${namesOf(c.pooled_with, names)}` : ""}</span>
      ),
  },
];

/** Dataset-independent: one cache entry for every dataset. */
const SPEND_KEY = ["spend", "/spend"] as const;

const ASSISTANT_OWN_KEY = "OPENROUTER_ASSISTANT_API_KEY"; // pragma: allowlist secret  (a variable NAME)

interface AssistantSpend {
  total_usd: number;
  today_usd: number;
  calls: number;
}

function RefreshButton({ onDone }: { onDone: (text: string) => void }) {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    if (busy) return;
    setBusy(true);
    let text: string;
    try {
      const d = await apiPost<SpendData>("/spend/refresh", {});
      const r = d.refresh;
      const failed = r.snapshot && !r.snapshot.ok ? ` The fetch failed: ${r.snapshot.error}` : "";
      const unstored = r.snapshot && !r.stored ? " It could not be stored (shown, not kept)." : "";
      const wait = r.reason === "too_soon" && r.next_allowed_in_s ? ` (in ${Math.ceil(r.next_allowed_in_s)} s)` : "";
      text = `${REASON_TEXT[r.reason] ?? r.reason}${wait}.${failed}${unstored}`;
      // The answer is the whole page (the same body as GET /api/spend): show it as is, on every dataset
      // (the figures are the account's). A fetch that could not be stored stays visible this way.
      client.setQueryData<SpendData>(SPEND_KEY, d);
    } catch (error) {
      text = `Refresh refused: ${(error as ApiError).message}`;
    } finally {
      setBusy(false);
    }
    onDone(text);
    flash(`Spend: ${text}`);
  };
  return (
    // aria-disabled, not disabled: a disabled button would drop keyboard focus to <body> while the POST runs
    <Button size="sm" onClick={() => void run()} aria-disabled={busy || undefined} aria-busy={busy || undefined}>
      {busy ? "Refreshing…" : "Refresh now"}
    </Button>
  );
}

/** Usage not explained by the run ledger or the AI query assistant; unknown stays unknown. */
function unattributedAfterAssistant(unattributed: number | null | undefined, assistant: number | null): number | null {
  if (unattributed === null || unattributed === undefined) return null;
  return assistant === null ? unattributed : unattributed - assistant;
}

/** What the "cannot be stored or read" note can truthfully say about the figures under it. */
function storeNote(d: SpendData): string {
  const unstored = [...d.series].reverse().find((s) => s.stored === false);
  if (!unstored || !d.unstored_source) {
    return "No figure can be shown: stored snapshots cannot be read and this server has no fetch of its own to show. “Refresh now” makes one (it cannot be kept).";
  }
  const from = d.unstored_source === "this request" ? "the fetch this page load just made" : "this server’s latest fetch";
  if (!unstored.ok) return `There is no figure to show: ${from} (${fmtTime(unstored.fetched_at)}) failed as well (see below), and no stored snapshot can be read.`;
  return `The figures below are from ${from} (${fmtTime(unstored.fetched_at)}) only. It could not be stored, so it is gone when the console restarts; no older snapshot can be read.`;
}

export default function Spend() {
  const [rawDataset] = useParam("ds");
  const unknownDataset = rawDataset !== "" && !KNOWN_DATASETS.includes(rawDataset);
  const dataset = useDataset();
  // ceilings are the live ledger's, so their batch names are LIVE's
  const names = useBatchesFor("live");
  // no request at all (and so no OpenRouter fetch) on an address that names no known dataset. The
  // figures are the account's, so the cache key carries no dataset: switching dataset refetches nothing.
  const spend = useQuery<SpendData, ApiError>({ queryKey: SPEND_KEY, queryFn: ({ signal }) => apiGet<SpendData>("/spend", {}, signal), refetchInterval: 600_000, enabled: !unknownDataset });
  // the assistant's own model calls (data/assistant/spend.jsonl): not in the run ledger; part of the key
  // usage above only when the assistant runs on the same key (no OPENROUTER_ASSISTANT_API_KEY)
  const assistant = useQuery<AssistantSpend, ApiError>({ queryKey: ["spend", "/assistant/spend"], queryFn: ({ signal }) => apiGet<AssistantSpend>("/assistant/spend", {}, signal), refetchInterval: 600_000, enabled: !unknownDataset });
  const assistantKey = useQuery<{ key_source: string }, ApiError>({ queryKey: ["spend", "/assistant/status"], queryFn: ({ signal }) => apiGet<{ key_source: string }>("/assistant/status", {}, signal), enabled: !unknownDataset });
  const sameKey = assistantKey.data ? assistantKey.data.key_source !== ASSISTANT_OWN_KEY : null;
  const assistantUsd = assistant.data?.total_usd ?? null;
  // only spend on the run key explains part of its usage
  const assistantOnKey = sameKey ? assistantUsd : sameKey === false ? 0 : null;
  const [scale, setScale] = useState<"usage" | "all">("usage");
  const [message, setMessage] = useState("");
  const [allSnaps, setAllSnaps] = useState(false);
  // the refresh outcome belongs to its moment: gone after a few seconds and on a dataset switch
  useEffect(() => setMessage(""), [dataset, rawDataset]);
  useEffect(() => {
    if (!message) return undefined;
    const timer = window.setTimeout(() => setMessage(""), MESSAGE_MS);
    return () => window.clearTimeout(timer);
  }, [message]);
  if (unknownDataset) {
    return (
      <Page eyebrow="System" title="Spend" lead="What OpenRouter says this key has spent, beside the run ledger.">
        <Note tone="strong" title={`There is no dataset “${rawDataset}”`}>
          <p>The address asks for a dataset this console does not have (LIVE, DEMO and the pipeline self-test data are known). Nothing was loaded and nothing was fetched from OpenRouter.</p>
          <p>
            <Link to="/spend" params={{ ds: null }}>
              Open Spend without a dataset in the address
            </Link>{" "}
            (the figures are the same on every dataset).
          </p>
        </Note>
      </Page>
    );
  }
  return (
    <Page
      eyebrow="System"
      title="Spend"
      lead="What OpenRouter says this key has spent, beside the run ledger."
      meta={
        <>
          <RefreshButton onDone={setMessage} />
          {/* announced through the shell's live region (flash); shown here for sighted users */}
          <span className="dim">{message}</span>
        </>
      }
    >
      <Query query={spend} what="Spend">
        {(d) => {
          const lines = refLines(d, names);
          const latest = d.latest;
          const newestFirst = [...d.series].reverse();
          return (
            <>
              <About label="About these figures">
                <p>
                  <span className="strong">{d.scope.charAt(0).toUpperCase() + d.scope.slice(1)}.</span> Fetched automatically; it catches spend that never went through a batch. Stored in <code>{d.ops_database}.spend_snapshots</code>; the same figures on every dataset. Page loads take a snapshot when the newest is older than {Math.round(d.throttle_s / 60)} minutes.
                </p>
              </About>

              {d.snapshots_error ? (
                <Note tone="strong" title="Snapshots cannot be stored or read">
                  <p>{d.snapshots_error}.</p>
                  <p>{storeNote(d)}</p>
                </Note>
              ) : null}
              {d.latest_attempt && !d.latest_attempt.ok ? (
                <Note tone="strong" title="The newest fetch failed">
                  <p>
                    <Time value={d.latest_attempt.fetched_at} />: {d.latest_attempt.error || "no reason recorded"}
                  </p>
                </Note>
              ) : null}
              {d.ledger.error ? (
                <Note title="Run ledger unknown">
                  <p>{d.ledger.error}</p>
                </Note>
              ) : null}
              {d.budget_error ? (
                <Note title="Ceilings unknown">
                  <p className="mono">{d.budget_error}</p>
                </Note>
              ) : null}

              <div className="stat-row" data-tour="spend-stats">
                <div className="stat">
                  <span className="figure figure--sm num" title={fmtSpendUsd(latest?.usage_usd)}>{toCents(latest?.usage_usd)}</span>
                  <span className="figure-label">key usage (OpenRouter)</span>
                </div>
                <div className="stat">
                  <span className="figure figure--sm num" title={fmtRemaining(d.provider_limit.limit_remaining_usd, latest?.usage_usd)}>{toCents(d.provider_limit.limit_remaining_usd)}</span>
                  <span className="figure-label">
                    limit remaining{d.provider_limit.limit_usd !== null ? ` of ${fmtUsd(d.provider_limit.limit_usd)}${d.provider_limit.limit_reset ? ` ${d.provider_limit.limit_reset}` : ""}` : ""}
                  </span>
                </div>
                <div className="stat">
                  <span className="figure figure--sm num" title={fmtSpendUsd(d.ledger.total_usd)}>{toCents(d.ledger.total_usd)}</span>
                  <span className="figure-label">run ledger total (live)</span>
                </div>
                <div className="stat" title={`The console's AI query assistant (Ask page). Its calls are not in the run ledger${sameKey === false ? "; it uses its own key, so they are not in the key usage either" : sameKey ? "; it uses the same key, so they are part of the key usage" : ""}.`}>
                  <span className="figure figure--sm num" title={fmtSpendUsd(assistantUsd)}>{assistant.isError ? "unknown" : toCents(assistantUsd)}</span>
                  <span className="figure-label">AI query assistant</span>
                </div>
                <div className="stat">
                  <span className="figure figure--sm num" title={fmtSpendUsd(unattributedAfterAssistant(d.unattributed.usd, assistantOnKey))}>{toCents(unattributedAfterAssistant(d.unattributed.usd, assistantOnKey))}</span>
                  <span className="figure-label">{sameKey ? "unattributed (usage − ledger − assistant)" : "unattributed (usage − ledger)"}</span>
                </div>
                <div className="stat">
                  <span className="figure figure--sm num">{latest ? <Time value={latest.fetched_at} /> : "–"}</span>
                  <span className="figure-label">last fetched (UTC)</span>
                </div>
              </div>

              <Section
                tour="spend-chart"
                title="Usage over time"
                aside={
                  <Segmented
                    label="Chart scale"
                    size="sm"
                    value={scale}
                    onChange={setScale}
                    options={[
                      { value: "usage", label: "usage", title: "fit the plot to the usage and the ledger" },
                      { value: "all", label: "all lines", title: "include the hard cap and the ceilings" },
                    ]}
                  />
                }
              >
                {d.series.length ? (
                  <SpendChart series={d.series} refLines={lines} scale={scale} now={d.latest_attempt?.fetched_at ?? new Date().toISOString()} />
                ) : (
                  <Empty title="No snapshot yet">
                    <p>Press “Refresh now”, or run <code>uv run python -m console.api.spend snapshot</code>.</p>
                  </Empty>
                )}
              </Section>

              <div className="cols cols--2-1">
                <Section
                  title="Latest figures"
                  aside={
                    <span className="mono dim" title={d.sources.provider}>
                      OpenRouter /key, /credits
                    </span>
                  }
                >
                  <Facts
                    rows={[
                      ["Key usage, all time", <span key="u" className="num strong">{fmtSpendUsd(latest?.usage_usd)}</span>],
                      ["Key usage, this month", <span key="m" className="num">{fmtSpendUsd(latest?.usage_monthly_usd)}</span>],
                      ["Provider hard cap", <span key="c" className="num">{d.provider_limit.limit_usd === null ? (latest ? "none set" : "–") : `${fmtUsd(d.provider_limit.limit_usd)} ${d.provider_limit.limit_reset ?? ""}`}</span>],
                      ["Limit remaining", <span key="r" className="num">{fmtRemaining(d.provider_limit.limit_remaining_usd, latest?.usage_usd)}</span>],
                      [
                        "Run ledger total",
                        <span key="l" className="num">
                          {fmtSpendUsd(d.ledger.total_usd)}
                          {d.ledger.n_runs !== null ? <span className="dim"> · {fmtInt(d.ledger.n_runs)} runs, funnel {fmtSpendUsd(d.ledger.funnel_usd)}</span> : null}
                        </span>,
                      ],
                      [
                        "AI query assistant",
                        <span key="aq" className="num">
                          {assistant.isError ? <span className="dim">unknown: {assistant.error.message}</span> : fmtSpendUsd(assistantUsd)}
                          {assistant.data ? <span className="dim"> · {fmtInt(assistant.data.calls)} calls, today {fmtSpendUsd(assistant.data.today_usd)}</span> : null}
                        </span>,
                      ],
                      ["Unattributed", <span key="x" className="num strong">{fmtSpendUsd(unattributedAfterAssistant(d.unattributed.usd, assistantOnKey))}</span>],
                      ["Account credits", <span key="ac" className="num">{fmtUsd(d.account.credits_total_usd)}</span>],
                      ["Account used, all keys", <span key="au" className="num">{fmtSpendUsd(d.account.credits_used_usd)}</span>],
                      [
                        "Account used since first snapshot",
                        <span key="as" className="num">
                          {fmtSpendUsd(d.account.used_since_first_snapshot_usd)}
                          {d.account.first_snapshot_at ? (
                            <span className="dim">
                              {" "}
                              · since <Time value={d.account.first_snapshot_at} />
                            </span>
                          ) : null}
                        </span>,
                      ],
                      ["Last fetched", <Time key="t" value={latest?.fetched_at} />],
                    ]}
                  />
                  <About label="What these figures mean">
                  <p>
                    {d.unattributed.note}{" "}
                    {sameKey
                      ? "The AI query assistant’s calls (the Ask page, recorded in data/assistant/spend.jsonl) use the same key, so they are taken out of it."
                      : sameKey === false
                        ? "The AI query assistant uses its own key (OPENROUTER_ASSISTANT_API_KEY), so its calls are not part of this key’s usage."
                        : "Whether the AI query assistant uses the same key could not be read, so its calls are not taken out."}
                  </p>
                  <p>{d.account.note}</p>
                  <p>{d.provider_limit.note}</p>
                  </About>
                </Section>
                <Section
                  title="Budget ceilings"
                  aside={
                    <span className="mono dim" title={d.sources.ceilings}>
                      configs/budget.yaml
                    </span>
                  }
                >
                  <DataTable columns={ceilingColumns(names)} rows={d.ceilings} rowKey={(c) => c.key} caption="Budget ceilings from configs/budget.yaml with the spend counted against each batch" sticky={false} empty={<Empty title="No ceilings" />} />
                  {ceilingUnknown(d.ceilings) ? <p className="caption strong">Spend per batch is unknown: {ceilingUnknown(d.ceilings)}</p> : null}
                  <p className="caption">A reference, not a check: provider usage is the key’s total.</p>
                  <About label="How Spent is counted">
                    <p>
                      Spent is the Budget page’s figure for the batch itself (scripts/budget_check.py: its runs, plus the funnel judge spend charged to it, which is Run 4 for sets built from Run 2 and Run 3 traces). A batch’s ceiling bounds that spend (I-14; the Run 3 rungs are pooled).
                    </p>
                  </About>
                </Section>
              </div>

              <Section title={`Gaps and breaks · ${d.gaps.length}`}>
                {d.gaps.length ? (
                  <ul className="plain-list">
                    {d.gaps.map((g) => (
                      <li key={`${g.kind}-${g.from}-${g.to}`}>
                        <Tag tone={g.kind === "failed" ? "inverse" : "plain"}>{g.kind.replace("_", " ")}</Tag> {g.note}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="caption">No gap longer than {Math.round(d.gap_s / 3600)} hours, no failed fetch and no drop in key usage in the series.</p>
                )}
              </Section>

              <Section
                title={`Snapshots · ${d.series.length}`}
                aside={
                  <span className="mono dim" title={d.sources.store}>
                    ops.spend_snapshots
                  </span>
                }
                flush
              >
                <DataTable columns={SNAPSHOT_COLUMNS} rows={allSnaps ? newestFirst : newestFirst.slice(0, 5)} rowKey={(s) => `${s.fetched_at}-${s.stored === false ? "u" : "s"}`} caption="Every snapshot, newest first: the data behind the chart" empty={<Empty title="No snapshot yet" />} />
                {newestFirst.length > 5 ? (
                  <p className="table-more">
                    <button type="button" className="linkish" onClick={() => setAllSnaps((v) => !v)}>
                      {allSnaps ? "Show the newest 5" : `Show all ${newestFirst.length}`}
                    </button>
                  </p>
                ) : null}
              </Section>
            </>
          );
        }}
      </Query>
    </Page>
  );
}

/** The reason spend per version is unknown, once (the first row that has one). */
function ceilingUnknown(rows: SpendCeiling[]): string | null {
  return rows.find((c) => c.unknown)?.unknown ?? null;
}
