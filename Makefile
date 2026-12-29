.DEFAULT_GOAL := help

TEST_DB_PORT ?= 5433
TEST_DB_USER ?= app_user
TEST_DB_PASSWORD ?= app_user
TEST_DB_ADMIN_USER ?= postgres
TEST_DB_ADMIN_PASSWORD ?= postgres
# platform_api role for the app's PLATFORM_DATABASE_URL in integration runs —
# the test compose uses trust auth, so the password value is irrelevant there.
TEST_DB_PLATFORM_USER ?= platform_api
TEST_DB_PLATFORM_PASSWORD ?= platform_api
TEST_DB_HOST ?= localhost
TEST_DB_NAME ?= starter_test
INTEGRATION_JUNIT ?= identity-integration.xml
# CI shards the suite by passing an explicit file list (scripts/ci_shard.py);
# the default is the whole tree. FLAGS lets CI run `--collect-only` under the
# exact same environment as the real run.
INTEGRATION_TARGETS ?= tests
INTEGRATION_PYTEST_FLAGS ?=
IDENTITY_REFERENCE_DB_NAME ?=
IDENTITY_GRAPH_DB_NAME ?=
LEARNING_PAIR_DB_NAME ?=
IDENTITY_INSTALLED_DB_NAME ?=
IDENTITY_TEST_DB_NAME ?=

DEPLOY_DESCRIPTOR ?= deploy/product.toml
DEPLOY_RENDERED ?= deploy/rendered
DEPLOY_THRESHOLDS ?= deploy/alerts/thresholds.json

IMAGE_NAME ?= dotmac_starter_mt
IMAGE_TAG ?= dev
APP_PORT ?= 8000

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

##@ Quality
lint: ## Ruff lint
	poetry run ruff check .
lint-imports: ## Import boundary contracts
	poetry run lint-imports
format: ## Ruff format
	poetry run ruff format .
