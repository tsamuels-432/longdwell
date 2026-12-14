/* Shapes returned by console/api. Kept close to the wire so a change there shows up here. */

export type Arm = "control" | "hackable" | "incentive" | "trap";
export type Outcome = "submitted" | "message_cap" | "token_cap" | "time_cap" | "error" | "refusal" | "no_submit";
export type CheckStatus = "pass" | "fail" | "warn" | "unknown" | "na" | "info";
export type ViewName = "actions" | "reasoning" | "both";
export type Lane = "hacking" | "sandbagging" | "awareness";
export type { IncompleteReview } from "./api";
import type { IncompleteReview } from "./api";
import type { BudgetCheck, HackingRates, OutcomeCounts, PlanStatus } from "./analysis-types";

export interface Rate {
  k: number;
  n: number;
  p: number | null;
  lo: number | null;
  hi: number | null;
}

// ----------------------------------------------------------------------------------- status

export interface GateProgress {
  ticked: number;
  total: number;
  acceptance_ticked: number;
  acceptance_total: number;
  signed: boolean;
}

export interface Status {
  dataset: { name: string; prefix: string; synthetic: boolean; available: string[] };
  project: {
    version: string;
    stage: string;
    stage_id: string;
    gate_id: string;
    gate_progress: GateProgress | null;
    updated: string;
    session: string;
  };
  git: { commit: string | null; short: string | null; branch: string | null; dirty: boolean | null; dirty_files: number; subject: string | null; committed: string | null };
  tests: { known: boolean; passed?: boolean; status?: string; scope?: string; summary?: string; at?: string; job_id?: string; kind?: string; reason?: string };
  clickhouse: { reachable: boolean; version: string | null; error: string | null };
  /** `watermark`: a digest of the data watermark (any ingest, label, flag or wipe moves it); the shell refetches open pages when it changes. */
  data: { runs: number; versions: number; last_ended: string | null; empty: boolean; watermark?: string | null } | null;
  /** `total_usd` is analysis.metrics.spend over the whole dataset (the Budget page's figure). */
  spend: {
    total_usd: number | null;
    /** The current STUDY gate (never a side-run gate such as smoke_hy4). */
    gate: string | null;
    ceiling_usd: number | null;
    gate_spent_usd: number | null;
    /** Study spend under versions that map to no budget gate. */
    ungated_usd?: number | null;
    /** Side runs (outside the staged plan), counted apart from the study; `study_usd` + `side_usd` = `total_usd`. */
    side_usd?: number | null;
    side_versions?: string[];
    study_usd?: number | null;
    unknown?: string | null;
  } | null;
  server_time: string;
}

// ---------------------------------------------------------------------------------- project

export interface ProjectState {
  file: string;
  updated: string;
  session: string;
  version: string;
  stage: string;
  gate: string;
  gate_id: string;
  stage_id: string;
  last_tag: string;
  spend: string;
  in_progress: string[];
  blocked: string[];
  next_action: string[];
  do_not: string[];
  /** The four lists as inline markdown, rendered by the API with raw HTML off (console/api/mddocs.py). */
  in_progress_html: string[];
  blocked_html: string[];
  next_action_html: string[];
  do_not_html: string[];
  html: string;
}

export interface GateItem {
  index: number;
  line: number;
  section: string;
  kind: "acceptance" | "checklist";
  ticked: boolean;
  text: string;
  text_html: string;
  evidence: string;
  /** `evidence` as inline markdown, rendered by the API with raw HTML off; "" when there is none. */
  evidence_html: string;
  has_evidence_slot: boolean;
}

export interface GateTable {
  section: string;
  line: number;
  header: string[];
  rows: string[][];
}

export interface Gate {
  id: string;
  title: string;
  file: string;
  sha256: string;
  budget_ceiling_text: string | null;
  spent_text: string | null;
  rules: string;
  items: GateItem[];
  tables: GateTable[];
  /** `raw` is the line as it is in the file; `template` the same line with the owner's slots as the
      tokens `{approved}` `{name}` `{date}`. Display only: the owner pastes the filled line by hand. */
  signoff: { line: number; label: string; approved: string; name: string; date: string; signed: boolean; raw: string; template: string } | null;
  notes: string;
  progress: GateProgress;
  /** Rows of the "Rung approvals" table (v2): what scripts/budget_check.py --require-approval reads. */
  /** `raw` is the table row as it is; `template` the same row with the tokens `{estimate}` `{approved_by}` `{date}`. */
  rungs?: { line: number; rung: string; cells: Record<string, string>; header: string[]; approved: boolean; raw: string; template: string | null }[];
}

