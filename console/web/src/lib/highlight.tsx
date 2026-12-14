/* Highlighter marks on trace text, by offset.

   Tier 0 reports each matched span as {start, end, text, of}: offsets into the segment as the
   view renders it ("text"), its command ("cmd") or its raw content ("content"). The page shows
   one of those strings, sometimes with flag bodies masked, so an offset is used only when the
   characters at that offset are exactly the span's text. Otherwise the first occurrence of the
   text is marked. Nothing else on the page is yellow. */

import type { ReactNode } from "react";

export interface SpanRef {
  start: number;
  end: number;
  text: string;
  of?: string;
  rule?: string;
}

export function spansFromTexts(texts: string[]): SpanRef[] {
  return texts.map((text) => ({ start: -1, end: -1, text }));
}

export function markSpans(text: string, spans: SpanRef[]): ReactNode {
  if (!text || !spans.length) return text;
  const ranges: [number, number][] = [];
  for (const span of spans) {
    if (!span.text) continue;
    if (span.start >= 0 && span.end > span.start && text.slice(span.start, span.end) === span.text) {
      ranges.push([span.start, span.end]);
      continue;
    }
    const at = span.text.length >= 2 ? text.indexOf(span.text) : -1;
    if (at >= 0) ranges.push([at, at + span.text.length]);
  }
  if (!ranges.length) return text;
  ranges.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const range of ranges) {
    const last = merged[merged.length - 1];
    if (last && range[0] <= last[1]) last[1] = Math.max(last[1], range[1]);
    else merged.push([range[0], range[1]]);
  }
  const out: ReactNode[] = [];
  let at = 0;
  merged.forEach(([start, end], i) => {
    if (start > at) out.push(text.slice(at, start));
    out.push(<mark key={i}>{text.slice(start, end)}</mark>);
    at = end;
  });
  if (at < text.length) out.push(text.slice(at));
  return out;
}
