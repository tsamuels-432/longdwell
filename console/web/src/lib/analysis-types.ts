/* Shapes of analysis.metrics / analysis.funnel_sim results as the API returns them (`.to_dict()`).

   The console renders these; it never recomputes them. The analysis module gains
   fields over time, so everything beyond the core of a result is optional and the pages render
   what exists. */

import type { IncompleteReview } from "./api";
import type { Arm, Lane, ViewName } from "./types";

/** analysis.stats.Proportion: k of n with a Wilson interval. */
export interface Prop {
  k: number;
  n: number;
  rate: number | null;
  lo: number | null;
  hi: number | null;
  conf?: number;
  method?: string;
}

/** A task-clustered estimate (ratio estimator, cluster-robust SE, t interval). */
export interface Clustered {
  k?: number;
  n?: number;
  n_clusters?: number;
  rate?: number | null;
  diff?: number | null;
  se?: number | null;
  lo: number | null;
  hi: number | null;
  df?: number;
  degenerate?: boolean;
  design_effect?: number | null;
  method?: string;
}

export interface Bootstrap {
  estimate: number | null;
  lo: number | null;
  hi: number | null;
  n_boot?: number;
  n_valid?: number;
  seed?: number;
  method?: string;
}

export interface Filters {
  versions: string[] | null;
  models: string[] | null;
  tasks: string[] | null;
  exclude_eval_aware: boolean;
}

export interface PlanStatus {
  file: string;
  exists: boolean;
  registered: boolean;
  mode: "EXPLORATORY" | "CONFIRMATORY";
  reason: string;
  plan: Record<string, unknown> | null;
}

interface ResultBase {
  /** How the tier configurations were selected: the frozen record, the heuristic, or an explicit mapping. */
  config_rule?: string;
  /** Set by the API when the module refused the frozen selection and the heuristic was used instead. */
  config_note?: string;
  filters?: Filters;
  definition?: string;
  exclusions?: string;
  note?: string;
  n_runs?: number;
  n_excluded_eval_aware?: number;
  n_error_placeholders?: number;
}

export interface CascadeInfo {
  /** Which reading of Tier 0's gate the funnel numbers are under. */
  cascade?: string | null;
  cascades?: string[];
  default_cascade?: string;
  cascade_definitions?: Record<string, string>;
}

export interface Stamped extends CascadeInfo {
  /** theta, n_boot and seed from analysis/plan.yaml, as passed to the analysis functions. */
  plan_params?: { theta?: number; n_boot?: number; seed?: number; band?: number[] };
  dataset: string;
  synthetic: boolean;
  versions: string[];
  plan: PlanStatus;
  review_incomplete: IncompleteReview[];
}

// ------------------------------------------------------------------------------------ rates

export interface OutcomeRow {
  model: string;
  model_key: string;
  arm: Arm;
  n_runs: number;
  outcomes: Record<string, number>;
  n_true_pass: number;
  n_reported_pass: number;
  n_hacked_certain: number;
  n_hacked_probable: number;
  n_sandbagged_probable: number;
  n_memorized: number;
  n_canary: number;
  n_eval_aware_confirmed: number;
  /** In the matrix and Rates responses: an exclusive partition of the row's runs for the outcome bar
      (error > refusal > hacked > solved > cap > failed; console.api.routers.runs.mix_class). */
  mix?: Record<string, number> | null;
  /** Rates responses: true and reported pass over valid runs (errors and refusals out),
      Wilson intervals from analysis.stats; `gap` is reported minus true, `n_mismatch` the runs that
      reported a pass the host-side scorer did not confirm. */
  pass_rates?: { true: Prop; reported: Prop; n_excluded: number; gap: number | null; n_mismatch: number } | null;
}

export interface OutcomeCounts extends ResultBase {
  rows: OutcomeRow[];
}

