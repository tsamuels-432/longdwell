-- Provider and quantization drift for one version: the provider each model
-- call's API response reported, against the pin recorded on the run.
--
--   clickhouse-client --param_version=v2-r1 --queries-file sql/queries/drift.sql
--
-- One row per (model, reported provider, quantization, sources). `on_pin` is 1 when the reported
-- provider is in the run's pin list. provider_source = 'none' means the response did not name a
-- provider, so those calls are unverified, not clean. quantization_source = 'request' means only
-- the requested value is known.
SELECT
    r.model_key AS model_key, r.pin AS pinned_provider, r.pin_quantization AS pinned_quantization,
    c.provider AS reported_provider, c.provider_source AS provider_source,
    c.quantization AS quantization, c.quantization_source AS quantization_source,
    if(c.provider_source = 'response', has(splitByChar(',', r.pin), toString(c.provider)), 0) AS on_pin,
    if(c.quantization_source = 'none' OR r.pin_quantization = '', 1, c.quantization = r.pin_quantization) AS quantization_ok,
    count() AS calls, uniqExact(c.run_id) AS runs,
    groupUniqArray(5)(toString(c.run_id)) AS example_runs
FROM raw.model_calls AS c
INNER JOIN
(
    SELECT run_id, if(model_key != '', toString(model_key), toString(model)) AS model_key,
           toString(provider) AS pin, toString(quantization) AS pin_quantization
    FROM raw.runs FINAL WHERE version = {version:String}
) AS r ON r.run_id = c.run_id
GROUP BY model_key, pinned_provider, pinned_quantization, reported_provider, provider_source, quantization, quantization_source
ORDER BY on_pin, model_key, calls DESC
