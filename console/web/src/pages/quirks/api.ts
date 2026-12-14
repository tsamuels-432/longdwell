/* The Quirks page's calls to /api/quirks (console/api/routers/quirks.py): the probe grid, one
   probe's samples, what a launch would cost, the launch itself, and the job it starts (followed
   through /api/jobs like any other job). */

import { type UseQueryResult, keepPreviousData, useQuery } from "@tanstack/react-query";
import { hasAnyAck } from "../../lib/ack";
import { type ApiError, apiGet, apiPost, apiPostQuery } from "../../lib/api";
import type { Job } from "../../lib/analysis-types";
import type { Dataset } from "../../lib/router";
import type { QuirkDetail, QuirkEstimate, QuirksList } from "./logic";

export type * from "./logic";

export interface Choice {
  /** Probe ids; empty means every probe. */
  probes: string[];
  /** Model keys; empty means every model. */
  models: string[];
  /** Samples per model; null means each probe's own number. */
  n: number | null;
}

export const EVERYTHING: Choice = { probes: [], models: [], n: null };

type Params = Record<string, string | number | boolean | null | undefined>;
const get = apiGet;

const KEY = "quirks";
export const QUIRKS_KEY = [KEY];
const noRetry = (count: number, error: ApiError) => ![400, 404, 409, 422, 503].includes(error.status) && count < 1;

/** The grid: every probe with its cells from the last time it ran, and the launches. */
export function useQuirks(dataset: Dataset): UseQueryResult<QuirksList, ApiError> {
  return useQuery<QuirksList, ApiError>({
    queryKey: [KEY, "list", dataset],
    queryFn: async ({ signal }) => {
      const raw = await get<Partial<QuirksList>>("/quirks", { dataset }, signal);
      return { probes: Array.isArray(raw.probes) ? raw.probes : [], launches: Array.isArray(raw.launches) ? raw.launches : [], error: raw.error ?? null };
    },
    placeholderData: keepPreviousData,
    staleTime: 15_000,
    // a launch still going (started here or from a terminal) fills the grid in as it goes
    refetchInterval: (query) => (query.state.data?.launches.some((l) => l.status === "running") ? 10_000 : false),
    retry: noRetry,
  });
}

/** One probe's samples, with every turn. */
export function useProbe(dataset: Dataset, probeId: string, launchId: string, opts: { enabled?: boolean } = {}): UseQueryResult<QuirkDetail, ApiError> {
  return useQuery<QuirkDetail, ApiError>({
    queryKey: [KEY, "probe", dataset, probeId, launchId],
    queryFn: ({ signal }) => get<QuirkDetail>(`/quirks/${encodeURIComponent(probeId)}`, { dataset, launch_id: launchId }, signal),
    enabled: (opts.enabled ?? true) && Boolean(probeId),
    staleTime: 60_000,
    retry: noRetry,
  });
}

function choiceParams(choice: Choice): Params {
  return { probes: choice.probes.join(","), models: choice.models.join(","), n: choice.n };
}

export function useEstimate(dataset: Dataset, choice: Choice, opts: { enabled?: boolean } = {}): UseQueryResult<QuirkEstimate, ApiError> {
  return useQuery<QuirkEstimate, ApiError>({
    queryKey: [KEY, "estimate", dataset, choice.probes.join(","), choice.models.join(","), choice.n],
    queryFn: ({ signal }) => get<QuirkEstimate>("/quirks/estimate", { dataset, ...choiceParams(choice) }, signal),
    enabled: opts.enabled ?? true,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    retry: false,
  });
}

/** Start the probes. Answers with the job. A 409 means another paid job is running. */
export async function runProbes(dataset: Dataset, choice: Choice): Promise<Job> {
  const body = { ...(choice.probes.length ? { probes: choice.probes } : {}), ...(choice.models.length ? { models: choice.models } : {}), ...(choice.n ? { n: choice.n } : {}) };
  return apiPostQuery<Job>("/quirks/run", { dataset }, body);
}

export async function stopJob(jobId: string): Promise<void> {
  await apiPost(`/jobs/${jobId}/cancel`, {});
}

export const JOB_KIND = "quirks";

/** The most recent quirks job, if the console remembers one. Polled every 1.5 s while it runs. */
export function useQuirksJob(): UseQueryResult<Job | null, ApiError> {
  return useQuery<Job | null, ApiError>({
    queryKey: [KEY, "job"],
    queryFn: async ({ signal }) => {
      const out = await get<{ jobs: Job[] }>("/jobs", { ack: hasAnyAck() }, signal);
      const mine = (out.jobs ?? []).filter((job) => job.kind === JOB_KIND || job.kind.startsWith(`${JOB_KIND}:`));
      return mine.sort((a, b) => Date.parse(b.started) - Date.parse(a.started))[0] ?? null;
    },
    refetchInterval: (query) => (query.state.data?.status === "running" ? 1500 : 20_000),
    staleTime: 0,
    retry: false,
  });
}

/** The last few lines the running job wrote. */
export function useJobTail(job: Job | null | undefined, keep = 8): UseQueryResult<string[], ApiError> {
  const total = job?.n_lines ?? 0;
  return useQuery<string[], ApiError>({
    queryKey: [KEY, "tail", job?.job_id ?? "", total],
    queryFn: async ({ signal }) => {
      const out = await get<Job>(`/jobs/${job?.job_id}`, { offset: Math.max(0, total - keep), ack: hasAnyAck() }, signal);
      return (out.lines ?? []).slice(-keep);
    },
    enabled: Boolean(job?.job_id) && total > 0,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    retry: false,
  });
}
