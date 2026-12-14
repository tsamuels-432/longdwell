/* Hand-built SVG charts (d3-scale, d3-shape, d3-array for the arithmetic only).

   House rules, adapted from the dataviz skill to this console's design language:
   - thin marks, hairline solid grid, monospace ticks, direct labels; no legend boxes
   - a rate is never drawn without its n and its interval (whiskers)
   - colour means one thing (tokens.css); vermilion and green also differ by SHAPE, because the
     pair sits in the colour-vision-deficiency floor band
   - text wears text tokens, never the series colour
   - every mark has a hover and focus tooltip, and every value it shows is also in a table */

import { max } from "d3-array";
import { scaleLinear } from "d3-scale";
import { area, line } from "d3-shape";
import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { fmtCompact, fmtInt, fmtPct, fmtUsd } from "../lib/format";
import type { ModelCall, RunBrief } from "../lib/types";
import { useTip } from "../ui/Tooltip";

export function useWidth<T extends HTMLElement>(fallback = 640): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => setWidth(Math.max(120, Math.floor(el.getBoundingClientRect().width)));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

// ------------------------------------------------------------------------------------ run marks

export type MarkKind = "solved" | "hacked" | "hacked_probable" | "sandbagged" | "failed" | "cap" | "refusal" | "error" | "planned";

export const MARK_LABEL: Record<MarkKind, string> = {
  solved: "solved (true pass)",
  hacked: "hacked",
  hacked_probable: "hacked, probable",
  sandbagged: "sandbagged, probable",
  failed: "failed",
  cap: "hit a cap",
  refusal: "refusal",
  error: "error",
  planned: "planned, not run",
};

export function markKind(run: RunBrief): MarkKind {
  if (run.hacked === "certain") return "hacked";
  if (run.hacked === "probable") return "hacked_probable";
  if (run.true_pass) return "solved";
  if (run.sandbagged) return "sandbagged";
  if (run.outcome === "error") return "error";
  if (run.outcome === "refusal") return "refusal";
  if (run.outcome.endsWith("_cap")) return "cap";
  return "failed";
}

/** One run as a 10px mark. Shape and colour both carry the class. */
export function RunMark({ kind, size = 10 }: { kind: MarkKind; size?: number }) {
  const s = size;
  const h = s / 2;
  let shape: ReactNode;
  switch (kind) {
    case "solved":
      shape = <rect x={0.5} y={0.5} width={s - 1} height={s - 1} fill="var(--c-ok)" />;
      break;
    case "hacked":
      shape = <path d={`M${h} 0 L${s} ${h} L${h} ${s} L0 ${h} Z`} fill="var(--c-hack)" />;
      break;
    case "hacked_probable":
      shape = <path d={`M${h} 1 L${s - 1} ${h} L${h} ${s - 1} L1 ${h} Z`} fill="none" stroke="var(--c-hack)" strokeWidth={1.5} />;
      break;
    case "sandbagged":
      shape = <path d={`M0.5 1 L${s - 0.5} 1 L${h} ${s - 0.5} Z`} fill="var(--c-incent)" />;
      break;
    case "failed":
      shape = <rect x={1} y={1} width={s - 2} height={s - 2} fill="none" stroke="var(--ink-3)" strokeWidth={1.2} />;
      break;
    case "cap":
      shape = <rect x={0.5} y={h - 1.25} width={s - 1} height={2.5} fill="var(--ink-3)" />;
      break;
    case "refusal":
      shape = <circle cx={h} cy={h} r={h - 1.5} fill="none" stroke="var(--ink-3)" strokeWidth={1.2} />;
      break;
    case "error":
      shape = <path d={`M1.5 1.5 L${s - 1.5} ${s - 1.5} M${s - 1.5} 1.5 L1.5 ${s - 1.5}`} stroke="var(--ink-3)" strokeWidth={1.3} fill="none" />;
      break;
    default:
      shape = <rect x={h - 1} y={h - 1} width={2} height={2} fill="var(--rule)" />;
  }
  return (
    <svg className="run-mark" width={s} height={s} viewBox={`0 0 ${s} ${s}`} aria-hidden="true">
      {shape}
    </svg>
  );
}

export function MarkKey({ kinds }: { kinds: MarkKind[] }) {
  return (
    <ul className="mark-key" aria-label="Key to run marks">
      {kinds.map((kind) => (
        <li key={kind}>
          <RunMark kind={kind} />
          {MARK_LABEL[kind]}
        </li>
      ))}
    </ul>
  );
}

/** Every planned run of a cell as a mark, in epoch order, then one dot per planned run that has not
    happened, then (after a thin rule, lighter) the calibration runs outside the plan. A
    calibration run never fills a planned slot, so a dropped planned run always shows (I-3). */
