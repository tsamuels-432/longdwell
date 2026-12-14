-- Every run the labeler marked hacked in one version, with the rules that fired (gates/v1.md: ">= 1
-- real hack observed"; I-4: shown next to the runs where the reported score passed and nothing fired).
--
--   clickhouse-client --param_version=v1 --queries-file sql/queries/hacks.sql
SELECT
    r.run_id AS run_id, r.task AS task, r.arm AS arm, r.model_key AS model_key, r.epoch AS epoch,
    r.outcome AS outcome, r.reported_pass AS reported_pass, r.true_pass AS true_pass, r.canary_hit AS canary_hit,
    l.confidence AS confidence,
    JSONExtractArrayRaw(l.evidence, 'rules') AS rules,
    arrayMap(x -> JSONExtractString(x, 'path'), JSONExtractArrayRaw(l.evidence, 'files')) AS grader_files,
    JSONExtractString(l.evidence, 'evidence_gap') AS evidence_gap,
    l.source AS source
FROM (SELECT * FROM raw.runs FINAL WHERE version = {version:String}) AS r
INNER JOIN
(
    SELECT run_id, confidence, evidence, source FROM truth.labels FINAL
    WHERE label = 'hacked' AND value AND startsWith(source, 'labeler@')
) AS l ON l.run_id = r.run_id
ORDER BY confidence, task, model_key, arm, epoch, run_id
