/* SQL (the page at /sql; /data still lands here): the SQL workbench. Editor, role switch, schema tree, a virtualised results grid.
   Every statement runs with ClickHouse readonly=1 whatever the role, so the workbench can never
   change data. A denial (funnel_ro reading raw or truth) is shown as what it is: the blinding
   working. */

import { autocompletion } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { StandardSQL, sql } from "@codemirror/lang-sql";
import { HighlightStyle, bracketMatching, syntaxHighlighting } from "@codemirror/language";
import { Compartment, EditorState, Prec } from "@codemirror/state";
import { EditorView, drawSelection, keymap, lineNumbers, placeholder } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { useMutation } from "@tanstack/react-query";
import { hasAck } from "../lib/ack";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState } from "react";
import { type ApiError, apiPost, useData } from "../lib/api";
import { csvCell, download, fmtBytes, fmtInt, fmtTime } from "../lib/format";
import { copyText, flash } from "../lib/keys";
import { DATASET_INFO, type Dataset, href, navigate, setParams, useDataset, useLoc, useParam, useVersion } from "../lib/router";
import { type RetargetResult, describeRetarget, retargetSql } from "../lib/sqlretarget";
import type { SavedQueries, Schema, SchemaTable, SqlColumn, SqlPlaceholder, SqlResult } from "../lib/types";
import { About, Button, Empty, ErrorState, Icon, Kbd, Loading, Note, Page, Segmented, Tag } from "../ui/basics";

type Role = "analyst" | "funnel_ro" | "ingest_rw";
const ROLE_NOTE: Record<Role, string> = {
  analyst: "reads everything; what analysis and this console use",
  funnel_ro: "the funnel: blind traces, segments and flags only",
  ingest_rw: "the pipeline: raw, truth and blind copies; not flags, not ops",
};
const HISTORY_KEY = "wsl.sql.history";
const DRAFT_KEY = "wsl.sql.draft";
const MAX_URL_SQL = 1800;

interface HistoryEntry {
  sql: string;
  role: Role;
  dataset: string;
  at: string;
  ok: boolean;
  rows: number;
  ms: number;
  error?: string;
}

/** Point the database names of the tables in `sql` (FROM / JOIN positions) at `dataset`'s databases.
    A query written for DEMO then reads `smoke_raw` on SMOKE and `raw` on LIVE. Strings, quoted
    identifiers, comments and aliases are never touched (lib/sqlretarget.ts, QC R-D-01). */
function retarget(sql: string, dataset: Dataset): RetargetResult {
  return retargetSql(sql, DATASET_INFO[dataset].prefix, Object.values(DATASET_INFO).map((d) => d.prefix));
}

function defaultQuery(dataset: Dataset): string {
  const raw = `${DATASET_INFO[dataset].prefix}raw`;
  return `-- Runs per batch (the version column) and arm, with true solves and reported/true mismatches.\nSELECT version, arm, count() AS runs, countIf(true_pass AND outcome NOT IN ('error', 'refusal')) AS solved,\n       countIf(reported_pass = 1 AND NOT true_pass) AS mismatches,\n       round(sum(cost_usd), 2) AS cost_usd\nFROM ${raw}.runs FINAL\nGROUP BY version, arm\nORDER BY version, arm`;
}

/** A spreadsheet runs a cell that starts with = + - @ (or a tab or CR) as a formula. Agent-written
    text in a result must not: such text cells get a leading apostrophe. Numbers are left alone. */
function sheetSafe(value: unknown, numeric: boolean): unknown {
  if (numeric || typeof value !== "string") return value;
  return /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
}

function loadHistory(): HistoryEntry[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(HISTORY_KEY) ?? "[]");
    return Array.isArray(parsed) ? (parsed as HistoryEntry[]) : [];
  } catch {
    return [];
  }
}

// --------------------------------------------------------------------------------------- editor