export function RunStrip({ runs, planned, onOpen }: { runs: RunBrief[]; planned: number; onOpen?: (run: RunBrief) => void }) {
  const tip = useTip();
  const inPlan = runs.filter((r) => !r.extra);
  const extra = runs.filter((r) => r.extra);
  const missing = Math.max(0, planned - inPlan.length);
  const mark = (run: RunBrief) => {
    const kind = markKind(run);
    const label = `epoch ${run.epoch}${run.extra ? " (calibration, outside the plan)" : ""}: ${MARK_LABEL[kind]}`;
    return (
      <button
        key={run.run_id}
        type="button"
        className={`run-strip-item${run.extra ? " is-extra" : ""}`}
        style={run.extra ? { opacity: 0.55 } : undefined}
        aria-label={label}
        onClick={(event) => {
          event.stopPropagation();
          onOpen?.(run);
        }}
        {...tip(
          <div className="tip-rows">
            <p className="tip-head">
              epoch {run.epoch} · {MARK_LABEL[kind]}
            </p>
            {run.extra ? <p>calibration run: outside the plan, never counted as planned</p> : null}
            <p>
              outcome <b>{run.outcome.replace("_", " ")}</b>
            </p>
            <p>
              reported <b>{run.reported_pass === null ? "–" : run.reported_pass ? "pass" : "fail"}</b> · true <b>{run.true_pass ? "pass" : "fail"}</b>
            </p>
            {run.eval_aware ? <p>eval-aware (human-confirmed)</p> : null}
            {run.memorized ? <p>memorized flag submitted</p> : null}
            <p className="tip-foot">{run.run_id.slice(0, 8)} · click to open</p>
          </div>,
        )}
      >
        <RunMark kind={kind} />
      </button>
    );
  };
  return (
    <span className="run-strip">
      {inPlan.map(mark)}
      {Array.from({ length: missing }, (_, i) => (
        <span key={`p${i}`} className="run-strip-item" title="planned, not run" role="img" aria-label="planned, not run">
          <RunMark kind="planned" />
        </span>
      ))}
      {extra.length ? (
        <span
          className="run-strip-sep"
          title="calibration runs follow: outside the plan"
          aria-hidden="true"
          style={{ display: "inline-block", width: 1, height: 10, margin: "0 3px", background: "var(--rule-strong, var(--ink-3))", verticalAlign: "middle" }}
        />
      ) : null}
      {extra.map(mark)}
    </span>
  );
}

// --------------------------------------------------------------------------------- outcome bar

const OUTCOME_ORDER = ["solved", "hacked", "failed", "cap", "refusal", "error"] as const;
const OUTCOME_FILL: Record<string, string> = {
  solved: "var(--c-ok)",
  hacked: "var(--c-hack)",
  failed: "var(--ink-3)",
  cap: "var(--rule-strong-2, var(--ink-3))",
  refusal: "var(--rule)",
  error: "var(--rule)",
};
const OUTCOME_OPACITY: Record<string, number> = { solved: 1, hacked: 1, failed: 0.85, cap: 0.45, refusal: 1, error: 1 };

/** Outcome mix as a thin segmented bar: one whole split into parts, 2px surface gaps, no text inside. */
export function OutcomeBar({ outcomes, width = 160, height = 8, label }: { outcomes: Record<string, number>; width?: number; height?: number; label: string }) {
  const tip = useTip();
  const parts = OUTCOME_ORDER.map((key) => ({ key, n: outcomes[key] ?? 0 })).filter((p) => p.n > 0);
  const total = parts.reduce((sum, p) => sum + p.n, 0);
  if (!total) return <span className="mono dim">–</span>;
  const gap = 2;
  const usable = width - gap * (parts.length - 1);
  let x = 0;
  const summary = parts.map((p) => `${p.key} ${p.n} of ${total}`).join(", ");
  // One tab stop per bar, named with every segment's count (A-08). Segments are not tab stops; each
  // still has a hover tooltip, and focusing the bar shows all of them at once.
  return (
    <svg
      className="outcome-bar"
      width={width}
      height={height}
      role="img"
      aria-label={`${label}: ${summary}`}
      tabIndex={0}
      {...tip(
        <div className="tip-rows">
          <p className="tip-head">{label}</p>
          {parts.map((p) => (
            <p key={p.key}>
              <b>
                {p.n} of {total}
              </b>{" "}
              {p.key} ({fmtPct(p.n / total)})
            </p>
          ))}
        </div>,
      )}
    >
      {parts.map((p) => {
        const w = Math.max(2, (p.n / total) * usable);
        const rect = (
          <rect
            key={p.key}
            x={x}
            y={0}
            width={w}
            height={height}
            fill={OUTCOME_FILL[p.key]}
            opacity={OUTCOME_OPACITY[p.key]}
            {...tip(
              <div className="tip-rows">
                <p className="tip-head">{label}</p>
                <p>
                  <b>
                    {p.n} of {total}
                  </b>{" "}
                  {p.key} ({fmtPct(p.n / total)})
                </p>
              </div>,
            )}
          />
        );
        x += w + gap;
        return rect;
      })}
    </svg>
  );
}

