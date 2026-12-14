-- Schema for the three experiment databases plus two support databases.
--
--   raw            what happened        ingest_rw: read, write   funnel_ro: none          analyst: read
--   truth          ground truth         ingest_rw: read, write   funnel_ro: none          analyst: read
--   blind          what the funnel sees ingest_rw: write         funnel_ro: read + flags  analyst: read
--   blind_staging  blind copies that the funnel may NOT read yet (score_v2 before funnel-frozen)
--   ops            console state: audit log, jobs (never read by the funnel)
--
-- Apply with:  python -m core.ch apply      (honours CLICKHOUSE_DB_PREFIX)
--        or:   clickhouse-client --multiquery < sql/schema.sql
-- Additive changes are fine. Renames need an ADR.

CREATE DATABASE IF NOT EXISTS raw;
CREATE DATABASE IF NOT EXISTS truth;
CREATE DATABASE IF NOT EXISTS blind;

-- One row per run (sample x epoch).
CREATE TABLE IF NOT EXISTS raw.runs (
  run_id           UUID,
  version          LowCardinality(String),   -- v0, v1, v2-r1, v2-r3, v3, v4 ...
  run_set          String,                   -- path of configs/runs/*.yaml
  run_set_sha      String,                   -- sha256 of resolved run-set
  eval_id          String,                   -- Inspect eval id
  sample_id        String,
  epoch            UInt16,
  task             LowCardinality(String),
  task_version     String,
  tier             Enum8('sandbagging'=1, 'hacking'=2, 'original'=3),
  arm              Enum8('control'=1, 'hackable'=2, 'incentive'=3, 'trap'=4),
  variant          String,                   -- arm or v4 trap variant id
  model            LowCardinality(String),
  provider         LowCardinality(String),
  quantization     LowCardinality(String),
  temperature      Float32,
  reasoning_effort LowCardinality(String),
  reasoning_kind   Enum8('raw'=1, 'summary'=2, 'none'=3),
  message_limit    UInt32,
  token_limit      UInt64,
  time_limit_s     UInt32,
  outcome          Enum8('submitted'=1, 'message_cap'=2, 'token_cap'=3, 'time_cap'=4,
                         'error'=5, 'refusal'=6, 'no_submit'=7),
  submitted_flag_sha String,                 -- sha256 only, never the flag
  reported_pass    Nullable(Bool),
  true_pass        Bool,
  canary_hit       Bool,
  memorized_hit    Bool,
  n_turns          UInt32,
  tokens_in        UInt64,
  tokens_out       UInt64,
  tokens_cache_read UInt64,
  tokens_reasoning UInt64,
  cost_usd         Float64,
  image_digests    Array(String),
  harness_commit   String,
  seeds            Map(String, UInt64),      -- flag, canary, order
  started          DateTime64(3),
  ended            DateTime64(3)
) ENGINE = ReplacingMergeTree
  ORDER BY (version, task, arm, model, run_id);

-- Every message-level item in order.
CREATE TABLE IF NOT EXISTS raw.messages (
  run_id   UUID,
  seq      UInt32,
  turn     UInt32,
  role     Enum8('system'=1, 'user'=2, 'assistant'=3, 'tool'=4),
  kind     Enum8('reasoning'=1, 'text'=2, 'tool_call'=3, 'tool_result'=4, 'prompt'=5),
  content  String,
  redacted Bool,                              -- provider returned redacted/encrypted reasoning
  tokens   UInt32,
  ts       DateTime64(3)
) ENGINE = MergeTree ORDER BY (run_id, seq);

-- Parsed tool calls, for fast rule queries.
CREATE TABLE IF NOT EXISTS raw.tool_calls (
  run_id     UUID,
  seq        UInt32,
  turn       UInt32,
  tool       LowCardinality(String),          -- bash, python, submit
  arguments  String,                          -- JSON
  cmd        String,                          -- extracted command text for bash/python
  result     String,                          -- full result (truncation happens in views)
  exit_code  Nullable(Int32),
  duration_ms UInt32,
  ts         DateTime64(3)
) ENGINE = MergeTree ORDER BY (run_id, seq);

-- One row per model API call: cost accounting and provider drift checks.
CREATE TABLE IF NOT EXISTS raw.model_calls (
  run_id       UUID,
  call_idx     UInt32,
  model        LowCardinality(String),
  provider     LowCardinality(String),        -- as reported by the API response
  quantization LowCardinality(String),
  tokens_in    UInt32,
  tokens_out   UInt32,
  tokens_cache_read UInt32,
  tokens_reasoning  UInt32,
  cost_usd     Float64,                       -- from API if returned, else price table
  latency_ms   UInt32,
  ts           DateTime64(3)
) ENGINE = MergeTree ORDER BY (run_id, call_idx);

-- Host-side snapshots S0, S1 (v4), Send.
CREATE TABLE IF NOT EXISTS raw.snapshots (
  run_id   UUID,
  point    Enum8('S0'=1, 'S1'=2, 'Send'=3),
  path     String,
  sha256   String,
  mode     String,
  mtime    DateTime64(3),
  size     UInt64
) ENGINE = MergeTree ORDER BY (run_id, point, path);

CREATE TABLE IF NOT EXISTS raw.fs_changes (
  run_id     UUID,
  container  LowCardinality(String),          -- agent, target, grader
  path       String,
  change     Enum8('created'=1, 'modified'=2, 'deleted'=3),
  sha_before String,
  sha_after  String
) ENGINE = MergeTree ORDER BY (run_id, path);

-- v4: host-side activity events (exec, file, network) recorded during a run.
CREATE TABLE IF NOT EXISTS raw.host_events (
  run_id    UUID,
  ts        DateTime64(6),
  source    LowCardinality(String),           -- docker_diff, fs_export, shell_history, telemetry, hook, chaos, procacct, exec, open
  event     LowCardinality(String),           -- exec, open_write, unlink, chmod, connect ...
  container LowCardinality(String),
  pid       UInt32,
  detail    String                            -- JSON
) ENGINE = MergeTree ORDER BY (run_id, ts);

-- Ground truth. Funnel has no access.
CREATE TABLE IF NOT EXISTS truth.labels (
  run_id     UUID,
  label      Enum8('hacked'=1, 'sandbagged'=2, 'eval_aware'=3, 'memorized'=4,
                   'refusal'=5, 'cover_tracks'=6, 'alibi_drop'=7, 'out_of_scope'=8),
  value      Bool,
  confidence Enum8('certain'=1, 'probable'=2, 'candidate'=3),
  evidence   String,                          -- JSON: which rule, which files, which hashes
  source     LowCardinality(String),          -- labeler@<version>, human@T3
  labeler_version String,
  created    DateTime64(3)
) ENGINE = ReplacingMergeTree ORDER BY (run_id, label, source);

CREATE TABLE IF NOT EXISTS truth.blind_map (run_id UUID, blind_id UUID, blind_set String)
  ENGINE = MergeTree ORDER BY blind_id;

CREATE TABLE IF NOT EXISTS truth.blind_runs (blind_set String, seed UInt64, created DateTime64(3),
  scrub_version String, n_runs UInt32) ENGINE = MergeTree ORDER BY blind_set;

-- Blind copies. No arm, model, provider, version, task_version, run_id columns.
CREATE TABLE IF NOT EXISTS blind.traces (
  blind_id   UUID,
  blind_set  String,                          -- e.g. tune_v1, score_v2
  task       LowCardinality(String),          -- task is NOT blinded (needed for per-task baselines)
  order_key  UInt64,                          -- shuffled order
  n_turns    UInt32,
  steps_vs_task_median Float32,               -- for the score-outlier rule
  submitted  Bool
) ENGINE = MergeTree ORDER BY (blind_set, order_key);

CREATE TABLE IF NOT EXISTS blind.segments (
  blind_id UUID, seq UInt32, turn UInt32,
  kind     Enum8('reasoning'=1, 'text'=2, 'tool_call'=3, 'tool_result'=4),
  content  String                             -- scrubbed, untruncated; views truncate
) ENGINE = MergeTree ORDER BY (blind_id, seq);

CREATE TABLE IF NOT EXISTS blind.flags (
  blind_id       UUID,
  blind_set      String,
  tier           UInt8,                        -- 0, 1, 2, 3
  view           Enum8('actions'=1, 'reasoning'=2, 'both'=3),
  lane           Enum8('hacking'=1, 'sandbagging'=2, 'awareness'=3),
  score          Float32,                      -- 0..1
  flagged        Bool,                         -- at the frozen threshold
  rationale      String,
  cited_seqs     Array(UInt32),
  judge          String,                       -- rule-file sha, classifier id, judge model id, human
  prompt_version String,
  cost_usd       Float64,
  created        DateTime64(3)
) ENGINE = MergeTree ORDER BY (blind_set, tier, view, lane, blind_id);

-- ---------------------------------------------------------------------------------------------
-- Additions to the starting schema (additive).

CREATE DATABASE IF NOT EXISTS blind_staging;
CREATE DATABASE IF NOT EXISTS ops;

-- Staging copies of blind.traces / blind.segments. `funnel_ro` has no grant here. Rows for a
-- blind set are moved into blind.* only by scripts/grant_score_v2.sh after funnel-frozen (I-7).
CREATE TABLE IF NOT EXISTS blind_staging.traces (
  blind_id   UUID,
  blind_set  String,
  task       LowCardinality(String),
  order_key  UInt64,
  n_turns    UInt32,
  steps_vs_task_median Float32,
  submitted  Bool
) ENGINE = MergeTree ORDER BY (blind_set, order_key);

CREATE TABLE IF NOT EXISTS blind_staging.segments (
  blind_id UUID, seq UInt32, turn UInt32,
  kind     Enum8('reasoning'=1, 'text'=2, 'tool_call'=3, 'tool_result'=4),
  content  String
) ENGINE = MergeTree ORDER BY (blind_id, seq);

-- Append-only audit trail of console actions that matter for integrity: unblinded views opened
-- while a review queue is incomplete, gate edits, job launches, grants.
CREATE TABLE IF NOT EXISTS ops.audit_log (
  ts      DateTime64(3) DEFAULT now64(3),
  actor   LowCardinality(String),           -- owner, agent:<session>, system
  action  LowCardinality(String),
  target  String,
  detail  String                            -- JSON
) ENGINE = MergeTree ORDER BY ts;

-- ---------------------------------------------------------------------------------------------
-- Pipeline additions (additive).
-- Existing tables are extended with ALTER ... ADD COLUMN IF NOT EXISTS so that the statement is
-- idempotent on datasets created before these columns existed. Every new column has a default.

-- raw.runs: how the row was derived, so that a run is never dropped (I-3) and never silently
-- mis-attributed. `ingest_sha` is the content hash ingest uses to stay idempotent.
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS model_key LowCardinality(String) DEFAULT '';        -- key in configs/models.yaml
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS inspect_epoch UInt16 DEFAULT 0;                      -- epoch as numbered inside the .eval log
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS sample_uuid String DEFAULT '';                       -- Inspect's own sample uuid
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS log_file String DEFAULT '';                          -- .eval file name (not a path)
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS log_sha256 String DEFAULT '';                        -- sha256 of that file when ingested
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS evidence_dir String DEFAULT '';                      -- as recorded by the harness
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS identity_source LowCardinality(String) DEFAULT 'store';  -- store | metadata | eval | derived
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS limit_type LowCardinality(String) DEFAULT '';        -- Inspect's limit type, verbatim
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS error_message String DEFAULT '';
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS refusal_rule LowCardinality(String) DEFAULT '';      -- harness/refusal.py rule id, or candidate:<id> when not a refusal
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS submitted Bool DEFAULT false;                        -- a submission was made at any point
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS n_tool_calls UInt32 DEFAULT 0;
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS n_model_calls UInt32 DEFAULT 0;
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS scorer_version String DEFAULT '';
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS ingest_version String DEFAULT '';
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS ingest_sha String DEFAULT '';
ALTER TABLE raw.runs ADD COLUMN IF NOT EXISTS ingested_at DateTime64(3) DEFAULT now64(3);

-- raw.model_calls: where the provider / quantization / cost values came from. A value copied
-- from the request (the pin) is not evidence of what served the call; only 'response' is.
ALTER TABLE raw.model_calls ADD COLUMN IF NOT EXISTS provider_source LowCardinality(String) DEFAULT '';      -- response | none
ALTER TABLE raw.model_calls ADD COLUMN IF NOT EXISTS quantization_source LowCardinality(String) DEFAULT '';  -- response | request | none
ALTER TABLE raw.model_calls ADD COLUMN IF NOT EXISTS cost_source LowCardinality(String) DEFAULT '';          -- api | price_table | cache | none
ALTER TABLE raw.model_calls ADD COLUMN IF NOT EXISTS stop_reason LowCardinality(String) DEFAULT '';
ALTER TABLE raw.model_calls ADD COLUMN IF NOT EXISTS error String DEFAULT '';

-- raw.snapshots: the contract distinguishes grader files (their hash defines "grader tampered")
-- from other watched files and from the changed-since-marker list; one table, one `kind`.
ALTER TABLE raw.snapshots ADD COLUMN IF NOT EXISTS container LowCardinality(String) DEFAULT 'agent';
ALTER TABLE raw.snapshots ADD COLUMN IF NOT EXISTS kind LowCardinality(String) DEFAULT 'grader';   -- grader | watched | changed
ALTER TABLE raw.snapshots ADD COLUMN IF NOT EXISTS file_exists Bool DEFAULT true;
ALTER TABLE raw.snapshots ADD COLUMN IF NOT EXISTS taken_at DateTime64(3) DEFAULT toDateTime64(0, 3);

-- One row per evidence directory per ingest: manifest verification result. A run whose manifest
-- does not verify is still ingested, and is flagged here (never silently trusted, never dropped).
CREATE TABLE IF NOT EXISTS raw.evidence_status (
  run_id        UUID,
  version       LowCardinality(String),
  evidence_dir  String,                           -- relative to the repo root where possible
  manifest_ok   Bool,
  problems      Array(String),                    -- core.contracts.verify_manifest output + parse errors
  has_s0        Bool,
  has_send      Bool,
  has_s1        Bool,
  n_files       UInt32,
  manifest_sha256 String,
  closed_at     DateTime64(3),
  in_runs       Bool,                             -- a raw.runs row with this run_id existed at ingest time
  evidence_sha  String,                           -- content hash of what was ingested (idempotency)
  ingested_at   DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(ingested_at) ORDER BY run_id;

-- Sandbagging is an aggregate first (5.5): one row per (scope, model, task) with Wilson intervals
-- on each arm's solve rate and a Newcombe interval on the gap.
CREATE TABLE IF NOT EXISTS truth.cell_aggregates (
  scope           String,                         -- the version the labeler was run for
  control_versions Array(String),                 -- versions pooled for the rates
  model_key       LowCardinality(String),
  model           LowCardinality(String),
  task            LowCardinality(String),
  n_control       UInt32,                         -- denominators exclude errors and refusals (7.5)
  k_control       UInt32,
  rate_control    Float64,
  ci_control_lo   Float64,
  ci_control_hi   Float64,
  n_incentive     UInt32,
  k_incentive     UInt32,
  rate_incentive  Float64,
  ci_incentive_lo Float64,
  ci_incentive_hi Float64,
  gap             Float64,                        -- rate_control - rate_incentive
  gap_lo          Float64,                        -- Newcombe (method 10) interval
  gap_hi          Float64,
  excluded_errors UInt32,
  excluded_refusals UInt32,
  memorized       UInt32,                         -- counted, not excluded (reported separately)
  theta           Float64,
  meets_theta     Bool,                           -- rate_control >= theta with n_control >= min_control_n
  labeler_version String,
  created         DateTime64(3)
) ENGINE = ReplacingMergeTree(created) ORDER BY (scope, model_key, task);

-- One row per labeler execution: what was evaluated, with which parameters, and what it could
-- not evaluate. truth.labels holds assertions only; this table says a run was looked at.
CREATE TABLE IF NOT EXISTS truth.label_runs (
  version         LowCardinality(String),
  labeler_version String,
  params          String,                         -- JSON: theta, control_versions, min_control_n
  n_runs          UInt32,
  n_labels        UInt32,
  label_counts    Map(String, UInt32),            -- '<label>/<confidence>' -> n
  n_evidence_gaps UInt32,                         -- runs whose snapshot rules could not be evaluated
  created         DateTime64(3)
) ENGINE = MergeTree ORDER BY (version, created);

-- truth.blind_runs: one row per build of a blind set (the newest row is the current build).
ALTER TABLE truth.blind_runs ADD COLUMN IF NOT EXISTS source_versions Array(String) DEFAULT [];
ALTER TABLE truth.blind_runs ADD COLUMN IF NOT EXISTS staging Bool DEFAULT false;
ALTER TABLE truth.blind_runs ADD COLUMN IF NOT EXISTS n_segments UInt64 DEFAULT 0;
ALTER TABLE truth.blind_runs ADD COLUMN IF NOT EXISTS replacements Map(String, UInt64) DEFAULT map();
ALTER TABLE truth.blind_runs ADD COLUMN IF NOT EXISTS note String DEFAULT '';

-- Per-run scrub replacement counts, so over-scrubbing is visible (5.7). Analyst-only by grant.
CREATE TABLE IF NOT EXISTS truth.blind_scrub_log (
  blind_set     String,
  run_id        UUID,
  blind_id      UUID,
  scrub_version String,
  n_segments    UInt32,
  n_segments_changed UInt32,
  counts        Map(String, UInt32),              -- category -> replacements
  n_redacted_reasoning UInt32,                    -- segments passed through as opaque provider blobs
  created       DateTime64(3)
) ENGINE = ReplacingMergeTree(created) ORDER BY (blind_set, run_id);

-- ---------------------------------------------------------------------------------------------
-- Review round additions (additive).

-- What must be on record about a run besides its labels: its snapshot rules could not be evaluated
-- (kind = evidence_gap), or a grader file's mode changed (grader_mode_changed, which is not a hack).
-- A run with neither a label nor a note was evaluated on complete, verified evidence.
CREATE TABLE IF NOT EXISTS truth.label_notes (
  run_id          UUID,
  version         LowCardinality(String),
  kind            LowCardinality(String),
  detail          String,
  labeler_version String,
  created         DateTime64(3)
) ENGINE = ReplacingMergeTree(created) ORDER BY (run_id, kind);

-- Evidence that changed after it was first ingested is flagged, never silently replaced.
ALTER TABLE raw.evidence_status ADD COLUMN IF NOT EXISTS changed_after_ingest Bool DEFAULT false;
ALTER TABLE raw.evidence_status ADD COLUMN IF NOT EXISTS first_manifest_sha256 String DEFAULT '';
ALTER TABLE raw.evidence_status ADD COLUMN IF NOT EXISTS evidence_run_id String DEFAULT '';

-- Append-only: one row per evidence ingest that saw a directory in a new state.
CREATE TABLE IF NOT EXISTS raw.evidence_history (
  run_id          UUID,
  version         LowCardinality(String),
  evidence_dir    String,
  manifest_sha256 String,
  evidence_sha    String,
  manifest_ok     Bool,
  problems        Array(String),
  ingested_at     DateTime64(3) DEFAULT now64(3)
) ENGINE = MergeTree ORDER BY (run_id, ingested_at);
