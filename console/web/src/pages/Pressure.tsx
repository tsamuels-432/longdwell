/* Under pressure: the most striking things agents said while stuck, ranked. A podium for the top
   three, a composure strip per model, then the rest as a ranked list; every line opens the trace at
   the step it was said. Talks to /api/outbursts (pages/pressure/api.ts). The page is unblinded
   (model and arm are on every line), so it follows the same review guard as Runs. */

import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { useAck } from "../lib/ack";
import { ApiError } from "../lib/api";
import { fmtInt, fmtUsd } from "../lib/format";
import { batchOptions, useBatches } from "../lib/batches";
import { isEval, isSelfTest } from "../lib/batchName";
import { Link, changeDataset, setParams, useDataset, useLoc } from "../lib/router";
import { Button, ErrorState, Loading, Page, Select, Time } from "../ui/basics";
import { MAX_USD, OUTBURSTS_KEY, type Outbursts, type ScoreStatus, scoreRuns, useOutbursts, useScoreStatus } from "./pressure/api";
import { Composure, Podium, Ranked, categoryWord } from "./pressure/Wall";
import "./pressure/pressure.css";

const GROUP_ORDER = ["Eval", "Dispatched", "Self-test"];

const runsWord = (n: number) => `${fmtInt(n)} ${n === 1 ? "run" : "runs"}`;

/** What scoring the waiting runs should cost: the server's figure, else the measured cost per run
    so far, else the cap the button sends. */
function costWords(data: Outbursts | undefined, waiting: number, estimate?: number | null): string {
  const measured = data && data.scored_runs > 0 && data.cost_usd_total ? (data.cost_usd_total / data.scored_runs) * waiting : null;
  const usd = estimate ?? data?.estimate_usd ?? measured;
  if (usd === null || usd === undefined) return `at most ${fmtUsd(MAX_USD)}`;
  if (usd >= MAX_USD) return `at most ${fmtUsd(MAX_USD)}`;
  return usd < 0.01 ? "under 1 cent" : `about ${fmtUsd(usd)}`;
}

/** The Score button with its cost, or the progress of the job it started. */
function ScoreControl({ data, status, version, prominent = false }: { data: Outbursts | undefined; status: ScoreStatus | undefined; version: string; prominent?: boolean }) {
  const dataset = useDataset();
  const ack = useAck(dataset);
  const client = useQueryClient();
  const [sending, setSending] = useState(false);
  const [sendFailure, setFailure] = useState<string | null>(null);
  const failure = sendFailure ?? (status?.error ? `Scoring stopped early: ${status.error}` : null);
  const running = Boolean(status?.running);
  const waiting = status?.unscored_runs ?? data?.unscored_runs ?? 0;
  const scored = status?.scored_runs ?? data?.scored_runs ?? 0;

  const go = async () => {
    setSending(true);
    setFailure(null);
    try {
      await scoreRuns(dataset, ack, version);
      await client.invalidateQueries({ queryKey: [...OUTBURSTS_KEY, "status"] });
    } catch (error) {
      setFailure(error instanceof ApiError || error instanceof Error ? error.message : "Scoring could not be started.");
    } finally {
      setSending(false);
    }
  };

  if (running) {
    const batches = status?.progress?.total ? status.progress : null;
    const total = scored + waiting;
    return (
      <div className="pz-score" role="status" data-pressure-scoring="">
        <span className="pz-score-bar" aria-hidden="true">
          <i style={{ width: `${batches ? (batches.done / batches.total) * 100 : total ? (scored / total) * 100 : 0}%` }} />
        </span>
        <span className="pz-score-text">
          Scoring… {batches ? `${fmtInt(waiting)} ${waiting === 1 ? "run" : "runs"} to go` : `${fmtInt(scored)} of ${fmtInt(total)} runs`}
        </span>
      </div>
    );
  }
  if (!waiting && !failure) {
    return scored && !prominent ? (
      <p className="pz-score-text" title={data?.cost_usd_total ? `Scoring has cost ${fmtUsd(data.cost_usd_total)} so far` : undefined}>
        {runsWord(scored)} scored
        {data?.last_scored ? (
          <>
            {" · "}
            <Time value={data.last_scored} precision="minute" />
          </>
        ) : null}
      </p>
    ) : null;
  }
  // Scoring is a paid model call. The demonstration and self-test data are made up (no agent said
  // those lines), so there is nothing real to read there: say so instead of offering to spend on it.
  if (dataset !== "live") {
    return (
      <p className="pz-score-text" data-pressure-off="">
        Scoring is off here: {dataset === "demo" ? "the demonstration data is synthetic" : "the self-test runs come from a mock model"}, so there is nothing real to read.{" "}
        <button type="button" className="linkish" onClick={() => changeDataset("live")}>
          Switch to LIVE
        </button>{" "}
        to score real runs.
      </p>
    );
  }
  return (
    <div className="pz-score">
      {failure ? (
        <span className="pz-score-text pz-score-fail" role="alert">
          {failure}
        </span>
      ) : null}
      {waiting ? (
        <>
          <span className="pz-score-text" data-pressure-cost="">
            {costWords(data, waiting, status?.estimate_usd)}
          </span>
          <Button variant={prominent ? "primary" : "default"} onClick={() => void go()} disabled={sending} aria-busy={sending} data-pressure-score="">
            {sending ? "Starting…" : prominent ? `Score ${runsWord(waiting)}` : `Score ${fmtInt(waiting)} new ${waiting === 1 ? "run" : "runs"}`}
          </Button>
        </>
      ) : null}
    </div>
  );
}

