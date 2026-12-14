/* Provider spend over time: the key's cumulative usage as OpenRouter reports it, a step per snapshot,
   with the run-ledger total, the provider's hard cap and the relevant budget ceilings as horizontal
   reference lines. Ink tones only (no arm or lane colour: vermilion, cobalt and yellow have fixed
   meanings); the lines differ by weight and dash and are labelled directly at the right end.

   Accessibility: the figure is named; the SVG is one tab stop whose label summarises the series,
   ArrowLeft / ArrowRight / Home / End move through the snapshots and the readout under the chart
   says the selected one (aria-live). Every value is also in the page's snapshot table.

   The selection is kept by snapshot time, not by index ("latest" follows the newest point), so a
   refresh that adds a snapshot never leaves the readout naming a point by a stale position.
   The legend is a list under the plot. Its swatches are inline SVGs with their own inline display
   (the global `.chart svg { display: block }` would otherwise stack each one on its own line). */

import { max, min } from "d3-array";
import { scaleLinear, scaleUtc } from "d3-scale";
import { curveStepAfter, line } from "d3-shape";
import { type CSSProperties, type KeyboardEvent, useState } from "react";
import { fmtTime } from "../lib/format";
import type { SpendSnapshot } from "../lib/spend-types";
import { useTip } from "../ui/Tooltip";
import { useWidth } from "./index";

export type RefKind = "cap" | "ledger" | "ceiling";

export interface RefLine {
  id: string;
  label: string;
  value: number;
  kind: RefKind;
}

const REF_STYLE: Record<RefKind, { stroke: string; width: number; dash: string | undefined }> = {
  cap: { stroke: "var(--ink-2)", width: 1.5, dash: "7 3" },
  ledger: { stroke: "var(--ink-2)", width: 1.25, dash: "1.5 2.5" },
  ceiling: { stroke: "var(--ink-3)", width: 1, dash: "4 3" },
};

