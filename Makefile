# Two compose projects:
#   docintel        dev stack: make up / down / migrate. db publishes no port.
#   docintel-test   (TEST_PROJECT) tests: make up-test / test / down-test. db + blob only, on
#                   127.0.0.1:DOCINTEL_TEST_DB_PORT (55432) and :DOCINTEL_TEST_S3_PORT (58333);
#                   the integration tests connect there and drop every table.
COMPOSE      := docker compose
TEST_PROJECT ?= docintel-test
TEST_COMPOSE := docker compose -p $(TEST_PROJECT) -f compose.yaml -f compose.test.yaml
# env -u PYTHONPATH: a host PYTHONPATH (e.g. ROS) would leak foreign pytest plugins into the venv.
CORE         := cd services/core && env -u PYTHONPATH uv run
S3_BUCKET    ?= docintel
WEED_SHELL   := weed shell -master=127.0.0.1:9333 -filer=127.0.0.1:8888

.PHONY: eval-latency test-report up-gpu up-private up-public down-public demo-public demo demo-clean e2e e2e-stack secrets up up-test bucket down down-test migrate test test-web gen-api test-parser test-ocr lint \
        models scan sbom synth eval eval-ca eval-user eval-ablate eval-ablate-check report calibrate

# Random secrets, created once and never overwritten.
secrets:
	@mkdir -p secrets && chmod 700 secrets
	@for f in db_password db_owner_password db_app_password s3_access_key s3_secret_key \
	          jwt_volume_write jwt_volume_read jwt_filer_write jwt_filer_read; do \
	  [ -s secrets/$$f ] || head -c 24 /dev/urandom | base64 | tr -d '/+=\n' > secrets/$$f; done
	@# session_secret keys HMACs for auth bookkeeping; auth refuses keys under 32 bytes, so use 48 random bytes.
	@[ "$$(wc -c < secrets/session_secret 2>/dev/null || echo 0)" -ge 48 ] || head -c 48 /dev/urandom | base64 -w0 > secrets/session_secret
	@[ -s secrets/master_key ] || head -c 32 /dev/urandom | base64 -w0 > secrets/master_key
	@[ -s secrets/database_url ] || printf 'postgresql+psycopg://docintel_app:%s@db:5432/docintel' \
	  "$$(cat secrets/db_app_password)" > secrets/database_url
	@[ -s secrets/s3_config.json ] || printf '{"identities":[{"name":"docintel","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Read","Write","List","Tagging"]}]}' \
	  "$$(cat secrets/s3_access_key)" "$$(cat secrets/s3_secret_key)" > secrets/s3_config.json
	@[ -s secrets/seaweedfs_security.toml ] || printf '[jwt.signing]\nkey = "%s"\n[jwt.signing.read]\nkey = "%s"\n[jwt.filer_signing]\nkey = "%s"\n[jwt.filer_signing.read]\nkey = "%s"\n' \
	  "$$(cat secrets/jwt_volume_write)" "$$(cat secrets/jwt_volume_read)" \
	  "$$(cat secrets/jwt_filer_write)" "$$(cat secrets/jwt_filer_read)" > secrets/seaweedfs_security.toml
	@# Empty unless LLM_PROVIDER=claude: paste the key into this file (never into .env).
	@[ -e secrets/anthropic_api_key ] || : > secrets/anthropic_api_key
	@# Containers run as non-root users under rootless Docker, so the files they mount must be world-readable;
	@# the secrets/ directory itself stays 700. Only the files this target manages are opened up: anything else
	@# kept here (test credentials, third-party keys) keeps its own mode.
	@cd secrets && chmod 644 db_password db_owner_password db_app_password s3_access_key s3_secret_key \
	  jwt_volume_write jwt_volume_read jwt_filer_write jwt_filer_read session_secret master_key database_url \
	  s3_config.json seaweedfs_security.toml anthropic_api_key

# First boot on empty volumes works: db and blob first, then the schema, then everything else
# (api and worker run DBOS with migrations off, so the worker needs the schema before it starts).
up: secrets
	$(COMPOSE) build
	$(COMPOSE) up -d --wait db blob
	@$(MAKE) --no-print-directory bucket
	@$(MAKE) --no-print-directory migrate
	$(COMPOSE) up -d --wait

