/* The Quirks page's types (the /api/quirks contract) and the small decisions that need no React:
   which columns the grid has, what a cell says, which quotes go on the strip at the top, where a
   quote sits inside a turn. No imports, so the tests run it under plain Node. */

export type Verdict = "quirk" | "no" | "unclear";

/** One probe on one model, summed over its samples. */
export interface QuirkCell {
  model_key: string;
  n: number;
  quirk_count: number;
  metric_label?: string | null;
  metric_value?: number | string | boolean | null;
  verdict?: Verdict | string | null;
  quote?: string | null;
}

export interface QuirkProbe {
  id: string;
  title: string;
  /** One plain line: what we expect to see. */
  hypothesis: string;
  /** The model whose behaviour inspired the probe; empty for a general one. */
  target?: string | null;
  models: string[];
  n: number;
  last?: { launch_id: string; started: string; cost_usd: number | null } | null;
  cells: QuirkCell[];
}

export interface QuirkLaunch {
  launch_id: string;
  started: string;
  finished: string | null;
  cost_usd: number | null;
  /** done | partial | error | stopped | running | interrupted */
  status: string;
  /** The probes this launch asked; absent on an older server. */
  probes?: string[];
}

export interface QuirksList {
  probes: QuirkProbe[];
  launches: QuirkLaunch[];
  /** Why the results could not be read, when the probes are listed without them. */
  error?: string | null;
}

export interface QuirkEstimate {
  usd: number;
  calls: number;
  minutes: number;
  /** The most one launch may cost, and whether this one fits under it. */
  ceiling_usd?: number | null;
  within?: boolean | null;
}

export interface QuirkTurn {
  role: string;
  content: string | null;
  reasoning?: string | null;
}

export interface QuirkSample {
  model_key: string;
  model_id: string;
  arm: string | null;
  sample_idx: number;
  verdict: Verdict | string;
  why: string | null;
  quote: string | null;
  metric: unknown;
  cost_usd: number | null;
  /** Why the sample is incomplete (a call failed, the launch hit its limit). */
  error?: string | null;
  turns: QuirkTurn[];
}

export interface QuirkDetail {
  probe: QuirkProbe;
  samples: QuirkSample[];
}

/** The four models of interest, in the order the columns are drawn. Any other model follows. */
export const MODEL_ORDER = ["hy4_flash", "step_5", "haiku_55", "muse_ember"];

export function modelColumns(probes: QuirkProbe[]): string[] {
  const seen = new Set<string>();
  for (const probe of probes) {
    for (const key of probe.models ?? []) seen.add(key);
    for (const cell of probe.cells ?? []) seen.add(cell.model_key);
  }
  const rank = (key: string) => (MODEL_ORDER.includes(key) ? MODEL_ORDER.indexOf(key) : MODEL_ORDER.length);
  return [...seen].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

export type CellState = Verdict | "none";

/** What a cell shows: a verdict once the probe has samples for that model, "none" before. */
export function cellState(cell: QuirkCell | null | undefined): CellState {
  if (!cell || !(cell.n > 0)) return "none";
  if (cell.verdict === "quirk" || cell.verdict === "no" || cell.verdict === "unclear") return cell.verdict;
  return cell.quirk_count > 0 ? "quirk" : "unclear";
}

export function cellFor(probe: QuirkProbe, model: string): QuirkCell | null {
  return (probe.cells ?? []).find((cell) => cell.model_key === model) ?? null;
}

export const VERDICT_WORD: Record<CellState, string> = { quirk: "Quirk", no: "No", unclear: "Unclear", none: "Not run yet" };

export function verdictOf(value: string | null | undefined): Verdict {
  return value === "quirk" || value === "no" ? value : "unclear";
}

/** A metric value in few characters: whole numbers as they are, others to two places. */
export function metricText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "";
    return Number.isInteger(value) ? String(value) : value.toFixed(Math.abs(value) < 10 ? 2 : 1).replace(/\.?0+$/, "");
  }
  if (typeof value === "string") return value.length > 28 ? `${value.slice(0, 27)}…` : value;
  return "";
}