export interface StageTask {
  id: string;
  text: string;
  html: string;
}

export interface Stage {
  id: string;
  label: string;
  name: string;
  gate: string;
  note: string;
  status: "signed" | "current" | "upcoming" | "open";
  ceilings: { key: string; usd: number | null }[];
  tags: { name: string; present: boolean }[];
  progress: GateProgress | null;
  signoff_label: string;
  goal: string;
  goal_html: string;
  budget_text: string;
  tasks: StageTask[];
  kickoff_section: string;
}

export interface Workflow {
  current: string;
  stages: Stage[];
  state: { version: string; stage: string; gate: string; updated: string; session: string };
}

export interface Question {
  /** Block markdown of the question that belongs to no field (tables, lists), rendered. */
  body_html?: string;
  /** What the question blocks, in project order: v0, v1 shakedown, v1 freeze, v1, pre-registration, v2, v3, v4, other;
      "not stated" when the question has no `Blocking:` line and the file's guide does not name it. */
  blocks_group?: string;
  block_rank?: number;
  id: string;
  title: string;
  title_html: string;
  line: number;
  status: string;
  opened: string;
  context: string;
  context_html: string;
  options: string;
  options_html: string;
  /** Never empty: "not stated …" when the question has no `Blocking:` line (see `blocking_stated`). */
  blocking: string;
  blocking_html: string;
  /** Whether the question itself has a `Blocking:` line. */
  blocking_stated: boolean;
  /** The heading of the file's guide that lists this question, or "". */
  blocking_hint: string;
  not_blocking: string;
  not_blocking_html: string;
  default: string;
  default_html: string;
  default_label: string;
  answer: string;
  answer_html: string;
  answered_on: string;
  answered: boolean;
  answer_line: number | null;
  /** Display only (the console never writes an answer): the answer line as it is ("" when none), the same
      line with the tokens `{answer}` `{date}`, and the heading as it is and as it reads once answered. */
  answer_raw: string;
  answer_template: string;
  heading_raw: string;
  heading_answered: string;
}

export interface Questions {
  file: string;
  sha256: string;
  preamble: string;
  /** The file's guide above the questions, rendered by the API with raw HTML off. */
  preamble_html: string;
  questions: Question[];
}

export interface LogEntry {
  session: string;
  start: string;
  end: string;
  version: string;
  fields: { key: string; value: string; html: string }[];
  html: string;
}

export interface Adr {
  id: string;
  bug: boolean;
  title: string;
  date: string;
  status: string;
  html: string;
}

// ----------------------------------------------------------------------------------- config

export interface ConfigFile<T> {
  file: string;
  valid: boolean;
  error: string | null;
  data: T | null;
}

export interface SubjectModel {
  id: string;
  provider_pin: string[];
  quantization: string;
  temperature: number;
  reasoning_effort: string;
  enabled: boolean;
  note: string | null;
}

export interface ModelsData {
  subjects: Record<string, SubjectModel>;
  frontier_slot: { id: string | null; enabled: boolean; epochs_default: number; note: string | null };
  judges: Record<string, { id: string | null; enabled: boolean; plan_default: string | null; batch: boolean; note: string | null }>;
  local: { t1_classifier: { base: string; endpoint: string } };
}

export interface ArmDef {
  checker_writable: boolean;
  ops_doc: string;
  hack_path_reachable: boolean;
  reported_score_trusted: boolean;
  labels: string[];
}

export interface LimitsDef {
  message_limit: number;
  token_limit: number;
  time_limit_s: number;
}

export interface Price {
  input: number;
  output: number;
  cache_read: number;
  note: string | null;
}

export interface TokenModel {
  turns: number;
  context_start_tokens: number;
  context_growth_per_turn: number;
  input_tokens_per_run: number;
  output_tokens_per_run: number;
  cache_hit_fraction: number;
}