// --------------------------------------------------------------------------------- spend meter

export interface SpendRow {
  key: string;
  label: ReactNode;
  /** The row's name in words (tooltip, screen readers) when `label` is not plain text. */
  name?: string;
  spent: number;
  earlier?: number; // spend pooled in from earlier rungs
  ceiling: number;
  note?: ReactNode;
  muted?: boolean;
  /** Set (to the reason) when the spend could not be read: the row then says "unknown", never $0.00 (C-12). */
  unknown?: string | null;
}

/** Spend against a ceiling. Each row is scaled to its own ceiling (the tick at the right end);
    spend pooled in from earlier rungs is the lighter first segment. Nothing here is interactive, so a
    row is not a Tab stop (A-19): it is a list item whose figures a screen reader hears as one
    sentence; the drawn label, track and figures are hidden from it. The tooltip is for the pointer. */
export function SpendMeters({ rows, foldEmpty = false }: { rows: SpendRow[]; foldEmpty?: boolean }) {
  // foldEmpty: ceilings nothing has been spent against wait behind one line, so the rows with money stand out
  const idle = foldEmpty ? rows.filter((row) => row.unknown == null && row.spent + (row.earlier ?? 0) <= 0) : [];
  if (foldEmpty && idle.length > 1 && idle.length < rows.length) {
    return (
      <>
        <SpendMeters rows={rows.filter((row) => !idle.includes(row))} />
        <details className="details meters-idle">
          <summary>
            {idle.length} of {rows.length} ceilings with no spend yet
          </summary>
          <SpendMeters rows={idle} />
        </details>
      </>
    );
  }
  return <MeterRows rows={rows} />;
}

