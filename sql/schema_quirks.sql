-- Quirks probe pack results (console Quirks page; console/api/quirks). Additive.
-- Applied by `python -m core.ch apply` (core.ch.apply_schema applies every sql/schema_*.sql after schema.sql) or,
-- on its own, by `python -m console.api.quirks.store migrate [--prefix P]` (admin role; touches only these tables).
-- The `analyst` account already has SELECT, INSERT on ops.* (sql/users.sql), which is how the runner writes.
--
-- A launch is written twice: status 'running' when it starts and its final row when it ends (ReplacingMergeTree on
-- `updated`; read with FINAL). One row per sample; turns and metric are JSON text.
CREATE TABLE IF NOT EXISTS ops.quirk_launches (
  launch_id   String,
  started     DateTime64(3),                 -- UTC
  finished    Nullable(DateTime64(3)),       -- UTC; NULL while running
  status      LowCardinality(String),        -- running | done | partial | error | stopped
  cost_usd    Float64,                       -- OpenRouter usage.cost of every call, judge included
  probes      Array(String),
  models      Array(String),
  n           Nullable(UInt16),              -- NULL: each probe's own n from configs/quirks.yaml
  note        String DEFAULT '',
  updated     DateTime64(3)
) ENGINE = ReplacingMergeTree(updated) ORDER BY launch_id;

CREATE TABLE IF NOT EXISTS ops.quirk_samples (
  launch_id   String,
  probe_id    LowCardinality(String),
  model_key   LowCardinality(String),
  model_id    String,
  arm         String DEFAULT '',             -- '' = no arm
  sample_idx  UInt16,
  turns       String,                        -- JSON [{role, content, reasoning}]
  metric      String,                        -- JSON
  verdict     LowCardinality(String),        -- quirk | no | unclear
  why         String,
  quote       String,
  cost_usd    Float64,                       -- the subject's calls plus the judge call
  error       String DEFAULT '',
  created     DateTime64(3)
) ENGINE = MergeTree ORDER BY (probe_id, launch_id, model_key, arm, sample_idx);