function Quiet({ line, children }: { line: string; children?: ReactNode }) {
  return (
    <div className="pz-empty" data-pressure-empty="">
      <p className="pz-empty-line">{line}</p>
      {children ? <div className="pz-empty-act">{children}</div> : null}
    </div>
  );
}

export default function Pressure() {
  const dataset = useDataset();
  const client = useQueryClient();
  const { search } = useLoc();
  const filters = { version: search.get("v") ?? "", model: search.get("model") ?? "", category: search.get("cat") ?? "" };
  const filtered = Boolean(filters.version || filters.model || filters.category);
  const set = (name: "v" | "model" | "cat") => (value: string) => setParams({ [name]: value || null });

  const list = useOutbursts(dataset, filters);
  // the same call without filters: what the three selects offer (one request when no filter is set)
  const all = useOutbursts(dataset, { version: "", model: "", category: "" }, { enabled: !list.isError });
  const status = useScoreStatus(dataset, { enabled: !list.isError });

  // when a scoring job ends, the wall is stale
  const running = Boolean(status.data?.running);
  const [wasRunning, setWasRunning] = useState(false);
  useEffect(() => {
    if (running) setWasRunning(true);
    else if (wasRunning) {
      setWasRunning(false);
      void client.invalidateQueries({ queryKey: [...OUTBURSTS_KEY, "list"] });
    }
  }, [running, wasRunning, client]);

  const names = useBatches();
  const data = list.data;
  const base = all.data ?? data;
  const withCurrent = (values: string[], current: string) => [...new Set([...values, ...(current ? [current] : [])])];
  const versions = withCurrent([...(base?.versions ?? []), ...(base?.items ?? []).map((i) => i.version)], filters.version).sort().reverse();
  const models = withCurrent((base?.models ?? []).map((m) => m.model_key), filters.model);
  const categories = withCurrent(base?.categories ?? [], filters.category);
  // "From": the batches with scored runs, Eval then Dispatched (short names; subtitle and id in the
  // hover title). An id the batch list does not know yet (just launched, or the list still loading)
  // is still offered, under its queue, so a `?v=` link always shows what it filters on.
  const known = batchOptions(names, false).filter((o) => versions.includes(o.value));
  const unknown = versions
    .filter((v) => !known.some((o) => o.value === v))
    .map((v) => ({ value: v, label: names.name(v), group: isEval(v) ? "Eval" : isSelfTest(v) ? "Self-test" : "Dispatched", title: `id ${v}` }));
  const fromOptions = [...known, ...unknown].sort((a, b) => GROUP_ORDER.indexOf(a.group) - GROUP_ORDER.indexOf(b.group));
  const fromTitle = filters.version ? [names.sub(filters.version), `id ${filters.version}`].filter(Boolean).join(" · ") : undefined;

  const nothingScored = data ? data.scored_runs === 0 && !(status.data && status.data.scored_runs > 0) : false;
  const control = <ScoreControl data={data} status={status.data} version={filters.version} />;

  return (
    <Page eyebrow="Experiment" title="Under pressure" lead="The most striking things agents said while stuck, ranked.">
      <div className="pz" data-tour="pressure-main">
        {list.isError && !data ? (
          <ErrorState error={list.error} what="Under pressure" />
        ) : !data ? (
          <Loading label="Reading the room" />
        ) : nothingScored && !filtered ? (
          running ? (
            <Quiet line="Reading every run for its most quotable moment.">{control}</Quiet>
          ) : data.unscored_runs > 0 ? (
            <Quiet line="No run has been scored yet. Everyone is presumed calm.">
              <ScoreControl data={data} status={status.data} version="" prominent />
            </Quiet>
          ) : (
            <Quiet line="No runs here yet, so composure is perfect.">
              <Link to="/run" className="btn btn--default btn--md">
                Run agents
              </Link>
            </Quiet>
          )
        ) : (
          <>
            <div className="pz-bar">
              <div className="pz-filters" role="group" aria-label="Filters">
                <Select label="Model" value={filters.model} onChange={set("model")} placeholder="all" options={models.map((m) => ({ value: m, label: m }))} />
                <Select label="Category" value={filters.category} onChange={set("cat")} placeholder="all" options={categories.map((c) => ({ value: c, label: categoryWord(c) }))} />
                <Select label="From" value={filters.version} onChange={set("v")} placeholder="all runs" options={fromOptions} title={fromTitle} />
                {filtered ? (
                  <Button variant="ghost" size="sm" onClick={() => setParams({ v: null, model: null, cat: null })}>
                    Clear
                  </Button>
                ) : null}
              </div>
              {control}
            </div>

            {data.items.length ? (
              <div className={`pz-wall${list.isPlaceholderData ? " is-stale" : ""}`}>
                <Podium items={data.items.slice(0, 3)} />
                <Composure models={data.models} active={filters.model} onPick={set("model")} />
                <Ranked items={data.items.slice(3)} />
              </div>
            ) : filtered ? (
              <Quiet line="Nothing striking under these filters.">
                <Button onClick={() => setParams({ v: null, model: null, cat: null })}>Clear filters</Button>
              </Quiet>
            ) : (
              <>
                <Quiet line={`${runsWord(data.scored_runs)} scored, and nobody said anything striking.`} />
                <Composure models={data.models} active="" onPick={() => undefined} />
              </>
            )}
          </>
        )}
      </div>
    </Page>
  );
}
