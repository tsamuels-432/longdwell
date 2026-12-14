/* The one generic chart behind generated answers: line, bar, area, scatter, histogram over named
   result columns. Hand-built SVG like the rest of the console (d3-scale / d3-shape for arithmetic).

   - one y axis per plot; several measures share it when their scales are alike. Measures whose
     scales differ by more than 10x (runs 0-8 beside cost 0-0.15) are drawn as small multiples,
     one plot per scale over the same x, so no series is flattened onto the zero line
   - series colours are a fixed-order categorical palette (ask.css, checked for both themes); a
     single series is drawn in ink. More than eight series are not drawn: the table has them
   - two or more series get a legend, and so does a chart split by a column even when only one
     of its values is present (so a comparison that lost a group still says which group is drawn);
     text is always ink, never the series colour
   - a y column that is a console-computed rate (result.intervals) gets its Wilson 95% interval drawn
     as a whisker on bars, lines and points, and listed in the tooltip
   - a bar chart over evenly spaced numeric buckets (a histogram made in SQL) gets its empty buckets
     back as zero-height positions, so 25 never sits next to 45
   - every x position (or point, or bin) has a hover and focus tooltip with the exact values */

import { bin, max, min } from "d3-array";
import { scaleBand, scaleLinear } from "d3-scale";
import { area, line } from "d3-shape";
import type { ReactNode } from "react";
import { useWidth } from "../../charts";
import { useTip } from "../../ui/Tooltip";
import { fmtTick, fmtTimeFull, fmtTimeTick, fmtValue, isNumericType, isTimeType, num, text, timeMs } from "./format";
import type { ChartBlock, Col, IntervalMeta } from "./types";

const MAX_SERIES = 8;
const MAX_CATEGORIES = 80;
const HEIGHT = 280;
const TOP = 20;
const BOTTOM = 34;

interface Series {
  name: string;
  color: string;
  /** value per x key */
  values: Map<string, number>;
  /** Wilson 95% bounds per x key, when the measure is a console-computed rate */
  lo: Map<string, number>;
  hi: Map<string, number>;
}

interface XPoint {
  key: string;
  /** position value: ms, number, or the index of a category */
  v: number;
  label: string;
}

function seriesColor(i: number, single: boolean): string {
  return single ? "var(--ink)" : `var(--ask-s${i + 1})`;
}

function Legend({ series, always = false }: { series: Series[]; always?: boolean }) {
  if (series.length < 2 && !(always && series.length)) return null;
  return (
    <ul className="ask-legend" aria-label="Legend">
      {series.map((s) => (
        <li key={s.name}>
          <span className="ask-swatch" style={{ background: s.color }} aria-hidden="true" />
          {s.name}
        </li>
      ))}
    </ul>
  );
}

function clip(label: string, chars: number): string {
  return label.length > chars ? `${label.slice(0, Math.max(1, chars - 1))}…` : label;
}

function Frame({ spec, note, legend, children }: { spec: ChartBlock; note?: ReactNode; legend?: ReactNode; children: ReactNode }) {
  return (
    <>
      {spec.title ? <figcaption className="chart-title">{spec.title}</figcaption> : null}
      {legend}
      {children}
      {note ? <p className="chart-note">{note}</p> : null}
    </>
  );
}

/** Evenly spaced numeric bucket starts with gaps: the missing ones, so they can be drawn empty. */
function missingBuckets(values: number[]): number[] {
  const sorted = [...new Set(values)].sort((a, b) => a - b);
  if (sorted.length < 3) return [];
  let step = Number.POSITIVE_INFINITY;
  for (let i = 1; i < sorted.length; i++) step = Math.min(step, (sorted[i] as number) - (sorted[i - 1] as number));
  if (!(step > 0)) return [];
  const first = sorted[0] as number;
  const last = sorted[sorted.length - 1] as number;
  const slots = Math.round((last - first) / step) + 1;
  if (slots <= sorted.length || slots > MAX_CATEGORIES) return [];
  // every value must sit on the grid, or these are not buckets
  if (!sorted.every((v) => Math.abs((v - first) / step - Math.round((v - first) / step)) < 1e-6)) return [];
  const have = new Set(sorted.map((v) => Math.round((v - first) / step)));
  const out: number[] = [];
  for (let i = 0; i < slots; i++) if (!have.has(i)) out.push(Number((first + i * step).toPrecision(12)));
  return out;
}