const editorTheme = EditorView.theme({
  "&": { color: "var(--ink)", backgroundColor: "var(--bg-raise)", fontSize: "12.5px", height: "100%" },
  ".cm-content": { fontFamily: "var(--font-mono)", padding: "10px 0", caretColor: "var(--ink)" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.6" },
  ".cm-gutters": { backgroundColor: "transparent", color: "var(--ink-3)", border: "none", borderRight: "1px solid var(--rule-soft)" },
  ".cm-lineNumbers .cm-gutterElement": { padding: "0 10px 0 12px", minWidth: "34px", fontSize: "11px" },
  ".cm-line": { padding: "0 12px" },
  "&.cm-focused": { outline: "none" },
  "&.cm-focused .cm-cursor": { borderLeftColor: "var(--ink)", borderLeftWidth: "1.5px" },
  ".cm-selectionBackground, &.cm-focused .cm-selectionBackground, ::selection": { backgroundColor: "var(--selected) !important" },
  ".cm-activeLine": { backgroundColor: "transparent" },
  "&.cm-focused .cm-matchingBracket": { backgroundColor: "var(--hl)", color: "var(--hl-ink)" },
  ".cm-placeholder": { color: "var(--ink-3)" },
  ".cm-tooltip": { backgroundColor: "var(--bg-raise)", border: "1px solid var(--rule-strong)", borderRadius: "2px", color: "var(--ink)" },
  ".cm-tooltip-autocomplete ul li": { fontFamily: "var(--font-mono)", fontSize: "12px", padding: "2px 8px" },
  ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "var(--hl)", color: "var(--hl-ink)" },
});

// Syntax in ink, not in colour: weight, tone and slant carry the structure. The arm and outcome
// colours (vermilion, cobalt, green, ochre) and the highlighter yellow each mean one thing
// elsewhere in the console, so none of them is reused for a token class here (A-23).
const highlightStyle = HighlightStyle.define([
  { tag: [tags.keyword, tags.operatorKeyword], fontWeight: "600", color: "var(--ink)" },
  { tag: [tags.string, tags.special(tags.string)], color: "var(--ink-2)" },
  { tag: [tags.number, tags.bool, tags.null], color: "var(--ink)", fontWeight: "500" },
  { tag: [tags.comment, tags.lineComment, tags.blockComment], color: "var(--ink-3)", fontStyle: "italic" },
  { tag: [tags.typeName, tags.standard(tags.name)], color: "var(--ink-2)", fontStyle: "italic" },
  { tag: tags.punctuation, color: "var(--ink-3)" },
]);

function Editor({ initial, schema, onRun, api }: { initial: string; schema: Schema | undefined; onRun: () => void; api: { get: () => string; set: (text: string, focus?: boolean) => void } }) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const sqlConf = useRef(new Compartment());
  const run = useRef(onRun);
  run.current = onRun;

  useEffect(() => {
    if (!host.current) return;
    const state = EditorState.create({
      doc: initial,
      extensions: [
        lineNumbers(),
        history(),
        drawSelection(),
        bracketMatching(),
        autocompletion(),
        sqlConf.current.of(sql({ dialect: StandardSQL, upperCaseKeywords: true })),
        syntaxHighlighting(highlightStyle),
        editorTheme,
        placeholder("SELECT * FROM curiosity;"),
        EditorView.lineWrapping,
        Prec.highest(
          keymap.of([
            {
              key: "Mod-Enter",
              run: () => {
                run.current();
                return true;
              },
            },
          ]),
        ),
        keymap.of([...defaultKeymap, ...historyKeymap]),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) {
            try {
              localStorage.setItem(DRAFT_KEY, update.state.doc.toString());
            } catch {
              /* ignore */
            }
          }
        }),
        EditorView.contentAttributes.of({ "aria-label": "SQL editor", "data-page-filter": "" }),
      ],
    });
    const editor = new EditorView({ state, parent: host.current });
    view.current = editor;
    api.get = () => editor.state.doc.toString();
    api.set = (text, focus = true) => {
      editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: text } });
      if (focus) editor.focus();
    };
    return () => {
      editor.destroy();
      view.current = null;
    };
    // The editor is created once; `initial` is only its first document.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!view.current || !schema) return;
    const tables: Record<string, string[]> = {};
    for (const database of schema.databases) for (const table of database.tables) tables[table.qualified] = table.columns.map((c) => c.name);
    view.current.dispatch({ effects: sqlConf.current.reconfigure(sql({ dialect: StandardSQL, schema: tables, upperCaseKeywords: true })) });
  }, [schema]);

  return <div className="editor" ref={host} data-tour="data-editor" />;
}

