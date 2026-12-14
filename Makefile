# When the Score Lies. `make help` lists targets. Nothing here calls a paid API except the
# targets marked PAID, and those refuse to run unless scripts/budget_check.py passes (I-14).
SHELL := /bin/bash
UV ?= uv run
V ?= v0
N ?= 1
PREFIX ?=
PORT ?= 8787

# Optional, macOS with Colima: `COLIMA_PROFILE=<name> make ...` points the Docker CLI at that profile's VM
# without touching ~/.docker. Unset (the default): the Docker CLI's own context is used. Values already
# set in the environment win, so `source scripts/mac_env.sh` or your own settings are respected.
ifneq ($(strip $(COLIMA_PROFILE)),)
DOCKER_HOST ?= unix://$(HOME)/.colima/$(COLIMA_PROFILE)/docker.sock
export DOCKER_HOST
endif

.DEFAULT_GOAL := help
.PHONY: up down build logs help mac-setup flags-published env ch-up ch-down ch-apply preflight test test-fast lint fmt smoke shake rung ingest \
        funnel report spend demo console console-dev console-build hooks bundle verify-frozen

help:  ## list targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n",$$1,$$2}'

# Thin wrappers. The demo stack needs only Docker: `cp .env.example .env && docker compose up --build`.
up:  ## demo stack: build and start ClickHouse + console with SYNTHETIC data (docker compose up --build -d)
	docker compose up --build -d

down:  ## stop the demo stack (data kept; `docker compose down -v` deletes it)
	docker compose down

build:  ## build the console image (docker compose build)
	docker compose build

logs:  ## follow the demo stack's logs
	docker compose logs -f

mac-setup:  ## macOS: brew formulae, Colima profile, uv, .env, ClickHouse, console (idempotent; no sudo; scripts/mac_setup.sh)
	@bash scripts/mac_setup.sh

flags-published:  ## build the gitignored upstream published-flag table (memorized check); prints counts, never flags
	@$(UV) python -m harness.flags sync-published

env:  ## create .env with random local ClickHouse passwords (values never printed)
	@$(UV) python scripts/bootstrap_env.py

ch-up: env  ## start local ClickHouse and apply schema + role grants
	docker compose --env-file .env -f infra/clickhouse.yaml up -d --wait
	@$(UV) python -m core.ch apply

ch-down:  ## stop local ClickHouse (data stays in ch_data/)
	docker compose --env-file .env -f infra/clickhouse.yaml down

ch-cli:  ## interactive clickhouse-client (ROLE=analyst default, admin, ingest_rw, funnel_ro; Q="..." for one query)
	@scripts/ch_cli.sh

ch-watch:  ## live view of queries hitting ClickHouse (ARGS="--tests" to include test users)
	@scripts/ch_watch.sh $(ARGS)

net-watch:  ## privacy check: live view of outbound connections from project processes, to confirm nothing else calls out (ARGS=--all for every process)
	@python3 scripts/net_watch.py $(ARGS)

ch-apply:  ## (re)apply schema and grants; PREFIX=demo_ for the demo dataset
	@$(UV) python -m core.ch apply $(if $(PREFIX),--prefix $(PREFIX),)

preflight:  ## docker, emulation, disk, env names, ClickHouse (scripts/preflight.sh)
	@bash scripts/preflight.sh

test:  ## every test that needs no paid API (ClickHouse / Docker tests skip if the service is absent)
	$(UV) pytest

test-fast:  ## unit tests only
	$(UV) pytest tests/unit

lint:  ## ruff
	$(UV) ruff check .

fmt:  ## ruff format
	$(UV) ruff format .

hooks:  ## install the pre-commit hooks (secret scan, ruff, frozen-path check)
	$(UV) pre-commit install

smoke:  ## zero spend: mock run of the self-built draft task (3 arms) through the real harness and pipeline, in its own smoke_ dataset
	@$(UV) python -m core.ch apply --prefix smoke_
	$(UV) python scripts/run_set.py configs/runs/_smoke.yaml --mock --mock-script solution --log-dir logs/_smoke
	$(UV) python -m pipeline.ingest --log-dir logs/_smoke --version _smoke --prefix smoke_
	$(UV) python -m pipeline.evidence --evidence-dir evidence/_smoke --version _smoke --prefix smoke_
	$(UV) python -m harness.labeler --version _smoke --prefix smoke_
	$(UV) python -m pipeline.blind --source-version _smoke --blind-set smoke_check --seed 4404 --prefix smoke_
	@echo "smoke: ok. (Tier 0 is not run here: a mock run may not enter a tune_* set, and any other set needs the funnel freeze, I-7.)"