up-test: secrets
	$(TEST_COMPOSE) up -d --build --wait db blob
	@$(MAKE) --no-print-directory bucket COMPOSE="$(TEST_COMPOSE)"

# The app's S3 identity has no Admin right, so the bucket is created here, inside the blob
# container (master and filer listen on its loopback only).
bucket:
	@$(COMPOSE) exec -T blob sh -c 'echo s3.bucket.list | $(WEED_SHELL) | grep -qw "$(S3_BUCKET)" \
	  || echo "s3.bucket.create -name $(S3_BUCKET)" | $(WEED_SHELL)' >/dev/null
	@echo "bucket $(S3_BUCKET) ready"

down:
	$(COMPOSE) down

down-test:
	$(TEST_COMPOSE) down -v

# alembic, then `dbos migrate` (DBOS system tables in docintel_dbos; api and worker run DBOS with
# run_migrations off). Runs as docintel_owner against the dev stack, in the one-off compose `migrate` service on the
# internal network. If db publishes a port (e.g. make migrate COMPOSE="$(TEST_COMPOSE)"), it
# runs from the host through it instead.
# (`compose port` prints "invalid IP:0", exit 0, for an unpublished port.)
migrate:
	@addr=$$($(COMPOSE) port db 5432 2>/dev/null); \
	case "$$addr" in \
	  *:[1-9]*) cd services/core && pw=$$(cat ../../secrets/db_owner_password) && \
	    export DATABASE_OWNER_URL="postgresql+psycopg://docintel_owner:$$pw@$$addr/docintel" && \
	    env -u PYTHONPATH uv run alembic upgrade head && env -u PYTHONPATH uv run python -m docintel.cli migrate-dbos ;; \
	  *) $(COMPOSE) run --rm migrate ;; \
	esac

test: up-test test-web
	$(CORE) pytest -m "not gpu and not live"

test-web:
	cd web && pnpm install --frozen-lockfile && pnpm test && pnpm typecheck && pnpm lint && pnpm build

# The schema comes from the code (the served /api/v1/openapi.json needs a session). OPENAPI=<file or URL> overrides.
gen-api:
	@[ -n "$(OPENAPI)" ] || $(CORE) python -c 'import json; from docintel.api.app import create_app; print(json.dumps(create_app().openapi()))' > /tmp/docintel-openapi.json
	cd web && OPENAPI=$(or $(OPENAPI),/tmp/docintel-openapi.json) pnpm gen:api

# PYTEST_DISABLE_PLUGIN_AUTOLOAD: keeps stray system pytest plugins (e.g. ROS) off the path
test-parser:
	cd services/parser && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -v

# Model weights, downloaded once into the host cache that embed and the vLLM servers mount read-only with
# HF_HUB_OFFLINE=1 (pinned revisions = compose.yaml / compose.gpu.yaml). ~19 GB for Qwen3.5-9B; files already
# present are skipped. VL=1 adds the opt-in PaddleOCR-VL reader. RapidOCR's PP-OCRv6 ONNX weights ship inside
# its wheel in the ocr image, so there is nothing to fetch for the default reader.
HF_HUB_CACHE_HOST ?= $(HOME)/.cache/huggingface/hub
HF_DOWNLOAD := uvx --from huggingface_hub==1.27.0 hf download --cache-dir $(HF_HUB_CACHE_HOST)
models:
	@df -h $(dir $(HF_HUB_CACHE_HOST)) 2>/dev/null || df -h $(HOME)
	$(HF_DOWNLOAD) Qwen/Qwen3.5-9B --revision c202236235762e1c871ad0ccb60c8ee5ba337b9a
	$(HF_DOWNLOAD) Qwen/Qwen3-Embedding-0.6B --revision 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3
	$(if $(VL),$(HF_DOWNLOAD) PaddlePaddle/PaddleOCR-VL-1.8 --revision 104b2c073daf3dd0fa96d2f1eca46c5002f0e6f5)

