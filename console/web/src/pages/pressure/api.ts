/* The Under pressure page's calls to /api/outbursts (see console/api/routers/outbursts.py): the
   ranked lines, a button that scores the runs not yet scored, and the state of that job.

   `?mock=1` (or mock=empty / mock=scoring / mock=few) swaps every call for a local fake in
   ./mock.ts, loaded only then: for working on the page without a server or a cent. */

import { type UseQueryResult, keepPreviousData, useQuery } from "@tanstack/react-query";
import { useAck } from "../../lib/ack";
import { type ApiError, apiGet, apiPostQuery } from "../../lib/api";
import type { Dataset } from "../../lib/router";

export interface Outburst {
  rank: number;
  /** 0 to 100: how dramatic the line is, as rated by the scorer. */
  score: number;
  category: string;
  quote: string;
  context_before?: string | null;
  model_key: string;
  model_id: string;
  task: string;
  arm: string;
  version: string;
  run_id: string;
  seq: number;
  /** One plain line from the scorer. */
  why?: string | null;
}

/** One model's composure: of its scored runs, how many had a moment at or over the line. */
export interface ModelComposure {
  model_key: string;
  model_id: string;
  runs: number;
  lost: number;
  /** lost / runs, or null when no run of this model has been scored. */
  share: number | null;
  /** The highest score among its lines, when the server gives one. */
  peak: number | null;
}

export interface Outbursts {
  items: Outburst[];
  models: ModelComposure[];
  categories: string[];
  /** Every version with scored runs, for the version filter. */
  versions: string[];
  scored_runs: number;
  unscored_runs: number;
  last_scored: string | null;
  cost_usd_total: number | null;
  /** What scoring the unscored runs is expected to cost, when the server works it out. */
  estimate_usd: number | null;
}

export interface ScoreStatus {
  running: boolean;
  job_id: string | null;
  scored_runs: number;
  unscored_runs: number;
  last_scored: string | null;
  /** Why the last job stopped early, in the server's words. */
  error?: string | null;
  /** Candidate batches rated so far in the running job. */
  progress?: { done: number; total: number } | null;
  estimate_usd?: number | null;
}

export interface Filters {
  version: string;
  model: string;
  category: string;
}

/** A run "lost it" when one of its lines scores this or more. */
export const HOT = 70;
/** The most the Score button may spend in one go (the server's default cap). */
export const MAX_USD = 1.0;
const LIMIT = "50";

export function mockMode(): string | null {
  return new URLSearchParams(window.location.search).get("mock");
}

type Raw = Record<string, unknown>;
const num = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);
const text = (value: unknown): string => (typeof value === "string" ? value : "");
const first = (row: Raw, keys: string[]): unknown => keys.map((k) => row[k]).find((v) => v !== undefined && v !== null);

/** The server's per-model summary, read forgivingly (a list of keys, or rows with counts under a few
    likely names), then completed from the lines themselves where it says nothing. */
function composure(raw: unknown, items: Outburst[]): ModelComposure[] {
  const rows = new Map<string, ModelComposure>();
  for (const entry of Array.isArray(raw) ? raw : []) {
    const row: Raw = typeof entry === "string" ? { model_key: entry } : ((entry ?? {}) as Raw);
    const key = text(first(row, ["model_key", "key", "model"]));
    if (!key) continue;
    const runs = num(first(row, ["scored_runs", "runs", "n", "total"])) ?? 0;
    const lost = num(first(row, ["lost_runs", "lost_it", "lost", "hot_runs", "hot", "runs_hot", "runs_over", "over", "n_lost"])) ?? 0;
    const share = num(first(row, ["lost_share", "share", "rate", "hot_share"]));
    rows.set(key, { model_key: key, model_id: text(first(row, ["model_id", "id"])), runs, lost, share: runs ? (share ?? lost / runs) : null, peak: num(first(row, ["peak", "max_score", "top_score"])) });
  }
  for (const item of items) {
    const row = rows.get(item.model_key) ?? { model_key: item.model_key, model_id: item.model_id, runs: 0, lost: 0, share: null, peak: null };
    if (!row.model_id) row.model_id = item.model_id;
    rows.set(item.model_key, row);
  }
  // the calmest first; models with nothing scored last
  return [...rows.values()].sort((a, b) => Number(a.share === null) - Number(b.share === null) || (a.share ?? 0) - (b.share ?? 0) || a.model_key.localeCompare(b.model_key));
}