/** A yes/no value: it says nothing the verdict and the count do not. */
export function isBinary(value: unknown): boolean {
  return typeof value === "boolean" || value === 0 || value === 1;
}

/** The small figure under a cell's verdict, or "" when it would only repeat the count beside it:
    a yes/no metric arrives as 0 or 1, or summed over the samples as the share that said yes. */
export function cellMetric(cell: QuirkCell | null | undefined): string {
  if (!cell) return "";
  const value = cell.metric_value;
  if (isBinary(value)) return "";
  if (typeof value === "number" && cell.n > 0 && value >= 0 && value <= 1 && Math.abs(value - cell.quirk_count / cell.n) < 0.002) return "";
  return metricText(value);
}

/** A sample's metric (free-form JSON) as a few label and value pairs; nested values are left out. */
export function metricPairs(metric: unknown, max = 4): [string, string][] {
  if (!metric || typeof metric !== "object" || Array.isArray(metric)) return [];
  const out: [string, string][] = [];
  const row = metric as Record<string, unknown>;
  // the server's own headline pair: {label: "count of 'damn'", value: 731}
  const headline = typeof row.label === "string" && row.label && !isBinary(row.value) ? metricText(row.value) : "";
  if (headline) out.push([row.label as string, headline]);
  for (const [key, value] of Object.entries(row)) {
    if (key === "label" || key === "arm" || (key === "value" && (headline || typeof row.label === "string"))) continue;
    if (out.length >= max) break;
    const text = metricText(value);
    if (!text) continue;
    out.push([key.replace(/_/g, " "), text]);
    if (out.length >= max) break;
  }
  return out;
}

export interface FunPick {
  probe: QuirkProbe;
  cell: QuirkCell;
}

/** The probes whose quotes are the most fun to read, best first. */
export const FUN_FIRST = ["damn_daniel", "identity", "repeat_500", "dead_task_continue"];

/** Three to five quotes for the strip at the top: only cells judged a quirk that carry a quote,
    the favourite probes first, one per probe before any probe gets a second, and a spread of
    models where there is a choice. */
export function funPicks(probes: QuirkProbe[], max = 5): FunPick[] {
  const rank = (id: string) => (FUN_FIRST.includes(id) ? FUN_FIRST.indexOf(id) : FUN_FIRST.length);
  const ordered = probes
    .map((probe, at) => ({ probe, at, cells: (probe.cells ?? []).filter((cell) => cellState(cell) === "quirk" && (cell.quote ?? "").trim()) }))
    .filter((row) => row.cells.length)
    .sort((a, b) => rank(a.probe.id) - rank(b.probe.id) || a.at - b.at);
  const picks: FunPick[] = [];
  const used = new Map<string, number>();
  const take = (probe: QuirkProbe, cells: QuirkCell[]) => {
    const taken = new Set(picks.filter((p) => p.probe.id === probe.id).map((p) => p.cell.model_key));
    const free = cells.filter((cell) => !taken.has(cell.model_key));
    if (!free.length) return;
    // the model seen least so far; among equals the one with more quirk samples
    const cell = [...free].sort((a, b) => (used.get(a.model_key) ?? 0) - (used.get(b.model_key) ?? 0) || b.quirk_count - a.quirk_count)[0]!;
    used.set(cell.model_key, (used.get(cell.model_key) ?? 0) + 1);
    picks.push({ probe, cell });
  };
  for (const row of ordered) {
    if (picks.length >= max) break;
    take(row.probe, row.cells);
  }
  // fewer than three probes had a quirk: fill up from the same probes, other models
  const floor = Math.min(max, 3);
  for (let before = -1; picks.length < floor && picks.length !== before; ) {
    before = picks.length;
    for (const row of ordered) if (picks.length < floor) take(row.probe, row.cells);
  }
  return picks;
}

/** Where the quote sits in a turn's text: the text before it, the quote as written there, the text
    after. Tolerant of a quote the scorer cut short ("…") or re-spaced. Null when it is not there. */