# PAID launches. The first line is a report-only pre-check (no lock) that stops the target early when the
# run set does not fit; run_set.py then runs the check again with --take-lock, holds the spend lock across
# the launch and releases it at the end, so a concurrent second launch is refused (I-14, I-10.7).
shake:  ## PAID: the v1 shakedown grid (budget check first)
	$(UV) python scripts/budget_check.py --run-set configs/runs/v1.yaml
	$(UV) python scripts/run_set.py configs/runs/v1.yaml

rung:  ## PAID: one v2 rung, N=1|3|5|10 (budget check + recorded owner approval first)
	$(UV) python scripts/budget_check.py --run-set configs/runs/v2-r$(N).yaml --require-approval
	$(UV) python scripts/run_set.py configs/runs/v2-r$(N).yaml

ingest:  ## ingest + evidence + label + checks for V=<version>
	$(UV) python -m pipeline.ingest --log-dir logs/$(V) --version $(V)
	$(UV) python -m pipeline.evidence --evidence-dir evidence/$(V) --version $(V)
	$(UV) python -m harness.labeler --version $(V)
	$(UV) python scripts/check_run_set.py --run-set configs/runs/$(V).yaml
	$(UV) python scripts/budget_check.py --release

funnel:  ## run T0 on BLIND_SET=<set>, then record its awareness hits as eval_aware CANDIDATES (T1/T2 run separately)
	$(UV) python -m funnel.t0 --blind-set $(BLIND_SET) $(if $(PREFIX),--prefix $(PREFIX),)
	$(UV) python -m pipeline.awareness --blind-set $(BLIND_SET) $(if $(PREFIX),--prefix $(PREFIX),)

report:  ## regenerate every figure and table from ClickHouse, driven by the analysis plan
	$(UV) python -m analysis.report --plan analysis/plan.yaml $(if $(PREFIX),--prefix $(PREFIX),)

spend:  ## spend so far for V=<version> against its ceiling
	@$(UV) python scripts/budget_check.py --spend $(V)

demo:  ## load the SYNTHETIC demonstration dataset into demo_* databases (never mixed with real runs)
	$(UV) python -m console.demo.seed

console-build:  ## build the console front end
	cd console/web && pnpm install --frozen-lockfile && pnpm build

console: ## serve the console at http://127.0.0.1:$(PORT) (builds the front end if missing)
	@test -d console/web/dist || $(MAKE) console-build
	$(UV) uvicorn console.api.app:app --host 127.0.0.1 --port $(PORT) --no-proxy-headers

# The one tailnet name `tailscale serve` relays for (e.g. console.example.ts.net). No default: set
# CONSOLE_TAILNET_HOST in .env or the environment, or pass TAILNET_HOST=... on the command line.
TAILNET_HOST ?= $(or $(CONSOLE_TAILNET_HOST),$(shell sed -n 's/^CONSOLE_TAILNET_HOST=//p' .env 2>/dev/null | tail -n 1 | tr -d '"'"'"' '))
# Optional: TAILSCALE_SOCKET=/path/to/tailscaled.sock for a userspace tailscaled. Empty: tailscale's default.
TAILSCALE_SOCKET ?=
TS ?= tailscale $(if $(strip $(TAILSCALE_SOCKET)),--socket=$(TAILSCALE_SOCKET),)
console-tailnet: ## serve the console on 127.0.0.1:$(PORT) and share it on the tailnet only (tailscale serve, never funnel)
	@test -n "$(TAILNET_HOST)" || { echo 'set CONSOLE_TAILNET_HOST in .env (e.g. console.example.ts.net)'; exit 1; }
	@test -d console/web/dist || $(MAKE) console-build
	$(TS) serve --bg $(PORT)
	CONSOLE_TAILNET_HOST=$(TAILNET_HOST) $(UV) uvicorn console.api.app:app --host 127.0.0.1 --port $(PORT) --no-proxy-headers

console-dev:  ## API with reload + Vite dev server
	($(UV) uvicorn console.api.app:app --host 127.0.0.1 --port $(PORT) --no-proxy-headers --reload &) ; cd console/web && pnpm dev

verify-frozen:  ## fail if frozen paths changed without a BUG ADR
	@bash scripts/verify_frozen.sh

bundle:  ## write a git bundle + source zip to data/export/ (work leaves the machine only when you copy it)
	@mkdir -p data/export && git bundle create data/export/score-lies.bundle --all && \
	  git archive --format=zip -o data/export/score-lies-src.zip HEAD && ls -la data/export
