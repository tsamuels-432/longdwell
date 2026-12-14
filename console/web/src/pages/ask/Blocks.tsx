/* Draws a validated layout (assistant/spec.py: UiSpec) over a query result: stat cards, tables,
   charts and notes. The layout is data; nothing here evaluates or injects anything a model wrote.
   Markdown in a note is rendered as React text nodes (bold, code, lists), never as HTML. */

import { Fragment, type ReactNode } from "react";
import { fmtInt } from "../../lib/format";
import { AskChart } from "./Chart";
import { fmtValue, isNumericType, num, text } from "./format";
import type { Block, Col, Format, IntervalMeta, StatItem, StatsBlock, TableBlock, TurnResult, UiSpec } from "./types";

function inline(source: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /\*\*([^*]+)\*\*|`([^`]+)`/g;
  let last = 0;
  for (let m = re.exec(source); m; m = re.exec(source)) {
    if (m.index > last) out.push(source.slice(last, m.index));
    out.push(m[1] !== undefined ? <b key={m.index}>{m[1]}</b> : <code key={m.index}>{m[2]}</code>);
    last = m.index + m[0].length;
  }
  if (last < source.length) out.push(source.slice(last));
  return out;
}

export function Markdown({ source }: { source: string }) {
  const blocks: ReactNode[] = [];
  let list: string[] = [];
  const flush = () => {
    if (!list.length) return;
    const items = list;
    list = [];
    blocks.push(
      <ul key={`l${blocks.length}`}>
        {items.map((item, i) => (
          <li key={i}>{inline(item)}</li>
        ))}
      </ul>,
    );
  };
  for (const raw of source.split(/\n/)) {
    const lineText = raw.trim();
    const bullet = /^[-*]\s+(.*)$/.exec(lineText);
    if (bullet) {
      list.push(bullet[1] ?? "");
      continue;
    }
    flush();
    if (lineText) blocks.push(<p key={`p${blocks.length}`}>{inline(lineText.replace(/^#+\s*/, ""))}</p>);
  }
  flush();
  return <div className="ask-note">{blocks}</div>;
}

function statValue(item: StatItem, columns: Col[], rows: unknown[][]): string {
  const i = columns.findIndex((c) => c.name === item.column);
  if (i < 0 || !rows.length) return "–";
  if (item.agg === "count") return fmtInt(rows.length);
  if (item.agg === "first") return fmtValue(rows[0]?.[i], isNumericType(columns[i]?.type ?? "") ? item.format : "text");
  const values = rows.map((r) => num(r[i])).filter((v): v is number => v !== null);
  if (!values.length) return "–";
  const total = values.reduce((s, v) => s + v, 0);
  const value = item.agg === "sum" ? total : item.agg === "avg" ? total / values.length : item.agg === "min" ? Math.min(...values) : Math.max(...values);
  return fmtValue(value, item.format);
}

/** For a card on a console-computed rate (first row): "95% interval 5.2% to 36.0% · 3 of 20". */
function intervalLine(item: StatItem, columns: Col[], rows: unknown[][], intervals: IntervalMeta[]): string {
  const iv = intervals.find((v) => v.name === item.column);
  if (!iv || item.agg !== "first" || !rows.length) return "";
  const at = (name: string) => num(rows[0]?.[columns.findIndex((c) => c.name === name)]);
  const lo = at(iv.lo);
  const hi = at(iv.hi);
  if (lo === null || hi === null) return "";
  const k = at(iv.k);
  const n = at(iv.n);
  return `95% interval ${fmtValue(lo, "percent")} to ${fmtValue(hi, "percent")}${k !== null && n !== null ? ` · ${fmtInt(k)} of ${fmtInt(n)}` : ""}`;
}

function Stats({ block, columns, rows, intervals }: { block: StatsBlock; columns: Col[]; rows: unknown[][]; intervals: IntervalMeta[] }) {
  return (
    <div className="stat-row ask-stats">
      {block.items.map((item, i) => {
        const ci = intervalLine(item, columns, rows, intervals);
        return (
          <div className="stat" key={i}>
            <span className="figure">{statValue(item, columns, rows)}</span>
            <p className="figure-label">
              {item.label}
              {item.caption ? <span className="dim"> · {item.caption}</span> : null}
            </p>
            {ci ? <p className="ask-ci">{ci}</p> : null}
          </div>
        );
      })}
    </div>
  );
}

export function ResultTable({ block, columns, rows }: { block?: TableBlock; columns: Col[]; rows: unknown[][] }) {
  const wanted = block?.columns.length ? block.columns : columns.map((c) => c.name);
  const picked = wanted.map((name) => columns.findIndex((c) => c.name === name)).filter((i) => i >= 0);
  const limit = block?.limit ?? 200;
  const shown = rows.slice(0, limit);
  const formatOf = (i: number): Format => block?.formats[columns[i]?.name ?? ""] ?? (columns[i]?.computed ? "percent" : isNumericType(columns[i]?.type ?? "") ? "number" : "text");
  return (
    <div className="ask-table">
      {block?.title ? <p className="chart-title">{block.title}</p> : null}
      <div className="table-wrap ask-table-scroll" tabIndex={0} role="region" aria-label={block?.title || "Result rows"}>
        <table className="table table--tight">
          <thead>
            <tr>
              {picked.map((i) => (
                <th key={i} className={isNumericType(columns[i]?.type ?? "") ? "al-right" : ""} title={columns[i]?.computed ? "Computed by the console from the counts (rate and Wilson 95% interval), not by the query" : columns[i]?.type}>
                  {columns[i]?.name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, r) => (
              <tr key={r}>
                {picked.map((i) => {
                  const numeric = isNumericType(columns[i]?.type ?? "");
                  const value = row[i];
                  const full = text(value);
                  return (
                    <td key={i} className={numeric ? "al-right num" : "mono"} title={full.length > 60 ? full.slice(0, 2000) : undefined}>
                      {value === null || value === undefined ? <span className="dim">NULL</span> : numeric ? fmtValue(value, formatOf(i)) : full.length > 120 ? `${full.slice(0, 120)}…` : full}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > shown.length ? (
        <p className="caption">
          Showing the first {fmtInt(shown.length)} of {fmtInt(rows.length)} rows. Open the query in SQL for all of them.
        </p>
      ) : null}
    </div>
  );
}

function BlockView({ block, columns, rows, intervals }: { block: Block; columns: Col[]; rows: unknown[][]; intervals: IntervalMeta[] }) {
  switch (block.type) {
    case "stats":
      return <Stats block={block} columns={columns} rows={rows} intervals={intervals} />;
    case "table":
      return <ResultTable block={block} columns={columns} rows={rows} />;
    case "chart":
      return <AskChart spec={block} columns={columns} rows={rows} intervals={intervals} />;
    case "note":
      return <Markdown source={block.markdown} />;
    default:
      return null;
  }
}

/** The generated answer. Every chart's numbers are also reachable as a table: when the layout has no
    table block, the rows sit in a closed "Rows" drawer under it. */
export function SpecView({ spec, result, heading = "" }: { spec: UiSpec; result: TurnResult; heading?: string }) {
  // a block title that only repeats the heading above it is dropped
  const said = new Set([spec.title, heading].map((t) => t.trim().toLowerCase()));
  const quiet = (block: Block): Block => ((block.type === "chart" || block.type === "table") && said.has(block.title.trim().toLowerCase()) ? { ...block, title: "" } : block);
  const hasTable = spec.blocks.some((b) => b.type === "table");
  const intervals = result.intervals ?? [];
  return (
    <div className="ask-blocks">
      {spec.blocks.map((block, i) => (
        <Fragment key={i}>
          <BlockView block={quiet(block)} columns={result.columns} rows={result.rows} intervals={intervals} />
        </Fragment>
      ))}
      {intervals.length ? (
        <p className="caption ask-ci-note">
          {intervals.map((v) => `${v.name} = ${v.k} / ${v.n}`).join("; ")}. The rate and its 95% interval (Wilson) are computed by the console from those counts, with the same function as the Analysis page; the model does not do this arithmetic.
        </p>
      ) : null}
      {!hasTable && result.columns.length ? (
        <details className="ask-drawer">
          <summary>Rows ({fmtInt(result.n_rows)})</summary>
          <ResultTable columns={result.columns} rows={result.rows} />
        </details>
      ) : null}
    </div>
  );
}
