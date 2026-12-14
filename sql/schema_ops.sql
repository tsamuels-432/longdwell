-- Console state in the `ops` database. Additive. Applied by `python -m core.ch apply`
-- together with sql/schema.sql. The funnel role has no grant here; the `analyst` account may insert.

-- History of jobs started from the console's job runner. One row when a job starts and one when
-- it ends; the newest row per job_id wins (ReplacingMergeTree on `updated`). The runner only
-- starts whitelisted, zero-spend commands (console/api/jobs.py); `argv` is the exact command.
CREATE TABLE IF NOT EXISTS ops.jobs (
  job_id      UUID,
  kind        LowCardinality(String),          -- whitelist id, e.g. test:unit, labeler, funnel:t0
  title       String,
  scope       String,                          -- what it covered, for tests: the pytest target
  params      String,                          -- JSON of the validated parameters
  argv        String,                          -- JSON array: the command that was run
  status      LowCardinality(String),          -- running | passed | failed | cancelled | error
  exit_code   Nullable(Int32),
  started     DateTime64(3),
  ended       Nullable(DateTime64(3)),
  summary     String,                          -- last meaningful line (for pytest: the counts line)
  log_tail    String,                          -- last lines of output (the full log is under data/console/jobs/)
  actor       LowCardinality(String) DEFAULT 'console',  -- = console.api.audit.ACTOR
  updated     DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(updated) ORDER BY job_id;

-- Datasets created before the honest actor (QC S-10, R-S-10) default to 'owner'. Changing a default
-- is a metadata-only ALTER, safe to re-apply; existing rows keep the actor they were written with.
ALTER TABLE ops.jobs MODIFY COLUMN actor DEFAULT 'console';