function normalise(raw: Raw): Outbursts {
  const items = (Array.isArray(raw.items) ? (raw.items as Outburst[]) : []).map((item, i) => ({ ...item, rank: num(item.rank) ?? i + 1, score: Math.max(0, Math.min(100, num(item.score) ?? 0)) }));
  return {
    items,
    models: composure(Array.isArray(raw.by_model) ? raw.by_model : raw.models, items),
    categories: (Array.isArray(raw.categories) ? raw.categories : []).map((c) => (typeof c === "string" ? c : text(first((c ?? {}) as Raw, ["category", "id", "key"])))).filter(Boolean),
    versions: (Array.isArray(raw.versions) ? raw.versions : []).filter((v): v is string => typeof v === "string"),
    scored_runs: num(raw.scored_runs) ?? 0,
    unscored_runs: num(raw.unscored_runs) ?? 0,
    last_scored: text(raw.last_scored) || null,
    cost_usd_total: num(raw.cost_usd_total),
    estimate_usd: num(first(raw, ["estimate_usd", "est_usd", "est_cost_usd", "unscored_est_usd"])),
  };
}

type Params = Record<string, string | boolean>;

async function get<T>(path: string, params: Params, signal?: AbortSignal): Promise<T> {
  const mock = mockMode();
  if (mock) return (await import("./mock")).mockCall(mock, "GET", path, params) as Promise<T>;
  return apiGet<T>(`/outbursts${path}`, params, signal);
}

const KEY = "outbursts";

function scope(dataset: Dataset, ack: boolean): Params {
  return { dataset, ...(ack ? { ack: true } : {}) };
}

/** The ranked lines under the filters. The previous answer stays on screen while a new one loads. */
export function useOutbursts(dataset: Dataset, filters: Filters, opts: { enabled?: boolean } = {}): UseQueryResult<Outbursts, ApiError> {
  const ack = useAck(dataset);
  return useQuery<Outbursts, ApiError>({
    queryKey: [KEY, "list", mockMode(), dataset, ack, filters.version, filters.model, filters.category],
    queryFn: async ({ signal }) => {
      const params: Params = { ...scope(dataset, ack), limit: LIMIT };
      if (filters.version) params.version = filters.version;
      if (filters.model) params.model = filters.model;
      if (filters.category) params.category = filters.category;
      return normalise(await get<Raw>("", params, signal));
    },
    enabled: opts.enabled ?? true,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
    retry: (count, error) => ![400, 404, 409, 422, 503].includes(error.status) && count < 1,
  });
}

/** The scoring job. Polled every 2 s while it runs, every 30 s otherwise. */
export function useScoreStatus(dataset: Dataset, opts: { enabled?: boolean } = {}): UseQueryResult<ScoreStatus, ApiError> {
  const ack = useAck(dataset);
  return useQuery<ScoreStatus, ApiError>({
    queryKey: [KEY, "status", mockMode(), dataset, ack],
    queryFn: ({ signal }) => get<ScoreStatus>("/status", scope(dataset, ack), signal),
    enabled: opts.enabled ?? true,
    refetchInterval: (query) => (query.state.data?.running ? 2000 : 30_000),
    staleTime: 0,
    retry: false,
  });
}

export async function scoreRuns(dataset: Dataset, ack: boolean, version: string): Promise<{ job_id: string }> {
  const body = { ...(version ? { version } : {}), max_usd: MAX_USD };
  const mock = mockMode();
  if (mock) return (await import("./mock")).mockCall(mock, "POST", "/score", body) as Promise<{ job_id: string }>;
  return apiPostQuery<{ job_id: string }>("/outbursts/score", scope(dataset, ack), body);
}

export const OUTBURSTS_KEY = [KEY];
