/* One naming convention for every set of runs launched together, in two queues.

     Eval        the formal stages, in stage order: "Run 1" (v0) to "Run 6" (v5); the rungs of
                 stage v2 are "Run 3 · rung 1", "Run 3 · rung 3", …
     Dispatched  everything you launched yourself, numbered by first run start across the dataset:
                 "Batch 1", "Batch 2", … The number never changes once given, because it comes
                 from the start time over the whole list, never from a filtered view.

   The id (`v0`, `smoke_quick_20261202_0412`) stays what the API, URLs and files use; it is shown
   only in hover titles and Details lines. No imports: the node tests load this file directly. */

/** The whole glossary, one line next to the queue labels (and in Explain this page). */
export const QUEUE_GLOSSARY = "Batch: runs launched together. Eval runs are the formal stages.";

/** "selftest" holds the pipeline self-test ids (`_smoke`, `_smoke_hack`, a leading underscore): never
    numbered among the batches, and in practice only present in the self-test dataset. */
export const QUEUE_LABEL = { eval: "Eval", dispatched: "Dispatched", selftest: "Self-test" } as const;
export type Queue = keyof typeof QUEUE_LABEL;

const STAGE = /^v([0-5])(?:-([a-z0-9]+))?$/;
/** How many formal stages there are (v0 to v5). */
export const EVAL_STAGES = 6;

/** True for a pipeline self-test id (`_smoke`): kept out of the Dispatched numbering. */
export function isSelfTest(id: string): boolean {
  return id.startsWith("_");
}

/** True for a formal stage or one of its rungs. */
export function isEval(id: string): boolean {
  return STAGE.test(id);
}

/** "Run 1" for v0, "Run 3 · rung 1" for v2-r1; null for anything that is not a formal stage. */
export function evalName(id: string): string | null {
  const m = STAGE.exec(id);
  if (!m) return null;
  const base = `Run ${Number(m[1]) + 1}`;
  if (!m[2]) return base;
  const rung = /^r(\d+)$/.exec(m[2]);
  return `${base} · ${rung ? `rung ${rung[1]}` : m[2]}`;
}

/** An ISO time as "Dec 2, 12:12" in local time (`timeZone` is for tests). */
export function shortWhen(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const parts = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone }).formatToParts(date);
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${get("month")} ${get("day")}, ${get("hour")}:${get("minute")}`;
}

/** What the API's /runs/versions gives per row (only these fields are read). */
export interface BatchRow {
  version: string;
  first_started?: string | null;
  runs?: number;
  model_keys?: string[];
  models?: number;
}

export interface Batch {
  id: string;
  queue: Queue;
  /** "Run 1" or "Batch 4". */
  name: string;
  /** "Dec 2, 04:12 · hy4_flash · 20 runs": the same format everywhere. */
  sub: string;
  runs: number;
  /** A formal stage with no runs yet (drawn greyed in the Eval queue). */
  upcoming: boolean;
  first_started: string | null;
}

function subtitle(row: BatchRow, timeZone?: string): string {
  const keys = row.model_keys ?? [];
  const models = keys.length > 3 ? `${keys.slice(0, 2).join(", ")} +${keys.length - 2}` : keys.length ? keys.join(", ") : row.models ? `${row.models} model${row.models === 1 ? "" : "s"}` : "";
  const runs = row.runs === undefined ? "" : `${row.runs} run${row.runs === 1 ? "" : "s"}`;
  return [shortWhen(row.first_started, timeZone), models, runs].filter(Boolean).join(" · ");
}

export interface Batches {
  byId: Map<string, Batch>;
  /** Stage order, the stages with no runs yet included (upcoming). */
  evalQueue: Batch[];
  /** Newest first. */
  dispatched: Batch[];
  /** The pipeline self-test ids, newest first (empty outside the self-test dataset). */
  selftest: Batch[];
}

/** Name every batch of a dataset from its full list of rows. */
export function buildBatches(rows: BatchRow[], timeZone?: string): Batches {
  const byId = new Map<string, Batch>();
  const started = (r: BatchRow) => r.first_started ?? "";
  const make = (row: BatchRow, queue: Queue, name: string): Batch => {
    const batch: Batch = { id: row.version, queue, name, sub: subtitle(row, timeZone), runs: row.runs ?? 0, upcoming: false, first_started: row.first_started ?? null };
    byId.set(row.version, batch);
    return batch;
  };
  const stageOf = (id: string) => Number(STAGE.exec(id)?.[1] ?? 0);
  const evalRows = rows.filter((r) => isEval(r.version)).sort((a, b) => stageOf(a.version) - stageOf(b.version) || started(a).localeCompare(started(b)) || a.version.localeCompare(b.version, "en", { numeric: true }));
  const evalQueue: Batch[] = [];
  for (let stage = 0; stage < EVAL_STAGES; stage += 1) {
    const mine = evalRows.filter((r) => stageOf(r.version) === stage);
    if (mine.length) for (const row of mine) evalQueue.push(make(row, "eval", evalName(row.version) ?? row.version));
    else evalQueue.push({ id: `v${stage}`, queue: "eval", name: `Run ${stage + 1}`, sub: "not run yet", runs: 0, upcoming: true, first_started: null });
  }
  const byStart = (a: BatchRow, b: BatchRow) => started(a).localeCompare(started(b)) || a.version.localeCompare(b.version);
  const others = rows.filter((r) => !isEval(r.version) && !isSelfTest(r.version)).sort(byStart);
  const dispatched = others.map((row, i) => make(row, "dispatched", `Batch ${i + 1}`)).reverse();
  const tests = rows.filter((r) => isSelfTest(r.version)).sort(byStart);
  const selftest = tests.map((row, i) => make(row, "selftest", tests.length > 1 ? `Self-test ${i + 1}` : "Self-test")).reverse();
  return { byId, evalQueue, dispatched, selftest };
}

/** The name of one id: from the list when it is there; a formal stage always has its name; a batch
    with no run in the data yet (just launched) is "New batch" until its first run lands. */
export function batchName(id: string, batches?: Batches | null): string {
  if (!id) return "";
  return batches?.byId.get(id)?.name ?? evalName(id) ?? (isSelfTest(id) ? "Self-test" : "New batch");
}

/** Find the ids of batches whose name, subtitle or id contains the text (the "All dispatched" search). */
export function matchBatches(list: Batch[], text: string): Batch[] {
  const q = text.trim().toLowerCase();
  if (!q) return list;
  return list.filter((b) => `${b.name} ${b.sub} ${b.id}`.toLowerCase().includes(q));
}