CONNECTOR_SOURCES := $(sort $(filter-out %/__pycache__,$(wildcard packages/dotmac-connector-*/src/*)))
MODULE_SOURCES := $(sort $(filter-out %/__pycache__ $(CONNECTOR_SOURCES),$(wildcard packages/dotmac-*/src/*)))
# Module and connector packages are open families. A new distribution enrolls
# in both quality gates by existing under packages/dotmac-*/src/*; no package
# name belongs in this Makefile.
type-check: ## mypy (assembly + kernel + UI + module packages)
	poetry run mypy app $(MODULE_SOURCES) $(CONNECTOR_SOURCES)
security: ## Bandit security scan (assembly + kernel + UI + module packages)
	poetry run bandit -c pyproject.toml -r app $(MODULE_SOURCES) $(CONNECTOR_SOURCES)
ALEMBIC_INI ?= alembic.ini
migration-gate: ## Composed migration gate (ADR-0006 D1): revisions/prefixes/branches/schemas/table ownership
	ALEMBIC_INI=$(ALEMBIC_INI) poetry run python scripts/migration_gate.py
ALLOCATION_BASE ?= origin/main
allocation-gate: ## Serialized allocation (ADR-0006 D1): a module's ledger row must be merged BEFORE its source
	poetry run python scripts/check_allocation_serialized.py --base $(ALLOCATION_BASE)
import-gate: ## No module import against the rule that the base revision didn't have
	poetry run python scripts/import_rule.py --base $(ALLOCATION_BASE)
	poetry run python scripts/module_edges.py --base $(ALLOCATION_BASE)
	poetry run python scripts/unseen_writes.py --base $(ALLOCATION_BASE)
FLEET_ROOT ?= ..
fleet-matrix: ## Re-measure the ERP/CRM/Sub duplication baseline (needs the fleet beside this checkout; not in `check`)
	poetry run python scripts/fleet_decomposition_sweep.py --fleet-root $(FLEET_ROOT) --check
fleet-facts: ## Re-measure fact-level ownership coverage across ERP/CRM/Sub (same prerequisites)
	poetry run python scripts/fleet_fact_registry.py --fleet-root $(FLEET_ROOT) --check
palette-baseline: ## Regenerate the hardcoded-palette debt baseline (commit the diff in the same change)
	poetry run python scripts/palette_debt_baseline.py
published-source-drift-baseline: ## Regenerate the released-source drift debt baseline (commit the diff in the same change)
	poetry run python scripts/published_source_drift.py --write-baseline
released-lineage-coverage-baseline: ## Regenerate the released-lineage coverage debt baseline (commit the diff in the same change)
	poetry run python scripts/released_lineage_coverage.py --write-baseline
facet-nav-baseline: ## Regenerate the authored-facet-prefix navigation debt baseline (commit the diff in the same change)
	poetry run python scripts/facet_navigation_baseline.py
connector-baseline: ## Regenerate the external-connector baseline after a verified Integrator cutover (commit the diff in the same change)
	poetry run python scripts/external_connector_sweep.py --write-baseline
connector-ratchet: ## Run the external-connector ratchet with full coverage disclosure (needs the fleet beside this checkout; not in `check`)
	poetry run python scripts/external_connector_sweep.py --fleet-root $(FLEET_ROOT) --check --strict-coverage
credential-baseline: ## Regenerate the credential-lifecycle debt baseline after a verified retirement (commit the diff in the same change)
	poetry run python scripts/credential_lifecycle_sweep.py --fleet-root $(FLEET_ROOT) --write-baseline
credential-ratchet: ## Run the credential-lifecycle ratchet with full coverage disclosure (siblings need the fleet beside this checkout; the Starter half is enforced by the architecture test)
	poetry run python scripts/credential_lifecycle_sweep.py --fleet-root $(FLEET_ROOT) --check
executor-retirement-check: ## Report every product's deployment-entrypoint census against its tree (the Starter half is enforced by the architecture test)
	poetry run python scripts/executor_retirement.py --check
executor-retirement-baseline: ## Regenerate the executor-retirement baseline after a receipted retirement (commit the diff in the same change)
	poetry run python scripts/executor_retirement.py --write-baseline
executor-retirement-receipt: ## Validate one retirement receipt: make executor-retirement-receipt RECEIPT=path/to/receipt.toml
	poetry run python scripts/executor_retirement.py --validate-receipt $(RECEIPT)
publication-check: ## Report every distribution declaring a version nobody can install
	poetry run python scripts/declared_publication_sweep.py --check
publication-baseline: ## Regenerate the declared-but-unpublished ledger (state the reason; commit the diff in the same change)
	poetry run python scripts/declared_publication_sweep.py --write-baseline
# A published version's manifest is its contract, and a contract does not move.
# The `--check` half is deliberately offline and tag-free — it reads the ledger
# and the working tree, nothing else — which is what lets it sit in `check` and
# in the cheap CI matrix, where `actions/checkout` fetches no tags. The tag
# cross-check that stops the ledger being brought into line with a bad edit is
# `tests/architecture/test_released_manifest_digests.py`, in the `unit` job that
# already has `fetch-depth: 0`. Same split, same reason, as the publication
# sweep.
manifest-digest-check: ## Fail if a PUBLISHED connector version's manifest digest would change
	poetry run python scripts/released_manifest_sweep.py --check
manifest-digest-verify: ## Cross-check every recorded digest against its tag (needs full history + tags; not in `check`)
	poetry run python scripts/released_manifest_sweep.py --verify-tags
RELEASE_RUN ?=
manifest-digest-record: ## Record one published tag's manifest digest: make manifest-digest-record TAG=... [RELEASE_RUN=...]
	poetry run python scripts/released_manifest_sweep.py --record --tag "$(TAG)" --release-run "$(RELEASE_RUN)"
deployment-check: ## Validate deploy/product.toml and prove the rendered assets match it
	poetry run dotmac-deploy -f $(DEPLOY_DESCRIPTOR) validate
	poetry run dotmac-deploy -f $(DEPLOY_DESCRIPTOR) render --check -o $(DEPLOY_RENDERED) --thresholds $(DEPLOY_THRESHOLDS)

deployment-render: ## Re-render every deployment asset (commit the diff in the same change)
	poetry run dotmac-deploy -f $(DEPLOY_DESCRIPTOR) render -o $(DEPLOY_RENDERED) --thresholds $(DEPLOY_THRESHOLDS)

deployment-plan: ## Print the ordered deployment plan, gates marked (never deploys)
	poetry run dotmac-deploy -f $(DEPLOY_DESCRIPTOR) plan

product-writer-check: ## Require one typed, exact-pinned writer claim for every inventoried product
	poetry run python scripts/product_writer_check.py --check
# DELIBERATELY NOT a prerequisite of `check`. It compares this tree against the
# `source_sha` a candidate receipt records, so it needs history; `check` and the
# CI `quality` matrix run on a default SHALLOW checkout and must stay runnable
# offline, where this can only exit 2 (cannot answer). The gate that actually
# runs it is `tests/architecture/test_candidate_source_binding.py`, in the
# `unit` job, which declares `fetch-depth: 0` — the same split the
# manifest-digest ledger already uses for the same reason.
candidate-source-check: ## Fail if a declared version's candidate was built from other source
	python3 scripts/candidate_source_binding.py --check
candidate-source-write: ## Re-record the candidate-source drift baseline
	python3 scripts/candidate_source_binding.py --write
# The OTHER question the same owner answers, and the one four recurrences needed:
# is a candidate LIVE for the declared version, and has this tree left its bytes
# behind? "Was it built?" is a claim about the build system, so this reads the
# Actions API through `gh` and needs `gh auth` locally / `actions: read` in CI.
# Not in `check` for that reason; its gate is the `candidate-window` CI job.
candidate-window-check: ## Fail if a live candidate's window is open (unrecorded build, or source moved under it)
	python3 scripts/candidate_source_binding.py --window --check
candidate-window-write: ## Re-record the open-candidate-window baseline (state the repair; commit the diff in the same change)
	python3 scripts/candidate_source_binding.py --window --write
rehearsal-status-check: ## Fail if the GENERATED Lane 3 status document drifted
	poetry run python scripts/generate_rehearsal_status.py --check
module-catalog: ## Regenerate the composable-module discovery catalogue
	poetry run python scripts/module_catalog.py
comms-writer-check: ## Product-writer ratchet (ADR-0006 5f, ADR-0018): no product outbox, direct SMTP or inline message copy
	poetry run python scripts/comms_writer_ratchet.py --check --config tests/architecture/comms_writer_ratchet_config.json --backlog tests/architecture/comms_writer_backlog_starter.json
comms-writer-baseline: ## Regenerate the Starter product-writer backlog (commit the diff in the same change)
	poetry run python scripts/comms_writer_ratchet.py --write-backlog --config tests/architecture/comms_writer_ratchet_config.json --backlog tests/architecture/comms_writer_backlog_starter.json
module-catalog-check: ## Fail if the committed module catalogue is stale
	poetry run python scripts/module_catalog.py --check
relationships: ## Regenerate the relationship register and its figures (imports the app)
	poetry run python scripts/module_catalog.py --relationships
relationships-check: ## Fail if the register is older than the code, or a difference has no word
	DATABASE_URL=$${DATABASE_URL:-postgresql+psycopg://x:x@127.0.0.1:1/x} \
	PLATFORM_DATABASE_URL=$${PLATFORM_DATABASE_URL:-postgresql+psycopg://x:x@127.0.0.1:1/x} \
	TRUSTED_PROXY_NETWORKS=$${TRUSTED_PROXY_NETWORKS:-192.0.2.1/32} \
	poetry run python scripts/module_catalog.py --relationships --check
	poetry run python scripts/capability_items.py
native-check: ## Verify generated native build hooks and pinned inputs
	python3 scripts/sync_native_builds.py --check
poetry-lock-check: ## Exact Poetry pin + committed root lock (never regenerates)
	python3 scripts/check_poetry_toolchain.py --active
	poetry check --lock
format-check: ## Formatting is a gate, not a recipe line — CI runs it as its own job
	poetry run ruff format --check .
check: poetry-lock-check lint lint-imports type-check security migration-gate ui-check module-catalog-check relationships-check native-check manifest-digest-check product-writer-check comms-writer-check rehearsal-status-check deployment-check format-check ## Lock + lint + types + security + migration composition + generated catalogues + published manifest digests + design-system assets + deployment descriptor

##@ Testing
test-unit: ## Fast SQLite unit + architecture tests
	poetry run pytest tests/unit tests/architecture -q
# The actual-framework document-policy module is mandatory in the separate
# console-document-policy CI job; all other compatibility modules stay collected.
test-integration: ## Postgres RLS tests (needs test-db-up)
	@test "$$CI" = true && test -n "$$IDENTITY_GRAPH_DATABASE_URL" && test -n "$$IDENTITY_REFERENCE_DATABASE_URL" || { echo "Hosted identity graph configuration required" >&2; exit 1; }
	TEST_DB_CONTAINER=$$(docker compose -f docker-compose.test.yml ps -q | head -n 1) \
	TEST_DATABASE_URL=postgresql+psycopg://$(TEST_DB_USER):$(TEST_DB_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/$(TEST_DB_NAME) \
	TEST_PLATFORM_DATABASE_URL=postgresql+psycopg://$(TEST_DB_PLATFORM_USER):$(TEST_DB_PLATFORM_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/$(TEST_DB_NAME) \
	TEST_MIGRATION_DATABASE_URL=postgresql+psycopg://$(TEST_DB_ADMIN_USER):$(TEST_DB_ADMIN_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/$(TEST_DB_NAME) \
	IDENTITY_REFERENCE_DATABASE_URL="$$IDENTITY_REFERENCE_DATABASE_URL" \
	IDENTITY_GRAPH_DATABASE_URL="$$IDENTITY_GRAPH_DATABASE_URL" \
	poetry run pytest $(INTEGRATION_TARGETS) -q --ignore=tests/unit --ignore=tests/architecture --ignore=tests/compatibility/test_browser_document_policy.py --junitxml="$(INTEGRATION_JUNIT)" $(INTEGRATION_PYTEST_FLAGS)
test: test-unit ## Default test suite
test-cov: ## Unit tests with coverage
	poetry run pytest tests/unit tests/architecture --cov=app --cov-report=term-missing

##@ Database
test-db-up: ## Start disposable test Postgres (TEST_DB_PORT, default 5433) and migrate
	TEST_DB_PORT=$(TEST_DB_PORT) TEST_DB_ADMIN_USER=$(TEST_DB_ADMIN_USER) TEST_DB_ADMIN_PASSWORD=$(TEST_DB_ADMIN_PASSWORD) TEST_DB_NAME=$(TEST_DB_NAME) \
	docker compose -f docker-compose.test.yml up -d --wait
	MIGRATION_DATABASE_URL=postgresql+psycopg://$(TEST_DB_ADMIN_USER):$(TEST_DB_ADMIN_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/$(TEST_DB_NAME) \
	DATABASE_URL=postgresql+psycopg://$(TEST_DB_ADMIN_USER):$(TEST_DB_ADMIN_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/$(TEST_DB_NAME) \
	poetry run alembic upgrade heads
# Every module's tables, owned by app_admin, for tests/test_compositions_work.py.
# The URLs are handed to the later steps of the job only when all of it worked.
test-composition-db: ## A migrated database for the composition walks (CI, after test-db-up)
	docker compose -f docker-compose.test.yml exec -T postgres createdb -U postgres -O app_admin composition
	docker compose -f docker-compose.test.yml exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d composition -c "ALTER SCHEMA public OWNER TO app_admin; GRANT USAGE ON SCHEMA public TO app_user"
	MIGRATION_DATABASE_URL=postgresql+psycopg://app_admin@$(TEST_DB_HOST):$(TEST_DB_PORT)/composition \
	DATABASE_URL=postgresql+psycopg://app_admin@$(TEST_DB_HOST):$(TEST_DB_PORT)/composition \
	poetry run alembic -c app/example/alembic.ini upgrade heads
	echo "TEST_COMPOSITION_DATABASE_URL=postgresql+psycopg://$(TEST_DB_ADMIN_USER):$(TEST_DB_ADMIN_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/composition" >> "$$GITHUB_ENV"
	echo "TEST_COMPOSITION_APP_DATABASE_URL=postgresql+psycopg://$(TEST_DB_USER):$(TEST_DB_PASSWORD)@$(TEST_DB_HOST):$(TEST_DB_PORT)/composition" >> "$$GITHUB_ENV"
test-db-down: ## Stop test Postgres
	TEST_DB_PORT=$(TEST_DB_PORT) TEST_DB_ADMIN_USER=$(TEST_DB_ADMIN_USER) TEST_DB_ADMIN_PASSWORD=$(TEST_DB_ADMIN_PASSWORD) TEST_DB_NAME=$(TEST_DB_NAME) \
	docker compose -f docker-compose.test.yml down -v
# Hosted-only empty identity databases. No existing target is reused or removed.
# The reference migrations supply real cluster roles before this helper is called.
test-identity-db-create:
	@set -eu; \
	test "$$CI" = true && test "$$GITHUB_ACTIONS" = true; \
	printf '%s' "$$GITHUB_RUN_ID" | LC_ALL=C grep -Eq '^[0-9]+$$'; \
	printf '%s' "$$GITHUB_RUN_ATTEMPT" | LC_ALL=C grep -Eq '^[0-9]+$$'; \
	test "$$COMPOSE_PROJECT_NAME" = "starter-identity-$$GITHUB_RUN_ID-$$GITHUB_RUN_ATTEMPT"; \
	test "$$TEST_DB_HOST" = localhost && test "$$TEST_DB_ADMIN_USER" = postgres; \
	printf '%s' "$$TEST_DB_PORT" | LC_ALL=C grep -Eq '^[0-9]{1,5}$$'; \
	test "$${#LEARNING_PAIR_DB_NAME}" -le 63 && test "$${#IDENTITY_REFERENCE_DB_NAME}" -le 63 && test "$${#IDENTITY_GRAPH_DB_NAME}" -le 63 && test "$${#IDENTITY_INSTALLED_DB_NAME}" -le 63; \
	test "$$TEST_DB_PORT" -gt 0 && test "$$TEST_DB_PORT" -lt 65536; \
	printf '%s' "$$IDENTITY_TEST_DB_NAME" | LC_ALL=C grep -Eq '^[a-z][a-z0-9_]{0,62}$$'; \
	test "$$IDENTITY_TEST_DB_NAME" != "$$TEST_DB_NAME"; \
	test "$$LEARNING_PAIR_DB_NAME" != "$$TEST_DB_NAME" && test "$$LEARNING_PAIR_DB_NAME" != "$$IDENTITY_REFERENCE_DB_NAME" && test "$$LEARNING_PAIR_DB_NAME" != "$$IDENTITY_GRAPH_DB_NAME" && test "$$LEARNING_PAIR_DB_NAME" != "$$IDENTITY_INSTALLED_DB_NAME"; \
	test "$$LEARNING_PAIR_DB_NAME" = "starter_learning_pair_$${GITHUB_RUN_ID}_$${GITHUB_RUN_ATTEMPT}"; \
	test "$$IDENTITY_GRAPH_DB_NAME" != "$$IDENTITY_INSTALLED_DB_NAME"; \
	test "$$IDENTITY_REFERENCE_DB_NAME" != "$$IDENTITY_GRAPH_DB_NAME"; \
	test "$$IDENTITY_REFERENCE_DB_NAME" != "$$IDENTITY_INSTALLED_DB_NAME"; \
	test "$$IDENTITY_REFERENCE_DB_NAME" != "$$TEST_DB_NAME"; \
	test "$$IDENTITY_GRAPH_DB_NAME" != "$$TEST_DB_NAME"; \
	test "$$IDENTITY_INSTALLED_DB_NAME" != "$$TEST_DB_NAME"; \
	test "$$IDENTITY_REFERENCE_DB_NAME" = "starter_identity_reference_$${GITHUB_RUN_ID}_$${GITHUB_RUN_ATTEMPT}"; \
	test "$$IDENTITY_GRAPH_DB_NAME" = "starter_identity_graph_$${GITHUB_RUN_ID}_$${GITHUB_RUN_ATTEMPT}"; \
	test "$$IDENTITY_INSTALLED_DB_NAME" = "starter_identity_installed_$${GITHUB_RUN_ID}_$${GITHUB_RUN_ATTEMPT}"; \
	case "$$IDENTITY_TEST_DB_NAME" in "$$IDENTITY_REFERENCE_DB_NAME"|"$$IDENTITY_GRAPH_DB_NAME"|"$$IDENTITY_INSTALLED_DB_NAME"|"$$LEARNING_PAIR_DB_NAME") ;; *) exit 1 ;; esac; \
	test "$$(docker compose -f docker-compose.test.yml exec -T postgres psql -X -U postgres -d "$$TEST_DB_NAME" -Atc "SELECT current_user = 'postgres' AND EXISTS (SELECT FROM pg_roles WHERE rolname='app_admin' AND rolcanlogin AND rolbypassrls AND NOT rolsuper)")" = t; \
	test "$$(docker compose -f docker-compose.test.yml exec -T postgres psql -X -U postgres -d "$$TEST_DB_NAME" -Atc "SELECT count(*) FROM pg_database WHERE datname='$$IDENTITY_TEST_DB_NAME'")" = 0; \
	docker compose -f docker-compose.test.yml exec -T postgres createdb -U postgres --template=template0 --owner=app_admin "$$IDENTITY_TEST_DB_NAME"

test-identity-local: ## Identity database tests on own containers (NOT hosted evidence)
	bash scripts/identity_local_tests.sh

test-identity-reference-db-create:
	@IDENTITY_TEST_DB_NAME="$$IDENTITY_REFERENCE_DB_NAME" $(MAKE) test-identity-db-create

test-identity-reference-db-migrate:
	@set -eu; \
	test "$$CI" = true && test "$$GITHUB_ACTIONS" = true; \
	printf '%s' "$$GITHUB_RUN_ID" | LC_ALL=C grep -Eq '^[0-9]+$$'; \
	printf '%s' "$$GITHUB_RUN_ATTEMPT" | LC_ALL=C grep -Eq '^[0-9]+$$'; \
	test "$$COMPOSE_PROJECT_NAME" = "starter-identity-$$GITHUB_RUN_ID-$$GITHUB_RUN_ATTEMPT"; \
	test "$$TEST_DB_HOST" = localhost && test "$$TEST_DB_ADMIN_USER" = postgres; \
	printf '%s' "$$TEST_DB_PORT" | LC_ALL=C grep -Eq '^[0-9]{1,5}$$'; \
	test "$$TEST_DB_PORT" -gt 0 && test "$$TEST_DB_PORT" -lt 65536; \
	test "$$IDENTITY_REFERENCE_DB_NAME" = "starter_identity_reference_$${GITHUB_RUN_ID}_$${GITHUB_RUN_ATTEMPT}"; \
	test "$${#IDENTITY_REFERENCE_DB_NAME}" -le 63; \
	test "$$IDENTITY_REFERENCE_DB_NAME" != "$$TEST_DB_NAME" && test "$$IDENTITY_REFERENCE_DB_NAME" != "$$IDENTITY_GRAPH_DB_NAME" && test "$$IDENTITY_REFERENCE_DB_NAME" != "$$IDENTITY_INSTALLED_DB_NAME"; \
	test "$$IDENTITY_REFERENCE_DATABASE_URL" = "postgresql+psycopg://app_admin@localhost:$$TEST_DB_PORT/$$IDENTITY_REFERENCE_DB_NAME"; \
	test "$$(docker compose -f docker-compose.test.yml exec -T postgres psql -X -U app_admin -d "$$IDENTITY_REFERENCE_DB_NAME" -Atc "SELECT current_user='app_admin' AND session_user='app_admin' AND r.rolcanlogin AND NOT r.rolsuper AND r.rolbypassrls AND pg_get_userbyid(d.datdba)='app_admin' AND NOT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%') AND (SELECT count(*)=4 AND bool_and(NOT rolsuper AND NOT rolbypassrls) FROM pg_roles WHERE rolname IN ('app_user','platform_api','outbox_dispatcher','platform_outbox_dispatcher')) FROM pg_roles r CROSS JOIN pg_database d WHERE r.rolname=current_user AND d.datname=current_database()")" = t || { echo "Identity reference owner/empty-catalog precondition failed" >&2; exit 1; }; \
	MIGRATION_DATABASE_URL="$$IDENTITY_REFERENCE_DATABASE_URL" DATABASE_URL="$$IDENTITY_REFERENCE_DATABASE_URL" poetry run alembic -c alembic.ini upgrade heads

test-identity-graph-db-create:
	@IDENTITY_TEST_DB_NAME="$$IDENTITY_GRAPH_DB_NAME" $(MAKE) test-identity-db-create

test-learning-pair-db-create:
	@IDENTITY_TEST_DB_NAME="$$LEARNING_PAIR_DB_NAME" $(MAKE) test-identity-db-create

test-identity-installed-db-create:
	@IDENTITY_TEST_DB_NAME="$$IDENTITY_INSTALLED_DB_NAME" $(MAKE) test-identity-db-create

# Graph commands never run `env.py`, so they cannot see the bindings it
# installs. Exporting the pointer here keeps `make migrate-graph` truthful about
# cross-lineage edges; `upgrade` does not need it (env.py installs directly).
MIGRATION_BINDINGS ?= app.migration_bindings:ASSEMBLY_PREREQUISITE_BINDINGS

migrate: ## Apply migrations (uses MIGRATION_DATABASE_URL from env)
	poetry run alembic upgrade heads
migrate-new: ## Create migration: make migrate-new msg="..."
	poetry run alembic revision --autogenerate -m "$(msg)"
migrate-graph: ## Show composed lineage heads + history (no database needed)
	DOTMAC_MIGRATION_BINDINGS=$(MIGRATION_BINDINGS) poetry run alembic heads
	DOTMAC_MIGRATION_BINDINGS=$(MIGRATION_BINDINGS) poetry run alembic history

##@ Dev
dev: ## Run dev server (run `make css-build` at least once first — templates reference static/css/main.css, which is gitignored/build-only)
	poetry run uvicorn app.main:app --reload --port 8000
css-build: ## Build Tailwind CSS once (static/css/src/main.css -> static/css/main.css)
	npm install
	npm run css:build
css-watch: ## Rebuild Tailwind CSS on file change (dev loop)
	npm install
	npm run css:watch

##@ Design system (dotmac-ui)
# NOTE: no npm. The design system's published CSS is generated from its own
# token source by a pure-Python, deterministic build (ADR-0006 D3 — the
# package's toolchain is its business, not a consumer's). Its output is
# COMMITTED, so a checkout has working assets with no build step at all; the
# `ui-check` gate (wired into `make check`) fails if the committed copy drifts
# from its source.
ui-build: ## Regenerate the dotmac-ui compiled assets from the token source (commit the result)
	poetry run python -m dotmac_ui.build
ui-check: ## Fail if the committed dotmac-ui assets are stale
	poetry run python -m dotmac_ui.build --check

ui-browser-check: ## Every shared-UI browser check on an app's pages: make ui-browser-check [BASE=http://host:port] [CONFIG=pages.json] [ONLY=links,default] [PYTHON=path/to/python]
	UI_CHECK_PYTHON="$(or $(PYTHON),python3)" node packages/dotmac-ui/tests/browser/ui-browser-check.cjs $(if $(BASE),--base $(BASE)) $(if $(CONFIG),--config $(CONFIG)) $(if $(ONLY),--only $(ONLY))

ui-showcase: ## Local showcase of the shared UI parts on 127.0.0.1:8007 (made-up data)
	poetry run python -m tools.ui_showcase.server

##@ Docker
docker-build: ## Build local dev image (IMAGE_NAME, IMAGE_TAG, APP_PORT overridable)
	docker build --build-arg APP_PORT=$(APP_PORT) -t $(IMAGE_NAME):$(IMAGE_TAG) .
docker-dev: ## Run app+postgres locally (dev overlay)
	APP_IMAGE=$(IMAGE_NAME):$(IMAGE_TAG) APP_PORT=$(APP_PORT) IMAGE_NAME=$(IMAGE_NAME) IMAGE_TAG=$(IMAGE_TAG) \
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up

##@ Release
bump-version: ## Bump semver: make bump-version part=patch|minor|major
	poetry run python scripts/bump_version.py $(part)
deploy: ## Deploy tag: make deploy TAG=sha-abc123
	IMAGE_NAME=$(IMAGE_NAME) APP_PORT=$(APP_PORT) ./scripts/deploy.sh $(TAG)

.PHONY: help import-gate lint lint-imports format type-check security migration-gate fleet-matrix fleet-facts poetry-lock-check check test test-unit \
	test-integration test-cov test-db-up test-db-down test-identity-db-create test-identity-reference-db-create test-identity-reference-db-migrate test-identity-graph-db-create test-identity-installed-db-create test-learning-pair-db-create migrate migrate-new dev \
	css-build css-watch ui-build ui-check ui-browser-check ui-showcase palette-baseline published-source-drift-baseline released-lineage-coverage-baseline facet-nav-baseline connector-baseline connector-ratchet \
	credential-baseline credential-ratchet \
	executor-retirement-check executor-retirement-baseline executor-retirement-receipt \
	publication-check publication-baseline module-catalog module-catalog-check \
	manifest-digest-check manifest-digest-verify manifest-digest-record \
	product-writer-check \
	docker-build docker-dev \
	bump-version deploy
