COMPOSE := docker compose
export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

.PHONY: backup restore refresh ui a2a deploy up down status migrate dbt registry extract chunk speakers links embed ner warm sync sync-full sync-deletes fixtures test lint fmt notebooks psql logs

.env:
	cp .env.example .env

up: .env
	mkdir -p logs
	$(COMPOSE) up -d --build  # app services start only after db + phoenix are healthy (depends_on)

down:
	$(COMPOSE) down

status:
	$(COMPOSE) exec -T app knesset status

migrate:
	uv run knesset migrate

# Sync runs natively: knesset.gov.il answers Israeli IPs only, so run from the Mac / home server.
sync:
	uv run knesset sync

sync-full:
	uv run knesset sync --full

sync-deletes:
	uv run knesset sync --deletes

fixtures:
	uv run knesset record-fixtures

backup:  # pg_dump of the knesset and Phoenix databases into ./backups (in the app container)
	$(COMPOSE) exec -T app knesset backup

restore:  # make restore DIR=backups/<time> — replaces the database (asks first)
	$(COMPOSE) exec app knesset restore $(DIR)

refresh:  # the incremental refresh in one command (needs an Israeli IP; GPU for embed/ner)
	uv run --extra embed knesset daily $(ARGS)

dbt:
	uv run knesset dbt build

registry:
	uv run knesset registry

# Extraction runs in the app container (LibreOffice inside); needs an Israeli IP.
# Pass options with ARGS, e.g. make extract ARGS="--priority 1 --limit 50"
extract:
	$(COMPOSE) exec -T app knesset extract $(ARGS)

# Chunking and embedding run natively (embedding needs the GPU: uv sync --extra embed).
chunk:
	uv run knesset chunk $(ARGS)

speakers:
	uv run knesset speakers $(ARGS)

links:
	uv run knesset links $(ARGS)

embed:
	uv run --extra embed knesset embed $(ARGS)

ner:
	uv run --extra embed knesset ner $(ARGS)

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

ui:  # the Chainlit UI natively (models on the local GPU); stops the docker `ui` on the same port
	-$(COMPOSE) stop ui 2>/dev/null
	uv run --extra embed chainlit run src/knesset/ui/app.py --host 127.0.0.1 --port 8000

a2a:  # the analyst and researcher as A2A services (docker; researcher on CPU)
	$(COMPOSE) --profile a2a up -d --build agent-analyst agent-researcher

deploy:  # on the home server: the latest main, images rebuilt, services restarted; data untouched
	git pull --ff-only
	$(COMPOSE) --profile a2a up -d --build
	$(COMPOSE) exec -T app knesset migrate
	$(COMPOSE) exec -T app knesset status

notebooks:
	uv run --extra embed jupytext --to ipynb --execute notebooks/[0-9]*.py

warm:  # load the vector index into shared buffers (kept across restarts by pg_prewarm)
	$(COMPOSE) exec -T db psql -U postgres -d knesset -c "create extension if not exists pg_prewarm" -c "select pg_prewarm('text.chunks_embedding_hnsw') as index_pages"

psql:
	$(COMPOSE) exec db psql -U postgres -d knesset

logs:
	$(COMPOSE) logs -f --tail 100