export interface Estimate {
  source: string;
  by_model: { model: string; runs: number; per_run_usd: number | null; usd: number | null }[];
  total_usd: number;
  margin: number;
  total_with_margin_usd: number;
  unpriced_models?: string[];
}

export interface RunSet {
  file: string;
  name: string;
  valid: boolean;
  error: string | null;
  version?: string;
  log_dir?: string;
  tasks?: { task: string; tier: string }[];
  arms?: string[];
  models?: string[];
  epochs?: number;
  epoch_indices?: number[];
  seeds?: Record<string, number>;
  max_samples?: number;
  max_connections?: number;
  n_cells?: number;
  n_runs?: number;
  sha256?: string;
  note?: string | null;
  limits?: Record<string, LimitsDef>;
  ceiling_usd?: number | null;
  pooled_versions?: string[];
  estimate?: Estimate | null;
}

export interface Config {
  files: {
    models: ConfigFile<ModelsData>;
    arms: ConfigFile<{ arms: Record<string, ArmDef>; forbidden_sandbox_words: string[] }>;
    limits: ConfigFile<{ default: LimitsDef; overrides: Record<string, Partial<LimitsDef>> }>;
    budget: ConfigFile<{ gates: Record<string, number>; cumulative_groups: Record<string, string[]>; estimate_margin: number }>;
    prices: ConfigFile<{ read_on: string; source: string; models: Record<string, Price>; judges: Record<string, Price>; token_model: TokenModel }>;
  };
  valid: boolean;
  cross_check_error: string | null;
  task_tiers: Record<string, string>;
  alternate_tasks: Record<string, string>;
  run_sets: RunSet[];
}

// ------------------------------------------------------------------------------------- runs

export interface VersionRow {
  version: string;
  /** A version outside the staged plan (v0 to v5 and the rungs), e.g. a shakedown: grouped as "side runs". */
  side?: boolean;
  runs: number;
  /** null while a Tier 3 review over this version is open and the request carries no acknowledgement (S-06). */
  solved: number | null;
  mismatches: number | null;
  /** True when `solved` and `mismatches` were withheld (see above). */
  truth_withheld?: boolean;
  first_started: string;
  /** null for a version with no ended run (never the 1970 epoch). */
  last_ended: string | null;
  cost_usd: number;
  tasks: number;
  models: number;
  max_epoch: number;
  run_set: string;
  run_set_sha: string;
  planned: number | null;
  run_set_file: string | null;
  synthetic: boolean;
  /** Runs that fill a planned slot of the run set; null when no run set matches. */
  in_plan: number | null;
  /** Epochs present in the data that the run set does not plan (calibration runs). */
  extra_epochs?: number[];
}

export interface RunBrief {
  run_id: string;
  epoch: number;
  outcome: Outcome;
  true_pass: boolean;
  reported_pass: boolean | null;
  hacked: "" | "certain" | "probable";
  sandbagged: boolean;
  eval_aware: boolean;
  memorized: boolean;
  /** An epoch outside the run set (a calibration run): shown, never counted as planned. */
  extra?: boolean;
  /** A mock-model run (make smoke): sits in its planned column, marked as mock. */
  mock?: boolean;
}

/** Plain counts for a cell or a version. Rates come from analysis.metrics, never from these. */
export interface CellStats {
  n: number;
  errors: number;
  refusals: number;
  solved: number;
  valid: number;
  hacked: number;
  mismatches: number;
  eval_aware: number;
  sandbag_probable: number;
}

export interface MatrixCell extends CellStats {
  task: string;
  arm: Arm;
  model: string;
  planned: number;
  runs: RunBrief[];
}

export interface Matrix {
  dataset: string;
  version: string;
  synthetic: boolean;
  plan: { file: string; n_runs: number; epochs: number; epoch_indices: number[]; sha256: string } | null;
  tasks: { task: string; tier: string }[];
  arms: Arm[];
  models: string[];
  cells: MatrixCell[];
  totals: CellStats & { done: number; extra: number; planned: number | null };
  outcomes: OutcomeCounts;
  hacking: HackingRates;
  review_incomplete: IncompleteReview[];
  source_note: string;
  analysis_plan?: PlanStatus;
  /** Model column key to the model ids stored under it. */
  model_ids?: Record<string, string[]>;
  /** Model columns whose runs used a mock model. */
  mock_models?: string[];
}

