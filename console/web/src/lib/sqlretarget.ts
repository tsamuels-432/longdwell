/* Point the SQL workbench's database names at another dataset (QC R-D-01).

   A query written on DEMO reads `demo_raw.runs`; switched to SMOKE it should read `smoke_raw.runs`,
   and on LIVE `raw.runs`. Only database names in a table position are rewritten:

   * `<db>.<table>` right after FROM, JOIN, TABLE, INTO, DESCRIBE / DESC or EXISTS, or after a comma
     in a FROM list (`FROM a, raw.b`);
   * a bare `<db>` after `SHOW TABLES FROM|IN`, `DATABASE` or `USE`.

   Never inside a '…' string, a "…" or `…` quoted identifier, a -- or /* … *\/ comment, never a part of
   a longer identifier (`raw_x`, `x.raw.y`), and never a table alias (`SELECT blind.score … AS blind`).
   A qualified name elsewhere that carries ANOTHER dataset's prefix (`demo_raw.runs.run_id` in a
   SELECT list) is left as written and reported in `skipped`, so the page can say so.

   Pure and dependency free so `console/web/tests/sqlretarget.test.ts` runs it with plain
   `node` (type stripping), no bundler. */

export const DATABASES = ["raw", "truth", "blind_staging", "blind", "ops"] as const;

export interface RetargetChange {
  from: string;
  to: string;
  line: number;
}

export interface RetargetResult {
  sql: string;
  changes: RetargetChange[];
  /** database-like names with another dataset's prefix that are not in a table position: left as written */
  skipped: RetargetChange[];
}

type Tok = { kind: "word" | "punct"; text: string; start: number; end: number };

