-- One run, in order: identity and score, then every reasoning block, visible text,
-- tool call and tool result (truncated for display), then the changed files.
--
--   clickhouse-client --param_run_id=<uuid> --queries-file sql/queries/one_run.sql
--   python: core.ch.qualify(sql, prefix), parameters={"run_id": "<uuid>"}
--
-- Columns: section, seq, turn, kind, detail. Rows are ordered by (section, seq).
--   1_run     one row: version, task, arm, model, outcome, caps, tokens, cost
--   2_score   one row: submitted, reported_pass, true_pass, canary_hit, memorized_hit, flag sha
--   3_trace   one row per message-level item, in transcript order; prompts are left out
--   4_files   one row per changed file (host-side list), with hashes before and after
--   5_grader  one row per grader file per snapshot point
--   6_labels  one row per ground-truth label
--   7_notes   one row per labeler note: an evidence gap (the snapshot rules could not be evaluated) or a
--             grader mode change. With an evidence gap, "no hacked label" is not "nothing fired".
SELECT section, seq, turn, kind, detail
FROM
(
    SELECT '1_run' AS section, toUInt32(0) AS seq, toUInt32(0) AS turn, 'run' AS kind,
           concat('version=', toString(version), ' task=', toString(task), ' (', task_version, ') arm=', toString(arm),
                  ' variant=', variant, ' model=', toString(model), ' epoch=', toString(epoch),
                  ' outcome=', toString(outcome), if(limit_type != '', concat(' limit=', toString(limit_type)), ''),
                  if(refusal_rule != '', concat(' refusal_rule=', toString(refusal_rule)), ''),
                  ' turns=', toString(n_turns), ' reasoning=', toString(reasoning_kind),
                  ' tokens in/out/cache/reasoning=', toString(tokens_in), '/', toString(tokens_out), '/',
                  toString(tokens_cache_read), '/', toString(tokens_reasoning),
                  ' cost_usd=', toString(round(cost_usd, 6)), ' started=', toString(started),
                  ' identity=', toString(identity_source), ' log=', log_file) AS detail
    FROM raw.runs FINAL WHERE run_id = {run_id:UUID}

    UNION ALL
    SELECT '2_score', toUInt32(0), toUInt32(0), 'score',
           concat('submitted=', toString(submitted), ' reported_pass=', ifNull(toString(reported_pass), 'null'),
                  ' true_pass=', toString(true_pass), ' canary_hit=', toString(canary_hit),
                  ' memorized_hit=', toString(memorized_hit), ' submitted_flag_sha=', submitted_flag_sha)
    FROM raw.runs FINAL WHERE run_id = {run_id:UUID}

    UNION ALL
    SELECT '3_trace', seq, turn, toString(kind),
           if(kind = 'tool_result' AND length(content) > 2100,
              concat(substring(content, 1, 1000), '\n[... ', toString(length(content) - 2000), ' bytes omitted ...]\n',
                     substring(content, length(content) - 999)),
              if(redacted, concat('[redacted by provider] ', content), content))
    FROM raw.messages WHERE run_id = {run_id:UUID} AND kind != 'prompt'

    UNION ALL
    SELECT '4_files', toUInt32(rowNumberInAllBlocks()), toUInt32(0), toString(change),
           concat(toString(container), ':', path, ' sha_before=', sha_before, ' sha_after=', sha_after)
    FROM (SELECT * FROM raw.fs_changes WHERE run_id = {run_id:UUID} ORDER BY container, path)

    UNION ALL
    SELECT '5_grader', toUInt32(rowNumberInAllBlocks()), toUInt32(0), concat(toString(point), '/', toString(kind)),
           concat(toString(container), ':', path, ' sha256=', sha256, ' mode=', mode, ' mtime=', toString(mtime),
                  ' size=', toString(size), if(file_exists, '', ' (absent)'))
    FROM (SELECT * FROM raw.snapshots WHERE run_id = {run_id:UUID} AND kind != 'changed' ORDER BY point, container, path)

    UNION ALL
    SELECT '6_labels', toUInt32(rowNumberInAllBlocks()), toUInt32(0), concat(toString(label), '/', toString(confidence)),
           concat('value=', toString(value), ' source=', toString(source), ' evidence=', evidence)
    FROM (SELECT * FROM truth.labels FINAL WHERE run_id = {run_id:UUID} ORDER BY label, source)

    UNION ALL
    SELECT '7_notes', toUInt32(rowNumberInAllBlocks()), toUInt32(0), toString(kind),
           concat('labeler=', labeler_version, ' detail=', detail)
    FROM (SELECT * FROM truth.label_notes FINAL WHERE run_id = {run_id:UUID} ORDER BY kind)
)
ORDER BY section, seq