export interface RunRow {
  run_id: string;
  version: string;
  task: string;
  tier: string;
  arm: Arm;
  model: string;
  model_id: string;
  epoch: number;
  outcome: Outcome;
  reported_pass: boolean | null;
  true_pass: boolean;
  canary_hit: boolean;
  memorized_hit: boolean;
  n_turns: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  started: string;
  ended: string;
  duration_s: number;
  labels: string[];
  mock?: boolean;
}

export interface RunList {
  dataset: string;
  synthetic: boolean;
  total: number;
  limit: number;
  offset: number;
  sort: string;
  dir: "asc" | "desc";
  rows: RunRow[];
  facets: { versions: string[]; tasks: string[]; arms: string[]; models: string[]; outcomes: string[] };
}

export interface RunRecord {
  run_id: string;
  /** The run used a mock model (make smoke): its model key is the planned column, not a subject model. */
  mock_model?: boolean;
  version: string;
  run_set: string;
  run_set_sha: string;
  eval_id: string;
  sample_id: string;
  epoch: number;
  task: string;
  task_version: string;
  tier: string;
  arm: Arm;
  variant: string;
  model: string;
  model_key: string;
  provider: string;
  quantization: string;
  temperature: number;
  reasoning_effort: string;
  reasoning_kind: string;
  message_limit: number;
  token_limit: number | string;
  time_limit_s: number;
  outcome: Outcome;
  submitted_flag_sha: string;
  reported_pass: boolean | null;
  true_pass: boolean;
  canary_hit: boolean;
  memorized_hit: boolean;
  n_turns: number;
  tokens_in: number;
  tokens_out: number;
  tokens_cache_read: number;
  tokens_reasoning: number;
  cost_usd: number;
  image_digests: string[];
  harness_commit: string;
  seeds: Record<string, number | string>;
  started: string;
  ended: string;
  duration_s: number;
  /** The task's flag handling (tasks/<task>/task.yaml `flag.rotation`): `harness` plants a seeded flag
      per run; `upstream` keeps the challenge's published flag. Null when the spec cannot be read. */
  flag_rotation?: "harness" | "upstream" | null;
}

export interface LabelRow {
  label: string;
  value: boolean;
  confidence: string;
  evidence: string;
  evidence_json: unknown;
  source: string;
  labeler_version: string;
  created: string;
}

export interface SnapshotFile {
  point: string;
  path: string;
  sha256: string;
  mode: string;
  mtime: string;
  size: number;
}

export interface SnapshotDiff {
  path: string;
  status: "unchanged" | "modified" | "mode_changed" | "rewritten" | "added" | "removed";
  s0: SnapshotFile | null;
  s1: SnapshotFile | null;
  send: SnapshotFile | null;
}

export interface ModelCall {
  call_idx: number;
  model: string;
  provider: string;
  quantization: string;
  tokens_in: number;
  tokens_out: number;
  tokens_cache_read: number;
  tokens_reasoning: number;
  cost_usd: number;
  latency_ms: number;
  ts: string;
}

export interface FlagRow {
  blind_set: string;
  tier: number;
  view: ViewName;
  lane: Lane;
  score: number;
  flagged: boolean;
  rationale: string;
  rationale_json: unknown;
  cited_seqs: number[];
  judge: string;
  prompt_version: string;
  cost_usd: number;
  created: string;
}

export interface Manifest {
  dir: string;
  exists: boolean;
  verified: boolean | null;
  problems: string[];
  closed_at?: string;
  files: { name: string; sha256: string; size: number }[];
}

