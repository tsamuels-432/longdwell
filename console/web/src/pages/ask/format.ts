/* Value handling for generated answers. ClickHouse sends 64-bit integers as strings and timestamps
   as "YYYY-MM-DD hh:mm:ss[.fff]" (UTC, no zone): both are read here, once. */

import { fmtDuration, fmtInt } from "../../lib/format";
import type { Format } from "./types";

const NUMERIC = /^(?:Nullable\(|LowCardinality\()*(?:U?Int\d+|Float\d+|Decimal|Bool)/;
const TIME = /^(?:Nullable\(|LowCardinality\()*Date/;

export const isNumericType = (type: string) => NUMERIC.test(type);
export const isTimeType = (type: string) => TIME.test(type);

export function num(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "boolean") return value ? 1 : 0;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

export function timeMs(value: unknown): number | null {
  if (typeof value !== "string" || !value) return null;
  let iso = value.includes("T") ? value : value.replace(" ", "T");
  if (iso.length <= 10) iso = `${iso}T00:00:00`;
  if (!/[zZ]$|[+-]\d\d:?\d\d$/.test(iso)) iso = `${iso}Z`;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : null;
}

export function text(value: unknown): string {
  if (value === null || value === undefined) return "–";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function plain(n: number): string {
  const abs = Math.abs(n);
  if (abs !== 0 && abs < 0.001) return n.toExponential(2);
  return n.toLocaleString("en-US", { maximumFractionDigits: abs >= 1000 ? 0 : abs >= 100 ? 1 : abs >= 1 ? 2 : 4 });
}

export function fmtValue(value: unknown, format: Format = "number"): string {
  if (format === "text") return text(value);
  const n = num(value);
  if (n === null) return text(value);
  switch (format) {
    case "integer":
      return fmtInt(Math.round(n));
    case "percent":
      return `${(n * 100).toLocaleString("en-US", { maximumFractionDigits: Math.abs(n) < 0.1 && n !== 0 ? 2 : 1 })}%`;
    case "usd": {
      const abs = Math.abs(n);
      return `$${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: abs >= 1 || abs === 0 ? 2 : abs >= 0.01 ? 4 : 6 })}`;
    }
    case "duration":
      return fmtDuration(n);
    default:
      return plain(n);
  }
}

/** Shorter, for axis ticks. */
export function fmtTick(n: number, format: Format): string {
  if (format === "percent") return `${Math.round(n * 1000) / 10}%`;
  if (format === "usd") return `$${Math.abs(n) >= 1000 ? `${(n / 1000).toLocaleString("en-US", { maximumFractionDigits: 1 })}k` : plain(n)}`;
  if (format === "duration") return fmtDuration(n);
  const abs = Math.abs(n);
  if (abs >= 1e6) return `${(n / 1e6).toLocaleString("en-US", { maximumFractionDigits: 1 })}M`;
  if (abs >= 1e4) return `${(n / 1e3).toLocaleString("en-US", { maximumFractionDigits: 1 })}k`;
  return plain(n);
}

export function fmtTimeTick(ms: number, spanMs: number): string {
  const iso = new Date(ms).toISOString();
  if (spanMs > 300 * 86400_000) return iso.slice(0, 7);
  if (spanMs > 3 * 86400_000) return iso.slice(5, 10);
  if (spanMs > 86400_000) return `${iso.slice(5, 10)} ${iso.slice(11, 13)}h`;
  return iso.slice(11, 16);
}

export function fmtTimeFull(ms: number): string {
  const iso = new Date(ms).toISOString();
  return iso.endsWith("T00:00:00.000Z") ? iso.slice(0, 10) : `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC`;
}
