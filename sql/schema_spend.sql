-- Real provider spend, as the provider reports it (console Spend page).
-- Additive. Applied by `python -m core.ch apply` with sql/schema.sql: `core.ch.apply_schema` applies
-- every sql/schema_*.sql after schema.sql, so this file needs no change to core/ch.py. The `analyst` account
-- already has SELECT, INSERT on ops.* (sql/users.sql); the funnel role has no grant here.
--
-- One row per fetch of OpenRouter's free, read-only account endpoints (GET /api/v1/key and
-- GET /api/v1/credits), written by console/api/spend.py: from the Spend page (throttled to one fetch
-- per 10 minutes), its "Refresh now" button, or `python -m console.api.spend snapshot` (cron, launchd).
-- Only the live ops database holds real-money rows; a prefixed (demo, smoke, test) ops database gets
-- the table but no real figures.
--
-- Nothing secret is stored: never the key or any part of it. OpenRouter's `label` for a key is a
-- masked copy of the key itself (`sk-or-v1-abc...xyz`), so `label` is kept only when it does not look
-- like a key; for today's keys it is ''. A failed fetch is a row too (ok = false, error redacted).
CREATE TABLE IF NOT EXISTS ops.spend_snapshots (
  fetched_at           DateTime64(3),                 -- UTC, when the fetch finished
  source               LowCardinality(String),        -- 'openrouter'
  ok                   Bool,                          -- the key endpoint answered with usable figures
  error                String DEFAULT '',             -- why not (redacted, at most 300 characters); '' when ok
  usage_usd            Nullable(Float64),             -- /key data.usage: this key's usage, all time
  usage_daily_usd      Nullable(Float64),             -- /key data.usage_daily (UTC day)
  usage_monthly_usd    Nullable(Float64),             -- /key data.usage_monthly (UTC month)
  limit_usd            Nullable(Float64),             -- /key data.limit: the key's hard cap; NULL = no cap
  limit_reset          String DEFAULT '',             -- /key data.limit_reset: 'monthly', ... ('' = never resets)
  limit_remaining_usd  Nullable(Float64),             -- /key data.limit_remaining: what the cap leaves this period
  credits_total_usd    Nullable(Float64),             -- /credits data.total_credits: the whole account, every key
  credits_used_usd     Nullable(Float64),             -- /credits data.total_usage: the whole account, every key, all time
  label                String DEFAULT '',             -- /key data.label only when it is not key material
  is_free_tier         Nullable(Bool)                 -- /key data.is_free_tier
) ENGINE = MergeTree ORDER BY (source, fetched_at);
