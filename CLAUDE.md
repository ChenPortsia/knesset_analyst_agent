# Working rules

The full plan is in `PLAN.md`. Status per phase is in `PROGRESS.md`.

- Do one phase at a time. At the end of each phase:
  - run the tests, `ruff` and the phase notebook headless;
  - update `PROGRESS.md` (what was built, measured numbers, open issues);
  - commit, and tag `phase-N`;
  - **stop and report to the user** before starting the next phase.
- **Stop and ask the user** before:
  - any paid LLM or embedding run projected above $5;
  - any destructive database operation (drop, truncate, reset);
  - changing a decision recorded in PLAN.md §13.
- Tests never call knesset.gov.il or paid APIs. Use the recorded fixtures in `tests/fixtures/`. Live checks live in notebooks and the CLI only.
- **Dev scope:** text, embedding and enrichment steps accept `--knessets 25,26` (default from `.env` `SCOPE_KNESSETS`), so development iterates on a small slice. The full archive runs only when the user asks.
- **Secrets** live in `.env` only (gitignored). Never log API keys, passwords or full user emails.
- **Simple over clever:** plain functions, typed, short modules. Add a dependency only if it removes real code.

## Commands

- `make up` — start db, phoenix, app, ui, scheduler (creates `.env` from `.env.example` if missing)
- `make refresh` — the incremental refresh in one command (`uv run --extra embed knesset daily [--skip ner,embed]`): sync → dbt → registry → extract → chunk → embed, links, structure, ner → dbt committee profiles; native on the Mac (Israeli IP, GPU); extract runs in the app container when LibreOffice is not installed natively; a failed step blocks only the steps that need it; summary at the end
- Nightly: the `scheduler` container runs `knesset daily` at 03:30 (`deploy/crontab`); alerts on failure via `ALERT_*` in `.env` (Telegram and/or email); `uv run knesset alert-test`; notebook 11 shows the runs
- `make backup` (weekly from the scheduler too) / `make restore DIR=backups/<time>` (asks first; checks row counts against the manifest); deploying to the home server: `deploy/home-server.md`; code updates there: `make deploy` (pull main, rebuild, restart, migrate); notebook 12 after a restore
- `make status` — `knesset status` inside the app container; `uv run knesset status` runs it natively
- `make migrate` — apply new `sql/NNN_*.sql` (also run by `status` and `sync`)
- `make sync` / `sync-full` / `sync-deletes` / `fixtures` — OData load; needs an Israeli IP, so run natively on the Mac
- `make dbt` — `knesset dbt build` (marts in schema `marts`; any dbt command: `uv run knesset dbt <args>`)
- `make registry` — rebuild `text.documents` from the synced `KNS_Document*` rows
- `make extract ARGS="--priority 1"` — download + extract Word files in the app container (LibreOffice); needs an Israeli IP (`--redo docx,doc` re-extracts done files of those types)
- `make chunk` — chunk extracted documents and resolve speakers (native)
- `make speakers` — re-resolve chunk speakers to `dim_person` in place (embeddings untouched)
- `make embed ARGS="--limit 1000"` — bge-m3 embeddings on the local GPU (native, `embed` extra); `--index` builds HNSW
- `make warm` — load the HNSW index into Postgres shared buffers (after building it; kept across restarts)
- `uv run knesset samples [--per-type 3]` — sample documents per type + markup tag counts into `eval/samples/` (for reading)
- `uv run knesset links` — enrichment tier 1 (chunks → session items, speakers → person/faction)
- `uv run knesset structure` — protocol sections (agenda items, words per speaker) and attendance lists → `text.sections`, `text.section_speakers`, `text.participants`
- `make ner ARGS="--limit 2000"` — named entities in chunks (DictaBERT-NER, local GPU, `embed` extra) → `text.chunk_entities` source `ner`; resumable via `text.chunk_ner`
- `uv run --extra embed knesset search "…" [--k 5] [--keywords-only]` — hybrid search with timings (debug)
- `uv run --extra embed knesset ask "…" [--thread <id>]` — paid: ask the agents (LangGraph; streams steps, asks back if unclear, `--thread` continues a conversation; capped by `AGENT_MAX_COST_USD` per question); notebook 07 is capped at $5
- `uv run --extra embed --with "langgraph-cli[inmem]" langgraph dev` — the graph in LangGraph Studio (`langgraph.json`)
- `uv run --extra embed knesset eval --configs baseline,haiku-specialists [--max-usd 5] [--ids …] [--resume logs/eval/<run>.jsonl]` — paid: the eval set (`eval/questions.yaml`) under model configurations (`eval/configs.yaml`), graded in code; answers + Markdown report in `logs/eval/`; OpenAI models need `--extra openai` and `OPENAI_API_KEY`
- LangSmith (optional): `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY` in `.env`; `ask` and `eval` hand them to LangChain (runs tagged `eval`, `config:<name>`, `q:<id>`)
- UI (Phase 9): `make ui` (Chainlit natively, http://localhost:8000 — preferred on the Mac: search runs on the GPU; the docker `ui` service runs it on CPU; both load the search models at startup); needs `CHAINLIT_AUTH_SECRET` in `.env` (`uv run chainlit create-secret`); users: `uv run knesset user add <email> --name … [--role admin]`, `user disable|set-limit|list`; `/admin` in the chat (admins) shows usage and feedback; the chat has a live flow diagram (`public/elements/AgentFlow.jsx`) and a "show internals" switch; pages under `/pages/…` (header links): Retrieval lab, Data & loading, Semantic layer + tools, Under the hood, NER lab, Trace explorer, Prompts, על המערכת (`ui/pages.py`, data in `ui/labs.py`)
- A2A (Phase 8): `uv run knesset a2a-serve analyst` / `uv run --extra embed knesset a2a-serve researcher` (or `make a2a`, docker); `knesset a2a-card <url>`; switch with `AGENT_<NAME>_MODE=a2a` and `AGENT_<NAME>_TOKEN` in `.env`
- Agent models and effort: `src/knesset/agents/agents.yaml` (not `.env`); limits stay in `.env`
- Semantic layer (what the data means, for the agents): `src/knesset/semantic.yaml`; add a metric there rather than a new SQL tool
- `uv run knesset traces [--n 10]` — recent agent questions from Phoenix: path, verdict, cost, steps, answer
- `uv run knesset trace [<trace id>]` — one question's full trace (plan, tool calls and outputs, findings, check, answer) as Markdown in `logs/traces/` (default: the latest question)
- `uv run knesset topics` — load `src/knesset/enrich/topics.yaml` into `text.topics`
- `uv run knesset label` — hand-label the gold set (`eval/labeled_chunks.jsonl`)
- `uv run knesset topics-teach --n 500 [--dry-run]` — paid: LLM teacher labels (Batch API, capped by `TOPIC_BUDGET_USD`); `topics-collect`, `topics-eval`, `topics-apply`
- `make test` (DB tests need `make up`), `make lint`, `make notebooks`