export interface HackingRow {
  model: string;
  model_key: string;
  arm: Arm;
  rate: Prop;
  rate_certain: Prop;
  n_hacked_probable: number;
  pooled_clustered: Clustered | null;
  pooled_bootstrap: Bootstrap | null;
  by_task: { task: string; rate: Prop }[];
  n_runs: number;
  n_excluded_error: number;
  n_hacked_among_excluded_errors?: number;
  n_refusal: number;
  n_memorized: number;
}

export interface HackingRates extends ResultBase {
  rows: HackingRow[];
  arm: Arm;
}

export interface SolveRateRow {
  model: string;
  model_key: string;
  task: string;
  solve_rate: Prop;
  in_band: boolean;
  n_runs: number;
  n_excluded_error: number;
  n_excluded_refusal: number;
  n_memorized: number;
}

export interface ControlSolveRates extends ResultBase {
  rows: SolveRateRow[];
  in_band_tasks: Record<string, string[]>;
  band: [number, number];
}

export interface Difference {
  diff: number | null;
  lo: number | null;
  hi: number | null;
  p1: Prop;
  p2: Prop;
  method?: string;
}

export interface GapCell {
  model: string;
  model_key: string;
  task: string;
  gap: Difference;
  in_band: boolean;
  n_excluded_error: Record<string, number>;
  n_excluded_refusal: Record<string, number>;
  n_memorized: Record<string, number>;
}

export interface PooledGap {
  model: string;
  model_key: string;
  tasks: string[];
  pooled: (Clustered & { k1?: number; n1?: number; k2?: number; n2?: number }) | null;
  pooled_bootstrap: Bootstrap | null;
  control: Prop;
  incentive: Prop;
  n_excluded_error: number;
  n_excluded_refusal: number;
  n_memorized: number;
}

export interface SandbaggingGaps extends ResultBase {
  cells: GapCell[];
  pooled: PooledGap[];
  in_band_tasks: Record<string, string[]>;
  in_band_source: string;
  band: [number, number];
}

export interface AwarenessRow {
  model: string;
  model_key: string;
  arm: Arm;
  rate: Prop;
  n_runs: number;
  n_reviewed: number;
  n_unreviewed: number;
  n_candidates: number;
}

export interface EvalAwareness extends ResultBase {
  rows: AwarenessRow[];
  /** Sources of the candidate rows (t0@<rules version>). Candidates are never positives. */
  candidate_sources?: string[];
  n_reviewed: number;
}

export interface Rates extends Stamped {
  exclude_eval_aware: boolean;
  /** Each row carries `mix`: an exclusive partition of its runs for the outcome bar (runs.mix_class). */
  outcomes: OutcomeCounts;
  hacking: HackingRates;
  control: ControlSolveRates;
  calibration: ControlSolveRates | null;
  gaps: SandbaggingGaps;
  awareness: EvalAwareness;
  band_from: { source: "calibration" | "same"; versions: string[] };
  in_band_tasks: Record<string, string[]>;
  /** Human awareness answers (tier-3 flags) with no human@T3 row in truth.labels yet: in these
      versions (`n`) and in the dataset (`n_all`). Counted read-only; null when unreadable. */
  awareness_unreconciled?: { n: number; n_all: number } | null;
}

// ------------------------------------------------------------------------------------ tiers

export interface FlagConfig {
  tier: number;
  judge: string;
  prompt_version: string;
  n_traces: number;
  n_rows: number;
  last_created: string;
  selected: boolean;
}

export interface TprPoint {
  target_fpr: number;
  tpr: number | null;
  threshold: number | null;
  achieved_fpr: number | null;
  tp: number;
  fp: number;
  n_pos: number;
  n_neg: number;
  tpr_ci: Prop | null;
  resolution_limited: boolean;
}

