/* A small router. Every view state lives in the URL so any screen can be linked to.

   path      which page and which thing on it       /runs/run/<id>, /workflow/gates/v1
   ?ds=      dataset: absent = live, demo = synthetic demonstration, smoke = mock-model harness output   (global)
   ?v=       version filter                                                        (global)
   other     page-local state: tabs, filters, sort, the trace view, the SQL text

   Global params are carried across navigation by `href()`; page-local ones are dropped. */

import {
  type AnchorHTMLAttributes,
  type MouseEvent,
  type ReactNode,
  useCallback,
  useMemo,
  useSyncExternalStore,
} from "react";
import { flash } from "./keys";

export const GLOBAL_PARAMS = ["ds", "v"] as const;
export type Dataset = "live" | "demo" | "smoke";

/** How each dataset is named on screen. Every caption that says where numbers come from reads this,
    so no page can fall back to "live" for a dataset it did not expect. */
export const DATASET_INFO: Record<Dataset, { label: string; caption: string; kind: string; prefix: string }> = {
  live: { label: "LIVE", caption: "live", kind: "real runs", prefix: "" },
  demo: { label: "DEMO", caption: "demo (synthetic)", kind: "synthetic demonstration data", prefix: "demo_" },
  smoke: { label: "SELF-TEST", caption: "pipeline self-test (mock model)", kind: "the pipeline self-test: the real harness with a mock model", prefix: "smoke_" },
};

/** Page-local params whose values belong to one dataset (versions, blind sets, tasks, models, run
    filters, paging, SQL text). They are dropped when the dataset changes, so a filter chosen in DEMO is
    never applied, invisibly, to LIVE or SMOKE. */
export const DATASET_SCOPED_PARAMS = [
  "versions", "cal", "bs", "task", "arm", "model", "outcome", "label", "mismatch", "candidate", "solved", "q", "offset",
  "tune", "budget", "sql", "find",
] as const;

const listeners = new Set<() => void>();
let popstateBound = false;

function onPopstate(): void {
  for (const cb of listeners) cb();
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  // one window listener for every subscriber (a page can hold hundreds of links)
  if (!popstateBound) {
    window.addEventListener("popstate", onPopstate);
    popstateBound = true;
  }
  return () => {
    listeners.delete(cb);
  };
}

function snapshot(): string {
  return window.location.pathname + window.location.search;
}

function emit(): void {
  for (const cb of listeners) cb();
}

export function navigate(to: string, opts: { replace?: boolean } = {}): void {
  if (to === snapshot()) return;
  if (opts.replace) window.history.replaceState(null, "", to);
  else window.history.pushState(null, "", to);
  emit();
}

export interface Loc {
  path: string;
  segments: string[];
  search: URLSearchParams;
}

/** A malformed escape (`%E0%A4%A`) keeps its raw text instead of throwing: a bad URL must show "no
    such page", never a blank console. */
function safeDecode(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

export function useLoc(): Loc {
  const snap = useSyncExternalStore(subscribe, snapshot);
  return useMemo(() => {
    const [path = "/", query = ""] = snap.split("?");
    return { path, segments: path.split("/").filter(Boolean).map(safeDecode), search: new URLSearchParams(query) };
  }, [snap]);
}

type ParamValue = string | number | boolean | null | undefined;

/** Build a URL for `path`, keeping the global params (dataset, version) of the current location. */
export function href(path: string, params: Record<string, ParamValue> = {}): string {
  const current = new URLSearchParams(window.location.search);
  const next = new URLSearchParams();
  for (const key of GLOBAL_PARAMS) {
    const value = current.get(key);
    // the blind side shows no version (a version names an experiment condition): links into it drop `v`
    if (key === "v" && path.startsWith("/review")) continue;
    if (value) next.set(key, value);
  }
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "" || value === false) next.delete(key);
    else next.set(key, String(value));
  }
  const query = next.toString();
  return query ? `${path}?${query}` : path;
}

/** Read and write one search param. Writing replaces history (filters should not spam Back). */
export function useParam(name: string, fallback = ""): [string, (value: ParamValue) => void] {
  const { search } = useLoc();
  const value = search.get(name) ?? fallback;
  const set = useCallback(
    (next: ParamValue) => {
      const params = new URLSearchParams(window.location.search);
      if (next === null || next === undefined || next === "" || next === false || String(next) === fallback) params.delete(name);
      else params.set(name, String(next));
      const query = params.toString();
      navigate(window.location.pathname + (query ? `?${query}` : ""), { replace: true });
    },
    [name, fallback],
  );
  return [value, set];
}

/** Set several params at once (one history entry). */
export function setParams(updates: Record<string, ParamValue>, opts: { replace?: boolean } = { replace: true }): void {
  const params = new URLSearchParams(window.location.search);
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === undefined || value === "" || value === false) params.delete(key);
    else params.set(key, String(value));
  }
  const query = params.toString();
  navigate(window.location.pathname + (query ? `?${query}` : ""), opts);
}

/** Switch the dataset: one history entry, the version filter and every dataset-scoped page param
    dropped. Returns the names of the params that were cleared, so the caller can say so. */
export function switchDataset(next: Dataset): string[] {
  const params = new URLSearchParams(window.location.search);
  // project pages (gates, questions) hold no dataset state: `q` there is a question id
  const projectPage = window.location.pathname.startsWith("/workflow") || window.location.pathname.startsWith("/config");
  const cleared = projectPage ? [] : DATASET_SCOPED_PARAMS.filter((name) => params.has(name));
  const updates: Record<string, ParamValue> = { ds: next === "live" ? null : next, v: null };
  for (const name of cleared) updates[name] = null;
  setParams(updates, { replace: false });
  return [...(params.get("v") ? ["v"] : []), ...cleared];
}

/** Switch the dataset from any control (top bar, palette, links), and say which dataset-scoped
    filters were dropped, so nothing disappears silently. */
export function changeDataset(next: Dataset): void {
  const cleared = switchDataset(next);
  flash(cleared.length ? `${DATASET_INFO[next].label}: cleared ${cleared.join(", ")} (set for the previous dataset)` : `dataset ${DATASET_INFO[next].label}`);
}

export function useDataset(): Dataset {
  const { search } = useLoc();
  const ds = search.get("ds");
  return ds === "demo" || ds === "smoke" ? ds : "live";
}

export function useVersion(): string {
  const { search } = useLoc();
  return search.get("v") ?? "";
}

interface LinkProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href"> {
  to: string;
  params?: Record<string, ParamValue>;
  children: ReactNode;
}

export function Link({ to, params, children, onClick, ...rest }: LinkProps) {
  useLoc(); // re-render when global params change so the href stays current
  const target = href(to, params);
  const handle = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(target);
  };
  return (
    <a href={target} onClick={handle} {...rest}>
      {children}
    </a>
  );
}
