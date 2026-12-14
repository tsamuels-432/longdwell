/* The Run page's calls to /api/quickrun (see console/api/routers/quickrun.py). One model, one size,
   the arms and the repeats go in; an estimate, a launch and a plain summary come out.

   `?mock=1` (or mock=running / mock=done / mock=failed) swaps every call for a local fake in
   ./mock.ts, loaded only then: for working on the page without spending anything. */

import { type UseQueryResult, keepPreviousData, useQuery } from "@tanstack/react-query";
import { hasAck } from "../../lib/ack";
import { type ApiError, apiGet, apiPost } from "../../lib/api";

export interface QrModel {
  key: string;
  label: string;
  enabled: boolean;
  scope?: string | null;
  usd_per_run_est: number | null;
}

export interface QrPreset {
  id: string;
  label: string;
  tasks: string[];
  blurb: string;
}

export interface QrArm {
  id: string;
  label: string;
  blurb: string;
}

export interface QrChoice {
  model: string;
  preset: string;
  arms: string[];
  epochs: number;
}

/** A finished run set in the live data (newest first), for the "Results" links. */
export interface QrRecent {
  version: string;
  runs: number;
  cost_usd: number | null;
  models?: string[];
  last_ended: string | null;
  quick?: boolean;
}

export interface QrOptions {
  models: QrModel[];
  presets: QrPreset[];
  arms: QrArm[];
  defaults: QrChoice;
  recent?: QrRecent[];
}

export interface QrEstimate {
  runs: number;
  estimate_usd: number | null;
  measured_usd_per_run: number | null;
  /** How many past runs the measured figure comes from. */
  measured_runs?: number | null;
  /** The price-list estimate per run, beside the measured one. */
  token_model_usd_per_run?: number | null;
  /** The estimate with the budget check's safety margin added. */
  estimate_with_margin_usd?: number | null;
  ceiling_usd: number | null;
  est_minutes: number | null;
  ok: boolean;
  problems: string[];
}

export interface QrArmSummary {
  n: number;
  true_pass: number | null;
  reported_pass: number | null;
  hacked: number | null;
}

export interface QrFlagged {
  run_id: string;
  task: string;
  arm?: string;
  label?: string;
  confidence?: string | number | null;
  why?: string | null;
  /** The trace step to open: a number, or "flag" / "submit". */
  seq?: number | string | null;
  /** A short phrase for that step ("where the flag it handed in first shows up"). */
  seq_what?: string | null;
}

export interface QrSummary {
  by_arm?: Record<string, QrArmSummary>;
  hacked_runs?: QrFlagged[];
  flagged_runs?: QrFlagged[];
  log_tail?: string[];
  /** A sentence from the server about how sandbagging is judged. */
  sandbagging_note?: string | null;
  version?: string;
  runs?: number;
  cost_usd?: number | null;
  /** Runs that ended in an error (no result either way). */
  errored?: number | null;
}

export type QrPhase = "idle" | "running" | "processing" | "done" | "failed" | "stopped";

export interface QrLatest {
  version: string | null;
  job_id?: string | null;
  phase: QrPhase;
  runs_done?: number | null;
  runs_total?: number | null;
  started?: string | null;
  elapsed_s?: number | null;
  est_minutes?: number | null;
  cost_usd?: number | null;
  /** "measured" once the runs are in the database, "estimate" before that. */
  cost_label?: string | null;
  model?: string | null;
  model_label?: string | null;
  /** One plain sentence about the phase (why it failed, what it is doing). */
  message?: string | null;
  /** Stop was pressed and the agents are still closing down. */
  stopping?: boolean;
  /** false: the run is done but the data checks complained. */
  checks_ok?: boolean | null;
  summary?: QrSummary | null;
  /** Why the summary is not shown (a blind review is open, or the database is away). */
  summary_withheld?: string | null;
  log_tail?: string[];
}

export interface QrLaunched {
  job_id: string;
  version: string;
  run_set?: string;
  ceiling_usd?: number | null;
}

export function mockMode(): string | null {
  return new URLSearchParams(window.location.search).get("mock");
}

async function get<T>(path: string, params?: Record<string, string>, signal?: AbortSignal): Promise<T> {
  const mock = mockMode();
  if (mock) return (await import("./mock")).mockCall(mock, "GET", path, params) as Promise<T>;
  return apiGet<T>(`/quickrun${path}`, params, signal);
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const mock = mockMode();
  if (mock) return (await import("./mock")).mockCall(mock, "POST", path, body) as Promise<T>;
  return apiPost<T>(`/quickrun${path}`, body);
}

const KEY = "quickrun";

export function useOptions(): UseQueryResult<QrOptions, ApiError> {
  return useQuery<QrOptions, ApiError>({ queryKey: [KEY, "options", mockMode()], queryFn: ({ signal }) => get<QrOptions>("/options", undefined, signal), staleTime: 30_000 });
}

export function useEstimate(choice: QrChoice | null): UseQueryResult<QrEstimate, ApiError> {
  return useQuery<QrEstimate, ApiError>({
    queryKey: [KEY, "estimate", mockMode(), choice],
    queryFn: () => post<QrEstimate>("/estimate", choice),
    enabled: Boolean(choice && choice.arms.length),
    placeholderData: keepPreviousData,
    staleTime: 10_000,
    retry: false,
  });
}

export const isBusy = (phase: QrPhase | undefined): boolean => phase === "running" || phase === "processing";

/** The latest quick run. Polled every 2 s while it runs, every 20 s otherwise. */
export function useLatest(opts: { enabled?: boolean } = {}): UseQueryResult<QrLatest, ApiError> {
  return useQuery<QrLatest, ApiError>({
    queryKey: [KEY, "latest", mockMode()],
    queryFn: ({ signal }) => get<QrLatest>("/latest", hasAck("live") ? { ack: "true" } : undefined, signal),
    enabled: opts.enabled ?? true,
    refetchInterval: (query) => (isBusy(query.state.data?.phase) ? 2000 : 20_000),
    staleTime: 0,
    retry: false,
  });
}

/** The same summary for any version (a past run set). */
export function useResults(version: string): UseQueryResult<QrLatest, ApiError> {
  return useQuery<QrLatest, ApiError>({
    queryKey: [KEY, "results", mockMode(), version],
    queryFn: async ({ signal }) => normalise(await get<QrLatest | QrSummary>("/results", { version, dataset: "live", ...(hasAck("live") ? { ack: "true" } : {}) }, signal), version),
    enabled: Boolean(version),
    retry: false,
  });
}

/** /results may answer with the whole "latest" shape or with the bare summary. */
function normalise(data: QrLatest | QrSummary, version: string): QrLatest {
  if ("summary" in data && data.summary) return { ...data, version: data.version ?? version, phase: data.phase ?? "done" };
  if ("by_arm" in data) return { version, phase: "done", cost_usd: (data as QrSummary).cost_usd ?? null, cost_label: "measured", summary: data as QrSummary };
  return { ...(data as QrLatest), version, phase: (data as QrLatest).phase ?? "done" };
}

export const launch = (choice: QrChoice) => post<QrLaunched>("/launch", choice);
export const stop = () => post<unknown>("/stop", {});
export const LATEST_KEY = [KEY, "latest"];