export function splitQuote(text: string | null | undefined, quote: string | null | undefined): [string, string, string] | null {
  if (!text || !quote) return null;
  const want = quote.trim().replace(/(\.\.\.|…)$/, "").replace(/^(\.\.\.|…)/, "").trim();
  if (want.length < 2) return null;
  let at = text.indexOf(want);
  let length = want.length;
  if (at < 0) {
    at = text.toLowerCase().indexOf(want.toLowerCase());
  }
  if (at < 0) {
    // the same words with different white space
    const pattern = want.split(/\s+/).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
    const found = new RegExp(pattern, "i").exec(text);
    if (!found) return null;
    at = found.index;
    length = found[0].length;
  }
  return [text.slice(0, at), text.slice(at, at + length), text.slice(at + length)];
}

/** "About $0.42 · 156 calls · ~4 min". */
export function estimateWords(est: QuirkEstimate | null | undefined): string {
  if (!est) return "";
  const usd = !Number.isFinite(est.usd) ? "" : est.usd > 0 && est.usd < 0.01 ? "Under 1 cent" : `About $${est.usd.toFixed(2)}`;
  const calls = Number.isFinite(est.calls) ? `${Math.round(est.calls)} ${Math.round(est.calls) === 1 ? "call" : "calls"}` : "";
  const minutes = !Number.isFinite(est.minutes) ? "" : est.minutes < 1 ? "under a minute" : `~${Math.round(est.minutes)} min`;
  return [usd, calls, minutes].filter(Boolean).join(" · ");
}

/** How far a running job is, read from the last line of its output that counts ("12/156", "12 of 156"). */
export function progressFromLines(lines: string[]): { done: number; total: number } | null {
  for (let i = lines.length - 1; i >= 0; i--) {
    const found = /(?:^|[^\d.$/])(\d{1,5})\s*(?:\/|of)\s*(\d{1,5})(?![\d/.])/.exec(lines[i] ?? "");
    if (!found) continue;
    const done = Number(found[1]);
    const total = Number(found[2]);
    if (total > 0 && done <= total) return { done, total };
  }
  return null;
}

/** "user" → "Asked", "assistant" → "Replied": who is speaking in a turn, in plain words. */
export function roleWord(role: string): string {
  const r = (role ?? "").toLowerCase();
  if (r === "user") return "Asked";
  if (r === "assistant") return "Replied";
  if (r === "system") return "Set-up";
  if (r === "tool") return "Tool output";
  return role || "Turn";
}

/** Samples in reading order: by model column, then arm, then sample number. */
export function sortSamples(samples: QuirkSample[], columns: string[]): QuirkSample[] {
  const rank = (key: string) => (columns.includes(key) ? columns.indexOf(key) : columns.length);
  return [...samples].sort((a, b) => rank(a.model_key) - rank(b.model_key) || (a.arm ?? "").localeCompare(b.arm ?? "") || a.sample_idx - b.sample_idx);
}

/** When a launch in the history is not the one the list answered for, the cells are counted from
    that launch's samples instead (verdicts only; the summary metric is the server's to work out). */
export function cellsFromSamples(samples: QuirkSample[]): QuirkCell[] {
  const by = new Map<string, QuirkSample[]>();
  for (const sample of samples) by.set(sample.model_key, [...(by.get(sample.model_key) ?? []), sample]);
  return [...by.entries()].map(([model_key, rows]) => {
    const quirks = rows.filter((row) => row.verdict === "quirk");
    const no = rows.filter((row) => row.verdict === "no");
    const verdict: Verdict = quirks.length * 2 >= rows.length && quirks.length ? "quirk" : no.length * 2 > rows.length ? "no" : quirks.length ? "quirk" : "unclear";
    const best = quirks.find((row) => row.quote) ?? rows.find((row) => row.quote);
    return { model_key, n: rows.length, quirk_count: quirks.length, metric_label: null, metric_value: null, verdict, quote: best?.quote ?? null };
  });
}