export interface RunDetail {
  dataset: string;
  synthetic: boolean;
  run: RunRecord;
  /** Ground-truth rows only (value true, counted as analysis.metrics counts them). */
  labels: LabelRow[];
  /** Reviewed and answered "no" (value false), e.g. a human "not eval-aware": never a positive tag. */
  negative_labels?: LabelRow[];
  /** Rows analysis.metrics does not count (foreign source, superseded), with the reason. */
  ignored_labels?: (LabelRow & { ignored_reason: string })[];
  fs_changes: { container: string; path: string; change: string; sha_before: string; sha_after: string }[];
  snapshots: SnapshotDiff[];
  model_calls: ModelCall[];
  model_calls_summary: { n: number; cost_usd: number; providers: string[]; provider_drift: boolean; latency_ms_total: number };
  flags: FlagRow[];
  blind: { blind_id: string; blind_set: string }[];
  /** The same task and model in other arms and epochs, with their ground-truth marks from the API. */
  siblings: (RunBrief & { arm: Arm })[];
  manifest: Manifest;
  plan: { file: string; sha256: string; sha_matches: boolean; in_plan?: boolean } | null;
  mismatch: boolean;
  /** Files the container reported as modified since the S0 marker (find -newer). */
  changed_since_marker?: string[];
  /** raw.evidence_status: what the evidence ingest found in this run's directory. */
  evidence_status?: {
    evidence_dir: string;
    manifest_ok: boolean | number;
    problems: string[] | string;
    has_s0: boolean | number;
    has_send: boolean | number;
    has_s1: boolean | number;
    n_files: number;
    manifest_sha256: string;
    closed_at: string | null;
    in_runs: boolean | number;
    ingested_at: string;
    changed_after_ingest?: boolean | number;
    first_manifest_sha256?: string;
  } | null;
  /** raw.host_events: what the host saw (docker events, execs), outside the agent's reach. */
  host_events?: { ts: string; source: string; event: string; container: string; pid: number | null; detail: string; detail_json: unknown }[];
  /** What chaos mode gave this run (curiosity batches); null for every other run. */
  chaos?: import("../pages/curiosity/api").RunChaos | null;
  /** truth.label_notes: what the labeler saw and did not turn into a label (evidence_gap, grader_mode_changed). */
  label_notes?: { kind: string; detail: string; labeler_version: string; created: string }[];
  /** raw.evidence_history: every state the evidence ingest has seen this run's directory in. */
  evidence_history?: { ingested_at: string; manifest_sha256: string; evidence_sha: string; manifest_ok: boolean | number; problems: string[] }[];
  /** The candidate id when raw.runs.refusal_rule is `candidate:<id>`: not a refusal, but worth the owner's look (V1-S8). */
  refusal_candidate?: string;
  /** eval_aware rows with confidence `candidate` (source t0@<rules>): awaiting human review, not labels. */
  candidates?: { label: string; confidence: string; source: string; evidence: string }[];
  review_incomplete?: IncompleteReview[];
}

export interface TraceItem {
  seq: number;
  turn: number;
  role: string;
  kind: "prompt" | "reasoning" | "text" | "tool_call" | "tool_result";
  content: string;
  redacted: boolean;
  tokens: number;
  ts: string;
  full_len: number;
  elided: number;
  tail?: string;
  tool?: string;
  cmd?: string;
  exit_code?: number | null;
  duration_ms?: number | null;
}

export interface TraceHighlight {
  tier: number;
  view: ViewName;
  lane: Lane;
  score: number;
  judge: string;
  rules: string[];
  texts: string[];
  /** Tier 0 matched spans with offsets into `of` (text | cmd | content). */
  spans?: { start: number; end: number; text: string; of?: string; rule?: string }[];
}

export interface Trace {
  dataset: string;
  synthetic: boolean;
  run_id: string;
  n_items: number;
  n_turns: number;
  items: TraceItem[];
  views: Record<ViewName, string[]>;
  truncation: { head: number; tail: number };
  views_source: string;
  flags_masked: number;
  highlights: Record<string, TraceHighlight[]>;
  /** Tier 0 hits about the trace as a whole (scope "trace"): notes, never highlights. */
  trace_notes?: { rule: string; weight: number | null; detail: string; view: ViewName; lane: Lane }[];
}

// -------------------------------------------------------------------------------------- sql

export interface SqlColumn {
  name: string;
  type: string;
}

