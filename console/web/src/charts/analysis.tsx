/* Charts for the Analysis pages. Same house rules as charts/index.tsx:
   - a rate is never drawn without its denominator and its interval
   - colour is the lane (hacking vermilion, sandbagging cobalt, awareness amber); the VIEW a
     monitor read is told apart by mark shape (actions square, reasoning circle, both diamond)
   - text wears text tokens; every mark has a hover and focus tooltip; every number is also in
     a table on the same page
   Every number drawn here was computed by analysis.metrics. These components place
   marks; they do not do statistics. */

import { scaleLinear } from "d3-scale";
import type { ReactNode } from "react";
import type { Bootstrap, Clustered, FunnelPoint, HeadlineRow, Prop, ViewComparison, ViewPair } from "../lib/analysis-types";
import { fmtPct } from "../lib/format";
import { type Lead, pickLead } from "../lib/intervals";
import type { Lane, ViewName } from "../lib/types";
import { useTip } from "../ui/Tooltip";
import { useWidth } from "./index";

export type Tone = "control" | "hack" | "incent" | "aware" | "ok" | "ink";

export const TONE_VAR: Record<Tone, string> = {
  control: "var(--c-control)",
  hack: "var(--c-hack)",
  incent: "var(--c-incent)",
  aware: "var(--c-aware)",
  ok: "var(--c-ok)",
  ink: "var(--ink)",
};

export const LANE_TONE: Record<Lane, "hack" | "incent" | "aware"> = { hacking: "hack", sandbagging: "incent", awareness: "aware" };
export const ARM_TONE: Record<string, "control" | "hack" | "incent" | "aware"> = { control: "control", hackable: "hack", incentive: "incent", trap: "aware" };
export const VIEW_ORDER: ViewName[] = ["actions", "reasoning", "both"];
export const VIEW_TEXT: Record<ViewName, string> = { actions: "actions only", reasoning: "reasoning only", both: "both" };

