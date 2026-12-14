/* Formatting for data. Numbers are always tabular; times are always UTC ISO. */

const int = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export function fmtInt(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "–";
  const n = typeof value === "string" ? Number(value) : value;
  return Number.isFinite(n) ? int.format(n) : String(value);
}

export function fmtUsd(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "–";
  return `$${value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

/** Cost of a single run: small amounts need four decimals to be legible. */
export function fmtCost(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  return fmtUsd(value, value < 1 ? 4 : 2);
}

export function fmtPct(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "–";
  return `${(value * 100).toFixed(digits)}%`;
}

export function fmtCompact(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "–";
  const n = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(n)) return String(value);
  const abs = Math.abs(n);
  if (abs >= 1e9) return `${(n / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${(n / 1e6).toFixed(2)}M`;
  if (abs >= 1e4) return `${(n / 1e3).toFixed(1)}K`;
  return int.format(n);
}

export function fmtBytes(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "–";
  const n = Number(value);
  if (!Number.isFinite(n)) return "–";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KiB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MiB`;
  return `${(n / 1024 ** 3).toFixed(2)} GiB`;
}

/** Wall time. Rounds once, before splitting, so 119.6 s reads "2m 00s", never "1m 60s". */
export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "–";
  const pad = (n: number) => String(n).padStart(2, "0");
  if (Math.round(seconds * 1000) < 1000) return `${Math.round(seconds * 1000)} ms`;
  if (Math.round(seconds * 10) < 100) return `${(Math.round(seconds * 10) / 10).toFixed(1)} s`;
  const t = Math.round(seconds);
  if (t < 60) return `${t} s`;
  if (t < 3600) return `${Math.floor(t / 60)}m ${pad(t % 60)}s`;
  const minutes = Math.round(t / 60);
  return `${Math.floor(minutes / 60)}h ${pad(minutes % 60)}m`;
}

const OFFSET_RE = /[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?([+-])(\d{2}):?(\d{2})$/;

/** A timestamp with an explicit UTC offset (`…+01:00`) converted to UTC ISO; anything else is
    returned unchanged (API timestamps are UTC already, with a Z or naive). */
export function toUtcIso(iso: string): string {
  const m = OFFSET_RE.exec(iso);
  if (!m) return iso;
  const normalised = iso.replace(" ", "T").replace(/([+-]\d{2}):?(\d{2})$/, "$1:$2");
  const date = new Date(normalised);
  return Number.isNaN(date.getTime()) ? iso : date.toISOString();
}

/** `2026-10-26T12:41:40.388Z` -> `2026-10-26 12:41:40Z` (UTC, second precision). An offset
    timestamp is converted to UTC first, never shown with its wall-clock time and a Z. */
export function fmtTime(iso: string | null | undefined, precision: "minute" | "second" | "ms" = "second"): string {
  if (!iso) return "–";
  const utc = toUtcIso(iso);
  const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2})(\.\d+)?)?/.exec(utc);
  if (!m) return iso;
  const [, date, hm, sec = "00", frac = ""] = m;
  if (precision === "minute") return `${date} ${hm}Z`;
  if (precision === "ms") return `${date} ${hm}:${sec}${frac || ".000"}Z`;
  return `${date} ${hm}:${sec}Z`;
}

export function fmtClock(iso: string | null | undefined): string {
  if (!iso) return "–";
  const m = /T(\d{2}:\d{2}:\d{2})/.exec(toUtcIso(iso));
  return m ? (m[1] as string) : iso;
}

export function shortHash(value: string, head = 8): string {
  const clean = value.replace(/^sha256:/, "");
  return clean.length <= head + 4 ? clean : clean.slice(0, head);
}

export function fmtRate(k: number, n: number): string {
  return `${k}/${n}`;
}

export function titleCase(text: string): string {
  return text.replace(/_/g, " ");
}

export function csvCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  let text = typeof value === "object" ? JSON.stringify(value) : String(value);
  // A text cell a spreadsheet would read as a formula is neutralised with a leading quote (trace text
  // is agent-controlled). Numbers, and strings that are plain numbers (64-bit ids), are left alone.
  if (typeof value === "string" && /^[=+\-@\t\r]/.test(text) && !/^[+-]?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(text)) text = `'${text}`;
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

export function download(filename: string, mime: string, content: string): void {
  const url = URL.createObjectURL(new Blob([content], { type: mime }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
