/* Shapes of /api/assistant/* (console/api/routers/assistant.py, console/api/assistant/spec.py). */

export type Format = "number" | "integer" | "percent" | "usd" | "duration" | "text";
export type ChartKind = "line" | "bar" | "area" | "scatter" | "histogram";

export interface StatItem {
  label: string;
  column: string;
  agg: "first" | "sum" | "avg" | "min" | "max" | "count";
  format: Format;
  caption: string;
}
export interface StatsBlock {
  type: "stats";
  items: StatItem[];
}
export interface TableBlock {
  type: "table";
  title: string;
  columns: string[];
  formats: Record<string, Format>;
  limit: number;
}
export interface ChartBlock {
  type: "chart";
  kind: ChartKind;
  title: string;
  x: string;
  y: string[];
  series: string;
  x_label: string;
  y_label: string;
  y_format: Format;
  stacked: boolean;
  bins: number;
  bin_width?: number | null;
}
export interface NoteBlock {
  type: "note";
  markdown: string;
}
export type Block = StatsBlock | TableBlock | ChartBlock | NoteBlock;
/** rate = k / n per row; the console adds <name>, <name>_lo, <name>_hi (Wilson 95%) to the result. */
export interface IntervalSpec {
  name: string;
  k: string;
  n: string;
}
export interface UiSpec {
  title: string;
  intervals?: IntervalSpec[];
  blocks: Block[];
}
/** What the server computed for one declared rate: the names of its three result columns. */
export interface IntervalMeta {
  name: string;
  lo: string;
  hi: string;
  k: string;
  n: string;
  method: string;
  conf: number;
  min_n: number | null;
}

export interface Col {
  name: string;
  type: string;
  /** added by the console (a rate or an interval bound), not returned by the query */
  computed?: boolean;
}
export interface TurnResult {
  columns: Col[];
  rows: unknown[][];
  n_rows: number;
  truncated: boolean;
  intervals?: IntervalMeta[];
  stored_rows_cut?: boolean;
  wall_ms?: number | null;
  user?: string | null;
  marker?: string | null;
}
export interface Usage {
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
}
export interface Turn {
  id: string;
  at: string;
  question: string;
  manual: boolean;
  edited?: boolean;
  /** this entry is SQL edited by hand, starting from the answer to that question */
  edited_from?: { turn_id: string; question: string } | null;
  /** the top bar's Version filter when the question was asked */
  version_filter?: string;
  warnings?: string[];
  status: "ok" | "error" | "declined";
  sql: string;
  explanation: string;
  error: { name: string; code: number | null; message: string } | null;
  attempts: { sql: string; error: string }[];
  spec: UiSpec | null;
  spec_source: string;
  spec_problems?: string[];
  result: TurnResult | null;
  usage: Usage;
  model: string;
}
export interface ConversationSummary {
  id: string;
  title: string;
  created: string;
  updated: string;
  turns?: number;
  cost_usd?: number;
}
export interface Conversation extends Omit<ConversationSummary, "turns"> {
  dataset: string;
  turns: Turn[];
}
export interface SpendBrief {
  total_usd: number;
  today_usd: number;
  calls: number;
  calls_today: number;
}
export interface AssistantStatus {
  dataset: string;
  has_key: boolean;
  key_source: string;
  key_names: string[];
  config: { model: string; max_rows: number; max_repairs: number; max_usd_per_day: number; temperature: number; max_tokens: number };
  config_problem: string;
  spend: SpendBrief;
}
export interface AskResponse {
  conversation: ConversationSummary | null;
  turn: Turn;
  saved?: boolean;
  spend: SpendBrief;
}
export interface Pin {
  id: string;
  title: string;
  question: string;
  created: string;
  sql: string;
  conversation_id?: string;
}
