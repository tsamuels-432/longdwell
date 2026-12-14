/* The batch names of a dataset, for React: one read of /runs/versions (shared by every caller
   through the query cache), named by lib/batchName.ts. */

import { useMemo } from "react";
import { useData, useDataFor } from "./api";
import { useTip } from "../ui/Tooltip";
import { type Batch, type Batches, QUEUE_GLOSSARY, QUEUE_LABEL, batchName, buildBatches, evalName, isEval } from "./batchName";
import type { Dataset } from "./router";
import type { VersionRow } from "./types";

export interface BatchNames extends Batches {
  /** False until the list has been read (names of ad hoc batches are not known before). */
  ready: boolean;
  name: (id: string) => string;
  /** "Dec 2, 04:12 · hy4_flash · 20 runs", or "" for an id not in the data. */
  sub: (id: string) => string;
  get: (id: string) => Batch | undefined;
}

function wrap(rows: VersionRow[] | undefined): BatchNames {
  const built = buildBatches(rows ?? []);
  return {
    ...built,
    ready: rows !== undefined,
    name: (id) => (rows === undefined ? (evalName(id) ?? "…") : batchName(id, built)),
    sub: (id) => built.byId.get(id)?.sub ?? "",
    get: (id) => built.byId.get(id),
  };
}

/** The current dataset's batches. */
export function useBatches(): BatchNames {
  const versions = useData<{ versions: VersionRow[] }>("/runs/versions");
  return useMemo(() => wrap(versions.data?.versions), [versions.data]);
}

/** The batches of a named dataset (Run agents always reads LIVE). */
export function useBatchesFor(dataset: Dataset): BatchNames {
  const versions = useDataFor<{ versions: VersionRow[] }>(dataset, "/runs/versions");
  return useMemo(() => wrap(versions.data?.versions), [versions.data]);
}

/** A batch by its short name; the id is the hover title. */
export function BatchName({ id, names, className }: { id: string; names: BatchNames; className?: string }) {
  return (
    <span className={`batch-name${className ? ` ${className}` : ""}`} title={[names.sub(id), `id ${id}`].filter(Boolean).join(" · ")}>
      {names.name(id)}
    </span>
  );
}

/** Options for a picker: the Eval queue (stages that have runs), then Dispatched, newest first (then
    the self-test ids, only present in that dataset). The subtitle goes in the label only with `withSub`;
    it is always in the hover title, with the id. */
export function batchOptions(names: BatchNames, withSub = false): { value: string; label: string; group: string; title: string }[] {
  const option = (b: Batch) => ({ value: b.id, label: withSub && b.sub ? `${b.name} · ${b.sub}` : b.name, group: QUEUE_LABEL[b.queue], title: [b.sub, `id ${b.id}`].filter(Boolean).join(" · ") });
  return [...names.evalQueue.filter((b) => !b.upcoming).map(option), ...names.dispatched.map(option), ...names.selftest.map(option)];
}

/** A server sentence with batch ids in it ("smoke_qc_tiny (5 runs)") with each known id replaced by its
    short name ("Batch 2 (5 runs)"). Longest ids first, so one id inside another is not cut. */
export function withNames(text: string, names: BatchNames): string {
  if (!text || !names.ready) return text;
  const ids = [...names.byId.keys()].filter((id) => !isEval(id) || text.includes(id)).sort((a, b) => b.length - a.length);
  let out = text;
  for (const id of ids) out = out.split(id).join(names.name(id));
  return out;
}

/** Short names for a list of ids, in the order given: "Run 1, Batch 2". */
export function namesOf(ids: string[], names: BatchNames): string {
  return ids.map((id) => names.name(id)).join(", ");
}

/** The glossary as a visible line, next to the queue labels. */
export function QueueGlossary({ className }: { className?: string }) {
  return <p className={`queue-glossary${className ? ` ${className}` : ""}`}>{QUEUE_GLOSSARY}</p>;
}

/** The "?" beside a picker: the same glossary line as a tip. */
export function QueueHelp() {
  const tip = useTip();
  return (
    <button type="button" className="queue-help" aria-label={`What the names mean. ${QUEUE_GLOSSARY}`} {...tip(QUEUE_GLOSSARY)}>
      ?
    </button>
  );
}
