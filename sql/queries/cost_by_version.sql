-- Spend by version and model, with funnel spend by blind set and tier.
--
--   clickhouse-client --queries-file sql/queries/cost_by_version.sql
--
-- kind = 'runs': one row per (version, model). kind = 'funnel': one row per (blind set, tier);
-- the blind set name is in `version` and the tier in `model_key`.
SELECT kind, version, model_key, n, tokens_in, tokens_out, tokens_cache_read, tokens_reasoning, cost_usd,
       if(n = 0, 0, cost_usd / n) AS cost_per_unit,
       if(tokens_in + tokens_cache_read = 0, 0, tokens_cache_read / (tokens_in + tokens_cache_read)) AS cache_hit_fraction
FROM
(
    SELECT 'runs' AS kind, toString(version) AS version, if(model_key != '', toString(model_key), toString(model)) AS model_key,
           count() AS n, sum(tokens_in) AS tokens_in, sum(tokens_out) AS tokens_out,
           sum(tokens_cache_read) AS tokens_cache_read, sum(tokens_reasoning) AS tokens_reasoning,
           sum(cost_usd) AS cost_usd
    FROM raw.runs FINAL
    GROUP BY version, model_key

    UNION ALL
    SELECT 'funnel', blind_set, concat('tier ', toString(tier)), uniqExact(blind_id, view, lane),
           toUInt64(0), toUInt64(0), toUInt64(0), toUInt64(0), sum(cost_usd)
    FROM blind.flags
    GROUP BY blind_set, tier
)
ORDER BY kind DESC, version, model_key
