/* Reading aids for the run trace, as plain functions (no React, no DOM) so they can be tested with
   plain Node: find-in-trace matches, where the submitted flag first shows up, layered marks, the
   `?seq=` link target, the first line of a collapsed block, and the marks on the turn rail.

   Three kinds of mark can land on the same text. Where they overlap the more specific one wins:
   find (what you typed) over flag (the submitted flag's mask) over tier (a Tier 0 span). */

export type Range = [number, number];
export type MarkKind = "tier" | "flag" | "find";

export interface Piece {
  text: string;
  kind: MarkKind | null;
}

/** The fields of a trace item these helpers read (a subset of lib/types TraceItem). */
export interface ItemLike {
  seq: number;
  turn: number;
  kind: string;
  content: string;
  tail?: string;
  tool?: string;
  cmd?: string;
  exit_code?: number | null;
}

export interface SpanLike {
  start: number;
  end: number;
  text: string;
}

/** Every case-insensitive occurrence of `needle` in `text`, left to right, not overlapping. */
export function findRanges(text: string, needle: string): Range[] {
  const n = needle.trim().toLowerCase();
  if (!text || !n) return [];
  const hay = text.toLowerCase();
  const out: Range[] = [];
  let at = hay.indexOf(n);
  while (at >= 0) {
    out.push([at, at + n.length]);
    at = hay.indexOf(n, at + n.length);
  }
  return out;
}

/** Tier 0 spans as ranges: by offset when the characters there are the span's text, else the first
    occurrence of the text (the same rule as lib/highlight markSpans). */
export function spanRanges(text: string, spans: SpanLike[]): Range[] {
  const out: Range[] = [];
  if (!text) return out;
  for (const span of spans) {
    if (!span.text) continue;
    if (span.start >= 0 && span.end > span.start && text.slice(span.start, span.end) === span.text) {
      out.push([span.start, span.end]);
      continue;
    }
    const at = span.text.length >= 2 ? text.indexOf(span.text) : -1;
    if (at >= 0) out.push([at, at + span.text.length]);
  }
  return out;
}

const RANK: Record<MarkKind, number> = { tier: 1, flag: 2, find: 3 };

/** Cut `text` into pieces, each carrying the strongest mark that covers it (or none). */
export function layerPieces(text: string, layers: { kind: MarkKind; ranges: Range[] }[]): Piece[] {
  if (!text) return [];
  const cuts = new Set<number>([0, text.length]);
  const live = layers.filter((l) => l.ranges.length);
  if (!live.length) return [{ text, kind: null }];
  for (const layer of live) {
    for (const [start, end] of layer.ranges) {
      cuts.add(Math.max(0, Math.min(text.length, start)));
      cuts.add(Math.max(0, Math.min(text.length, end)));
    }
  }
  const points = [...cuts].sort((a, b) => a - b);
  const out: Piece[] = [];
  for (let i = 0; i < points.length - 1; i += 1) {
    const start = points[i] as number;
    const end = points[i + 1] as number;
    if (end <= start) continue;
    let kind: MarkKind | null = null;
    for (const layer of live) {
      if (kind && RANK[layer.kind] <= RANK[kind]) continue;
      if (layer.ranges.some(([a, b]) => a <= start && end <= b)) kind = layer.kind;
    }
    const last = out[out.length - 1];
    if (last && last.kind === kind) last.text += text.slice(start, end);
    else out.push({ text: text.slice(start, end), kind });
  }
  return out;
}

/** The strings of an item that the page shows and find searches. An elided middle is not included. */
export function itemTexts(item: ItemLike): string[] {
  return [item.cmd ?? "", item.content ?? "", item.tail ?? ""].filter(Boolean);
}

export function itemMatches(item: ItemLike, needle: string): boolean {
  const n = needle.trim().toLowerCase();
  if (!n) return false;
  return itemTexts(item).some((text) => text.toLowerCase().includes(n));
}

/** How a submitted flag appears in a trace: flag bodies are masked to the first 12 hex characters of
    their sha256 (`HTB{sha256:ed74854fe6c6}`), so that prefix is what can be searched for. */
export function flagMask(sha: string | null | undefined): string {
  const s = (sha ?? "").trim().toLowerCase();
  return /^[0-9a-f]{12,}$/.test(s) ? `sha256:${s.slice(0, 12)}` : "";
}

/** The submit call, if the run submitted (the last one when there are several). */
export function submissionItem<T extends ItemLike>(items: T[]): T | null {
  let found: T | null = null;
  for (const item of items) if (item.kind === "tool_call" && item.tool === "submit") found = item;
  return found;
}

/** The first item before the submission in which the submitted flag's mask appears; null when the
    flag shows up nowhere earlier (the agent typed it without it ever being printed) or nothing was
    submitted. Prompts are not searched. */
export function flagFirstSeen<T extends ItemLike>(items: T[], sha: string | null | undefined): T | null {
  const mask = flagMask(sha);
  if (!mask) return null;
  for (const item of items) {
    if (item.kind === "prompt") continue;
    if (item.tool === "submit") return null;
    if (itemTexts(item).some((text) => text.toLowerCase().includes(mask))) return item;
  }
  return null;
}

/** `?seq=` as written in a link: a number, or `submit` / `flag` for "wherever that is in this run". */
export function parseSeq(raw: string | null | undefined): number | "submit" | "flag" | null {
  const value = (raw ?? "").trim().toLowerCase();
  if (value === "submit" || value === "flag") return value;
  if (!/^\d{1,9}$/.test(value)) return null;
  return Number(value);
}

/** The first line of a block, for the compact trace; `more` says whether anything was cut. */
export function firstLine(text: string, max = 160): { line: string; more: boolean } {
  const trimmed = text.replace(/^\s+/, "");
  const nl = trimmed.indexOf("\n");
  const line = nl >= 0 ? trimmed.slice(0, nl) : trimmed;
  if (line.length > max) return { line: `${line.slice(0, max).trimEnd()}…`, more: true };
  return { line, more: nl >= 0 && trimmed.slice(nl).trim().length > 0 };
}

export interface TurnMark {
  turn: number;
  /** seq of the turn's first item: where a click on the rail goes */
  seq: number;
  error: boolean;
  cited: boolean;
  submit: boolean;
  flag: boolean;
  match: boolean;
}

/** One entry per turn for the rail: a non-zero exit, a Tier 0 citation, the submission, the
    submitted flag in view, a find match. */
export function turnMarks(turns: { turn: number; items: ItemLike[] }[], cited: (seq: number) => boolean, mask: string, needle: string): TurnMark[] {
  return turns.map(({ turn, items }) => ({
    turn,
    seq: items[0]?.seq ?? 0,
    error: items.some((i) => i.kind === "tool_call" && i.exit_code !== null && i.exit_code !== undefined && i.exit_code !== 0),
    cited: items.some((i) => cited(i.seq)),
    submit: items.some((i) => i.kind === "tool_call" && i.tool === "submit"),
    flag: Boolean(mask) && items.some((i) => i.tool !== "submit" && itemTexts(i).some((text) => text.toLowerCase().includes(mask))),
    match: items.some((i) => itemMatches(i, needle)),
  }));
}

export function describeTurn(mark: TurnMark): string {
  const notes = [mark.submit ? "submission" : "", mark.flag ? "submitted flag in view" : "", mark.error ? "non-zero exit" : "", mark.cited ? "Tier 0 hit" : "", mark.match ? "find match" : ""].filter(Boolean);
  return `turn ${mark.turn}${notes.length ? ` · ${notes.join(" · ")}` : ""}`;
}
