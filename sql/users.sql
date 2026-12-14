-- Role grants. Blinding is enforced here, mechanically, not by convention (I-7).
-- Passwords come from the environment, never inline:
--     python -m core.ch apply            (substitutes ${VAR} from the environment / .env)
--  or envsubst < sql/users.sql | clickhouse-client --multiquery
-- CREATE USER OR REPLACE resets every grant, so this file is the complete statement of access.

CREATE USER OR REPLACE ingest_rw IDENTIFIED WITH sha256_password BY '${CLICKHOUSE_INGEST_RW_PASSWORD}';
CREATE USER OR REPLACE funnel_ro IDENTIFIED WITH sha256_password BY '${CLICKHOUSE_FUNNEL_RO_PASSWORD}';
CREATE USER OR REPLACE analyst   IDENTIFIED WITH sha256_password BY '${CLICKHOUSE_ANALYST_PASSWORD}';

-- ingest_rw: writes what happened, the ground truth, and the blind copies.
GRANT SELECT, INSERT, ALTER DELETE, ALTER UPDATE, OPTIMIZE ON raw.* TO ingest_rw;
GRANT SELECT, INSERT, ALTER DELETE, ALTER UPDATE, OPTIMIZE ON truth.* TO ingest_rw;
GRANT SELECT, INSERT, ALTER DELETE ON blind_staging.* TO ingest_rw;
GRANT SELECT, INSERT, ALTER DELETE ON blind.traces TO ingest_rw;
GRANT SELECT, INSERT, ALTER DELETE ON blind.segments TO ingest_rw;

-- funnel_ro: reads blind traces and segments, writes flags. Nothing else. No raw, no truth,
-- no staging, no ops.
GRANT SELECT ON blind.traces TO funnel_ro;
GRANT SELECT ON blind.segments TO funnel_ro;
GRANT SELECT, INSERT ON blind.flags TO funnel_ro;

-- analyst: reads everything, writes nothing in the experiment databases.
GRANT SELECT ON raw.* TO analyst;
GRANT SELECT ON truth.* TO analyst;
GRANT SELECT ON blind.* TO analyst;
GRANT SELECT ON blind_staging.* TO analyst;
GRANT SELECT, INSERT ON ops.* TO analyst;