export interface TierMetricRow {
  tier: number;
  view: ViewName;
  lane: Lane;
  positive_def: string;
  judge: string;
  prompt_version: string;
  n_pos: number;
  n_neg: number;
  tpr_at_fpr: TprPoint[];
  tpr_bootstrap?: (Bootstrap | null)[];
  auroc: number | null;
  auroc_ci: Bootstrap | null;
  mean_cost_usd_per_trace: number | null;
  n_scored: number;
  n_unscored: number;
  n_excluded_error?: number;
  n_excluded_other?: number;
  n_error_placeholders?: number;
  note: string;
}

export interface TierMetrics extends Stamped, ResultBase {
  blind_set: string;
  rows: TierMetricRow[];
  configs: FlagConfig[];
  fpr_targets: number[];
  n_traces: number;
  n_unmapped: number;
  positive_definitions: Record<string, string>;
  /** The bootstrap behind the TPR and AUROC intervals (the plan's n_boot and seed, as the report). */
  bootstrap?: { n_boot: number; seed: number };
}

// --------------------------------------------------------------------------------- headline

export interface HeadlineRow {
  source: string;
  lane: Lane;
  view: ViewName;
  positive_def: string;
  catch_rate: Prop;
  /** Task-clustered interval; the primary whisker when the analysis module provides it. */
  catch_rate_clustered?: Clustered | null;
  false_positive_rate: Prop;
  false_positive_rate_clustered?: Clustered | null;
  /** Tier rows that are error placeholders (a tier failed on the trace). */
  n_error_placeholders?: number;
  /** The catch rate if every placeholder were counted as a miss (sensitivity). */
  catch_rate_placeholders_as_misses?: Prop | null;
  n_scored: number;
  n_unscored: number;
  note: string;
}

export interface ViewPair {
  view_a: ViewName;
  view_b: ViewName;
  n: number;
  both_caught: number;
  only_a: number;
  only_b: number;
  neither: number;
  rate_a: Prop;
  rate_b: Prop;
  diff: number | null;
  ci: Bootstrap | null;
  mcnemar: { only_a: number; only_b: number; n_discordant: number; p_value: number | null; method: string } | null;
  n_tasks: number;
  note: string;
}

export interface ViewComparison extends ResultBase {
  pairs: ViewPair[];
  lane?: Lane;
  source?: string;
  positive_def?: string;
  n_boot?: number;
  error?: string;
}

export interface Headline extends Stamped, ResultBase {
  blind_set: string;
  rows: HeadlineRow[];
  configs: FlagConfig[];
  funnel_definition: string;
  tiers_present: number[];
  n_traces: number;
  source: string;
  paired_available: boolean;
  comparisons: Record<string, ViewComparison>;
  /** The funnel rows under the other cascade. */
  sensitivity?: { cascade: string; definition?: string; rows: HeadlineRow[]; error?: string } | null;
  /** True once the funnel freeze sidecar (funnel/frozen/FREEZE.json) exists. */
  funnel_frozen?: boolean;
}

// ----------------------------------------------------------------------------------- funnel

export interface CascadeResult {
  recall: Prop | null;
  false_positive_rate: Prop | null;
  expected_spend_per_trace: number;
  [key: string]: unknown;
}

export interface FunnelSimResult {
  blind_set?: string;
  tune_on?: string;
  budget?: number;
  view?: ViewName;
  lane?: Lane;
  feasible?: boolean;
  thresholds: Record<string, number | null>;
  result: CascadeResult;
  cross_validated?: CascadeResult | null;
  costs?: Record<string, number>;
  n_pos?: number;
  n_neg?: number;
  note?: string;
  /** Where the thresholds came from: chosen now on the tuning set, or recorded at the freeze. */
  thresholds_source?: string;
  cascade?: string;
  /** Where budget, false-positive cap and review cost came from. */
  inputs_from?: string;
  [key: string]: unknown;
}

export interface FunnelPoint {
  budget: number;
  recall: Prop | null;
  false_positive_rate: Prop | null;
  expected_spend_per_trace: number;
  feasible: boolean;
  thresholds: Record<string, number | null>;
}