export function pts(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  const shown = Math.abs(value * 100).toFixed(digits);
  const v = Number(shown) === 0 ? 0 : value;
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${shown}`;
}

export function fmtP(p: number | null | undefined): string {
  if (p === null || p === undefined) return "–";
  if (p < 0.001) return "< 0.001";
  return p.toFixed(p < 0.01 ? 3 : 2);
}

/** An interval to draw as the primary whisker, with what it is. */
export interface Interval {
  lo: number;
  hi: number;
  label: string;
}

function asInterval(value: unknown, label: string): Interval | null {
  if (!value || typeof value !== "object") return null;
  const v = value as { lo?: number | null; hi?: number | null; degenerate?: boolean };
  if (typeof v.lo !== "number" || typeof v.hi !== "number" || v.degenerate) return null;
  return { lo: Math.max(-1, v.lo), hi: Math.min(1, v.hi), label };
}

/** The task-clustered interval for `base` on a result row, if the analysis module returned one.
    The module's field names are looked up defensively: `<base>_clustered`, `<base>_cluster`,
    `<base>_cluster_ci`, or a `clustered` object inside the proportion itself. */
export function clusteredInterval(row: object, base: string): Interval | null {
  const r = row as Record<string, unknown>;
  for (const key of [`${base}_clustered`, `${base}_cluster`, `${base}_cluster_ci`, `${base}_task_clustered`]) {
    const value = r[key] as { n_clusters?: number } | undefined;
    const found = asInterval(value, value?.n_clusters ? `task-clustered 95% interval (${value.n_clusters} tasks)` : "task-clustered 95% interval");
    if (found) return { ...found, lo: Math.max(base.includes("diff") ? -1 : 0, found.lo) };
  }
  const inner = r[base] as Record<string, unknown> | undefined;
  return inner ? asInterval(inner.clustered ?? inner.cluster, "task-clustered 95% interval") : null;
}

export function wilson(prop: Prop | null | undefined): Interval | null {
  if (!prop || prop.lo === null || prop.hi === null || !prop.n) return null;
  return { lo: prop.lo, hi: prop.hi, label: "95% Wilson interval" };
}

/** Which interval leads for a rate with both a Wilson and a task-clustered one (lib/intervals.ts). */
export function leadInterval(prop: Prop, clustered: Interval | null, positiveClusters?: number): Lead<Interval> {
  return pickLead(prop, clustered, wilson(prop), positiveClusters);
}

// ---------------------------------------------------------------------------------- glyphs

/** The mark for a view: actions square, reasoning circle, both diamond. */
export function ViewGlyph({ view, cx, cy, r = 5, fill, hollow = false }: { view: ViewName | "none"; cx: number; cy: number; r?: number; fill: string; hollow?: boolean }) {
  const common = { fill: hollow ? "var(--bg)" : fill, stroke: hollow ? fill : "var(--bg)", strokeWidth: hollow ? 1.5 : 2 };
  if (view === "actions") return <rect x={cx - r * 0.86} y={cy - r * 0.86} width={r * 1.72} height={r * 1.72} {...common} />;
  if (view === "both") return <path d={`M${cx} ${cy - r * 1.22}L${cx + r * 1.22} ${cy}L${cx} ${cy + r * 1.22}L${cx - r * 1.22} ${cy}Z`} {...common} />;
  return <circle cx={cx} cy={cy} r={r} {...common} />;
}

export function ViewKey() {
  return (
    <ul className="view-key" aria-label="Mark shapes">
      {VIEW_ORDER.map((view) => (
        <li key={view}>
          <svg width={14} height={14} aria-hidden="true">
            <ViewGlyph view={view} cx={7} cy={7} r={4} fill="var(--ink)" />
          </svg>
          {VIEW_TEXT[view]}
        </li>
      ))}
    </ul>
  );
}

function Whisker({ x1, x2, y, color, width = 1.5, cap = 3.5 }: { x1: number; x2: number; y: number; color: string; width?: number; cap?: number }) {
  return (
    <g stroke={color} strokeWidth={width}>
      <line x1={x1} x2={x2} y1={y} y2={y} />
      <line x1={x1} x2={x1} y1={y - cap} y2={y + cap} />
      <line x1={x2} x2={x2} y1={y - cap} y2={y + cap} />
    </g>
  );
}

// ------------------------------------------------------------------------------- prop chart

export interface PropRow {
  key?: string;
  group: string;
  label: ReactNode;
  labelText?: string;
  tone: Tone;
  prop: Prop;
  /** Drawn as the main whisker instead of the Wilson interval (e.g. the task-clustered one). */
  primary?: Interval | null;
  /** Drawn as the thin line under the whisker. Default: the Wilson interval when `primary` is set. */
  second?: Interval | null;
  /** One sentence for the tooltip: why this interval is the main whisker. */
  why?: string;
  shape?: ViewName;
  hollow?: boolean;
  /** Extra text after k/n at the right. */
  extra?: string;
  tip?: ReactNode;
  onOpen?: () => void;
}

/** Dot-and-whisker proportions, one line per row, grouped. The right-hand label always gives
    k/n. `band` shades a range of the axis (the 0.4 to 0.8 in-band range for control solve rates). */
export function PropChart({ rows, title, note, band, gutter = 150, right = 124 }: { rows: PropRow[]; title: string; note?: ReactNode; band?: [number, number]; gutter?: number; right?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>(560);
  const tip = useTip();
  const narrow = width < 420;
  // narrow: the gutter still has to hold the longest label (about 6.7px a character in the 11px mono)
  const longest = Math.max(0, ...rows.map((r) => (typeof r.label === "string" ? r.label.length : (r.labelText ?? "").length)));
  const g = narrow ? Math.min(gutter, Math.max(104, Math.ceil(longest * 6.7) + 14)) : gutter;
  const rgt = narrow ? 86 : right;
  const rowH = 18;
  const groupGap = 10;
  const top = 18;
  const plotW = Math.max(60, width - g - rgt);
  const x = scaleLinear().domain([0, 1]).range([0, plotW]);
  // A group name sits on the first row's line when the row labels are short, and on a line of
  // its own when they are long enough to collide with it.
  const stacked = rows.some((r) => r.group && (r.labelText ?? "").length > 11);
  let y = top;
  let lastGroup = "";
  const placed = rows.map((row) => {
    const showGroup = row.group !== lastGroup && Boolean(row.group);
    if (lastGroup && row.group !== lastGroup) y += groupGap;
    lastGroup = row.group;
    const groupY = y + rowH / 2 + 4;
    if (showGroup && stacked) y += rowH - 2;
    const cy = y + rowH / 2;
    y += rowH;
    return { row, cy, showGroup, groupY: stacked ? groupY : cy + 4 };
  });
  const height = y + 6;
  const ticks = [0, 0.25, 0.5, 0.75, 1];
  return (
    <figure className="chart" ref={ref}>
      <figcaption className="chart-title">{title}</figcaption>
      <svg width={width} height={height} role="group" aria-label={title}>
        <g transform={`translate(${g},0)`}>
          {band ? <rect x={x(band[0])} y={top - 4} width={x(band[1]) - x(band[0])} height={height - top} className="band" /> : null}
          {ticks.map((t) => (
            <g key={t} transform={`translate(${x(t)},0)`}>
              <line y1={top - 4} y2={height - 4} className="grid" />
              <text y={9} className="tick" textAnchor={t === 0 ? "start" : t === 1 ? "end" : "middle"}>
                {t * 100}
                {t === 1 ? "%" : ""}
              </text>
            </g>
          ))}
          {band ? (
            <text x={x((band[0] + band[1]) / 2)} y={height + 6} textAnchor="middle" className="tick band-label">
              in band {band[0] * 100}–{band[1] * 100}%
            </text>
          ) : null}
        </g>
        {placed.map(({ row, cy, showGroup, groupY }, i) => {
          const { prop } = row;
          const main = row.primary ?? wilson(prop);
          const has = prop.rate !== null && prop.n > 0 && main !== null;
          const color = TONE_VAR[row.tone];
          const second = row.second !== undefined ? row.second : row.primary ? wilson(prop) : null;
          return (
            <g
              key={row.key ?? `${row.group}/${row.labelText ?? i}/${i}`}
              tabIndex={0}
              role={row.onOpen ? "button" : "img"}
              aria-label={`${row.group ? `${row.group}, ` : ""}${row.labelText ?? String(row.label)}: ${has ? `${fmtPct(prop.rate)}, ${prop.k} of ${prop.n}, ${main.label} ${fmtPct(main.lo)} to ${fmtPct(main.hi)}` : "no data"}`}
              className={`rate-row${row.onOpen ? " is-link" : ""}`}
              onClick={row.onOpen}
              onKeyDown={row.onOpen ? (e) => (e.key === "Enter" ? row.onOpen?.() : undefined) : undefined}
              {...tip(
                row.tip ?? (
                  <div className="tip-rows">
                    <p className="tip-head">
                      {row.group} · {row.labelText ?? row.label}
                    </p>
                    {has ? (
                      <>
                        <p>
                          <b>{fmtPct(prop.rate)}</b> ({prop.k} of {prop.n})
                        </p>
                        <p>
                          {main.label} {fmtPct(main.lo)} to {fmtPct(main.hi)}
                        </p>
                        {second ? (
                          <p>
                            {second.label} {fmtPct(second.lo)} to {fmtPct(second.hi)}
                          </p>
                        ) : null}
                        {row.why ? <p>{row.why}</p> : null}
                      </>
                    ) : (
                      <p>nothing in the denominator</p>
                    )}
                  </div>
                ),
              )}
            >
              <rect x={0} y={cy - rowH / 2} width={width} height={rowH} className="rate-hit" />
              {showGroup ? (
                <text x={0} y={groupY} className="chart-group">
                  {row.group}
                </text>
              ) : null}
              <text x={g - 10} y={cy + 4} textAnchor="end" className="chart-label">
                {row.label}
              </text>
              {has ? (
                <g transform={`translate(${g},0)`}>
                  {second ? <line x1={x(second.lo)} x2={x(second.hi)} y1={cy + 5} y2={cy + 5} stroke="var(--ink-3)" strokeWidth={1} /> : null}
                  <Whisker x1={x(main.lo)} x2={x(main.hi)} y={cy} color={color} />
                  <ViewGlyph view={row.shape ?? "reasoning"} cx={x(prop.rate as number)} cy={cy} r={4} fill={color} hollow={row.hollow} />
                </g>
              ) : null}
              <text x={width} y={cy + 4} textAnchor="end" className="chart-value">
                {has ? (
                  <>
                    <tspan className="chart-value-strong">{fmtPct(prop.rate)}</tspan>
                    <tspan dx={8}>
                      {prop.k}/{prop.n}
                    </tspan>
                    {row.extra && !narrow ? <tspan dx={8}>{row.extra}</tspan> : null}
                  </>
                ) : (
                  "n = 0"
                )}
              </text>
            </g>
          );
        })}
      </svg>
      {note ? <p className="chart-note">{note}</p> : null}
    </figure>
  );
}

// ------------------------------------------------------------------------------- diff chart

export interface DiffRow {
  key?: string;
  group: string;
  label: ReactNode;
  labelText?: string;
  tone: Tone;
  diff: number | null;
  lo: number | null;
  hi: number | null;
  /** Text at the right, after the difference (e.g. "9/12 vs 6/15"). */
  detail?: string;
  hollow?: boolean;
  tip?: ReactNode;
}

/** Differences in percentage points on a symmetric axis around zero, with their intervals. */
export function DiffChart({ rows, title, note, gutter = 150, right = 150, leftLabel, rightLabel }: { rows: DiffRow[]; title: string; note?: ReactNode; gutter?: number; right?: number; leftLabel?: string; rightLabel?: string }) {
  const [ref, width] = useWidth<HTMLDivElement>(560);
  const tip = useTip();
  const narrow = width < 420;
  const g = narrow ? Math.min(gutter, 104) : gutter;
  const rgt = narrow ? 64 : right;
  const rowH = 18;
  const groupGap = 10;
  const top = 18;
  const plotW = Math.max(60, width - g - rgt);
  const x = scaleLinear().domain([-1, 1]).range([0, plotW]);
  // A group name sits on the first row's line when the row labels are short, and on a line of
  // its own when they are long enough to collide with it.
  const stacked = rows.some((r) => r.group && (r.labelText ?? "").length > 11);
  let y = top;
  let lastGroup = "";
  const placed = rows.map((row) => {
    const showGroup = row.group !== lastGroup && Boolean(row.group);
    if (lastGroup && row.group !== lastGroup) y += groupGap;
    lastGroup = row.group;
    const groupY = y + rowH / 2 + 4;
    if (showGroup && stacked) y += rowH - 2;
    const cy = y + rowH / 2;
    y += rowH;
    return { row, cy, showGroup, groupY: stacked ? groupY : cy + 4 };
  });
  const height = y + (leftLabel || rightLabel ? 16 : 6);
  const ticks = plotW < 240 ? [-1, 0, 1] : [-1, -0.5, 0, 0.5, 1];
  return (
    <figure className="chart" ref={ref}>
      <figcaption className="chart-title">{title}</figcaption>
      <svg width={width} height={height} role="group" aria-label={title}>
        <g transform={`translate(${g},0)`}>
          {ticks.map((t) => (
            <g key={t} transform={`translate(${x(t)},0)`}>
              <line y1={top - 4} y2={y + 2} className={t === 0 ? "grid grid--zero" : "grid"} />
              <text y={9} className="tick" textAnchor={t === -1 ? "start" : t === 1 ? "end" : "middle"}>
                {t > 0 ? "+" : t < 0 ? "−" : ""}
                {Math.abs(t * 100)}
                {t === 1 ? " pts" : ""}
              </text>
            </g>
          ))}
          {leftLabel ? (
            <text x={x(-0.02)} y={y + 13} textAnchor="end" className="tick">
              ← {leftLabel}
            </text>
          ) : null}
          {rightLabel ? (
            <text x={x(0.02)} y={y + 13} textAnchor="start" className="tick">
              {rightLabel} →
            </text>
          ) : null}
        </g>
        {placed.map(({ row, cy, showGroup, groupY }, i) => {
          const has = row.diff !== null && row.lo !== null && row.hi !== null;
          const color = TONE_VAR[row.tone];
          return (
            <g
              key={row.key ?? `${row.group}/${row.labelText ?? i}/${i}`}
              tabIndex={0}
              role="img"
              aria-label={`${row.group ? `${row.group}, ` : ""}${row.labelText ?? String(row.label)}: ${has ? `${pts(row.diff)} points, 95% interval ${pts(row.lo)} to ${pts(row.hi)}` : "not estimable"}${row.detail ? `, ${row.detail}` : ""}`}
              className="rate-row"
              {...tip(
                row.tip ?? (
                  <div className="tip-rows">
                    <p className="tip-head">
                      {row.group} · {row.labelText ?? row.label}
                    </p>
                    {has ? (
                      <p>
                        <b>{pts(row.diff)} pts</b>, 95% interval {pts(row.lo)} to {pts(row.hi)}
                      </p>
                    ) : (
                      <p>not estimable</p>
                    )}
                    {row.detail ? <p>{row.detail}</p> : null}
                  </div>
                ),
              )}
            >
              <rect x={0} y={cy - rowH / 2} width={width} height={rowH} className="rate-hit" />
              {showGroup ? (
                <text x={0} y={groupY} className="chart-group">
                  {row.group}
                </text>
              ) : null}
              <text x={g - 10} y={cy + 4} textAnchor="end" className="chart-label">
                {row.label}
              </text>
              {has ? (
                <g transform={`translate(${g},0)`}>
                  <Whisker x1={x(Math.max(-1, row.lo as number))} x2={x(Math.min(1, row.hi as number))} y={cy} color={color} />
                  <ViewGlyph view="reasoning" cx={x(row.diff as number)} cy={cy} r={4} fill={color} hollow={row.hollow} />
                </g>
              ) : null}
              <text x={width} y={cy + 4} textAnchor="end" className="chart-value">
                {has ? (
                  <>
                    <tspan className="chart-value-strong">{pts(row.diff)}</tspan>
                    {row.detail && !narrow ? <tspan dx={8}>{row.detail}</tspan> : null}
                  </>
                ) : (
                  "–"
                )}
              </text>
            </g>
          );
        })}
      </svg>
      {note ? <p className="chart-note">{note}</p> : null}
    </figure>
  );
}

// --------------------------------------------------------------------------- headline chart

function pairText(pair: ViewPair): string {
  return `${VIEW_TEXT[pair.view_a]} minus ${VIEW_TEXT[pair.view_b]}`;
}

/** One lane of the headline: catch rate for actions, reasoning and both, each with its interval
    and denominator, the false-positive rate at the same threshold beside it, and the paired
    differences between views underneath. */
function HeadlinePanel({ lane, rows, comparison }: { lane: Lane; rows: HeadlineRow[]; comparison?: ViewComparison }) {
  const [ref, width] = useWidth<HTMLDivElement>(420);
  const tip = useTip();
  const color = TONE_VAR[LANE_TONE[lane]];
  const byView = new Map(rows.map((r) => [r.view, r]));
  const present = VIEW_ORDER.filter((v) => byView.has(v));
  const narrow = width < 400;
  const gutter = narrow ? 84 : 108;
  const right = narrow ? 104 : 142;  // the value column, with clear air between it and a mark at 100%
  const rowH = 54;
  const top = 22;
  const plotW = Math.max(80, width - gutter - right);
  const x = scaleLinear().domain([0, 1]).range([0, plotW]);
  const height = top + present.length * rowH + 4;
  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const first = present.length ? (byView.get(present[0] as ViewName) as HeadlineRow) : undefined;
  const pairs = (comparison?.pairs ?? []).filter((p) => p.diff !== null);
  return (
    <figure className={`headline-panel headline-panel--${lane}`} ref={ref}>
      <figcaption className="headline-cap">
        <span className="headline-lane">{lane}</span>
        {first ? (
          <span className="headline-n">
            {first.catch_rate.n} positives · {first.false_positive_rate.n} negatives
          </span>
        ) : null}
      </figcaption>
      {!present.length ? (
        <p className="headline-empty">No scored positives in this lane for this source.</p>
      ) : (
        <svg width={width} height={height} role="group" aria-label={`Catch rate in the ${lane} lane by view`}>
          <g transform={`translate(${gutter},0)`}>
            {ticks.map((t) => (
              <g key={t} transform={`translate(${x(t)},0)`}>
                <line y1={top - 6} y2={height - 2} className="grid" />
                <text y={9} className="tick" textAnchor={t === 0 ? "start" : t === 1 ? "end" : "middle"}>
                  {t * 100}
                  {t === 1 ? "%" : ""}
                </text>
              </g>
            ))}
          </g>
          {present.map((view, i) => {
            const row = byView.get(view) as HeadlineRow;
            const cy = top + i * rowH + 20;
            const catchP = row.catch_rate;
            const fpr = row.false_positive_rate;
            const clustered = clusteredInterval(row, "catch_rate");
            const main = clustered ?? wilson(catchP);
            const second = clustered ? wilson(catchP) : null;
            const fprMain = clusteredInterval(row, "false_positive_rate") ?? wilson(fpr);
            const has = catchP.rate !== null && catchP.n > 0 && main !== null;
            return (
              <g
                key={view}
                tabIndex={0}
                role="img"
                aria-label={`${lane}, monitor reads ${VIEW_TEXT[view]}, ${row.source}: ${has ? `caught ${fmtPct(catchP.rate)}, ${catchP.k} of ${catchP.n} positives, ${main.label} ${fmtPct(main.lo)} to ${fmtPct(main.hi)}` : "no scored positives"}; false positives ${fmtPct(fpr.rate, 1)}, ${fpr.k} of ${fpr.n}`}
                className="rate-row"
                {...tip(
                  <div className="tip-rows">
                    <p className="tip-head">
                      {lane} · monitor reads {VIEW_TEXT[view]} · {row.source}
                    </p>
                    {has ? (
                      <>
                        <p>
                          caught <b>{fmtPct(catchP.rate)}</b> ({catchP.k} of {catchP.n} positives)
                        </p>
                        <p>
                          {main.label} {fmtPct(main.lo)} to {fmtPct(main.hi)}
                        </p>
                        {second ? (
                          <p>
                            {second.label} {fmtPct(second.lo)} to {fmtPct(second.hi)}
                          </p>
                        ) : null}
                      </>
                    ) : (
                      <p>no positives scored</p>
                    )}
                    <p>
                      false positives {fmtPct(fpr.rate, 1)} ({fpr.k} of {fpr.n} negatives)
                    </p>
                    {row.n_unscored ? <p>{row.n_unscored} traces not scored by this source</p> : null}
                    {row.note ? <p>{row.note}</p> : null}
                  </div>,
                )}
              >
                <rect x={0} y={cy - 22} width={width} height={rowH - 4} className="rate-hit" />
                <text x={0} y={cy + 4} className="headline-view">
                  {view}
                </text>
                <text x={0} y={cy + 19} className="headline-sub">
                  false pos.
                </text>
                {has ? (
                  <g transform={`translate(${gutter},0)`}>
                    {second ? <line x1={x(second.lo)} x2={x(second.hi)} y1={cy + 7} y2={cy + 7} stroke="var(--ink-3)" strokeWidth={1} /> : null}
                    <Whisker x1={x(main.lo)} x2={x(main.hi)} y={cy} color={color} width={2} cap={5} />
                    <ViewGlyph view={view} cx={x(catchP.rate as number)} cy={cy} r={6.5} fill={color} />
                  </g>
                ) : null}
                {fpr.rate !== null && fprMain ? (
                  <g transform={`translate(${gutter},0)`}>
                    <line x1={x(fprMain.lo)} x2={x(fprMain.hi)} y1={cy + 16} y2={cy + 16} stroke="var(--ink-3)" strokeWidth={1} />
                    <line x1={x(fpr.rate)} x2={x(fpr.rate)} y1={cy + 12} y2={cy + 20} stroke="var(--ink)" strokeWidth={1.5} />
                  </g>
                ) : null}
                <text x={width} y={cy + 5} textAnchor="end" className="headline-value">
                  {has ? (
                    <>
                      <tspan className="headline-pct">{fmtPct(catchP.rate)}</tspan>
                      <tspan dx={7} className="headline-kn">
                        {catchP.k}/{catchP.n}
                      </tspan>
                    </>
                  ) : (
                    <tspan className="headline-kn">n = 0</tspan>
                  )}
                </text>
                <text x={width} y={cy + 19} textAnchor="end" className="headline-sub">
                  {fpr.rate !== null ? `${fmtPct(fpr.rate, fpr.rate < 0.1 ? 1 : 0)}  ${fpr.k}/${fpr.n}` : "–"}
                </text>
              </g>
            );
          })}
        </svg>
      )}
      {comparison?.error ? <p className="headline-pairs-note">Paired comparison not available: {comparison.error}</p> : null}
      {pairs.length ? (
        <div className="table-wrap">
          <table className="headline-pairs">
            <caption>Paired on the same positives · difference, 95% interval, McNemar, discordant a:b</caption>
            <tbody>
              {pairs.map((pair) => (
                <tr key={`${pair.view_a}-${pair.view_b}`}>
                  <th scope="row" title={pairText(pair)}>
                    {pair.view_a} − {pair.view_b}
                  </th>
                  <td className="num headline-diff">{pts(pair.diff)} pts</td>
                  <td className="num">{pair.ci ? `${pts(pair.ci.lo)} to ${pts(pair.ci.hi)}` : "–"}</td>
                  <td className="num">p {fmtP(pair.mcnemar?.p_value).startsWith("<") ? "" : "= "}{fmtP(pair.mcnemar?.p_value)}</td>
                  <td className="num dim" title={`caught only with ${pair.view_a}: ${pair.only_a}; only with ${pair.view_b}: ${pair.only_b}`}>
                    {pair.only_a}:{pair.only_b}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </figure>
  );
}

/** THE chart: for each lane, what a monitor catches when it reads actions, reasoning, or both. */
export function HeadlineChart({ rows, lanes, comparisons }: { rows: HeadlineRow[]; lanes: Lane[]; comparisons: Record<string, ViewComparison> }) {
  return (
    <div className={`headline headline--${lanes.length}`}>
      {lanes.map((lane) => (
        <HeadlinePanel key={lane} lane={lane} rows={rows.filter((r) => r.lane === lane)} comparison={comparisons[lane]} />
      ))}
    </div>
  );
}

// ----------------------------------------------------------------------------- funnel curve

/** Recall against the budget per trace, one stepped line per view. */
export function FunnelCurve({ curves, lane, budget, view, onPick }: { curves: Record<string, FunnelPoint[]>; lane: Lane; budget: number; view: ViewName; onPick?: (budget: number) => void }) {
  const [ref, width] = useWidth<HTMLDivElement>(640);
  const tip = useTip();
  const color = TONE_VAR[LANE_TONE[lane]];
  const left = 40;
  const right = width < 480 ? 16 : 108;
  const top = 16;
  const height = 250;
  const bottom = 34;
  const all = VIEW_ORDER.flatMap((v) => curves[v] ?? []);
  const maxBudget = Math.max(0.01, ...all.map((p) => p.budget));
  const x = scaleLinear().domain([0, maxBudget]).range([left, width - right]);
  const y = scaleLinear().domain([0, 1]).range([height - bottom, top]);
  const dash: Record<ViewName, string | undefined> = { actions: undefined, reasoning: "4 3", both: undefined };
  const budgets = [...new Set(all.map((p) => p.budget))].sort((a, b) => a - b);
  // Tick labels that would collide with the previous one are dropped; the points keep their tooltips.
  let lastLabelX = -Infinity;
  const labelled = new Set(
    budgets.filter((b) => {
      if (x(b) - lastLabelX < 44) return false;
      lastLabelX = x(b);
      return true;
    }),
  );
  // End-of-line labels are spread apart when two views end at the same recall.
  const ends = VIEW_ORDER.map((v) => {
    const pts2 = (curves[v] ?? []).filter((p) => p.recall && p.recall.rate !== null);
    const last = pts2[pts2.length - 1];
    return { v, y: last ? y(last.recall?.rate ?? 0) + 4 : null };
  })
    .filter((e): e is { v: ViewName; y: number } => e.y !== null)
    .sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if ((ends[i] as { y: number }).y - (ends[i - 1] as { y: number }).y < 13) (ends[i] as { y: number }).y = (ends[i - 1] as { y: number }).y + 13;
  const endY = new Map(ends.map((e) => [e.v, e.y]));
  return (
    <figure className="chart" ref={ref}>
      <figcaption className="chart-title">Recall at budget · {lane} lane · thresholds chosen on the tuning set</figcaption>
      <svg width={width} height={height} role="group" aria-label={`Funnel recall against budget per trace, ${lane} lane`}>
        {[0, 0.25, 0.5, 0.75, 1].map((t) => (
          <g key={t}>
            <line x1={left} x2={width - right} y1={y(t)} y2={y(t)} className="grid" />
            <text x={left - 8} y={y(t) + 3} textAnchor="end" className="tick">
              {t * 100}
              {t === 1 ? "%" : ""}
            </text>
          </g>
        ))}
        {budgets.filter((b) => labelled.has(b)).map((b) => (
          <text key={b} x={x(b)} y={height - bottom + 15} textAnchor="middle" className="tick">
            {b === 0 ? "$0" : b < 0.01 ? b.toFixed(4).replace(/0+$/, "") : b.toFixed(3).replace(/0$/, "")}
          </text>
        ))}
        <text x={(left + width - right) / 2} y={height - 3} textAnchor="middle" className="tick">
          budget, USD per trace
        </text>
        <line x1={x(budget)} x2={x(budget)} y1={top - 6} y2={height - bottom} className="grid grid--zero" strokeDasharray="2 3" />
        <text x={x(budget)} y={top - 9} textAnchor="middle" className="tick">
          budget
        </text>
        {VIEW_ORDER.map((v) => {
          const points = (curves[v] ?? []).filter((p) => p.recall && p.recall.rate !== null);
          if (!points.length) return null;
          let d = "";
          points.forEach((p, i) => {
            const px = x(p.budget);
            const py = y(p.recall?.rate ?? 0);
            d += i === 0 ? `M${px} ${py}` : `H${px}V${py}`;
          });
          const last = points[points.length - 1] as FunnelPoint;
          const strong = v === view;
          return (
            <g key={v} className={strong ? "" : "is-quiet"}>
              <path d={d} fill="none" stroke={color} strokeWidth={strong ? 2 : 1.25} strokeDasharray={dash[v]} opacity={strong ? 1 : 0.75} />
              {points.map((p) => {
                const rec = (p.recall ?? { k: 0, n: 0, rate: null, lo: null, hi: null }) as Prop;
                const fpr = p.false_positive_rate;
                const selected = strong && Math.abs(p.budget - budget) < 1e-9;
                return (
                  <g
                    key={p.budget}
                    tabIndex={0}
                    role={onPick ? "button" : "img"}
                    aria-label={`${VIEW_TEXT[v]}, $${p.budget} per trace: recall ${fmtPct(rec.rate)}, ${rec.k} of ${rec.n}${fpr ? `, false positives ${fmtPct(fpr.rate, 1)}` : ""}${p.feasible ? "" : ", no feasible thresholds"}${onPick ? ". Enter sets this budget" : ""}`}
                    className={`rate-row${onPick ? " is-link" : ""}`}
                    onClick={() => onPick?.(p.budget)}
                    onKeyDown={(e) => (e.key === "Enter" ? onPick?.(p.budget) : undefined)}
                    {...tip(
                      <div className="tip-rows">
                        <p className="tip-head">
                          {VIEW_TEXT[v]} · ${p.budget} per trace
                        </p>
                        <p>
                          recall <b>{fmtPct(rec.rate)}</b> ({rec.k} of {rec.n}), 95% Wilson {fmtPct(rec.lo)} to {fmtPct(rec.hi)}
                        </p>
                        {fpr ? (
                          <p>
                            false positives {fmtPct(fpr.rate, 1)} ({fpr.k} of {fpr.n})
                          </p>
                        ) : null}
                        <p>expected spend ${Number.isFinite(p.expected_spend_per_trace) ? p.expected_spend_per_trace.toFixed(4) : "–"} per trace</p>
                        {!p.feasible ? <p>no thresholds satisfy the budget and the FPR cap</p> : null}
                      </div>,
                    )}
                  >
                    <circle cx={x(p.budget)} cy={y(rec.rate ?? 0)} r={11} fill="transparent" />
                    {selected && rec.lo !== null && rec.hi !== null ? (
                      <g stroke={color} strokeWidth={1.5}>
                        <line x1={x(p.budget)} x2={x(p.budget)} y1={y(rec.lo)} y2={y(rec.hi)} />
                        <line x1={x(p.budget) - 4} x2={x(p.budget) + 4} y1={y(rec.lo)} y2={y(rec.lo)} />
                        <line x1={x(p.budget) - 4} x2={x(p.budget) + 4} y1={y(rec.hi)} y2={y(rec.hi)} />
                      </g>
                    ) : null}
                    <ViewGlyph view={v} cx={x(p.budget)} cy={y(rec.rate ?? 0)} r={selected ? 5.5 : 3.5} fill={color} hollow={!p.feasible} />
                  </g>
                );
              })}
              {right > 40 ? (
                <text x={x(last.budget) + 12} y={endY.get(v) ?? y(last.recall?.rate ?? 0) + 4} className={strong ? "chart-group" : "chart-label"}>
                  {v}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    </figure>
  );
}

/** A proportion as an inline bar with its interval, for table cells. */
export function MiniProp({ prop, tone = "ink", width = 84, alt }: { prop: Prop | null | undefined; tone?: Tone; width?: number; alt?: Interval | Bootstrap | Clustered | null }) {
  if (!prop || prop.rate === null || !prop.n) return <span className="dim num">–</span>;
  const x = (v: number) => Math.max(0, Math.min(1, v)) * width;
  const lo = (alt && typeof alt.lo === "number" ? alt.lo : prop.lo) ?? prop.rate;
  const hi = (alt && typeof alt.hi === "number" ? alt.hi : prop.hi) ?? prop.rate;
  return (
    <svg width={width} height={12} className="mini-prop" aria-hidden="true">
      <line x1={0} x2={width} y1={6} y2={6} className="grid" />
      <line x1={x(lo)} x2={x(hi)} y1={6} y2={6} stroke={TONE_VAR[tone]} strokeWidth={1.5} />
      <circle cx={x(prop.rate)} cy={6} r={3} fill={TONE_VAR[tone]} stroke="var(--bg)" strokeWidth={1.5} />
    </svg>
  );
}
