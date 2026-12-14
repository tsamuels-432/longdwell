/* Shapes of GET /api/spend and POST /api/spend/refresh (console/api/routers/spend.py). Every figure
   is OpenRouter's own, analysis.metrics.spend's, or configs/budget.yaml's; nothing secret is in it. */

export interface SpendSnapshot {
  fetched_at: string;
  ok: boolean;
  error: string;
  usage_usd: number | null;
  usage_daily_usd: number | null;
  usage_monthly_usd: number | null;
  limit_usd: number | null;
  limit_reset: string;
  limit_remaining_usd: number | null;
  credits_total_usd: number | null;
  credits_used_usd: number | null;
  /** false for a fetch that could not be written to ops.spend_snapshots (shown, not kept) */
  stored?: boolean;
  label?: string;
  is_free_tier?: boolean | null;
}

export interface SpendRefresh {
  attempted: boolean;
  reason: "fresh" | "stale" | "forced" | "first" | "too_soon";
  stored: boolean;
  store_error: string | null;
  age_s: number | null;
  next_allowed_in_s: number | null;
  snapshot: SpendSnapshot | null;
}

export interface SpendGap {
  kind: "gap" | "failed" | "usage_drop";
  from: string;
  to: string;
  note: string;
  seconds?: number;
  count?: number;
}

export interface SpendLedger {
  dataset: string;
  source: string;
  error: string | null;
  total_usd: number | null;
  runs_usd: number | null;
  funnel_usd: number | null;
  n_runs: number | null;
  by_version: Record<string, number>;
}

export interface SpendCeiling {
  key: string;
  ceiling_usd: number;
  /** spend counted against this version as the Budget page counts it (funnel included); null when none or unknown */
  ledger_spent_usd: number | null;
  /** the funnel judge spend inside ledger_spent_usd (charged to v3, or v4 / v5) */
  funnel_usd: number | null;
  /** why this version's spend is unknown (ClickHouse down, a refused cost); null when known */
  unknown: string | null;
  pooled_with: string[];
  relevant: boolean;
  why: string;
}

export interface SpendData {
  source: string;
  scope: string;
  ops_database: string;
  throttle_s: number;
  force_min_s: number;
  gap_s: number;
  refresh: SpendRefresh;
  snapshots_error: string | null;
  /** where an unstored fetch on the page comes from: "this request", "an earlier fetch by this server", or null */
  unstored_source: string | null;
  latest: SpendSnapshot | null;
  latest_attempt: SpendSnapshot | null;
  series: SpendSnapshot[];
  gaps: SpendGap[];
  provider_limit: { limit_usd: number | null; limit_reset: string | null; limit_remaining_usd: number | null; note: string };
  ledger: SpendLedger;
  ceilings: SpendCeiling[];
  budget_error: string | null;
  unattributed: { usd: number | null; key_usage_usd: number | null; ledger_total_usd: number | null; note: string };
  account: {
    credits_total_usd: number | null;
    credits_used_usd: number | null;
    first_snapshot_at: string | null;
    used_since_first_snapshot_usd: number | null;
    note: string;
  };
  sources: Record<string, string>;
}