# Images this repo builds (the third-party ones are pinned by digest in the compose files).
BUILT_IMAGES = $$($(COMPOSE) config --format json | python3 -c 'import json,sys; c=json.load(sys.stdin); print(" ".join(s.get("image") or c["name"]+"-"+n for n,s in c["services"].items() if "build" in s))')
# The daemon's own socket (DOCKER_HOST covers rootless Docker), so the scanners read local images.
DOCKER_SOCK  := -v $(patsubst unix://%,%,$(or $(DOCKER_HOST),unix:///var/run/docker.sock)):/var/run/docker.sock:ro
TRIVY        := docker run --rm $(DOCKER_SOCK) -v docintel-trivy-cache:/root/.cache -v $(CURDIR)/.trivyignore:/.trivyignore:ro \
                aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
SYFT         := docker run --rm $(DOCKER_SOCK) anchore/syft:v1.57.2@sha256:e97e20b6e6d1699c60296b66ab337941724f9bd06ac279d893eda89601fc4b2a

# Fails on any CRITICAL finding not listed, with its reason, in .trivyignore (docs/security.md). Run after a build.
scan:
	@set -e; imgs=$(BUILT_IMAGES); [ -n "$$imgs" ] || { echo "no images: $(COMPOSE) config listed no built services" >&2; exit 1; }; for img in $$imgs; do echo "== $$img"; \
	  $(TRIVY) image --scanners vuln --severity CRITICAL --exit-code 1 --ignorefile /.trivyignore --no-progress $$img; done

# SPDX JSON per built image, in sbom/ (git-ignored).
sbom:
	@mkdir -p sbom; set -e; imgs=$(BUILT_IMAGES); [ -n "$$imgs" ] || { echo "no images: $(COMPOSE) config listed no built services" >&2; exit 1; }; for img in $$imgs; do \
	  $(SYFT) $$img -o spdx-json > sbom/$$(echo $$img | tr '/:' '__').spdx.json; echo "sbom/$$(echo $$img | tr '/:' '__').spdx.json"; done

test-ocr:
	cd services/ocr && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -m "not gpu" -v

lint:
	$(CORE) ruff check .
	$(CORE) ruff format --check .
	$(CORE) mypy src tests

synth:
	uv run --project eval python -m eval.synth.generate --n 300 --seed 7 --out data/synth

PROVIDER ?= local
# eval needs the system up (make eval-ca eval-user once); ablations: make eval-ablate ABL=...
eval:
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset synth --split test --provider $(PROVIDER)
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset synth_scan --split test --provider $(PROVIDER)
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset cord --split test --provider $(PROVIDER)
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset sroie --split test --provider $(PROVIDER)
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset streams --provider $(PROVIDER)
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset register --provider $(PROVIDER)

EVAL_ENV = EVAL_CA_BUNDLE=$(CURDIR)/secrets/caddy-root.crt EVAL_EMAIL=$${EVAL_EMAIL:-eval@docintel.local} EVAL_PASSWORD=$${EVAL_PASSWORD:-$$(cat secrets/eval-password)}

# Copy Caddy's internal root CA out of the running stack (gitignored; the harness trusts only this, verification stays on).
eval-ca:
	@mkdir -p secrets && $(COMPOSE) exec -T caddy cat /data/caddy/pki/authorities/local/root.crt > secrets/caddy-root.crt && echo "wrote secrets/caddy-root.crt"

# Dedicated eval admin (admin: GET /config and DELETE /files need it). Password is generated into secrets/eval-password.
eval-user:
	@[ -s secrets/eval-password ] || { head -c 18 /dev/urandom | base64 | tr -d '/+=\n' > secrets/eval-password; chmod 600 secrets/eval-password; }
	@printf '%s\n%s\n' "$$(cat secrets/eval-password)" "$$(cat secrets/eval-password)" | $(COMPOSE) exec -T api python -m docintel.cli create-user --email eval@docintel.local --role admin

# make eval-ablate ABL=none|no_grounding|no_second_reader|text_only|text_image|rapidocr|paddleocr_vl|local [LIMIT=20] [GPU=1]
# Restarts only the worker with the env override, checks it, runs eval.run with the label, restores the worker.
eval-ablate:
	$(EVAL_ENV) eval/ablate.sh $(ABL)

# Same, but only prove the switch (no run): make eval-ablate-check ABL=no_second_reader
eval-ablate-check:
	$(EVAL_ENV) eval/ablate.sh $(ABL) --switch-only

report:
	uv run --project eval python -m eval.report

# writes the pipeline's calibration.json from the synthetic dev-split results (run `eval` on --split dev first)
# calibration.json is baked into the core image: rebuild and recreate the worker after writing it
# (the worker publishes calibration_fitted, build_id and ocr_engine to GET /config at startup).
calibrate:
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset synth --split dev --provider local
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset synth_scan --split dev --provider local
	uv run --project eval python -m eval.calibrate
	$(COMPOSE) build api
	$(COMPOSE) up -d --force-recreate --wait worker

# Unloaded per-document latency: one sample in flight, 20 samples.
eval-latency:
	$(EVAL_ENV) uv run --project eval python -m eval.run --dataset synth --split test --provider $(PROVIDER) --concurrency 1 --limit 20

# Playwright end-to-end tests (web/README.md, "Testing").
# e2e: the mock project, no backend needed (starts its own Next dev server with the MSW mock API on :3210).
# e2e-stack: smoke tests against the running stack through Caddy (`make up` first); skips if it is down.
e2e:
	cd web && pnpm install --frozen-lockfile && pnpm exec playwright install chromium && pnpm e2e

e2e-stack:
	cd web && pnpm install --frozen-lockfile && pnpm exec playwright install chromium && pnpm e2e:stack

# Modes and demo (docs/walkthrough-script.md).
#
# make up-gpu       the stack plus the local LLM on an NVIDIA GPU (compose.gpu.yaml; LLM_PROVIDER defaults to local)
# make up-private   the same plus compose.private.yaml: no route out for the worker, cloud providers refused
# Both reuse `up` (secrets, build, db and blob, bucket, migrate, start). COMPOSE given on the sub-make's command
# line reaches its own sub-makes (bucket, migrate) too. Afterwards use the same files for every other command, down
# included: plain `make down` knows only compose.yaml and would leave vllm-llm running. So:
#   make down COMPOSE="docker compose -f compose.yaml -f compose.gpu.yaml"
GPU_COMPOSE     := docker compose -f compose.yaml -f compose.gpu.yaml
PRIVATE_COMPOSE := $(GPU_COMPOSE) -f compose.private.yaml

up-gpu:
	@$(MAKE) --no-print-directory up COMPOSE="$(GPU_COMPOSE)"

up-private:
	@$(MAKE) --no-print-directory up COMPOSE="$(PRIVATE_COMPOSE)"

# make demo: the walkthrough's file set (docs/walkthrough-script.md) on the running stack.
# Creates the admin demo@docintel.local once (password generated into secrets/demo-password; admin so that
# make demo-clean can erase), copies Caddy's root CA (it changes on every Caddy restart), then
# scripts/demo_seed.py generates and uploads the files. DEMO_SEED=<n> gives a new set that is not a duplicate.
DEMO_EMAIL ?= demo@docintel.local
DEMO_SEED  ?= 2026
DEMO_ENV    = EVAL_CA_BUNDLE=$(CURDIR)/secrets/caddy-root.crt DEMO_EMAIL=$(DEMO_EMAIL) DEMO_PASSWORD="$$(cat secrets/demo-password)"

demo: eval-ca
	@[ -s secrets/demo-password ] || { head -c 18 /dev/urandom | base64 | tr -d '/+=\n' > secrets/demo-password; chmod 600 secrets/demo-password; }
	@out=$$(printf '%s\n%s\n' "$$(cat secrets/demo-password)" "$$(cat secrets/demo-password)" | \
	  $(COMPOSE) exec -T api python -m docintel.cli create-user --email $(DEMO_EMAIL) --role admin 2>&1) \
	  || echo "$$out" | grep -q "user exists" || { echo "$$out"; exit 1; }
	@echo "demo user: $(DEMO_EMAIL), password in secrets/demo-password"
	$(DEMO_ENV) uv run --project eval python scripts/demo_seed.py --seed $(DEMO_SEED)

demo-clean: eval-ca
	$(DEMO_ENV) uv run --project eval python scripts/demo_seed.py --delete

# Hosted demo (README "Hosted demo", compose.public.yaml): project iis beside the dev stack, on 127.0.0.1:8580 for
# the Cloudflare tunnel and https://localhost:8544 locally. Put the hosted model's key in secrets/qwen4_api_key and its
# base URL in secrets/qwen4_base_url first.
# Use PUBLIC_COMPOSE for every other command on it, e.g. make migrate COMPOSE="$(PUBLIC_COMPOSE)"; plain
# `docker compose` here means the project named in compose.yaml (docintel), not this one.
PUBLIC_COMPOSE := IIS_LLM_BASE_URL=$$(cat secrets/qwen4_base_url) EDGE_PORT=8544 EDGE_NET_PREFIX=10.231.20 docker compose -p iis -f compose.yaml -f compose.public.yaml
VIEWER_EMAIL   ?= demo-viewer@docintel.local

up-public:
	@[ -s secrets/qwen4_api_key ] || { echo "secrets/qwen4_api_key is missing: the hosted model's API key" >&2; exit 1; }
	@[ -s secrets/qwen4_base_url ] || { echo "secrets/qwen4_base_url is missing: the hosted model's base URL" >&2; exit 1; }
	@chmod 644 secrets/qwen4_api_key  # read by the worker's uid, like the other mounted secrets
	@$(MAKE) --no-print-directory up COMPOSE="$(PUBLIC_COMPOSE)"

down-public:
	$(PUBLIC_COMPOSE) down

# The shared viewer (password generated into secrets/demo-viewer-password, handed out by the owner), then make demo
# on the public stack as its admin demo@docintel.local.
demo-public:
	@[ -s secrets/demo-viewer-password ] || { head -c 18 /dev/urandom | base64 | tr -d '/+=\n' > secrets/demo-viewer-password; chmod 600 secrets/demo-viewer-password; }
	@out=$$(printf '%s\n%s\n' "$$(cat secrets/demo-viewer-password)" "$$(cat secrets/demo-viewer-password)" | \
	  $(PUBLIC_COMPOSE) exec -T api python -m docintel.cli create-user --email $(VIEWER_EMAIL) --role viewer 2>&1) \
	  || echo "$$out" | grep -q "user exists" || { echo "$$out"; exit 1; }
	@echo "viewer: $(VIEWER_EMAIL), password in secrets/demo-viewer-password"
	@$(MAKE) --no-print-directory demo COMPOSE="$(PUBLIC_COMPOSE)" EVAL_BASE_URL=https://localhost:8544

# Test report (Task 27).
# make test-report: every suite (core with coverage, parser, ocr, web unit, Playwright mock and
# stack) with JUnit XML into docs/test-results/, plus coverage.txt and SUMMARY.md generated from
# the XML. The test project also runs the real parser, ocr and embed for the failure scenarios
# (services/core/tests/failure; ports DOCINTEL_TEST_{PARSER,OCR,EMBED}_PORT, from the extra
# overlay compose.test-services.yaml, which only this target and those tests add).
# The Playwright stack suite needs the dev stack (`make up`); it skips itself when that is down.
# A failing suite does not stop the rest; the target fails at the end if any suite failed.
TEST_SERVICES_COMPOSE := $(TEST_COMPOSE) -f compose.test-services.yaml
test-report: secrets
	$(TEST_SERVICES_COMPOSE) up -d --build --wait db blob parser ocr embed
	@$(MAKE) --no-print-directory bucket COMPOSE="$(TEST_SERVICES_COMPOSE)"
	cd web && pnpm install --frozen-lockfile && pnpm exec playwright install chromium
	DOCINTEL_TEST_PROJECT=$(TEST_PROJECT) python3 scripts/test_report.py