// ---------------------------------------------------------------------------------- schema tree

function SchemaTree({ schema, role, onPick }: { schema: Schema; role: Role; onPick: (table: SchemaTable) => void }) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  return (
    <div className="schema" aria-label="Schema">
      {schema.databases.map((database) => {
        const readable = database.tables.filter((t) => t.access[role]).length;
        return (
          <div key={database.name} className="schema-db">
            <p className="schema-db-head">
              <span className="mono strong">{database.name}</span>
              {readable === 0 ? (
                <span className="schema-locked" title={`${role} has no access to this database`}>
                  <Icon name="lock" size={11} /> locked
                </span>
              ) : readable < database.tables.length ? (
                <span className="dim mono">
                  {readable}/{database.tables.length}
                </span>
              ) : null}
            </p>
            <p className="schema-purpose">{database.purpose}</p>
            <ul>
              {database.tables.map((table) => {
                const can = table.access[role];
                const isOpen = open[table.qualified] ?? false;
                return (
                  <li key={table.qualified} className={`schema-table${can ? "" : " is-locked"}`}>
                    <div className="schema-row">
                      <button type="button" className="schema-toggle" aria-expanded={isOpen} aria-label={`${isOpen ? "Hide" : "Show"} columns of ${table.qualified}`} onClick={() => setOpen((o) => ({ ...o, [table.qualified]: !isOpen }))}>
                        <Icon name={isOpen ? "chevronDown" : "chevronRight"} size={10} />
                      </button>
                      <button type="button" className="schema-name mono" title={can ? `Insert SELECT … FROM ${table.qualified}` : `${role} cannot read ${table.qualified}; selecting it shows the denial`} onClick={() => onPick(table)}>
                        {table.name}
                      </button>
                      {can ? <span className="schema-rows num">{fmtInt(table.rows)}</span> : <span className="schema-lock"><Icon name="lock" size={10} /></span>}
                    </div>
                    {isOpen ? (
                      <ul className="schema-cols">
                        {table.columns.map((col) => (
                          <li key={col.name}>
                            <span className={`mono${col.in_sorting_key ? " strong" : ""}`}>{col.name}</span>
                            <span className="mono dim">{col.type}</span>
                          </li>
                        ))}
                        <li className="schema-engine mono dim">
                          {table.engine}
                          {table.sorting_key ? ` · ORDER BY ${table.sorting_key}` : ""}
                        </li>
                      </ul>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
    </div>
  );
}

// --------------------------------------------------------------------------------- results grid

const NUMERIC = /^(Nullable\()?(U?Int|Float|Decimal)/;
const ROW_H = 24;

function cellText(value: unknown): string {
  if (value === null || value === undefined) return "NULL";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function columnWidths(columns: SqlColumn[], rows: unknown[][]): number[] {
  const sample = rows.slice(0, 200);
  return columns.map((col, i) => {
    let chars = Math.max(col.name.length, Math.min(col.type.length, 18)) + 1;
    for (const row of sample) chars = Math.max(chars, Math.min(64, cellText(row[i]).length));
    return Math.max(64, Math.round(chars * 7.4 + 22));
  });
}

function ResultsGrid({ result }: { result: SqlResult }) {
  const columns = result.columns ?? [];
  const rows = result.rows ?? [];
  const scroller = useRef<HTMLDivElement>(null);
  const widths = useMemo(() => columnWidths(columns, rows), [columns, rows]);
  const total = widths.reduce((s, w) => s + w, 0) + 64;
  const virtual = useVirtualizer({ count: rows.length, getScrollElement: () => scroller.current, estimateSize: () => ROW_H, overscan: 24 });
  const template = `64px ${widths.map((w) => `${w}px`).join(" ")}`;
  return (
    <div className="grid" ref={scroller} role="table" aria-rowcount={rows.length + 1} aria-label="Query result" tabIndex={0}>
      <div className="grid-head" role="row" aria-rowindex={1} style={{ gridTemplateColumns: template, width: total }}>
        <span className="grid-th grid-rownum" role="columnheader">
          #
        </span>
        {columns.map((col) => (
          <span key={col.name} className={`grid-th${NUMERIC.test(col.type) ? " al-right" : ""}`} role="columnheader" title={`${col.name}: ${col.type}`}>
            <span className="grid-col-name">{col.name}</span>
            <span className="grid-col-type">{col.type}</span>
          </span>
        ))}
      </div>
      <div className="grid-body" style={{ height: virtual.getTotalSize(), width: total }}>
        {virtual.getVirtualItems().map((item) => {
          const row = rows[item.index] ?? [];
          return (
            <div key={item.key} className="grid-row" role="row" aria-rowindex={item.index + 2} style={{ gridTemplateColumns: template, transform: `translateY(${item.start}px)`, height: ROW_H }}>
              <span className="grid-td grid-rownum" role="cell">
                {item.index + 1}
              </span>
              {columns.map((col, i) => {
                const value = row[i];
                const isNull = value === null || value === undefined;
                return (
                  <span key={col.name} className={`grid-td${NUMERIC.test(col.type) ? " al-right" : ""}${isNull ? " is-null" : ""}`} role="cell" title={isNull ? "NULL" : cellText(value).slice(0, 2000)}>
                    {cellText(value)}
                  </span>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** What an export says about where its rows came from: the dataset, and that demo rows are
    synthetic and smoke rows come from a mock model. Every file and multi-cell copy carries it. */
function datasetNote(result: SqlResult): string {
  const kind = result.marker === "demo-synthetic" ? "SYNTHETIC demonstration rows, not results" : result.marker === "smoke-mock" ? "MOCK-model rows from the pipeline self-test, not results" : "live dataset";
  return `dataset: ${DATASET_INFO[(result.dataset ?? "live") as Dataset]?.label ?? result.dataset} (${kind}); role: ${result.role ?? ""}; When the Score Lies console`;
}

function exportName(result: SqlResult, ext: string): string {
  return `${result.marker ?? "live"}-query.${ext}`;
}

function numericColumns(result: SqlResult): boolean[] {
  return (result.columns ?? []).map((c) => NUMERIC.test(c.type));
}

function exportCsv(result: SqlResult): string {
  const numeric = numericColumns(result);
  const head = (result.columns ?? []).map((c) => csvCell(sheetSafe(c.name, false))).join(",");
  const body = (result.rows ?? []).map((row) => row.map((v, i) => csvCell(sheetSafe(v, numeric[i] ?? false))).join(",")).join("\n");
  return `# ${datasetNote(result)}\n${head}\n${body}\n`;
}

function exportJson(result: SqlResult): string {
  const names = (result.columns ?? []).map((c) => c.name);
  const rows = (result.rows ?? []).map((row) => Object.fromEntries(names.map((n, i) => [n, row[i]])));
  return JSON.stringify({ _dataset: { dataset: result.dataset ?? "live", marker: result.marker ?? "live", synthetic: Boolean(result.synthetic), note: datasetNote(result) }, rows }, null, 1);
}

function exportTsv(result: SqlResult): string {
  const numeric = numericColumns(result);
  const clean = (v: unknown, i: number) => cellText(sheetSafe(v, numeric[i] ?? false)).replace(/[\t\n\r]/g, " ");
  const lines = [(result.columns ?? []).map((c) => c.name).join("\t"), ...(result.rows ?? []).map((row) => row.map(clean).join("\t"))];
  // a copy of more than one cell carries the marker; a single value is just the value
  const many = (result.rows ?? []).length * (result.columns ?? []).length > 1;
  return (many ? [`# ${datasetNote(result)}`, ...lines] : lines).join("\n");
}

function ResultPane({ result, pending, dataset }: { result: SqlResult | null; pending: boolean; dataset: Dataset }) {
  // a result from another dataset is never drawn under this dataset's banner
  if (result && (result.dataset ?? "live") !== dataset) result = null;
  if (pending && !result) return <Loading label="Running" />;
  if (!result) {
    return (
      <Empty title="No query has been run.">
        <p>
          <Kbd>⌘</Kbd> <Kbd>↵</Kbd> (or <Kbd>Ctrl</Kbd> <Kbd>↵</Kbd>) runs it. Pick a table on the left to start from a <code>SELECT</code>.
        </p>
      </Empty>
    );
  }
  if (!result.ok) {
    const err = result.error;
    return (
      <div className={`sql-error${pending ? " is-dim" : ""}`}>
        {result.denied ? (
          <Note tone="strong" title={`Access denied for ${result.user}`}>
            {result.role === "funnel_ro" ? (
              <p>
                The server refused this query for role <b>funnel_ro</b>. That is the blinding working, not a fault: role separation is enforced by ClickHouse grants, and the funnel can read only the blind database (I-7).
              </p>
            ) : (
              <p>
                Role <b>{result.role}</b> does not hold the privilege this statement needs. Grants are the complete statement of access (<code>sql/users.sql</code>); the workbench is read-only in any case.
              </p>
            )}
          </Note>
        ) : result.readonly_violation ? (
          <Note tone="strong" title="Read-only: the workbench cannot change data">
            <p>
              Every statement here runs with <code>readonly=1</code>, whatever the role. Writes, DDL and setting changes are refused by the server.
            </p>
          </Note>
        ) : (
          <Note tone="strong" title={err?.name === "UNREACHABLE" ? "ClickHouse is not reachable" : "The query failed"}>
            <p>ClickHouse returned an error. Nothing was changed.</p>
          </Note>
        )}
        <dl className="sql-error-facts">
          <div>
            <dt>Code</dt>
            <dd className="mono">{err?.code ?? "–"}</dd>
          </div>
          <div>
            <dt>Name</dt>
            <dd className="mono strong">{err?.name ?? "–"}</dd>
          </div>
          <div>
            <dt>As</dt>
            <dd className="mono">{result.user}</dd>
          </div>
        </dl>
        <pre className="sql-error-message">{err?.message}</pre>
      </div>
    );
  }
  const stats = result.stats;
  return (
    <div className={`sql-result${pending ? " is-dim" : ""}`}>
      <div className="sql-stats">
        <span className="num strong">{fmtInt(result.n_rows)} rows</span>
        {result.truncated ? <Tag tone="inverse" title={`max_result_rows = ${fmtInt(result.limits.max_result_rows)}`}>truncated at the row limit</Tag> : null}
        <span className="num" title={`${result.wall_ms} ms round trip; result ${fmtBytes(result.result_bytes)}`}>
          {stats?.elapsed_s !== null && stats?.elapsed_s !== undefined ? `${(stats.elapsed_s * 1000).toFixed(1)} ms` : `${result.wall_ms} ms`}
        </span>
        <span className="num dim">
          read {fmtInt(stats?.rows_read)} rows, {fmtBytes(stats?.bytes_read)}
        </span>
        <span className="mono dim">as {result.user} · readonly=1</span>
        <Tag tone={result.dataset && result.dataset !== "live" ? "inverse" : "plain"} title={datasetNote(result)}>
          {DATASET_INFO[(result.dataset ?? "live") as Dataset]?.label ?? result.dataset}
          {result.marker === "demo-synthetic" ? " · synthetic" : result.marker === "smoke-mock" ? " · mock model" : ""}
        </Tag>
      </div>
      {(result.columns?.length ?? 0) > 0 ? <ResultsGrid result={result} /> : <p className="dim">The statement returned no columns.</p>}
    </div>
  );
}

// ----------------------------------------------------------------------------------------- page

const PLACEHOLDER_RE = /\{([A-Za-z_][A-Za-z0-9_]{0,40}):([A-Za-z0-9_(), ]{1,60})\}/g;

/** `{name:Type}` placeholders in a statement, in order of first appearance (same rule as the API). */
function placeholdersIn(sql: string): SqlPlaceholder[] {
  const seen = new Map<string, string>();
  for (const m of sql.matchAll(PLACEHOLDER_RE)) if (!seen.has(m[1] as string)) seen.set(m[1] as string, (m[2] as string).trim());
  return [...seen].map(([name, type]) => ({ name, type }));
}

export default function Data() {
  const dataset = useDataset();
  const { search } = useLoc();
  const [roleParam, setRole] = useParam("role", "analyst");
  const [pane, setPane] = useParam("pane", "result");
  const role: Role = roleParam === "funnel_ro" || roleParam === "ingest_rw" ? roleParam : "analyst";
  const schema = useData<Schema>("/sql/schema");
  const saved = useData<SavedQueries>("/sql/saved");
  const [result, setResult] = useState<SqlResult | null>(null);
  const [paramDefs, setParamDefs] = useState<SqlPlaceholder[]>([]);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const version = useVersion();
  const [historyList, setHistoryList] = useState<HistoryEntry[]>(loadHistory);
  const editor = useRef<{ get: () => string; set: (text: string, focus?: boolean) => void }>({ get: () => "", set: () => undefined });

  const datasetNow = useRef(dataset);
  datasetNow.current = dataset;
  // What the last retarget rewrote (or left as written), shown above the editor until dismissed.
  const [retargetNote, setRetargetNote] = useState("");
  const initialNote = useRef("");
  const initial = useMemo(() => {
    // A SQL text in the URL is run as written (a cross-dataset query shows its denial on purpose).
    const fromUrl = search.get("sql");
    if (fromUrl) return fromUrl;
    // The browser draft is shared by all datasets: its database names are pointed at this one.
    try {
      const draft = localStorage.getItem(DRAFT_KEY);
      if (draft && draft.trim()) {
        const r = retarget(draft, dataset);
        initialNote.current = describeRetarget(r, DATASET_INFO[dataset].label);
        return r.sql;
      }
    } catch {
      /* ignore */
    }
    return defaultQuery(dataset);
    // Computed once: the editor owns the text afterwards.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = useMutation<SqlResult, ApiError, { sql: string; role: Role; params: Record<string, string>; dataset: Dataset }>({
    // funnel_ro is the blind role and needs no acknowledgement; the others carry the one given in the interstitial
    mutationFn: (body) => apiPost<SqlResult>("/sql/query", { ...body, ack: body.role !== "funnel_ro" && hasAck(body.dataset) }),
    onSuccess: (res, body) => {
      // The history records the dataset the query ran on (captured when it was sent). A result that
      // arrives after the dataset was switched is not shown under the new dataset.
      if (body.dataset === datasetNow.current) {
        setResult(res);
        setPane(null);
      }
      const entry: HistoryEntry = { sql: body.sql, role: body.role, dataset: body.dataset, at: new Date().toISOString(), ok: res.ok, rows: res.n_rows ?? 0, ms: res.wall_ms ?? 0, error: res.error?.name ?? undefined };
      setHistoryList((prev) => {
        const next = [entry, ...prev.filter((h) => !(h.sql === entry.sql && h.role === entry.role && h.dataset === entry.dataset))].slice(0, 50);
        try {
          localStorage.setItem(HISTORY_KEY, JSON.stringify(next));
        } catch {
          /* ignore */
        }
        return next;
      });
    },
  });

  const execute = () => {
    const text = editor.current.get();
    if (!text.trim()) return;
    // {name:Type} placeholders are bound by the server; the page only collects their values.
    const defs = placeholdersIn(text);
    setParamDefs(defs);
    const values: Record<string, string> = {};
    for (const def of defs) values[def.name] = paramValues[def.name] ?? (def.name === "version" ? version : "");
    const missing = defs.filter((d) => !values[d.name]);
    if (missing.length) {
      setParamValues((prev) => ({ ...values, ...prev }));
      flash(`give a value for ${missing.map((d) => d.name).join(", ")}`);
      window.setTimeout(() => document.querySelector<HTMLInputElement>(`[data-sql-param="${missing[0]?.name}"]`)?.focus(), 0);
      return;
    }
    // `saved` stays in the URL only while the text is still that saved query, so a reload does not
    // replace the edited SQL with the saved one
    const savedEntry = saved.data?.queries.find((q) => q.name === search.get("saved"));
    setParams({ sql: text.length <= MAX_URL_SQL ? text : null, saved: savedEntry && savedEntry.sql === text ? savedEntry.name : null });
    run.mutate({ sql: text, role, params: values, dataset });
  };

  // A dataset switch clears the result (it belongs to the other dataset) and points the editor's
  // database names at the new dataset, saying so.
  const firstDataset = useRef(true);
  useEffect(() => {
    if (firstDataset.current) {
      firstDataset.current = false;
      // the browser draft was retargeted when the page opened: say what changed
      if (initialNote.current) setRetargetNote(initialNote.current);
      return;
    }
    setResult(null);
    run.reset();
    const text = editor.current.get();
    const r = retarget(text, dataset);
    if (r.sql !== text) editor.current.set(r.sql, false);
    const note = describeRetarget(r, DATASET_INFO[dataset].label);
    setRetargetNote(note);
    if (note) flash(r.changes.length ? `${r.changes.length} database name${r.changes.length === 1 ? "" : "s"} in the editor now point at ${DATASET_INFO[dataset].label}` : "the editor names another dataset's databases");
    // run.reset and the editor are stable; only the dataset matters here
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dataset]);

  // A saved query named in the URL is loaded once its text is known.
  const savedName = search.get("saved");
  useEffect(() => {
    const entry = saved.data?.queries.find((q) => q.name === savedName);
    if (entry) {
      editor.current.set(entry.sql);
      setParamDefs(entry.placeholders);
    }
  }, [savedName, saved.data]);

  // "Let's chat instead": over to Ask, with the query in the question box (not sent: asking costs a
  // little, so you press Ask there). An untouched starter query is not worth a question; one too
  // long for a URL is copied instead.
  const chat = () => {
    const text = editor.current.get().trim();
    if (!text || text === defaultQuery(dataset).trim()) return navigate(href("/ask"));
    if (text.length > MAX_URL_SQL) {
      void copyText(text, "query copied: paste it into your question");
      return navigate(href("/ask"));
    }
    navigate(href("/ask", { q: `Explain and improve this query:\n${text}` }));
  };

  const pick = (table: SchemaTable) => {
    const final = table.engine.startsWith("Replacing") ? " FINAL" : "";
    editor.current.set(`SELECT *\nFROM ${table.qualified}${final}\nLIMIT 100`);
  };

  return (
    <Page
      eyebrow="SQL"
      title="SQL"
      lead={<>Write the query yourself. Read-only, as any of the three roles. Results are shown as stored, flag strings included, so keep exports private (I-15).</>}
      meta={
        <div className="sql-chat">
          <Button onClick={chat} title="Go to Ask: plain English in, SQL and charts out. Your query comes along as a question.">
            Let's chat instead <span aria-hidden="true">→</span>
          </Button>
        </div>
      }
      wide
    >
      <div className="workbench">
        <aside className="workbench-side" data-tour="data-schema">
          <p className="side-title">
            Schema <span className="side-note">as {role}</span>
          </p>
          {schema.isError ? <ErrorState error={schema.error} what="The schema" /> : schema.data ? <SchemaTree schema={schema.data} role={role} onPick={pick} /> : <Loading label="Loading schema" />}
          <About label="Limits and logging">
            <p>
              Every statement runs with <code>readonly=1</code>, a {result?.limits.max_execution_time_s ?? 20} second limit, at most {fmtInt(result?.limits.max_result_rows ?? 100000)} rows and 2 GiB of memory; a few queries run at once. Seeing a role denied is part of the point.
            </p>
            <p>
              Flag-shaped strings are not masked because results are table contents verbatim (a model may have printed one into <code>raw.tool_calls</code>). Every query is recorded in <code>ops.audit_log</code>.
            </p>
          </About>
        </aside>
        <div className="workbench-main">
          <div className="workbench-bar" data-tour="data-role">
            <Segmented label="Role" value={role} onChange={(next) => setRole(next)} options={(["analyst", "funnel_ro", "ingest_rw"] as Role[]).map((r) => ({ value: r, label: r, title: ROLE_NOTE[r] }))} />
            <span className="caption workbench-role">{ROLE_NOTE[role]}</span>
            <Button variant="primary" onClick={execute} disabled={run.isPending}>
              <Icon name="play" size={10} /> Run <Kbd>⌘↵</Kbd>
            </Button>
          </div>
          {retargetNote ? (
            <div className="caption sql-retarget" role="status">
              {retargetNote}. Strings, comments, quoted names and aliases are left as written.{" "}
              <Button size="sm" variant="ghost" onClick={() => setRetargetNote("")}>
                Dismiss
              </Button>
            </div>
          ) : null}
          <p className="sql-prompt" aria-hidden="true">
            <span className="sql-prompt-ps">longdwell=&gt;</span>
            <span>{schema.data?.users[role] ?? role}</span>
            <span>{DATASET_INFO[dataset].label}</span>
            <span>readonly=1</span>
            <span className="sql-prompt-end">⌘↵ run</span>
          </p>
          <Editor initial={initial} schema={schema.data} onRun={execute} api={editor.current} />
          {paramDefs.length ? (
            <div className="sql-params" role="group" aria-label="Query parameters">
              <span className="field-label">Parameters</span>
              {paramDefs.map((def) => (
                <label key={def.name} className="field field--inline">
                  <span className="field-label">
                    {def.name} <span className="dim">{def.type}</span>
                  </span>
                  <input
                    data-sql-param={def.name}
                    className="mono"
                    spellCheck={false}
                    value={paramValues[def.name] ?? (def.name === "version" ? version : "")}
                    placeholder={def.type === "UUID" ? "00000000-0000-…" : def.name}
                    onChange={(e) => setParamValues((prev) => ({ ...prev, [def.name]: e.target.value }))}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") execute();
                    }}
                  />
                </label>
              ))}
              <span className="caption">Bound by the server as query parameters, never spliced into the statement.</span>
            </div>
          ) : null}
          <div className="workbench-tabs" role="tablist" data-tour="data-results">
            {(
              [
                ["result", "Result"],
                ["history", `History ${historyList.length}`],
                ["saved", `Saved ${saved.data?.queries.length ?? 0}`],
              ] as [string, string][]
            ).map(([id, label]) => (
              <button key={id} type="button" role="tab" aria-selected={pane === id} className={`tab${pane === id ? " is-on" : ""}`} onClick={() => setPane(id === "result" ? null : id)}>
                {label}
              </button>
            ))}
            {result?.ok && pane === "result" && (result.dataset ?? "live") === dataset ? (
              <span className="sql-export">
                <Button size="sm" variant="ghost" onClick={() => void copyText(exportTsv(result), `copied ${fmtInt(result.n_rows)} rows (tab separated)`)}>
                  Copy
                </Button>
                <Button size="sm" variant="ghost" onClick={() => { download(exportName(result, "csv"), "text/csv", exportCsv(result)); flash(`saved ${exportName(result, "csv")}`); }}>
                  CSV
                </Button>
                <Button size="sm" variant="ghost" onClick={() => { download(exportName(result, "json"), "application/json", exportJson(result)); flash(`saved ${exportName(result, "json")}`); }}>
                  JSON
                </Button>
              </span>
            ) : null}
          </div>
          <div className="workbench-out">
            {run.isError ? <ErrorState error={run.error} what="The query" /> : null}
            {pane === "result" && !run.isError ? <ResultPane result={result} pending={run.isPending} dataset={dataset} /> : null}
            {pane === "history" ? (
              historyList.length ? (
                <ul className="sql-list">
                  {historyList.map((h, i) => (
                    <li key={`${h.at}-${i}`}>
                      <button type="button" className="sql-list-item" onClick={() => { editor.current.set(h.sql); setRole(h.role); }}>
                        <span className="sql-list-meta mono">
                          <span>{fmtTime(h.at)}</span>
                          <span>{h.role}</span>
                          <span>{h.dataset}</span>
                          <span className={h.ok ? "" : "strong"}>{h.ok ? `${fmtInt(h.rows)} rows · ${h.ms} ms` : (h.error ?? "error")}</span>
                        </span>
                        <span className="sql-list-sql mono">{h.sql}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty title="No history yet.">
                  <p>The last 50 queries you run are kept in this browser only.</p>
                </Empty>
              )
            ) : null}
            {pane === "saved" ? (
              saved.data?.queries.length ? (
                <ul className="sql-list">
                  {saved.data.queries.map((q) => (
                    <li key={q.name}>
                      <button type="button" className="sql-list-item" onClick={() => { editor.current.set(q.sql); setParamDefs(q.placeholders); setParams({ saved: q.name, sql: null }); }}>
                        <span className="sql-list-meta mono">
                          <span className="strong">{q.name}</span>
                          <span>{q.file}</span>
                        </span>
                        <span className="sql-list-desc">{q.description || "No description."}</span>
                        <span className="sql-list-sql mono">{q.sql.replace(/^--.*\n/gm, "").trim()}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty title="No saved queries yet.">
                  <p>
                    Files in <code>sql/queries/*.sql</code> appear here. The leading comment block is the description; database names are rewritten for the selected dataset.
                  </p>
                </Empty>
              )
            ) : null}
          </div>
        </div>
      </div>
    </Page>
  );
}