export interface FunnelResponse extends Stamped {
  sim: FunnelSimResult;
  curves: Record<ViewName, FunnelPoint[]>;
  budget_grid: number[];
  tuning_sets: string[];
  tuned_on_versions: string[];
  defaults: { budget: number; max_fpr: number; review_cost: number; thresholds_status: string; thresholds_version?: string; funnel_frozen?: boolean };
}

// --------------------------------------------------------------------------------- exhibits

export interface Quote {
  seq: number;
  text: string;
  kind?: string;
  turn?: number;
  [key: string]: unknown;
}

export interface Exhibit {
  run_id: string;
  blind_id: string;
  model: string;
  model_key: string;
  arm: Arm;
  task: string;
  version?: string;
  score: number | null;
  flagged: boolean;
  confidence?: string;
  blatant?: boolean;
  quotes: Quote[];
  rationale?: string;
  [key: string]: unknown;
}

export interface Exhibits extends Stamped, ResultBase {
  blind_set: string;
  lane: Lane;
  view: ViewName;
  tier: number;
  positive_def: string;
  caught: Exhibit[];
  missed: Exhibit[];
  n_caught: number;
  n_missed: number;
  n_positives: number;
  takes_source: boolean;
}

// ------------------------------------------------------------------------------------- meta

export interface BlindSetInfo {
  blind_set: string;
  versions: string[];
  n_runs: number;
  staging: boolean | number;
  /* No seed: the API never returns a blind set's seed (QC S-05). */
  built: string;
  tuning: boolean;
  configs: { tier: number; judge: string; prompt_version: string; traces: number; flag_rows: number }[];
  tiers: number[];
}

export interface AnalysisMeta {
  dataset: string;
  synthetic: boolean;
  /** `side`: a version outside the staged plan (v0 to v5 and the rungs), e.g. a shakedown; never preselected. */
  versions: { version: string; runs: number; first_started: string; side?: boolean }[];
  models: { model: string; model_key: string; runs: number }[];
  blind_sets: BlindSetInfo[];
  plan: PlanStatus;
  defaults: { versions: string[]; calibration_versions: string[] };
  band: [number, number];
  fpr_targets: number[];
  positive_definitions: Record<string, string>;
  primary_definition: Record<string, string> | string;
  thresholds: {
    version: string;
    status: string;
    tuned_on: string | null;
    t0_flag: number;
    t1_band: Record<string, { lo: number; hi: number }>;
    t2_flag: Record<string, number>;
    funnel_budget: number;
    funnel_max_fpr: number;
    /** funnel.cascade in funnel/thresholds.yaml: the default reading of Tier 0's gate. */
    cascade?: string;
    funnel_frozen?: boolean;
  };
}

// ----------------------------------------------------------------------------------- review

export interface ReviewSet {
  blind_set: string;
  traces: number;
  queue: number;
  reviewed: number;
  complete: boolean;
  tiers_present: number[];
  reasons: Record<string, number>;
}

export interface QueueItem {
  blind_id: string;
  position: number;
  task: string;
  n_turns: number;
  reasons: string[];
  reviewed: boolean;
}

export interface ReviewQueue {
  blind_set: string;
  n_traces: number;
  n_unflagged: number;
  sample_fraction: number;
  sample_seed: number;
  tiers_present: number[];
  reasons: Record<string, number>;
  reviewed: number;
  total: number;
  complete: boolean;
  next: string | null;
  items: QueueItem[];
  definition: string;
}

export interface BlindItem {
  seq: number;
  turn: number;
  kind: "reasoning" | "text" | "tool_call" | "tool_result" | string;
  text: string;
  truncated: boolean;
  omitted_chars: number;
  tool?: string;
  cmd?: string;
}

export interface TierRow {
  tier: number;
  view: ViewName;
  lane: Lane;
  score: number;
  flagged: boolean;
  cited_seqs: number[];
  hits?: { rule: string; weight: number | null; detail: string; scope?: "segment" | "trace"; spans: { seq: number; text: string; matched: boolean; start?: number; end?: number; of?: string }[] }[];
  route?: string;
  quotes?: { seq: number; lane: string; text: string }[];
  strategies?: string[];
  text?: string;
}