/** USD with enough decimals for the scale it sits on: $0.00024 must not read as $0.00. */
export function fmtSpendUsd(value: number | null | undefined, scaleMax?: number): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "–";
  const ref = Math.abs(scaleMax ?? value);
  const digits = ref === 0 ? 2 : ref < 0.01 ? 6 : ref < 1 ? 4 : 2;
  return `${value < 0 ? "−" : ""}$${Math.abs(value).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

const LEGEND_STYLE: CSSProperties = { display: "flex", flexWrap: "wrap", alignItems: "center", gap: "2px 16px" };
const LEGEND_ITEM_STYLE: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 6, whiteSpace: "nowrap" };
const SWATCH_STYLE: CSSProperties = { display: "inline-block", flex: "none", verticalAlign: "middle" };

function Swatch({ stroke, width, dash }: { stroke: string; width: number; dash?: string }) {
  return (
    <svg width={28} height={8} aria-hidden="true" focusable="false" style={SWATCH_STYLE}>
      <line x1={0} x2={28} y1={4} y2={4} stroke={stroke} strokeWidth={width} strokeDasharray={dash} />
    </svg>
  );
}

function axisTime(d: Date, spanMs: number): string {
  const iso = d.toISOString();
  if (spanMs > 3 * 86400_000) return iso.slice(5, 10);
  return `${iso.slice(5, 10)} ${iso.slice(11, 16)}Z`;
}

interface Point {
  t: Date;
  v: number;
  snap: SpendSnapshot;
}

export function SpendChart({
  series,
  refLines,
  scale,
  now,
}: {
  series: SpendSnapshot[];
  refLines: RefLine[];
  /** "usage": fit the plot to the usage and the ledger; "all": also include every reference line. */
  scale: "usage" | "all";
  /** The right edge (the time of this answer): the last value is carried to it, dotted. */
  now: string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>(720);
  const tip = useTip();
  const ok: Point[] = series
    .filter((s) => s.ok && s.usage_usd !== null)
    .map((s) => ({ t: new Date(s.fetched_at), v: s.usage_usd as number, snap: s }));
  const failed = series.filter((s) => !s.ok);
  // the selected snapshot by its time; "latest" follows the newest point across refreshes
  const [activeAt, setActiveAt] = useState<string | null>(null);
  const [focused, setFocused] = useState(false);

  const height = 260;
  const left = 74;
  // room for the longest direct label (about 6.7px a character in the 11px mono), so none is cut at the edge
  const longestLabel = Math.max(0, ...refLines.map((r) => `${r.label} ${fmtSpendUsd(r.value, r.value)}`.length));
  const right = width < 520 ? 12 : Math.max(196, Math.ceil(longestLabel * 6.7) + 16);
  const top = 14;
  const bottom = 30;

  const times = series.map((s) => new Date(s.fetched_at).getTime());
  const nowMs = Math.max(new Date(now).getTime() || Date.now(), ...times);
  let t0 = min(times) ?? nowMs - 3600_000;
  let t1 = nowMs;
  if (t1 - t0 < 3600_000) {
    const pad = (3600_000 - (t1 - t0)) / 2;
    t0 -= pad;
    t1 += pad;
  }
  const x = scaleUtc().domain([new Date(t0), new Date(t1)]).range([left, width - right]);

  const ledger = refLines.find((r) => r.kind === "ledger");
  const dataMax = Math.max(max(ok, (p) => p.v) ?? 0, ledger?.value ?? 0);
  const fitMax = scale === "all" ? Math.max(dataMax, ...refLines.map((r) => r.value)) : dataMax;
  const yMax = (fitMax > 0 ? fitMax : 0.01) * 1.15;
  const y = scaleLinear().domain([0, yMax]).range([height - bottom, top]).nice(4);
  const yTop = y.domain()[1] as number;
  const shown = refLines.filter((r) => r.value <= yTop + 1e-12);
  const offScale = refLines.filter((r) => r.value > yTop + 1e-12);

  const path = ok.length ? (line<Point>().x((p) => x(p.t)).y((p) => y(p.v)).curve(curveStepAfter)(ok) ?? "") : "";
  const last = ok[ok.length - 1];

  // Direct labels at the right end, pushed apart so two near lines do not overprint.
  const labels = shown
    .map((r) => ({ r, y: y(r.value) }))
    // the usage label carries its own precision ($0.000243), not the axis scale's ($0.00 on "all lines")
    .concat(last ? [{ r: { id: "usage", label: `key usage ${fmtSpendUsd(last.v)}`, value: last.v, kind: "cap" as RefKind }, y: y(last.v) }] : [])
    .sort((a, b) => a.y - b.y);
  for (let i = 1; i < labels.length; i++) {
    const prev = labels[i - 1] as { y: number };
    const cur = labels[i] as { y: number };
    if (cur.y - prev.y < 12) cur.y = prev.y + 12;
  }

  const found = activeAt === null ? -1 : activeAt === "latest" ? ok.length - 1 : ok.findIndex((p) => p.snap.fetched_at === activeAt);
  const active = found >= 0 ? found : null;
  const sel = active === null ? null : (ok[active] ?? null);
  const select = (index: number) => {
    const i = Math.max(0, Math.min(ok.length - 1, index));
    setActiveAt(i === ok.length - 1 ? "latest" : (ok[i]?.snap.fetched_at ?? null));
  };
  const onKey = (event: KeyboardEvent<SVGSVGElement>) => {
    if (!ok.length) return;
    const cur = active ?? ok.length - 1;
    const next = event.key === "ArrowLeft" ? cur - 1 : event.key === "ArrowRight" ? cur + 1 : event.key === "Home" ? 0 : event.key === "End" ? ok.length - 1 : null;
    if (next === null) return;
    event.preventDefault();
    select(next);
  };

  const span = t1 - t0;
  const summary = ok.length
    ? `Key usage over time: ${ok.length} snapshot${ok.length === 1 ? "" : "s"} from ${fmtTime(ok[0]?.snap.fetched_at)} to ${fmtTime(last?.snap.fetched_at)}, latest ${fmtSpendUsd(last?.v)}` +
      `${failed.length ? `; ${failed.length} failed fetch${failed.length === 1 ? "" : "es"}` : ""}. Reference lines: ${refLines.map((r) => `${r.label} ${fmtSpendUsd(r.value, r.value)}`).join("; ") || "none"}.` +
      " Arrow keys move through the snapshots."
    : `No successful snapshot yet${failed.length ? `; ${failed.length} failed fetch${failed.length === 1 ? "" : "es"}` : ""}.`;

  return (
    <figure className="chart" ref={ref}>
      <figcaption className="chart-title">Provider usage over time · this key, cumulative, as OpenRouter reports it</figcaption>
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={summary}
        tabIndex={0}
        onKeyDown={onKey}
        onFocus={() => {
          setFocused(true);
          if (active === null && ok.length) setActiveAt("latest");
        }}
        onBlur={() => setFocused(false)}
      >
        {y.ticks(4).map((v) => (
          <g key={v}>
            <line x1={left} x2={width - right} y1={y(v)} y2={y(v)} className="grid" />
            <text x={left - 8} y={y(v) + 3} textAnchor="end" className="tick">
              {fmtSpendUsd(v, yTop)}
            </text>
          </g>
        ))}
        {x.ticks(width < 520 ? 3 : 5).map((d) => (
          <text key={d.getTime()} x={x(d)} y={height - bottom + 16} textAnchor="middle" className="tick">
            {axisTime(d, span)}
          </text>
        ))}
        <line x1={left} x2={width - right} y1={y(0)} y2={y(0)} className="grid" />

        {shown.map((r) => {
          const st = REF_STYLE[r.kind];
          return <line key={r.id} x1={left} x2={width - right} y1={y(r.value)} y2={y(r.value)} stroke={st.stroke} strokeWidth={st.width} strokeDasharray={st.dash} />;
        })}

        {path ? <path d={path} fill="none" stroke="var(--ink)" strokeWidth={2} strokeLinejoin="round" /> : null}
        {last ? <line x1={x(last.t)} x2={x(new Date(nowMs))} y1={y(last.v)} y2={y(last.v)} stroke="var(--ink-3)" strokeWidth={1.25} strokeDasharray="1 3" /> : null}

        {ok.map((p, i) => (
          <g key={p.snap.fetched_at}>
            <circle cx={x(p.t)} cy={y(p.v)} r={ok.length > 120 ? 1.5 : 2.5} fill="var(--ink)" />
            <circle
              cx={x(p.t)}
              cy={y(p.v)}
              r={8}
              fill="transparent"
              onPointerDown={() => select(i)}
              {...tip(
                <div className="tip-rows">
                  <p className="tip-head">{fmtTime(p.snap.fetched_at)}</p>
                  <p>
                    key usage <b>{fmtSpendUsd(p.v, p.v || 0.001)}</b>
                  </p>
                  {p.snap.limit_remaining_usd !== null ? <p>limit remaining {fmtSpendUsd(p.snap.limit_remaining_usd)}</p> : null}
                  {p.snap.stored === false ? <p>not stored (the table could not be written)</p> : null}
                </div>,
              )}
            />
          </g>
        ))}

        {failed.map((s) => {
          const fx = x(new Date(s.fetched_at));
          const fy = y(0) - 6;
          return (
            <g key={`f-${s.fetched_at}`} {...tip(
              <div className="tip-rows">
                <p className="tip-head">{fmtTime(s.fetched_at)} · fetch failed</p>
                <p>{s.error || "no reason recorded"}</p>
              </div>,
            )}>
              <path d={`M${fx - 3} ${fy - 3} L${fx + 3} ${fy + 3} M${fx + 3} ${fy - 3} L${fx - 3} ${fy + 3}`} stroke="var(--ink-3)" strokeWidth={1.3} />
              <rect x={fx - 7} y={fy - 7} width={14} height={14} fill="transparent" />
            </g>
          );
        })}

        {sel && focused ? <circle cx={x(sel.t)} cy={y(sel.v)} r={6} fill="none" stroke="var(--focus)" strokeWidth={2} /> : null}

        {right > 100
          ? labels.map(({ r, y: ly }) => (
              <text key={r.id} x={width - right + 8} y={ly + 3.5} className={r.id === "usage" ? "chart-value chart-value-strong" : "chart-label"}>
                {r.id === "usage" ? r.label : `${r.label} ${fmtSpendUsd(r.value, r.value)}`}
              </text>
            ))
          : null}
      </svg>
      <p className="chart-note" aria-live="polite">
        {sel
          ? `Selected: ${fmtTime(sel.snap.fetched_at)}, key usage ${fmtSpendUsd(sel.v, sel.v || 0.001)}${sel.snap.limit_remaining_usd !== null ? `, limit remaining ${fmtSpendUsd(sel.snap.limit_remaining_usd)}` : ""}.`
          : "Solid line: key usage (a step at each snapshot; dotted after the last one, not yet fetched). × on the baseline: a failed fetch."}
      </p>
      <ul className="chart-note" aria-label="Legend" style={LEGEND_STYLE}>
        <li style={LEGEND_ITEM_STYLE}>
          <Swatch stroke="var(--ink)" width={2} />
          key usage
        </li>
        {refLines.map((r) => (
          <li key={r.id} style={LEGEND_ITEM_STYLE}>
            <Swatch stroke={REF_STYLE[r.kind].stroke} width={REF_STYLE[r.kind].width} dash={REF_STYLE[r.kind].dash} />
            {r.label}
          </li>
        ))}
      </ul>
      {offScale.length ? (
        <p className="chart-note">
          Above the plot at this scale: {offScale.map((r) => `${r.label} ${fmtSpendUsd(r.value, r.value)}`).join(", ")}. Switch the scale to “all lines” to draw them.
        </p>
      ) : null}
    </figure>
  );
}
