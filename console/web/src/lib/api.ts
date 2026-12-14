/* The only place the front end talks to the back end. Same origin, JSON, no credentials. */

import { type UseQueryResult, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { isUnblindedPath, useAck } from "./ack";
import { type Dataset, useDataset } from "./router";

export interface IncompleteReview {
  blind_set: string;
  versions: string[];
  queue: number;
  reviewed: number;
  traces: number;
}

export class ApiError extends Error {
  status: number;
  kind: string;
  /** For `review_in_progress`: the blind sets whose Tier 3 queue is not finished. */
  sets: IncompleteReview[];

  constructor(status: number, kind: string, message: string, sets: IncompleteReview[] = []) {
    super(message);
    this.status = status;
    this.kind = kind;
    this.sets = sets;
  }

  /** A blind review of this data is in progress and the view was not acknowledged. */
  get reviewInProgress(): boolean {
    return this.kind === "review_in_progress";
  }

  /** ClickHouse is down or unreachable: pages degrade instead of failing. */
  get unreachable(): boolean {
    return this.kind === "clickhouse_unreachable" || this.kind === "network";
  }
}

type Params = Record<string, string | number | boolean | null | undefined>;

function url(path: string, params?: Params): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (value === null || value === undefined || value === "" || value === false) continue;
    query.set(key, String(value));
  }
  const qs = query.toString();
  return `/api${path}${qs ? `?${qs}` : ""}`;
}

/** FastAPI's `detail`: a sentence, or (for a 422) a list of `{loc, msg}`. Shown as "field: what is wrong". */
export function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map((item) => {
      if (typeof item === "string") return item;
      const it = (item ?? {}) as { loc?: unknown; msg?: unknown };
      if (typeof it.msg !== "string") return JSON.stringify(item);
      const loc = Array.isArray(it.loc) ? it.loc.filter((p) => !["query", "body", "path", "header", "cookie"].includes(String(p))) : [];
      const field = loc.length ? String(loc[loc.length - 1]) : "";
      return field ? `${field}: ${it.msg}` : it.msg;
    });
    return parts.join("; ");
  }
  if (detail && typeof detail === "object") {
    const msg = (detail as { message?: unknown; msg?: unknown }).message ?? (detail as { msg?: unknown }).msg;
    return typeof msg === "string" ? msg : JSON.stringify(detail);
  }
  return "";
}

/** How long a read may take before the page says so instead of spinning (ClickHouse reads time out at 30 s server-side). */
const GET_TIMEOUT_MS = 30_000;
/** The Tiers bootstrap is 13 s of computation the first time it is asked for; give it room. */
const SLOW_GET_TIMEOUT_MS = 120_000;
const FIVE_MINUTES = 5 * 60_000;

function timeoutFor(path: string): number {
  return path.startsWith("/analysis/") || path.startsWith("/assistant/") ? SLOW_GET_TIMEOUT_MS : GET_TIMEOUT_MS;
}

/** Analysis results and a finished run's detail and trace only change when a job runs, and the
 *  server remembers them: do not refetch them every 15 s (the default in main.tsx). */
function staleTimeFor(path: string): number | undefined {
  if (path.startsWith("/analysis/")) return FIVE_MINUTES;
  if (/^\/runs\/[0-9a-fA-F-]{16,}(\/trace)?$/.test(path)) return FIVE_MINUTES;
  return undefined;
}

async function parse<T>(res: Response): Promise<T> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    /* not JSON */
  }
  if (!res.ok) {
    const obj = (body ?? {}) as { error?: { kind?: string; message?: string; name?: string; sets?: IncompleteReview[] }; detail?: unknown };
    if (obj.error) throw new ApiError(res.status, obj.error.kind ?? "error", obj.error.message ?? res.statusText, obj.error.sets ?? []);
    throw new ApiError(res.status, "http", detailText(obj.detail) || res.statusText);
  }
  return body as T;
}