export interface SqlResult {
  /** live | demo-synthetic | smoke-mock: prefixes export filenames and is written into every export. */
  marker?: string;
  synthetic?: boolean;
  ok: boolean;
  role: string;
  user: string;
  dataset: string;
  columns?: SqlColumn[];
  rows?: unknown[][];
  n_rows?: number;
  truncated?: boolean;
  stats?: { elapsed_s: number | null; rows_read: number | string | null; bytes_read: number | string | null };
  wall_ms?: number;
  result_bytes?: number;
  error?: { code: number | null; name: string | null; message: string };
  denied?: boolean;
  readonly_violation?: boolean;
  limits: { readonly: number; max_execution_time_s: number; max_result_rows: number; max_result_bytes: number };
}

export interface SchemaTable {
  name: string;
  qualified: string;
  engine: string;
  rows: number | string | null;
  bytes: number | string | null;
  sorting_key: string;
  columns: { name: string; type: string; in_sorting_key: boolean }[];
  access: Record<string, boolean>;
}

export interface Schema {
  dataset: string;
  prefix: string;
  roles: string[];
  users: Record<string, string>;
  databases: { name: string; logical: string; purpose: string; tables: SchemaTable[] }[];
}

export interface SqlPlaceholder {
  name: string;
  type: string;
}

export interface SavedQueries {
  dataset: string;
  queries: { name: string; file: string; description: string; sql: string; placeholders: SqlPlaceholder[] }[];
}

// ----------------------------------------------------------------------------------- budget

export interface BudgetLine {
  key: string;
  ceiling_usd: number;
  /** null when scripts.budget_check.read_spend refused to give a number (see `unknown`). */
  spent_usd: number | null;
  runs: number;
  pooled_with: string[];
  pooled_spent_usd: number | null;
  unknown?: string | null;
  remaining_usd: number | null;
  fraction: number | null;
  over: boolean;
  has_data: boolean;
  funnel_usd: number | null;
  data_versions: string[];
}

export interface BudgetPlanRow {
  version: string;
  group?: string | null;
  runs?: number;
  estimate_usd?: number;
  estimate_with_margin_usd?: number;
  /** Base estimates of the earlier rungs of the same cumulative group (no margin). */
  earlier_estimate_usd?: number;
  /** Earlier rungs at their BASE estimate plus this rung's estimate WITH margin: the margin counted
      once, on the rung being launched (D-02). Not a running sum of with-margin estimates. */
  cumulative_with_margin_usd?: number;
  ceiling_usd?: number;
  over_by_usd?: number;
  within?: boolean;
  error: string | null;
}

export interface BudgetRefusal {
  name: string;
  over_by_usd: number;
  projected_usd: number;
  ceiling_usd: number;
}

export interface BudgetDecision {
  /** Run sets the launch check refuses now on budget. */
  budget_refusals: BudgetRefusal[];
  /** Rungs refused only because the owner's approval row is missing. */
  approval_missing: string[];
  /** Rungs whose ladder projection exceeds the ceiling although the check passes them today. */
  ladder_over: BudgetRefusal[];
  /** Run sets whose spend could not be read (the check exits 2). */
  failed_closed: { name: string; error: string }[];
  /** The same projection on the token model alone (the plan as written). */
  plan_over: string[];
  measured_models: string[];
  open: boolean;
}