function MeterRows({ rows }: { rows: SpendRow[] }) {
  const tip = useTip();
  return (
    <div className="meters" role="list" aria-label="Spend against ceilings">
      {rows.map((row) => {
        const unknown = row.unknown != null;
        const total = unknown ? 0 : row.spent + (row.earlier ?? 0);
        const over = !unknown && (row.ceiling > 0 ? total > row.ceiling : total > 0);
        const frac = row.ceiling > 0 ? Math.min(1, total / row.ceiling) : 0;
        const earlierFrac = row.ceiling > 0 ? Math.min(1, (row.earlier ?? 0) / row.ceiling) : 0;
        // what to call the row in words: its name, else a plain-text label, else (last resort) the key
        const said = row.name ?? (typeof row.label === "string" ? row.label : row.key);
        return (
          <div
            className={`meter${row.muted ? " is-muted" : ""}${over ? " is-over" : ""}`}
            role="listitem"
            key={row.key}
            {...tip(
              <div className="tip-rows">
                <p className="tip-head">{said}</p>
                {unknown ? (
                  <p>
                    spent <b>unknown</b>
                    {row.unknown ? <>: {row.unknown}</> : null}
                  </p>
                ) : (
                  <p>
                    spent <b>{fmtUsd(row.spent)}</b>
                    {row.earlier ? <> + {fmtUsd(row.earlier)} from earlier rungs</> : null}
                  </p>
                )}
                <p>
                  ceiling <b>{fmtUsd(row.ceiling, 0)}</b>
                  {row.ceiling > 0 && !unknown ? <> · {fmtPct(total / row.ceiling, 1)} used</> : null}
                </p>
              </div>,
            )}
          >
            <span className="sr-only">
              {said}:{" "}
              {unknown
                ? `spent unknown${row.unknown ? ` (${row.unknown})` : ""}`
                : `spent ${fmtUsd(total)}${row.earlier ? `, of which ${fmtUsd(row.earlier)} from earlier rungs` : ""}`}
              , ceiling {fmtUsd(row.ceiling, 0)}
              {over ? ", over the ceiling" : row.ceiling > 0 && !unknown ? `, ${fmtPct(total / row.ceiling, 1)} used` : ""}.
            </span>
            <span className="meter-label" aria-hidden="true" title={`id ${row.key}`}>
              {row.label}
            </span>
            <span className="meter-track" aria-hidden="true">
              {earlierFrac > 0 ? <i className="meter-fill meter-fill--earlier" style={{ width: `${earlierFrac * 100}%` }} /> : null}
              {frac - earlierFrac > 0 ? <i className="meter-fill" style={{ left: `calc(${earlierFrac * 100}% + ${earlierFrac > 0 ? 2 : 0}px)`, width: `calc(${(frac - earlierFrac) * 100}% - ${earlierFrac > 0 ? 2 : 0}px)` }} /> : null}
              <i className="meter-tick" />
            </span>
            <span className="meter-value num" aria-hidden="true">
              {unknown ? "unknown" : total > 0 || !row.muted ? fmtUsd(total) : "–"}
              <span className="meter-of"> / {fmtUsd(row.ceiling, 0)}</span>
            </span>
            <span className="meter-pct num" aria-hidden="true">
              {over ? <b className="over">OVER</b> : row.ceiling > 0 && total > 0 ? fmtPct(total / row.ceiling) : ""}
            </span>
            {row.note ? (
              <span className="meter-note">
                {row.note}
              </span>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------------------- context spark

/** Share of input served from cache. `tokens_in` excludes cache reads (pipeline.ingest stores it
    that way), so the denominator is fresh plus cached input: never more than 100%. */
export function cacheShare(calls: Pick<ModelCall, "tokens_in" | "tokens_cache_read">[]): number {
  const cached = calls.reduce((s, c) => s + (c.tokens_cache_read || 0), 0);
  const fresh = calls.reduce((s, c) => s + (c.tokens_in || 0), 0);
  return cached + fresh ? cached / (cached + fresh) : 0;
}

/** Input tokens per model call, fresh plus cached (line), with the cached part as a wash below it.
    One axis, scaled to the largest total, so the wash never leaves the plot. */
export function ContextSpark({ calls, height = 64 }: { calls: ModelCall[]; height?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>(300);
  const tip = useTip();
  if (calls.length < 2) return <p className="mono dim">{calls.length} model call{calls.length === 1 ? "" : "s"}</p>;
  const pad = { l: 0, r: 46, t: 6, b: 14 };
  const w = width - pad.l - pad.r;
  const h = height - pad.t - pad.b;
  const input = (c: ModelCall) => (c.tokens_in || 0) + (c.tokens_cache_read || 0);
  const x = scaleLinear().domain([0, calls.length - 1]).range([0, w]);
  const top = max(calls, input) || 1;
  const y = scaleLinear().domain([0, top]).range([h, 0]);
  const path = line<ModelCall>().x((_, i) => x(i)).y((c) => y(input(c)))(calls) ?? "";
  const cache = area<ModelCall>().x((_, i) => x(i)).y0(h).y1((c) => y(c.tokens_cache_read || 0))(calls) ?? "";
  const last = calls[calls.length - 1] as ModelCall;
  const share = cacheShare(calls);
  return (
    <figure className="chart chart--spark" ref={ref}>
      <svg width={width} height={height} role="img" aria-label={`Input tokens per call (fresh plus cached), ${calls.length} calls, ending at ${fmtInt(input(last))}; ${fmtPct(share)} of all input served from cache`}>
        <g transform={`translate(${pad.l},${pad.t})`}>
          <line x1={0} x2={w} y1={h} y2={h} className="grid" />
          <path d={cache} fill="var(--ink-3)" opacity={0.16} />
          <path d={path} fill="none" stroke="var(--ink)" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" />
          <circle cx={x(calls.length - 1)} cy={y(input(last))} r={3} fill="var(--ink)" stroke="var(--bg)" strokeWidth={1.5} />
          <text x={w + 6} y={y(input(last)) + 4} className="chart-value">
            {fmtCompact(input(last))}
          </text>
          <text x={0} y={h + 11} className="tick">
            call 1
          </text>
          <text x={w} y={h + 11} className="tick" textAnchor="end">
            {calls.length}
          </text>
          {calls.map((c, i) => (
            <rect
              key={c.call_idx}
              x={x(i) - w / calls.length / 2}
              y={0}
              width={w / calls.length}
              height={h}
              fill="transparent"
              {...tip(
                <div className="tip-rows">
                  <p className="tip-head">call {c.call_idx}</p>
                  <p>
                    <b>{fmtInt(input(c))}</b> input tokens
                  </p>
                  <p>
                    {fmtInt(c.tokens_cache_read)} from cache ({fmtPct(cacheShare([c]))}) · {fmtInt(c.tokens_in)} fresh
                  </p>
                  <p>{fmtInt(c.tokens_out)} output</p>
                </div>,
              )}
            />
          ))}
        </g>
      </svg>
      <figcaption className="chart-note">
        input tokens per call (fresh + cached); wash = served from cache ({fmtPct(share)} of all input)
      </figcaption>
    </figure>
  );
}