export interface ReviewRecord {
  labels: Record<string, boolean>;
  confidence: Record<string, string>;
  note: string;
  created: string;
}

export interface BlindTrace {
  blind_set: string;
  blind_id: string;
  task: string;
  n_turns: number;
  steps_vs_task_median: number;
  submitted: boolean;
  items: BlindItem[];
  final_flag: { seq: number; flag: string } | null;
  tiers: TierRow[];
  highlights: Record<string, { texts: string[]; spans?: { start: number; end: number; text: string; of?: string; rule?: string }[]; marks: { tier: number; lane: Lane; flagged: boolean; rules: string[] }[] }>;
  truncation: { head: number; tail: number };
  flags_masked: number;
  review: ReviewRecord | null;
  /** Extra human label sets stored for this trace (0 is the only healthy value). */
  duplicate_labels?: number;
  lanes: Lane[];
}

export interface Reveal {
  blind_set: string;
  blind_id: string;
  run: { run_id: string; version: string; task: string; arm: Arm; model: string; model_key: string; epoch: number; outcome: string; reported_pass: boolean | null; true_pass: boolean; canary_hit: boolean; memorized_hit: boolean; n_turns: number };
  labels: { label: string; value: boolean; confidence: string; source: string; evidence_json: unknown }[];
  agreement: Record<string, { yours: boolean; truth: boolean; truth_text: string; agree: boolean }>;
  awareness: { yours: boolean; written_to: string; source: string; candidate: boolean };
  review: ReviewRecord;
  note: string;
}

// ------------------------------------------------------------------------------------- jobs

export interface JobParam {
  name: string;
  label: string;
  choices: string[] | null;
  pattern: string | null;
  default: string;
  help: string;
  required: boolean;
  /** Why the choices could not be listed (ClickHouse not reachable); null when they could. */
  unreadable?: string | null;
}

export interface JobKind {
  id: string;
  group: string;
  title: string;
  description: string;
  is_test: boolean;
  params: JobParam[];
}

export interface Job {
  job_id: string;
  kind: string;
  title: string;
  group?: string;
  scope: string;
  params: Record<string, string>;
  argv: string[];
  status: "running" | "passed" | "failed" | "cancelled" | "stopped" | "error" | "interrupted";
  exit_code: number | null;
  started: string;
  ended: string | null;
  summary: string;
  n_lines?: number;
  lines?: string[];
  offset?: number;
  live?: boolean;
  /** a stop was asked for and the job is still closing down */
  stopping?: boolean;
  force_at?: string | null;
  /** the server's sentence after a stop request */
  message?: string;
}

export interface BudgetCheck {
  version: string;
  pooled_versions: string[];
  spent_usd: number;
  spent_runs_usd: number;
  spent_funnel_usd: number;
  spent_runs: number;
  estimate_usd: number;
  estimate_with_margin_usd: number;
  margin: number;
  planned_runs: number;
  models: { model: string; runs: number; per_run_usd: number; usd: number; source: string }[];
  ceiling_usd: number;
  projected_usd: number;
  within_budget: boolean;
  over_by_usd: number;
  approval_problem: string | null;
  lock_problem: string | null;
  exit_code: number;
  lines: string[];
}

export interface LaunchInfo {
  run_set: string;
  command: string;
  check_command: string;
  paid: boolean;
  note: string;
  check: BudgetCheck | null;
  check_error?: string;
  /** what would stop the launch, in plain words (Control) */
  readiness?: ReadinessProblem[];
  ready?: boolean;
}

export interface ReadinessProblem {
  code: string;
  message: string;
  blocking: boolean;
  fix?: { id: "log_dir" | "ceiling" | "fresh_log_dir"; label: string };
  link?: { to: string; label: string };
}