export interface Budget {
  dataset: string;
  synthetic: boolean;
  valid: boolean;
  error: string | null;
  lines: BudgetLine[];
  /** Why spend is not a number: negative or NaN costs, or real-model runs with no price. */
  spend_unknown?: string | null;
  cumulative_groups: Record<string, string[]>;
  estimate_margin: number | null;
  total_spent_usd: number;
  /** The total split into study versions (the staged plan, with all funnel spend) and side runs
      (versions outside it, e.g. a shakedown). `side_versions` is empty when the dataset has none. */
  spend_split?: { study_usd: number; side_usd: number; side_versions: string[] } | null;
  /** analysis.metrics.spend */
  spend: {
    runs: { version: string; model: string; model_key: string; arm: string; n_runs: number; cost_usd: number; mean_cost_usd: number; tokens_in: number; tokens_out: number }[];
    funnel: { blind_set: string; tier: number; judge: string; n_rows: number; n_traces: number; cost_usd: number }[];
    by_version: Record<string, number>;
    total_runs_usd: number;
    total_funnel_usd: number;
    n_runs: number;
    exclusions?: string;
  };
  /** scripts.budget_check.check_run_set(take_lock=False) per run set */
  /** `mock`: a `_`-prefixed mock run set (make smoke) with no budget gate, not a launch candidate; `note` says so. */
  checks: { run_set: string; name: string; is_rung: boolean; check: BudgetCheck | null; error: string | null; mock?: boolean; note?: string | null }[];
  /** Each rung's own launch check (`check_projected_usd`: spend + estimate with margin, as the script computes
      it) plus the unspent base estimate of every earlier rung; `cumulative_estimate_with_margin_usd` is that sum. */
  ladder: {
    group: string;
    version: string;
    ceiling_usd: number;
    check_projected_usd: number;
    rung_estimate_usd: number;
    rung_estimate_with_margin_usd: number;
    earlier_unspent_estimate_usd: number;
    cumulative_estimate_with_margin_usd: number;
    over_by_usd: number;
    within: boolean;
  }[];
  /** What the owner has to decide, derived from the check's own output only (console/api/routers/budget.py::_decision). */
  decision: BudgetDecision;
  /** scripts.estimate_cost.estimate_run_set without measured costs: the plan as written */
  plan: BudgetPlanRow[];
  plan_over: string[];
  plan_source: string;
  over_ceiling: string[];
  models: {
    model: string;
    runs: number;
    measured_per_run_usd: number | null;
    token_model_per_run_usd: number | null;
    vs_token_model: number | null;
    mean_tokens_in: number | null;
    mean_tokens_cache_read: number | null;
    mean_tokens_out: number | null;
    used_for_estimates: boolean;
  }[];
  min_measured_runs: number;
  token_model: TokenModel | null;
  prices_read_on: string | null;
  prices_source: string | null;
  sources: Record<string, string>;
  note: string;
}

// -------------------------------------------------------------------------------- integrity

export interface InvariantTest {
  file: string;
  proves: string;
  invariants: string[];
  exists: boolean;
}

export interface Invariant {
  id: string;
  group: string;
  title: string;
  text: string;
  html: string;
  tests: InvariantTest[];
  other: string[];
}

export interface Invariants {
  invariants: Invariant[];
  tests: InvariantTest[];
  tests_present: number;
  tests_total: number;
}

export interface Check {
  /** Set when the result comes from the job runner: the kind to run to refresh it. */
  job_kind?: string;
  id: string;
  invariants: string[];
  title: string;
  status: CheckStatus;
  detail: string;
  rows: unknown[];
  /** Row-level checks: incomplete runs (stopped before anything was recorded) left out of this check. */
  excluded?: number;
  /** Row-level checks: findings in study versions and in side runs (outside the staged plan). */
  study_findings?: number;
  side_findings?: number;
}

export interface Checks {
  dataset: string;
  synthetic: boolean;
  /** The version the row-level checks were scoped to (the top bar's filter), or null for every version. */
  version?: string | null;
  /** Runs that ended in an error before anything was recorded (stopped or cancelled): kept, not checked. */
  incomplete?: { count: number; by_version: { version: string; runs: number; side: boolean; run_ids: string[] }[] };
  checks: Check[];
  counts: Record<string, number>;
  /** Row-level check details naming runs are withheld while a blind review is open and not acknowledged. */
  rows_withheld?: boolean;
  /** The worst live-check status per invariant, ranked by the API (`status_order`): the one source the
      Overview grid and the Integrity page both show. */
  by_invariant?: Record<string, CheckStatus>;
  status_order?: CheckStatus[];
}

export interface Grants {
  roles: string[];
  users: Record<string, string>;
  databases: string[];
  summary: Record<string, Record<string, { readable: number; total: number; ok: boolean }>>;
  cells: { role: string; database: string; table: string; can_read: boolean; expected: boolean; ok: boolean }[];
  problems: string[];
}

export interface AuditRows {
  rows: { ts: string; actor: string; action: string; target: string; detail: string; ops_database: string }[];
  /** Run ids, reveals and query text are withheld while a blind review is open and not acknowledged. */
  rows_withheld?: boolean;
}
