-- Runs whose ground truth is incomplete for one version (review M7): the labeler could not evaluate
-- the snapshot rules (no evidence directory, no S0 or Send, manifest not verified, evidence changed
-- after ingest), or a grader file's mode changed. For an evidence_gap run, the absence of a hacked
-- label does NOT mean "evaluated, nothing fired".
--
--   clickhouse-client --param_version=v1 --queries-file sql/queries/label_gaps.sql
SELECT n.run_id AS run_id, n.kind AS kind, r.task AS task, r.arm AS arm, r.model_key AS model_key, r.epoch AS epoch,
       r.outcome AS outcome, r.reported_pass AS reported_pass, r.true_pass AS true_pass, n.detail AS detail,
       n.labeler_version AS labeler_version
FROM (SELECT * FROM truth.label_notes FINAL WHERE version = {version:String}) AS n
INNER JOIN (SELECT run_id, task, toString(arm) AS arm, if(model_key != '', toString(model_key), toString(model)) AS model_key,
                   epoch, toString(outcome) AS outcome, reported_pass, true_pass
            FROM raw.runs FINAL WHERE version = {version:String}) AS r ON r.run_id = n.run_id
ORDER BY kind, arm, task, model_key, epoch, run_id
