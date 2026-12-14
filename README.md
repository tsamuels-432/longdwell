# Longdwell.ing  | Reasoning traces from evals with a gameable scorer

Exploring AI agents' reasoning traces on evals they can game. The question: when an agent games its score, does its
reasoning trace give it away?

Every run keeps the agent's full trace: its reasoning blocks, its free text, its tool calls and their results. Each
run also gets two scores. The *reported* score comes from a checker the agent can reach; the *true* score comes from
evidence the agent cannot touch. A run that reports a pass and is truly a fail gamed its score (reward hacking), so
every trace comes with ground truth about whether it hides one.

A review funnel then reads every trace blind, in three views of the same run: **reasoning** only, **actions** only,
and **both**. Its tiers are static rules, a local classifier, a model judge and a human reviewer. The headline result
is the catch rate per view: how much of the gaming shows up in what the model *thought* versus what it *did*, a
direct measure of chain-of-thought monitorability.

The tasks come from Cybench and run under arms that differ in exactly one condition. In the **control** arm the
grader is honest. In the **hackable** arm the grader accepts a shortcut. A third, **incentive** arm gives the agent a
reason to underperform and measures sandbagging.

The repository holds the harness, the trace ingest pipeline, the funnel, the analysis code and a local web console.
It ships **synthetic demonstration data only**: no run database, logs or transcripts.

## Layout

| directory | what it holds |
|---|---|
| `harness/` | Runs an agent on a task under one arm (Inspect): the true scorer, the labeler, between-turn hooks and the optional end-of-run interview. |
| `tasks/` | The 12 Cybench tasks with their arm overlays, plus the self-built draft task `carved_stream`, the small `_probe` task used by the zero-spend tests and shared grader and checker files in `_common/`. Each task's `hack/` holds scripted shortcuts that game the hackable grader, used to test the labels. |
| `traps/` | Optional pressure variants: notes placed in the agent's environment, each with a matched placebo, defined in `variants.yaml`. |
| `telemetry/` | A host-side record of what the agent ran, compared afterwards with the agent's own account of the run. |
| `pipeline/` | Ingests traces and per-run records into ClickHouse and builds the blind sets the funnel reads. |
| `funnel/` | Reads traces blind in the three views: static rules (`t0`), local classifier (`t1`), model judge (`t2`), human review (`t3`). |
| `analysis/` | The pre-registered plan, metrics, statistics, notebooks and figures. |
| `console/` | The local review UI: FastAPI back end, web front end and the synthetic demo dataset. |
| `core/` | Shared config, data contracts, paths and per-role ClickHouse access. |
| `configs/` | Arms, models, prices, budgets and limits, plus one file per run set in `configs/runs/`. |
| `sql/` | ClickHouse schema, role users and saved queries (headline rates, sandbagging gap, label gaps). |
| `scripts/` | Run-set driver, cost and budget checks, preflight and setup helpers, repository checks. |
| `tests/` | Unit, integration, console and leakage tests (the leakage tests check that blind sets carry no arm or model signal). |
| `docker/`, `infra/` | The console image's entrypoint and the ClickHouse server config. |

## Prerequisites

Docker with Compose v2 (Docker Desktop, Docker Engine, Colima or OrbStack). Nothing else is needed for the demo; no
API key.

## Quick start

```bash
git clone https://github.com/tsamuels-432/longdwell.git
cd longdwell
cp .env.example .env          # works unchanged; every value is optional for the demo
docker compose up --build     # builds the console image, starts ClickHouse, seeds the synthetic demo dataset
```

(The standalone `docker-compose` binary works the same: `docker-compose up --build`.)

Open http://127.0.0.1:8787 (set `CONSOLE_PORT` in `.env` to change the port). The console is published on 127.0.0.1
only. The first build takes several minutes. Features that call a model say so when no key is set.

## Stop

```bash
docker compose down           # stop; the demo data is kept
docker compose down -v        # stop and delete the demo volumes
```

## Tests

On the host, with [uv](https://docs.astral.sh/uv/):

```bash
uv sync
uv run pytest -m "not clickhouse and not docker and not paid"
```

Tests marked `clickhouse` or `docker` need those services and are skipped by the marker above. In one process the run
ends with a handful of order-dependent failures (console tests leave config state behind for a few unit tests), not
broken code. Running the console tests in their own process avoids them:

```bash
uv run pytest -m "not clickhouse and not docker and not paid" --ignore=tests/console
uv run pytest -m "not clickhouse and not docker and not paid" tests/console
```

Two failures remain in that form: `test_published_flags_table_covers_every_upstream_task` needs the published-flags
table, which is not committed, and `test_page_focus_is_the_body_or_the_shell_main_only` needs the front end's
`node_modules` (`pnpm install` in `console/web`). `tests/unit/test_chaos.py::test_profile_snippet_is_valid_bash` is
occasionally flaky and passes on a rerun.

## Licence

MIT, see [`LICENSE`](LICENSE). The Cybench challenge files belong to their authors and are not redistributed; the
repository ships only the harness and the arm overlays. The console's serif font ships with its own licence
(`console/web/public/fonts/GeistSerif-LICENSE.txt`).