const SPLIT_RATIO = 10;
const PANEL_HEIGHT = 190;

/** The y columns grouped by scale: columns whose largest magnitudes are within 10x of each other
    share a plot. One group (the usual case) means one chart, exactly as before. */
function scaleGroups(spec: ChartBlock, columns: Col[], rows: unknown[][]): string[][] {
  if (spec.kind === "histogram" || spec.series || spec.stacked || spec.y.length < 2) return [spec.y];
  const size = (name: string): number => {
    const i = columns.findIndex((c) => c.name === name);
    if (i < 0) return 0;
    let top = 0;
    for (const row of rows) {
      const v = num(row[i]);
      if (v !== null && Number.isFinite(v)) top = Math.max(top, Math.abs(v));
    }
    return top;
  };
  const sized = spec.y.map((name) => ({ name, top: size(name) }));
  const groups: { floor: number; names: string[] }[] = [];
  // smallest first, so a group's floor is its smallest measure; an all-zero or missing column joins the first group
  for (const m of [...sized].filter((m) => m.top > 0).sort((a, b) => a.top - b.top)) {
    const last = groups[groups.length - 1];
    if (last && m.top <= last.floor * SPLIT_RATIO) last.names.push(m.name);
    else groups.push({ floor: m.top, names: [m.name] });
  }
  if (groups.length < 2) return [spec.y];
  const first = groups[0] as { floor: number; names: string[] };
  for (const m of sized) if (!(m.top > 0)) first.names.push(m.name);
  // back to the order the answer listed them in
  const order = (name: string) => spec.y.indexOf(name);
  return groups.map((g) => [...g.names].sort((a, b) => order(a) - order(b))).sort((a, b) => order(a[0] as string) - order(b[0] as string));
}

/** A format for one panel of a split chart: a whole-number format cannot label a 0-0.15 axis. */
function panelFormat(spec: ChartBlock, names: string[], columns: Col[], rows: unknown[][]): ChartBlock["y_format"] {
  if (spec.y_format !== "integer") return spec.y_format;
  const whole = names.every((name) => {
    const i = columns.findIndex((c) => c.name === name);
    return i < 0 || rows.every((row) => {
      const v = num(row[i]);
      return v === null || Number.isInteger(v);
    });
  });
  return whole ? "integer" : "number";
}

export function AskChart({ spec, columns, rows, intervals = [] }: { spec: ChartBlock; columns: Col[]; rows: unknown[][]; intervals?: IntervalMeta[] }) {
  const groups = scaleGroups(spec, columns, rows);
  if (groups.length < 2) return <Plot spec={spec} columns={columns} rows={rows} intervals={intervals} />;
  return (
    <div className="ask-multiples" role="group" aria-label={spec.title || "Chart"}>
      {groups.map((names, i) => (
        <Plot
          key={names.join("|")}
          spec={{ ...spec, y: names, title: i === 0 ? spec.title : "", y_label: names.length === 1 ? (names[0] as string) : "", y_format: panelFormat(spec, names, columns, rows) }}
          columns={columns}
          rows={rows}
          intervals={intervals}
          height={PANEL_HEIGHT}
          xLabel={i === groups.length - 1}
        />
      ))}
      <p className="chart-note">
        {groups.map((g) => g.join(", ")).join(" and ")} are on very different scales, so each has its own axis.
      </p>
    </div>
  );
}

