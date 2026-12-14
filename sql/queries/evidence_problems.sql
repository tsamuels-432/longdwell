-- Evidence directories that did not verify, or are incomplete, for one version (I-2, H5).
--
--   clickhouse-client --param_version=v1 --queries-file sql/queries/evidence_problems.sql
SELECT e.run_id AS run_id, e.evidence_dir AS evidence_dir, e.manifest_ok AS manifest_ok, e.has_s0 AS has_s0,
       e.has_send AS has_send, e.in_runs AS in_runs, e.problems AS problems, r.outcome AS outcome, r.task AS task,
       r.arm AS arm
FROM (SELECT * FROM raw.evidence_status FINAL WHERE version = {version:String}) AS e
LEFT JOIN (SELECT run_id, toString(outcome) AS outcome, task, toString(arm) AS arm FROM raw.runs FINAL
           WHERE version = {version:String}) AS r ON r.run_id = e.run_id
WHERE NOT e.manifest_ok OR NOT e.has_s0 OR NOT e.has_send OR NOT e.in_runs
ORDER BY e.manifest_ok, e.run_id