const TABLE_KEYWORDS = new Set(["FROM", "JOIN", "TABLE", "INTO", "DESCRIBE", "DESC", "EXISTS"]);
const BARE_DB_KEYWORDS = new Set(["DATABASE", "USE"]);
// Keywords that end a FROM list: a comma after one of these is not a table position.
const CLAUSE_KEYWORDS = new Set(["SELECT", "WHERE", "PREWHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "ON", "USING", "SETTINGS", "UNION", "WITH", "FORMAT", "WINDOW", "QUALIFY", "ARRAY", "SAMPLE", "VALUES", "SET"]);

function isIdentStart(ch: string): boolean {
  return /[A-Za-z_]/.test(ch);
}

function isIdentPart(ch: string): boolean {
  return /[A-Za-z0-9_]/.test(ch);
}

/** Skip a quoted run starting at `i` (the opening quote). Handles a doubled quote and a backslash escape. */
function skipQuoted(sql: string, i: number): number {
  const q = sql[i];
  let j = i + 1;
  while (j < sql.length) {
    const ch = sql[j];
    if (ch === "\\") {
      j += 2;
      continue;
    }
    if (ch === q) {
      if (sql[j + 1] === q) {
        j += 2;
        continue;
      }
      return j + 1;
    }
    j += 1;
  }
  return sql.length;
}

/** Skip a block comment starting at `i` ("/*"). ClickHouse block comments nest. */
function skipBlockComment(sql: string, i: number): number {
  let depth = 0;
  let j = i;
  while (j < sql.length) {
    if (sql.startsWith("/*", j)) {
      depth += 1;
      j += 2;
    } else if (sql.startsWith("*/", j)) {
      depth -= 1;
      j += 2;
      if (depth === 0) return j;
    } else {
      j += 1;
    }
  }
  return sql.length;
}

/** Words and punctuation outside strings, quoted identifiers and comments. A quoted identifier is a
    "punct" token (so it is never a database name we rewrite, and still breaks a word sequence). */
export function tokenize(sql: string): Tok[] {
  const out: Tok[] = [];
  let i = 0;
  while (i < sql.length) {
    const ch = sql[i] as string;
    if (ch === "'" ) {
      i = skipQuoted(sql, i);
    } else if (ch === '"' || ch === "`") {
      const end = skipQuoted(sql, i);
      out.push({ kind: "punct", text: sql.slice(i, end), start: i, end });
      i = end;
    } else if (sql.startsWith("--", i)) {
      const nl = sql.indexOf("\n", i);
      i = nl < 0 ? sql.length : nl + 1;
    } else if (sql.startsWith("/*", i)) {
      i = skipBlockComment(sql, i);
    } else if (/\s/.test(ch)) {
      i += 1;
    } else if (isIdentStart(ch)) {
      let j = i + 1;
      while (j < sql.length && isIdentPart(sql[j] as string)) j += 1;
      out.push({ kind: "word", text: sql.slice(i, j), start: i, end: j });
      i = j;
    } else if (/[0-9]/.test(ch)) {
      // a number (1e3, 0x1F, 1.5): never an identifier, so `1.raw` cannot be read as one
      let j = i + 1;
      while (j < sql.length && /[A-Za-z0-9_.]/.test(sql[j] as string)) j += 1;
      out.push({ kind: "punct", text: sql.slice(i, j), start: i, end: j });
      i = j;
    } else {
      out.push({ kind: "punct", text: ch, start: i, end: i + 1 });
      i += 1;
    }
  }
  return out;
}

function escapeRe(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Rewrite the database names of `sql` to `prefix` (e.g. "smoke_", or "" for LIVE). `knownPrefixes`
    are every dataset's prefix (the empty one may be included). */
export function retargetSql(sql: string, prefix: string, knownPrefixes: readonly string[]): RetargetResult {
  const prefixes = [...new Set(knownPrefixes.filter(Boolean))].sort((a, b) => b.length - a.length);
  const dbRe = new RegExp(`^(${prefixes.map(escapeRe).join("|")})?(${DATABASES.join("|")})$`);
  const toks = tokenize(sql);
  const edits: { start: number; end: number; text: string }[] = [];
  const changes: RetargetChange[] = [];
  const skipped: RetargetChange[] = [];
  const lineOf = (offset: number) => sql.slice(0, offset).split("\n").length;
  let clause = "";
  for (let k = 0; k < toks.length; k++) {
    const tok = toks[k] as Tok;
    const prev = toks[k - 1];
    const prev2 = toks[k - 2];
    const upper = tok.kind === "word" ? tok.text.toUpperCase() : "";
    const m = tok.kind === "word" ? dbRe.exec(tok.text) : null;
    // part of a qualified name (`x.raw`): never a database
    const afterDot = !!prev && prev.text === "." && prev.end === tok.start;
    const next = toks[k + 1];
    const next2 = toks[k + 2];
    const qualified = !!next && next.text === "." && next.start === tok.end && !!next2 && next2.start === next.end && (next2.kind === "word" || /^["`]/.test(next2.text));
    if (m && !afterDot) {
      const prevUpper = prev?.kind === "word" ? prev.text.toUpperCase() : prev?.text ?? "";
      const tablePos = qualified && (TABLE_KEYWORDS.has(prevUpper) || (prevUpper === "," && clause === "FROM"));
      const prev2Upper = prev2?.kind === "word" ? prev2.text.toUpperCase() : "";
      const barePos = !qualified && (BARE_DB_KEYWORDS.has(prevUpper) || ((prevUpper === "FROM" || prevUpper === "IN") && prev2Upper === "TABLES"));
      const db = m[2] as string;
      const target = `${prefix}${db}`;
      if (tablePos || barePos) {
        if (tok.text !== target) {
          edits.push({ start: tok.start, end: tok.end, text: target });
          changes.push({ from: tok.text, to: target, line: lineOf(tok.start) });
        }
      } else if (qualified && m[1] && m[1] !== prefix) {
        skipped.push({ from: tok.text, to: target, line: lineOf(tok.start) });
      }
    }
    if (upper === "FROM" || upper === "JOIN") clause = "FROM";
    else if (CLAUSE_KEYWORDS.has(upper)) clause = upper;
  }
  let out = sql;
  for (const edit of edits.reverse()) out = out.slice(0, edit.start) + edit.text + out.slice(edit.end);
  return { sql: out, changes, skipped };
}

/** One line for the page: what was rewritten (and what was left as written). Empty when nothing was. */
export function describeRetarget(result: RetargetResult, datasetLabel: string): string {
  const group = (list: RetargetChange[]) => {
    const by = new Map<string, number[]>();
    for (const c of list) by.set(`${c.from} → ${c.to}`, [...(by.get(`${c.from} → ${c.to}`) ?? []), c.line]);
    return [...by.entries()].map(([pair, lines]) => `${pair} (line ${[...new Set(lines)].join(", ")})`).join("; ");
  };
  const parts: string[] = [];
  if (result.changes.length) parts.push(`database names pointed at ${datasetLabel}: ${group(result.changes)}`);
  if (result.skipped.length) parts.push(`left as written (not a FROM / JOIN table): ${result.skipped.map((s) => `${s.from} (line ${s.line})`).join(", ")}`);
  return parts.join(". ");
}