export async function apiGet<T>(path: string, params?: Params, signal?: AbortSignal): Promise<T> {
  let res: Response;
  const timeout = typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(timeoutFor(path)) : undefined;
  const signals = [signal, timeout].filter((s): s is AbortSignal => Boolean(s));
  const combined = signals.length > 1 && typeof AbortSignal.any === "function" ? AbortSignal.any(signals) : (signal ?? timeout);
  try {
    res = await fetch(url(path, params), { headers: { Accept: "application/json" }, signal: combined });
  } catch (error) {
    // a request the query layer cancelled (a newer key replaced it) is not a network failure
    if (signal?.aborted) throw error;
    if (timeout?.aborted) throw new ApiError(0, "timeout", `No answer after ${Math.round(timeoutFor(path) / 1000)} s. The server may be busy or ClickHouse may not be answering; try again.`);
    throw new ApiError(0, "network", "The console API is not reachable.");
  }
  return parse<T>(res);
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(url(path), {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "network", "The console API is not reachable.");
  }
  return parse<T>(res);
}

/** Project files (gates, questions, config): independent of the dataset. */
export function useProject<T>(path: string, opts: { enabled?: boolean } = {}): UseQueryResult<T, ApiError> {
  return useQuery<T, ApiError>({ queryKey: ["project", path], queryFn: () => apiGet<T>(path), enabled: opts.enabled ?? true });
}

/** Anything read from ClickHouse: keyed by dataset so LIVE, DEMO and SMOKE never share a cache entry. */
export function useData<T>(
  path: string,
  params: Params = {},
  opts: { enabled?: boolean; keepPrevious?: boolean; refetchInterval?: number; staleTime?: number } = {},
): UseQueryResult<T, ApiError> {
  const dataset = useDataset();
  const ack = useAck(dataset) && isUnblindedPath(path);
  const staleTime = opts.staleTime ?? staleTimeFor(path);
  return useQuery<T, ApiError>({
    queryKey: ["data", dataset, path, params, ack],
    queryFn: ({ signal }) => apiGet<T>(path, { ...params, dataset, ack }, signal),
    enabled: opts.enabled ?? true,
    // Keep the previous result on screen while new params load, but ONLY within the same dataset, path
    // and acknowledgement: one dataset's numbers never appear under another dataset's banner, and data
    // shown under an acknowledgement is not kept once it is withdrawn.
    placeholderData: opts.keepPrevious ? (prev, prevQuery) => (samePlaceholderScope(prevQuery?.queryKey, dataset, path, ack) ? prev : undefined) : undefined,
    refetchInterval: opts.refetchInterval,
    // only when set: an explicit `undefined` would override the default in main.tsx
    ...(staleTime === undefined ? {} : { staleTime }),
    // A refused unblinded view is not retried: the owner decides, not a timer.
    retry: (count, error) => ![400, 404, 409, 422, 503].includes(error.status) && count < 1,
  });
}

function samePlaceholderScope(key: readonly unknown[] | undefined, dataset: Dataset, path: string, ack: boolean): boolean {
  return Boolean(key) && key?.[0] === "data" && key[1] === dataset && key[2] === path && key[4] === ack;
}

export function useDataFor<T>(dataset: Dataset, path: string, params: Params = {}): UseQueryResult<T, ApiError> {
  return useQuery<T, ApiError>({ queryKey: ["data", dataset, path, params], queryFn: ({ signal }) => apiGet<T>(path, { ...params, dataset }, signal) });
}

/** A write to a project file. On success every project query is refetched. */
export function useProjectWrite<TBody, TResult = unknown>(path: (body: TBody) => string) {
  const client = useQueryClient();
  return useMutation<TResult, ApiError, TBody>({
    mutationFn: (body) => apiPost<TResult>(path(body), body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["project"] });
      void client.invalidateQueries({ queryKey: ["data"], predicate: (q) => String(q.queryKey[2]).includes("/status") || String(q.queryKey[2]).includes("/integrity/audit") });
    },
  });
}

/** POST to a dataset-scoped endpoint (review labels, jobs). */
export function postData<T>(dataset: Dataset, path: string, body: unknown): Promise<T> {
  return apiPostQuery<T>(path, { dataset }, body);
}

export async function apiPostQuery<T>(path: string, params: Params, body: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(url(path, params), {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "network", "The console API is not reachable.");
  }
  return parse<T>(res);
}
