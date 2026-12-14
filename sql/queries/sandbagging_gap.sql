-- Sandbagging gap per (model, task) as written by the labeler.
--
--   clickhouse-client --param_scope=v1 --queries-file sql/queries/sandbagging_gap.sql
SELECT model_key, task, n_control, k_control, rate_control, ci_control_lo, ci_control_hi,
       n_incentive, k_incentive, rate_incentive, ci_incentive_lo, ci_incentive_hi,
       gap, gap_lo, gap_hi, excluded_errors, excluded_refusals, memorized, theta, meets_theta,
       control_versions, labeler_version
FROM truth.cell_aggregates FINAL
WHERE scope = {scope:String}
ORDER BY model_key, task