function Plot({ spec, columns, rows, intervals = [], height = HEIGHT, xLabel = true }: { spec: ChartBlock; columns: Col[]; rows: unknown[][]; intervals?: IntervalMeta[]; height?: number; xLabel?: boolean }) {
  const [ref, width] = useWidth<HTMLElement>(720);
  const tip = useTip();
  const idx = (name: string) => columns.findIndex((c) => c.name === name);
  const xi = idx(spec.x);
  const xType = columns[xi]?.type ?? "";
  const fmtY = (v: number) => fmtValue(v, spec.y_format);

  if (xi < 0 || !rows.length) {
    return (
      <figure className="chart ask-chart" ref={ref}>
        <Frame spec={spec} note={rows.length ? `The result has no column named ${spec.x}.` : "The result has no rows to draw."}>
          {null}
        </Frame>
      </figure>
    );
  }

  // ---------------------------------------------------------------------------------- histogram
  if (spec.kind === "histogram") {
    const values = rows.map((r) => num(r[xi])).filter((v): v is number => v !== null);
    // a named bucket size (bin_width, in the column's units) wins over a bin count
    const w = spec.bin_width ?? 0;
    const vLo = min(values) ?? 0;
    const vHi = max(values) ?? 1;
    const start = w > 0 ? Math.floor(vLo / w) * w : vLo;
    const stop = w > 0 ? Math.max(start + w, Math.ceil((vHi + 1e-9) / w) * w) : vHi;
    const edges = w > 0 && (stop - start) / w <= 200 ? Array.from({ length: Math.round((stop - start) / w) - 1 }, (_, i) => start + (i + 1) * w) : null;
    const bins = edges ? bin().domain([start, stop]).thresholds(edges)(values) : bin().thresholds(spec.bins)(values);
    const left = 52;
    const x = scaleLinear().domain([bins[0]?.x0 ?? 0, bins[bins.length - 1]?.x1 ?? 1]).range([left, width - 12]);
    const y = scaleLinear().domain([0, max(bins, (b) => b.length) ?? 1]).nice(4).range([HEIGHT - BOTTOM, TOP]);
    return (
      <figure className="chart ask-chart" ref={ref}>
        <Frame spec={spec} note={`${values.length.toLocaleString("en-US")} values of ${spec.x_label || spec.x} in ${bins.length} bins.`}>
          <svg width={width} height={HEIGHT} role="img" aria-label={`Histogram of ${spec.x}: ${values.length} values in ${bins.length} bins`}>
            {y.ticks(4).map((v) => (
              <g key={v}>
                <line x1={left} x2={width - 12} y1={y(v)} y2={y(v)} className="grid" />
                <text x={left - 8} y={y(v) + 3} textAnchor="end" className="tick">
                  {fmtTick(v, "integer")}
                </text>
              </g>
            ))}
            {bins.map((b, i) => {
              const x0 = x(b.x0 ?? 0);
              const x1 = x(b.x1 ?? 0);
              return (
                <g key={i} tabIndex={0} className="ask-hit" {...tip(
                  <div className="tip-rows">
                    <p className="tip-head">
                      {fmtValue(b.x0, spec.y_format === "integer" ? "number" : spec.y_format)} to {fmtValue(b.x1, spec.y_format === "integer" ? "number" : spec.y_format)}
                    </p>
                    <p>
                      <b>{b.length.toLocaleString("en-US")}</b> rows
                    </p>
                  </div>,
                )}>
                  <rect x={x0} y={TOP} width={Math.max(1, x1 - x0)} height={HEIGHT - BOTTOM - TOP} fill="transparent" />
                  <rect x={x0 + 1} y={y(b.length)} width={Math.max(1, x1 - x0 - 2)} height={y(0) - y(b.length)} fill="var(--ink)" />
                </g>
              );
            })}
            {x.ticks(width < 520 ? 4 : 8).map((v) => (
              <text key={v} x={x(v)} y={HEIGHT - BOTTOM + 14} textAnchor="middle" className="tick">
                {fmtTick(v, spec.y_format === "integer" ? "number" : spec.y_format)}
              </text>
            ))}
            <text x={(left + width - 12) / 2} y={HEIGHT - 4} textAnchor="middle" className="chart-label">
              {spec.x_label || spec.x}
            </text>
          </svg>
        </Frame>
      </figure>
    );
  }

  // ------------------------------------------------------------------------- x positions, series
  // a panel without the x label gives its strip back
  const H = xLabel ? height : height - 14;
  const continuous = spec.kind !== "bar" && (isTimeType(xType) || isNumericType(xType));
  const isTime = continuous && isTimeType(xType);
  const xOf = (raw: unknown): number | null => (isTime ? timeMs(raw) : num(raw));

  const points = new Map<string, XPoint>();
  for (const row of rows) {
    const raw = row[xi];
    const key = text(raw);
    if (points.has(key)) continue;
    if (continuous) {
      const v = xOf(raw);
      if (v === null) continue;
      points.set(key, { key, v, label: isTime ? fmtTimeFull(v) : fmtValue(v) });
    } else {
      const ms = isTimeType(xType) ? timeMs(raw) : null;
      points.set(key, { key, v: points.size, label: ms === null ? key : fmtTimeFull(ms).replace(" UTC", "") });
    }
  }
  // a histogram made in SQL (numeric bucket starts on a bar chart): empty buckets come back, in order
  const filled = new Set<string>();
  if (spec.kind === "bar" && isNumericType(xType)) {
    const present = [...points.keys()].map((k) => num(k)).filter((v): v is number => v !== null);
    if (present.length === points.size) {
      for (const v of missingBuckets(present)) {
        const key = String(v);
        if (!points.has(key)) {
          points.set(key, { key, v: 0, label: key });
          filled.add(key);
        }
      }
      const ordered = [...points.values()].sort((a, b) => (num(a.key) ?? 0) - (num(b.key) ?? 0));
      points.clear();
      ordered.forEach((p, i) => points.set(p.key, { ...p, v: i }));
    }
  }
  let xs = [...points.values()];
  if (continuous) xs.sort((a, b) => a.v - b.v);
  const cutCategories = !continuous && xs.length > MAX_CATEGORIES ? xs.length - MAX_CATEGORIES : 0;
  if (cutCategories) xs = xs.slice(0, MAX_CATEGORIES);
  const kept = new Set(xs.map((p) => p.key));

  const si = spec.series ? idx(spec.series) : -1;
  const byName = new Map<string, Series>();
  const get = (name: string) => {
    let s = byName.get(name);
    if (!s) {
      s = { name, color: "", values: new Map(), lo: new Map(), hi: new Map() };
      byName.set(name, s);
    }
    return s;
  };
  const put = (s: Series, row: unknown[], measure: string) => {
    const key = text(row[xi]);
    const v = num(row[idx(measure)]);
    if (v === null || !kept.has(key)) return;
    s.values.set(key, v);
    const iv = intervals.find((it) => it.name === measure);
    const lo = iv ? num(row[idx(iv.lo)]) : null;
    const hi = iv ? num(row[idx(iv.hi)]) : null;
    if (lo !== null && hi !== null) {
      s.lo.set(key, lo);
      s.hi.set(key, hi);
    }
  };
  if (si >= 0) {
    for (const row of rows) put(get(text(row[si])), row, spec.y[0] ?? "");
  } else {
    for (const name of spec.y) {
      const s = get(name);
      for (const row of rows) put(s, row, name);
    }
  }
  if (filled.size && !spec.stacked) for (const s of byName.values()) for (const key of filled) if (!s.values.has(key)) s.values.set(key, 0);
  const all = [...byName.values()].filter((s) => s.values.size);
  const series = all.slice(0, MAX_SERIES);
  series.forEach((s, i) => {
    s.color = seriesColor(i, series.length === 1);
  });
  const notes: string[] = [];
  if (all.length > MAX_SERIES) notes.push(`${all.length - MAX_SERIES} more series are not drawn (the table has every row).`);
  if (cutCategories) notes.push(`${cutCategories} more ${spec.x} values are not drawn.`);
  if (filled.size) notes.push(`${filled.size} empty ${filled.size === 1 ? "bucket is" : "buckets are"} shown at zero.`);

  // --------------------------------------------------------------------------------- y scale
  const stacked = spec.stacked && series.length > 1 && (spec.kind === "bar" || spec.kind === "area");
  const whiskers = !stacked && series.some((s) => s.hi.size > 0);
  if (whiskers) notes.push("Whiskers: 95% interval (Wilson), computed by the console.");
  const flat = series.flatMap((s) => [...s.values.values(), ...(whiskers ? [...s.hi.values()] : [])]);
  const stackTop = stacked ? (max(xs, (p) => series.reduce((sum, s) => sum + Math.max(0, s.values.get(p.key) ?? 0), 0)) ?? 0) : 0;
  const lo = Math.min(0, min(flat) ?? 0);
  const hi = Math.max(stacked ? stackTop : (max(flat) ?? 1), lo + 1e-9);
  const zeroBased = spec.kind === "bar" || spec.kind === "area" || lo < 0 || (min(flat) ?? 0) < hi * 0.6;
  const yDomain: [number, number] = zeroBased ? [lo, hi] : [min(flat) ?? 0, hi];
  const left = Math.max(44, Math.min(84, 14 + 6.2 * Math.max(...[yDomain[0], yDomain[1]].map((v) => fmtTick(v, spec.y_format).length))));
  const right = 14;
  const y = scaleLinear().domain(yDomain).nice(4).range([H - BOTTOM, TOP]);
  const plotW = Math.max(40, width - left - right);

  // --------------------------------------------------------------------------------- x scale
  const band = scaleBand<string>().domain(xs.map((p) => p.key)).range([left, left + plotW]).paddingInner(0.22).paddingOuter(0.1);
  const x0v = xs[0]?.v ?? 0;
  const x1v = xs[xs.length - 1]?.v ?? 1;
  const lin = scaleLinear().domain(x0v === x1v ? [x0v - 1, x1v + 1] : [x0v, x1v]).range([left + 6, left + plotW - 6]);
  const cx = (p: XPoint) => (continuous ? lin(p.v) : (band(p.key) ?? left) + band.bandwidth() / 2);
  const span = x1v - x0v;

  const tipFor = (p: XPoint) =>
    tip(
      <div className="tip-rows">
        <p className="tip-head">{p.label}</p>
        {series.map((s) =>
          s.values.has(p.key) && !(filled.has(p.key) && series.length > 1) ? (
            <p key={s.name}>
              <span className="ask-swatch" style={{ background: s.color }} /> {series.length > 1 || si >= 0 ? `${s.name} ` : ""}
              <b>{fmtY(s.values.get(p.key) as number)}</b>
              {s.hi.has(p.key) ? ` (95% interval ${fmtY(s.lo.get(p.key) as number)} to ${fmtY(s.hi.get(p.key) as number)})` : ""}
            </p>
          ) : null,
        )}
      </div>,
    );

  // hit columns: from the midpoint to the previous x to the midpoint to the next
  const hits = xs.map((p, i) => {
    const c = cx(p);
    const prev = xs[i - 1];
    const next = xs[i + 1];
    const a = prev ? (cx(prev) + c) / 2 : left;
    const b = next ? (c + cx(next)) / 2 : left + plotW;
    return { p, a, b };
  });

  // x tick labels: as many as fit
  const labelChars = continuous ? 11 : Math.min(20, Math.max(...xs.map((p) => p.label.length), 1));
  const every = Math.max(1, Math.ceil((xs.length * (labelChars * 6.4 + 10)) / plotW));
  const xTicks = continuous
    ? lin.ticks(Math.max(2, Math.min(8, Math.floor(plotW / 90)))).map((v) => ({ at: lin(v), label: isTime ? fmtTimeTick(v, span) : fmtTick(v, "number"), full: "" }))
    : xs.filter((_, i) => i % every === 0).map((p) => ({ at: cx(p), label: clip(p.label, labelChars), full: p.label }));

  const summary = `${spec.kind} chart${spec.title ? `: ${spec.title}` : ""}. ${spec.y_label || spec.y.join(", ")} by ${spec.x_label || spec.x}${si >= 0 ? `, split by ${spec.series}` : ""}; ${xs.length} positions, ${series.length} series.`;

  const whisker = (key: string, at: number, lo: number, hi: number) => (
    <g key={`w-${key}`} className="ask-whisker" aria-hidden="true">
      <path d={`M${at},${y(lo)}V${y(hi)}M${at - 3},${y(lo)}h6M${at - 3},${y(hi)}h6`} className="ask-whisker-halo" />
      <path d={`M${at},${y(lo)}V${y(hi)}M${at - 3},${y(lo)}h6M${at - 3},${y(hi)}h6`} className="ask-whisker-line" />
    </g>
  );
  const inner = scaleBand<string>().domain(series.map((s) => s.name)).range([0, band.bandwidth()]).paddingInner(series.length > 1 ? 0.08 : 0);
  const centre = (s: Series, p: XPoint) => (spec.kind === "bar" ? (band(p.key) ?? 0) + (inner(s.name) ?? 0) + inner.bandwidth() / 2 : cx(p));
  const whiskerMarks = whiskers
    ? series.flatMap((s) => xs.filter((p) => s.hi.has(p.key)).map((p) => whisker(`${s.name}-${p.key}`, centre(s, p), s.lo.get(p.key) as number, s.hi.get(p.key) as number)))
    : null;

  let marks: ReactNode = null;
  if (spec.kind === "bar") {
    marks = xs.map((p) => {
      let acc = 0;
      return (
        <g key={p.key}>
          {series.map((s) => {
            const v = s.values.get(p.key);
            if (v === undefined) return null;
            if (stacked) {
              const y0 = y(acc);
              acc += Math.max(0, v);
              const y1 = y(acc);
              return <rect key={s.name} x={band(p.key)} y={y1} width={band.bandwidth()} height={Math.max(0, y0 - y1 - 1)} fill={s.color} />;
            }
            const top = Math.min(y(v), y(0));
            return <rect key={s.name} x={(band(p.key) ?? 0) + (inner(s.name) ?? 0)} y={top} width={Math.max(1, inner.bandwidth())} height={Math.max(1, Math.abs(y(v) - y(0)))} fill={s.color} />;
          })}
        </g>
      );
    });
  } else if (spec.kind === "scatter") {
    marks = series.map((s) =>
      xs.map((p) => {
        const v = s.values.get(p.key);
        if (v === undefined) return null;
        return (
          <circle key={`${s.name}-${p.key}`} cx={cx(p)} cy={y(v)} r={4} fill={s.color} stroke="var(--bg-raise)" strokeWidth={1.5} tabIndex={0} className="ask-hit" {...tip(
            <div className="tip-rows">
              <p className="tip-head">{series.length > 1 || si >= 0 ? s.name : spec.y[0]}</p>
              <p>
                {spec.x_label || spec.x} <b>{p.label}</b>
              </p>
              <p>
                {spec.y_label || spec.y[0]} <b>{fmtY(v)}</b>
              </p>
            </div>,
          )} />
        );
      }),
    );
  } else {
    // line and area
    const base = new Map<string, number>();
    marks = series.map((s) => {
      const pts = xs.filter((p) => s.values.has(p.key)).map((p) => {
        const v = s.values.get(p.key) as number;
        const y0 = stacked ? (base.get(p.key) ?? 0) : 0;
        const y1 = stacked ? y0 + Math.max(0, v) : v;
        return { p, y0, y1 };
      });
      if (stacked) for (const pt of pts) base.set(pt.p.key, pt.y1);
      const path = line<(typeof pts)[number]>().x((d) => cx(d.p)).y((d) => y(d.y1))(pts) ?? "";
      const fill = spec.kind === "area" ? (area<(typeof pts)[number]>().x((d) => cx(d.p)).y0((d) => y(Math.max(d.y0, y.domain()[0] as number))).y1((d) => y(d.y1))(pts) ?? "") : "";
      return (
        <g key={s.name}>
          {fill ? <path d={fill} fill={s.color} opacity={stacked ? 0.55 : 0.16} /> : null}
          <path d={path} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          {pts.length <= 60 ? pts.map((d) => <circle key={d.p.key} cx={cx(d.p)} cy={y(d.y1)} r={pts.length === 1 ? 4 : 2.5} fill={s.color} stroke="var(--bg-raise)" strokeWidth={1} />) : null}
        </g>
      );
    });
  }

  return (
    <figure className="chart ask-chart" ref={ref}>
      <Frame spec={spec} legend={<Legend series={series} always={si >= 0} />} note={notes.join(" ") || undefined}>
        <svg width={width} height={H} role="img" aria-label={summary}>
          {y.ticks(4).map((v) => (
            <g key={v}>
              <line x1={left} x2={left + plotW} y1={y(v)} y2={y(v)} className="grid" />
              <text x={left - 8} y={y(v) + 3} textAnchor="end" className="tick">
                {fmtTick(v, spec.y_format)}
              </text>
            </g>
          ))}
          {y.domain()[0] !== undefined && (y.domain()[0] as number) <= 0 ? <line x1={left} x2={left + plotW} y1={y(0)} y2={y(0)} stroke="var(--rule-field)" strokeWidth={1} shapeRendering="crispEdges" /> : null}
          {marks}
          {whiskerMarks}
          {spec.kind !== "scatter"
            ? hits.map(({ p, a, b }) => <rect key={p.key} x={a} y={TOP} width={Math.max(1, b - a)} height={H - BOTTOM - TOP} fill="transparent" tabIndex={0} className="ask-hit ask-hit--col" {...tipFor(p)} />)
            : null}
          {xTicks.map((t, i) => (
            <text key={i} x={t.at} y={H - BOTTOM + 14} textAnchor="middle" className="tick">
              {t.full && t.full !== t.label ? <title>{t.full}</title> : null}
              {t.label}
            </text>
          ))}
          {xLabel ? (
            <text x={left + plotW / 2} y={H - 3} textAnchor="middle" className="chart-label">
              {spec.x_label || spec.x}
              {isTimeType(xType) ? " (UTC)" : ""}
            </text>
          ) : null}
          {spec.y_label || (si >= 0 && spec.y[0]) || spec.y.length === 1 ? (
            <text x={left} y={TOP - 3} className="chart-label" textAnchor="start">
              {spec.y_label || spec.y[0]}
            </text>
          ) : null}
        </svg>
      </Frame>
    </figure>
  );
}
