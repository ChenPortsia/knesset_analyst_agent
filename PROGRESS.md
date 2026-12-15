# Progress

## Phase 0 — Scaffold and observability ✅ (tag `phase-0`)

**Built**
- `uv` project (Python 3.12), `pyproject.toml` with ruff + pytest config, `uv.lock`.
- `Dockerfile`: python:3.12-slim-trixie + LibreOffice Writer (headless) + tzdata + supercronic v0.2.33; deps installed with `uv sync --locked`.
- `docker-compose.yml`: `db` (pgvector/pgvector:pg17, named volume `pgdata`), `phoenix` (arizephoenix/phoenix:version-21.1.0, Postgres storage in its own `phoenix` database), `app` (idle; `docker compose exec app knesset …`), `ui` (static placeholder on :8000), `scheduler` (supercronic, `deploy/crontab`, Israel time). Every port binds to 127.0.0.1. db and phoenix have healthchecks, so `make up` (`--wait`) returns only when they are ready.
- `sql/000_init.sql` (runs on first start of an empty volume): roles `etl`, `agent_ro` (read-only, 15 s statement timeout), `ui_app`, `phoenix`; extensions `vector`, `pg_trgm`; schemas `raw`, `ops`, `text`, `marts` (owned by etl), `app` (owned by ui_app); `ops.sync_state`, `ops.runs`, `ops.failures`. Passwords come from `.env` via psql `\getenv`.
- `src/knesset/`: `config.py` (settings from `.env`, device detection mps → cuda → cpu, cpu when torch is absent), `db.py`, `log.py` (structlog JSON lines to `logs/<step>/<date>.jsonl`, 90-day pruning, `run()` helper → run_id on every line, one span and one `ops.runs` row per step), `tracing.py` (Phoenix OTLP/HTTP, trace check, trace links), `nb.py` (`q`, `runs`, `failures`, `trace_link`), `cli.py` (`knesset status`).
- `knesset status` checks db + pgvector + schemas + roles, `agent_ro` login, Phoenix health, device and scope, then emits a test span and confirms Phoenix received it. Exit code 1 on any failure.
- Tests (8, offline), notebook `00_setup`, GitHub Actions (`test` job: ruff + pytest; `stack` job: `make up`, `make status`, native `uv run knesset status`, `make notebooks`).

**Measured (Linux container session)**
- `knesset status`: all checks ok; test span visible in Phoenix with its child span (`/redirects/traces/<id>` opens it).
- pytest: 8 passed in 0.3 s. ruff: clean. Notebook 00 runs headless.

**Notes and open issues**
- Phoenix 21 turns auth on by default, which silently rejected spans with 401. Set `PHOENIX_ENABLE_AUTH=false`, acceptable because Phoenix is bound to localhost / Tailscale only (PLAN §6). `knesset status` now fails if the test span does not arrive.
- The app image could not be built inside this dev session (its network blocks Debian mirrors and GitHub release downloads). The CI `stack` job verifies it on a clean Linux clone: image build, all 5 services healthy, `make status` in the container, native `uv run knesset status`, notebook 00 — green on run 3. macOS (M1, Docker Compose v2.6.0): `make status` and native `uv run knesset status` all ok, trace received.
- CI found two bugs, both fixed: supercronic must be started by absolute path (it re-execs `argv[0]`); containers ran as root and left root-owned files in the bind-mounted `logs/`, breaking native runs on Linux/WSL2 — app containers now run as the host user (`HOST_UID`/`HOST_GID`, exported by the Makefile).
- supercronic is downloaded per `TARGETARCH` without a checksum pin (one checksum per arch); revisit if needed.
- `sql/000_init.sql` only runs on an empty volume. Later DDL (Phase 1+) will need a small apply step (`knesset db migrate`), not a volume reset.
- `make up` no longer uses `--wait`: Compose v2.6 waits forever on services without a healthcheck. `depends_on: service_healthy` already holds app/ui/scheduler until db and phoenix are ready. Docker Desktop on the Mac (Compose v2.6.0, 2022) should be updated.
- Device shows `cpu` natively on the Mac because torch is not installed yet; the `gpu` extra (torch → `mps`) is added in Phase 4.
- The trace link printed inside the container uses the internal host `phoenix:6006`; open the same path on `localhost:6006`. Fix with a separate public URL setting when the UI needs links (Phase 9).
- `docker-compose.gpu.yml` deferred to Phase 4 (native `uv run knesset embed` against the Dockerized db already works since ports are on localhost).

## Phase 1 — Structured load ✅ (tag `phase-1`)

**Built**
- `odata.py`: `parse_metadata()` → `EntitySet(name, url_name, base_url, columns, has_last_updated)` with the §4 overrides (`KNS_DocumentQuerie` → `KNS_DocumentQuery`, lobbyist sets → `/OdataV4/Lobbyist`). One HTTP/2 `httpx.AsyncClient`, one global semaphore (`ODATA_CONCURRENCY`, default 8), retries with jittered backoff on 5xx / WAF answers (473, 481) / timeouts, concurrency halved once per WAF episode, `GeoBlockedError` on the `maintenance-page-geo` redirect or an HTML answer. Handles the bare-array, camelCase `KNS_DocumentQuery`.
- `sync.py`:
  - **Full load:** 8 Id-range partitions for tables > 100k rows (last one open-ended), keyset pages `Id gt last [and Id le hi]` by Id, `$top=100`; every 10 pages: `COPY` to a temp table → upsert (only changed docs) → per-partition checkpoint, all in one transaction. All tables run concurrently under the global semaphore. A restart resumes from the checkpoints; the primary key makes duplicates impossible.
  - **Incremental:** `LastUpdatedDate gt (watermark − 48h)` with keyset paging; tables without `LastUpdatedDate` are re-walked.
  - **Deletes** (`--deletes`): tables ≤ 100k rows, live Ids vs raw; missing rows move to `raw._deleted`. Refuses to delete > 10% (and > 10 rows) of a table in one go.
  - Stops a walk on a page with no new Ids, so an endpoint that ignores `$filter` can't loop forever.
  - One `ops.runs` row per sync (`rows_in` = HTTP requests, `rows_out` = rows written), per-table failures in `ops.failures`, a `table_synced` log line per table (mode, rows, requests, seconds).
  - Naive datetimes are read as Israel time (session timezone `Asia/Jerusalem`).
- `raw.<set lowercased>(id bigint pk, doc jsonb, last_updated timestamptz, loaded_at)`, created on demand.
- Migrations: `knesset migrate` applies `sql/NNN_*.sql` as etl (tracked in `ops.migrations`); `status` and `sync` run it automatically. `001_ops_raw.sql` holds the ops tables (moved out of `000_init.sql`, idempotent for existing volumes) and `raw._deleted`. Checked on an existing Phase 0 volume and on a fresh one.
- CLI: `knesset sync [--tables a,b] [--full] [--deletes]`, `knesset migrate`, `knesset record-fixtures`. Make: `sync`, `sync-full`, `sync-deletes`, `fixtures`, `migrate`.
- Tests: 24 offline (fake OData server via `httpx.MockTransport`, synthetic `tests/fixtures/metadata.xml`), incl. partitioned full load, crash + resume without duplicates, incremental filter and watermark, deletes and the mass-delete guard. DB tests use a throwaway `knesset_test` database and skip if Postgres is down; CI's test job runs them against a Postgres service.
- Notebook `01_odata_load`: counts vs live `$count` (asserts ≤ 0.5%), sync state, throughput, raw samples, kill-and-restart resume test on `KNS_Bill`, timed incremental run.
- Fix: `log.run` now records cancellation / Ctrl-C as `failed` (was `ok`).

**Acceptance (measured on the Mac, 17–18 Nov 2026)**

| Check | Target | Measured |
|---|---|---|
| Full load | < ~4.5 h (was ~1 h, changed with the user's approval) | 4 h 21 min, 48/48 tables, 3,320,486 rows (run `504e42bd30a8`) |
| Counts vs live `$count` | within 0.5% | 0 of 48 sets off; 3,397,137 raw rows; largest gap `KNS_DocumentBill` 0.28%, measured just before the incremental run that fetched 308 of those rows |
| Kill and restart | resumes, no duplicates | `KNS_Bill` cancelled after 20 s, resumed in 339 s: 60,291 rows = 60,291 distinct = 60,291 live |
| Incremental | minutes | 2.5 min, 501 rows written (308 `KNS_DocumentBill`, 193 `KNS_PlmSessionItem`) |
| Notebook 01 | runs headless | ✓ |
| Tests | offline | 24 passed, incl. the recorded live fixtures (`tests/fixtures/live/`) |

**Live findings**
- First full load on the Mac (run `86d4e91b1dbf`, 84 s): 16 tables done, 32 failed mid-walk on **HTTP 481**, a second non-standard firewall status besides 473. Fix: 481 handled like 473 (retry, halve concurrency), firewall backoff 10 s → 120 s with 8 attempts, at most one halving per 30 s. Checkpoints kept the partial progress.
- **Full load completed** (Mac, run `504e42bd30a8`, started at `ODATA_CONCURRENCY=4`, resuming the first attempt's checkpoints): **48/48 tables, 3,320,486 rows written in 4 h 21 min**, 0 failures. `KNS_PlenumVoteResult` 1,945,822 rows (§4: 1.95M).
  - The WAF answered 481 after ~90 s at concurrency 4 (≈ 15 req/s); concurrency fell to 2, then 1 within 3 min, and stayed at 1 with no further 481s. Sustained rate ≈ 2.1 requests/s (33,627 requests), the same pace as the reference implementation. The WAF limits requests per time window, so the < 1 h target is not reachable from one IP.
  - The server closes each HTTP/2 connection after 2,000 streams (`ConnectionTerminated last_stream_id:1999`); retried transparently, about every 5 min.
  - Fixed: the per-table `requests` in `table_synced` counted all concurrent requests; it now counts each table's own (a context-variable counter per table task).
- Compared with the reference `zomer-g/ckan-version-tracker` (`app/services/knesset_db.py`, `knesset_http.py`): same keyset paging, 10-page batches, 48 h overlap, endpoint overrides, and the same incremental literal (`LastUpdatedDate gt <UTC>Z and Id gt X`), which runs in their production; `Id gt` filtering works on `KNS_DocumentQuery` there too. The difference is pacing: they walk one table and one request at a time (≈ 2 pages/s, ≈ 5 h for a full load) and never meet the WAF. Copied their 90 s / 20 s connect timeout.
- `knesset_tables_meta.py` (Hebrew table descriptions) is to be copied with attribution in Phase 2, for the dbt docs and the Analyst prompt.
- From the recorded fixtures: the Lobbyist service supports `$count` (830 lobbyists); `KNS_DocumentQuery` is a bare array with camelCase keys and offset-less datetimes, as in §4.

**Open issues**
- Concurrency never climbs back after a WAF halving; harmless for the daily increment, revisit only if runs get slow.
- `KNS_BroadcastCommitteSession` (109k rows, no `LastUpdatedDate`) is re-walked on each incremental run; the whole incremental still took 2.5 min.
- Deletes (`knesset sync --deletes`) are built and tested offline but not yet run live; Phase 11 schedules them weekly.

## Phase 2 — dbt models ✅ (tag `phase-2`)

**Built**
- `dbt/` project (dbt-core 1.12, dbt-postgres 1.11); run with `knesset dbt <args>` (`make dbt` = build), which passes the `.env` connection to `dbt/profiles.yml` and logs one `ops.runs` row. Anonymous usage stats off.
- Sources: 20 `raw.*` tables (`models/sources.yml`), described in English plus the Hebrew descriptions from `src/knesset/tables_meta.py` (copied verbatim from zomer-g/ckan-version-tracker with its MIT notice; excluded from ruff).
- Staging: 20 ephemeral `stg_*` models (inlined into the marts, so no extra schema or grants), built with two macros:
  - `j(col, type)`: typed jsonb extraction. Source datetimes carry an Israel offset; `::timestamp` keeps the wall-clock time, so every mart timestamp is Israel local time.
  - `he_norm(expr)`: drops direction marks and niqqud, maps geresh/gershayim and curly quotes to ASCII, NBSP → space, collapses whitespace.
- Marts (16 tables in `marts`, readable by `agent_ro`): `dim_knesset`, `dim_status`, `dim_item_type`, `dim_ministry`, `dim_faction`, `dim_committee`, `dim_person` (name variants in both orders, incl. spellings from vote results; MK terms from faction memberships), `fct_person_position`, `fct_committee_session`, `fct_plenum_session`, `fct_session_item` (committee + plenum items, key `c:`/`p:` + id), `fct_bill` (status, `is_passed`, initiators/joiners), `fct_vote` (for/against/abstain counts), `fct_vote_result` (faction at vote time: the membership covering the vote date, latest start wins), `fct_query`, `fct_agenda`.
- `schema.yml`: bilingual ("English | עברית") descriptions for every mart and column (they feed the Analyst prompt in Phase 7). 48 tests: unique/not_null keys and accepted values fail the build; tests on source references (relationships, not_null foreign keys) and the guessed vote-result labels only warn.
- `tests/test_dbt.py`: builds the project on synthetic raw rows and checks faction at vote time (incl. a vote on a membership's last day), vote counts, Israel wall-clock timestamps, Hebrew normalization, name variants, `is_passed`, session-item keys, `dim_knesset`. Found and fixed: `dim_knesset.finish_date` took the max of past periods for the current Knesset.
- Notebook `02_marts`: row counts, dbt test results, faction-match rate (overall and per year), the real vote-result labels and bill statuses, sample analyses (bills per Knesset, top initiators, committee activity, queries per ministry, faction cohesion). Runs end to end on the synthetic marts.

**Real data (Mac, 18 Nov 2026)**
- `make dbt`: 16 models + 48 tests in 22 s; `PASS=61 WARN=3 ERROR=0`. Notebook 02 runs headless.
- Rows: `fct_vote_result` 1,953,822 · `fct_session_item` 249,778 · `fct_committee_session` 109,289 · `fct_bill` 60,291 · `fct_query` 42,824 · `fct_vote` 36,144 · `fct_person_position` 24,080 · `fct_agenda` 22,072 · `fct_plenum_session` 8,799 · `dim_person` 1,235 · `dim_faction` 556 · `dim_committee` 2,905 · `dim_ministry` 922 · `dim_status` 82 · `dim_knesset` 27 · `dim_item_type` 8.
- Faction at vote time matched for 100% of vote results, every year 1982–2026. Faction cohesion in Knesset 25: 99.3–100% of for/against votes follow the faction majority.
- The warnings, and what was done:
  1. Vote-result labels are בעד (7), נגד (8), נמנע (9), נוכח (6, present, did not vote), הצביע (11, voted, secret ballot), לא נכח/ אינו נוכח (10). Accepted values corrected; `fct_vote.n_present` added.
  2. 39,226 session items use item types missing from `KNS_ItemType`: 11 (28,043 items, mostly committee general topics), 9 (11,120 plenum topics), 950 (63 oral question slots). Added to `dim_item_type` with descriptions inferred from item names, flagged `is_inferred`.
  3. 3,763 vote results reference votes missing from `KNS_PlenumVote`: a source gap; stays a warning.
- `is_passed` now also counts status 6030 "פורסם ברשומות" (1,054 bills) besides 118 "התקבלה בקריאה שלישית" (7,752).
- Rebuild with the fixes: `PASS=63 WARN=1 ERROR=0` in 22 s; the one warning is the source gap in item 3.

**Open issues**
- 885 bills have no `knesset_num`.
- `dim_knesset` has 27 rows for Knessets 1–26: one extra `KnessetNum` value in `KNS_KnessetDates` to look at.

## Phase 3 — Document text (Word only) ✅ (tag `phase-3`)

**Built**
- `sql/002_text_documents.sql`: `text.documents` (PLAN §5 columns plus `source_updated`, `priority`, `group_type_id`, `detected_type`), indexes on status/priority and parent.
- `documents.py`:
  - **Registry** (`knesset registry`): one row per `KNS_Document*` row (7 source tables; `doc_id` = `<parent_type>:<source id>`), with Knesset, committee and date from the parent row. Selection: among files with the same name (same document, different formats) docx > doc > rtf, the rest `superseded`; a PDF is `superseded` when its parent and document type have a Word file, else `skipped_pdf`; other formats `skipped_other`. Several different Word files of one parent and type are all kept (e.g. attachments): a refinement of the plan's "per parent and document type". Priority 1 committee protocols, 2 plenum protocols (document type contains "פרוטוקול"), 3 bills, all in the scope Knessets; 4 the rest. Re-runs keep `done`/`failed` rows unless the URL or `LastUpdatedDate` changed, which resets them to `pending` with 0 attempts.
  - **Extraction** (`knesset extract [--knessets 25,26|all] [--priority N] [--limit N]`): batches of 200 pending documents by priority, Knesset (newest first) and date. Download through the WAF-aware client; format confirmed by magic bytes (a ".doc" that is really a PDF becomes `skipped_pdf`; an HTML page is a failed attempt); .docx with python-docx (body paragraphs and tables in order); .doc/.rtf with LibreOffice headless (`txt:Text (encoded):UTF8`), `SOFFICE_WORKERS` (default 4) slots, each with its own user profile, in a temp dir always removed. Cleaning: NFC, direction marks removed, maqaf/geresh/gershayim/NBSP normalized, whitespace collapsed, page numbers and repeated short lines (5+ times; running headers and footers) dropped, speaker lines (ending with ':') kept. Stores `text`, `n_chars`, `content_hash` (sha256), `detected_type`. Max 3 attempts, each failure in `ops.failures` with its attempt number. A geo-block aborts the run.
- `make registry`; `make extract ARGS=...` runs in the app container.
- Tests (31 total, 6 new): cleaning, magic bytes, .docx order, a real LibreOffice .doc conversion (skipped where LibreOffice is missing, as on the CI test runner), registry selection and change detection, extraction end to end against a fake file server (404 retried → `failed` after 3 attempts, PDF disguised as .doc, no temp files left).
- Notebook `03_documents`: status by priority/type, the ≥ 98% priority-1 check, the PDF-only gap report, failures, text quality (length, broken characters, Hebrew share), and 20 random protocols to read.
- Fixed: the logger kept a reference to the `sys.stderr` of the moment `configure()` ran (a closed stream after a CLI test); it now looks it up on each use.

**Live findings**
- Registry on the real data (11 s): 373,934 files; 185,937 pending (Word), 86,168 skipped_pdf, 54,322 skipped_other, 47,507 superseded.
- First trial batch: 47 of 50 downloads got **HTTP 406** because the client sent the API's `Accept: application/json`; fixed by sending `Accept: */*` for files (the fake server in the tests now answers 406 to a JSON Accept). The 47 documents keep 2 attempts.

- Priority 1 (committee protocols, Knessets 25–26): **9,377 / 9,377 done (100%)** in 47 min (≈ 3.3 docs/s, no WAF answers); one LibreOffice timeout succeeded on the rerun. 9,376 of the ".doc" files are really .docx (python-docx path).
- Text quality: median 53,514 chars, 1 document under 500 chars, 0 with U+FFFD, Hebrew share ≥ 0.9 in all (1.0 in 9,371). Samples read correctly: headers, attendance lists (table rows as `name | – | role`) and the Knesset's own `<< נושא >>` markup, which Phase 4 can use for speaker/topic boundaries.
- Fixed: plenum protocols are filed as "דברי הכנסת", not "פרוטוקול", so priority 2 was empty (they were in 4).
- PDF gap over all Knessets: committee protocols 30,925 PDF-only parents vs 62,324 with Word (33%), plus 32,036 scanned TIF protocol files (old Knessets); see notebook 03 for the per-Knesset table.

**Acceptance**

| Check | Target | Result |
|---|---|---|
| Priority-1 Word documents done | ≥ 98% | 9,377 / 9,377 (100%) |
| Sample of 20 reads correctly | user check | confirmed by the user |
| PDF gap quantified | report | notebook 03 + the table below |
| Notebook 03 | runs headless | ✓ |

**PDF gap, Knessets 25–26 (reviewed with the user, 18 Nov 2026)**: no committee or plenum protocol is PDF-only. PDF-only parents (vs with Word): committee background material 2,992 (1,017), bill texts for 1st reading 714 (0), for 2nd/3rd reading 606 (0), published laws 572 (0), ministers' answers to queries 629 (12), committee decisions 752 (644), drafts for committee discussion 678 (297), secondary-legislation filings 1,212 (45) and 724 (47), research-center documents 643 (1, out of scope §12). Bill texts after the early stage and written query answers are PDF-only. **Decision: keep "no PDFs" (§13 default) for now**; revisit in Phase 7 if the agents need bill wording or query answers.

**After the tag (dev scope completed)**
- Priority 2 (plenum protocols, 25–26): 421 done. Priority 3 (bills, 25–26): 7,615 done in 26 min; 1 file 404s on the server.
- Priority 4 in 25–26: 6,430 done in 21 min, 43 failed attempts in three groups, fixed: .docx files python-docx cannot open (broken internal references, `word/NULL`) or finds no body text in (text boxes) now fall back to LibreOffice; NUL and other control characters are removed in cleaning (Postgres rejects NUL). Rerun picks them up.
- Rerun with the fixes: 15 more done. Left without text (28 of ≈ 23,890 Word documents in Knessets 25–26, 0.1%): 23 with no text in either python-docx or LibreOffice (scanned pages inside Word files), 3 corrupt .docx LibreOffice cannot load either, 1 file 404 on the server. They end as `failed` after their third attempt.

**Notes**
- Chunk/embedding invalidation when a document's `content_hash` changes belongs to Phase 4 (no chunks exist yet).
- Whether `fs.knesset.gov.il` sits behind the same WAF as the API is unknown; the client handles 473/481 either way.

## Phase 4 — Chunking and embeddings ✅ (tag `phase-4`)

**Built**
- `sql/003_chunks.sql`: `text.chunks` (PLAN §5 columns plus `speaker_role`, `speaker_confidence`, `tsv_stripped`), GIN on both tsvectors, btree on `chunk_hash` and `person_id`; `text.he_strip()`; `text.documents.chunked_hash`.
  - Deviation from §5: `chunk_hash` is indexed, not unique. Identical text occurs in several documents (boilerplate, duplicate files); the hash is used to embed it once.
- `chunks.py` (`knesset chunk [--knessets]`):
  - Speaker turns from the Knesset's tags (`<< דובר >> name: << דובר >>`; topic tags `<< נושא >>` are not speakers). Protocols without tags fall back to short `name:` lines; non-protocol documents never do (bills have `הגדרות:` lines).
  - Chunks pack whole turns up to ~500 tokens; a longer turn is split into sentence windows with ~60 tokens of overlap and its speaker line repeated in every piece. Other documents: sentence windows that keep paragraph breaks. Never mid-sentence. Contiguous `ord`. bge-m3 tokenizer (`tokenizers`, downloaded once).
  - Speakers: dominant speaker per chunk → `dim_person` by normalized name (titles, faction in parentheses and role after a dash removed): exact variant of a person active on the session date (confidence 1.0 if also in the protocol's attendance list, else 0.9); unique variant but not active (0.6); last name unique among people present and active (0.7); else unresolved (most invitees are not in `dim_person`).
  - Documents whose `content_hash` differs from `chunked_hash` are re-chunked (old chunks deleted in the same transaction) — the invalidation deferred from Phase 3.
- `embed.py` (`knesset embed [--knessets] [--limit] [--batch] [--index]`, native with the `embed` extra): bge-m3 via sentence-transformers on the detected device (fp16 on mps/cuda), normalized, `max_seq_length` 1024, shortest chunks first, one commit per batch (resumable), each distinct text embedded once and copied to duplicates. `--index` builds HNSW (`halfvec_cosine_ops`) after the bulk embed.
- Hebrew keyword search: `he_strip` removes up to 3 prefix letters while 3+ letters remain, applied to text and query alike (ובכנסת, הכנסת, כנסת → נסת), in `tsv_stripped`; plain `tsv` is kept.
- Tests (40 total, 7 new; word count stands in for the tokenizer, a fake encoder for bge-m3): chunking of protocols/untagged/other documents, overlap, names, attendance, all resolution paths, prefix search, chunk → re-chunk → embed (shared embeddings) → HNSW → nearest neighbour.
- Notebook `04_chunks_embeddings` (smoke-tested on test data with the vector part off).

**Live findings**
- `make chunk` (Knessets 25–26): 23,858 documents → 650,985 chunks in 26 min; 494,781 chunks with a speaker, 164,933 resolved (33%) — under investigation (titles, spelling variants; guests are mostly not in `dim_person`).
- Embedding benchmark: 104 chunks/s on mps, but on the 1,000 shortest chunks (the embedder goes shortest first), so not representative. The overnight backfill finished (a rerun found nothing left; GPU 93–100% busy at ~27 W).
- Backfill complete: 650,985 / 650,985 chunks embedded; HNSW built in 728 s after the shm fix.
- Speakers on the real chunks (first pass, 33% resolved): by tag, דובר 63.7%, דובר_המשך 48.5%, קריאה 39.9%, יור 88%, אורח 2.7%; tags הצח, הפסקה, סיום, הלסי, אחרי_כן (≈ 46k chunks) are structural markers, not speakers; "קריאה"/"קריאות" (≈ 19k) are anonymous calls; ministers with long titles failed (השר לביטחון לאומי איתמר בן גביר); many unresolved דובר names are committee legal advisors and officials, and most guests are invitees — not in `dim_person`. Fixed: structural tags are no longer speakers (new chunking) and are skipped in resolution; anonymous calls are not counted; new rule: an active person whose full first and last name both appear in the speaker string, unique → confidence 0.8.
- Speaker resolution moved to its own step (`knesset speakers`, also run by `knesset chunk` for new documents): it updates `person_id` / `speaker_confidence` in place, so better matching never re-chunks or loses embeddings.
- HNSW build failed with `DiskFull: could not resize shared memory segment`: Docker gives the db container 64 MB of `/dev/shm`, and a parallel build needs a segment of `maintenance_work_mem` (was 2 GB). Fixed: `shm_size: 2gb` on the db service, `maintenance_work_mem` 1 GB.

**Acceptance (Knessets 25–26, measured on the Mac 18–19 Nov 2026)**

| Check | Result |
|---|---|
| Priority-1 chunks embedded | 455,138 / 455,138 (100%); all 650,985 chunks embedded (overnight on mps, ≈ 13 chunks/s over the full backfill), HNSW in 728 s |
| Speaker match rate reported | by tag: יור 92.5%, דובר 67.0%, דובר_המשך 59.8%, קריאה 46.2% (incl. anonymous calls), אורח 2.7% (invitees, mostly not in `dim_person`); confidence 1.0: 46,818 chunks, 0.9: 109,796, 0.8: 16,666, 0.7: 4,139, 0.6: 2,583 |
| Notebook 04 | runs headless |

- Chunks: 494,783 speaker-turn, 114,121 paragraph, 42,081 header; median 488 / 466 / 483 tokens; 610,375 distinct texts.
- Keyword hits plain → prefix-stripped: מכסות לייבוא דבש 6 → 17, יוקר המחיה 3,407 → 4,976, החטופים בעזה 3,831 → 7,958, רפורמה משפטית 299 → 1,855.
- Vector search finds the relevant debates (beekeepers' protocol for the honey quota, hostage families' testimony); keyword ranking often puts attendance-list header chunks first; hybrid (RRF) balances the two.
- After the notebook: `<< מנהל >>` (a chair-change note) and `שאילתה` are structural tags too; titles with a comma ("שר הנגב, הגליל והחוסן הלאומי …") now match on the whole string. Run `make speakers` to apply (no re-chunking). Applied: 182,103 of 420,944 named-speaker chunks resolved (43%; ≈ 70% without guests, who are mostly not in `dim_person`).

**Open issues**
- A few chunks exceed the target: max 22,315 tokens, where a "sentence" has no sentence end (long tables or lists). bge-m3 reads the first 1,024 tokens of those; the rest is keyword-searchable only. Fix: split over-long sentences by words, then re-chunk just those documents.
- Many unresolved `דובר` speakers are committee legal advisors and officials (e.g. legal advisor ד"ר עידית חנוכה), and most guests are invitees: not in `dim_person`. A staff/guest list would be a later addition.
- Header chunks rank high in keyword search; Phase 6 search should down-weight or filter them.

## Phase 5 — Enrichment ✅ (tag `phase-5`)

**Plan change (user, 22 Nov 2026): structure + NER instead of topic labeling.** Hand labeling topics per chunk proved ambiguous (law fragments, short chunks, document types differ). Topics now come from the documents' own markup and metadata; the only model-based NLP is named-entity recognition. The taxonomy, LLM teacher, classifier and labeling page stay in the code (`topics`, `topics-teach`, `topics-eval`, `topics-apply`, `label`; tests kept) but were not run and nothing was spent.

**Document types (`knesset samples`, `eval/samples/`)**: committee and plenum protocols are speaker-turn transcripts; bills (preliminary bills: sponsor header, clauses, דברי הסבר), law texts, committee drafts and secondary legislation are legal wording; background material, decisions, conclusions and press releases are short written documents; queries and agenda motions are one chunk each. The current chunking fits all of them; only protocols get sections and participants.

**Extraction fixes found by reading the samples (all protocols re-extracted, re-chunked, re-embedded)**
- Speaker lines sit in Word content controls (`w:sdt`), which python-docx skipped: `docx_text` now reads every `w:t`, inline and block.
- `clean()` dropped short lines repeated 5+ times as running headers, which deleted a frequent speaker's tagged line (`<< יור >> … << יור >>` ends in `>>`, not `:`). Lines with `<<` are always kept.
- `extract --redo docx,doc` re-queues done documents of those types; unchanged text keeps its chunks and embeddings.
- The embedder sees chunk text without protocol markers (`embed.plain`); the stored text keeps them.
- WAF answers now pause every request for 60 s together (one `odata_paused` log line) instead of per-request backoff.
- Effect (Knessets 25–26, committee protocols): chair (`יור`) chunks 2,958 → 117,095 (99.9% resolved); plenum speakers 94.4% resolved. Protocols without any speaker tag: 2 of 9,377 committee, 0 of 421 plenum. Chunk sizes: median 467 tokens (committee), 460 (plenum); < 1.3% under 30 tokens. Re-embedding: 627,473 chunks in 14.4 h on the Mac GPU (12 chunks/s).

**Step 1 — links (`knesset links`)**: protocol chunks → session items by `<< נושא >>` titles; speakers → person and faction on the session date. After the fixes: 529,146 chunk ↔ item links, 329,666 person and 316,137 faction entities (was 182,104 / 172,520).

**Step 2 — protocol structure (`knesset structure`, 93 s, no model)**
- `text.sections`: protocols split at `<< נושא >>` / `<< הצח >>` / `<< הלסי >>`; a marker straight after a marker (< 20 words between) is one section and the נושא title wins; titles matched to session items. Words before a speaker line belong to whoever spoke last.
- `text.section_speakers`: words and turns per speaker per section (דובר and דובר_המשך merged), speakers resolved as on chunks. This answers "share of the session per agenda item / speaker / faction".
- `text.participants`: committee attendance lists — name, heading (חברי הוועדה, מוזמנים, …), description as written, organization (last comma part), person id for members and exact matches. The transcription service is skipped.
- Results: 9,798 protocols, 15,381 sections, 217,529 section speakers, 229,257 participants. Committee sections 95.8% titled, 90.9% linked to an item; plenum 99.9% / 70.2% (the rest is procedure, not items). Top organizations: משרד האוצר (3,958 sessions), משרד המשפטים, המשרד לביטחון לאומי, משרד הביטחון, משרד הבריאות.
- Caveat for the agent: filter by committee and session, not by a word in a title (a "תקציב" title search also returns unrelated bills).

**Step 3 — NER (`make ner`, DictaBERT-NER, CC BY 4.0)**
- `dicta-il/dictabert-ner` via the transformers pipeline (whole-word aggregation, stride 64) on the Mac GPU. Input: chunk text without speaker lines and markup; header chunks skipped. Kept labels: person, org, place (GPE/LOC), facility, event, product, work, language, misc; dates and titles dropped; score ≥ 0.5. Resumable through `text.chunk_ner`.
- Linking: a person links to `dim_person` when the full name (any first-name word with the last name; geresh ignored) or a last name alone — if it is nobody's first name — belongs to exactly one person holding a position at that date; `ביבי` is an alias. Parties link to faction ids on exact names. Prefix forms merge into the plain form when it was also found (בישראל → ישראל, בכנסת → הכנסת; the article ה is never stripped).
- Validated on three 2,000-chunk trials before the full run (each fixed: mid-word spans, the article stripped, prefix forms counted apart, last names and middle names unlinked, a first name linked as a last name). Final trial: 75.3% of people linked; unlinked are first names alone, shared last names (כהן, כץ, ביטון) and people outside the marts.
- Full run: 691,207 chunks in 4.7 h (≈ 40 chunks/s); 3,821,394 entities, 461,399 linked; 1,070,899 prefix forms merged.
- Known limit: a last name that is also a common first name of someone outside the marts can mislink (e.g. שירי → נאור שירי, where it may mean Shiri Bibas). The surface form is kept on every entity.

**Tests**: 59. Notebook `05_enrichment`: links, sections (shares per item in one session, speakers in its largest item), participants, entities per type, top names, linked spot check.

**Open**: section speakers and entities are not yet aggregated per faction in marts (the agent can join them); org entities beyond factions (ministries, committees, companies) keep their names without ids.

## Phase 6 — Retrieval layer and tools ✅ (tag `phase-6`)

**Search (`search.py`, `knesset search`)**
- Hybrid: bge-m3 vector top-50 (HNSW, `ef_search` 100, iterative scan) + keyword top-50 on the prefix-stripped `tsv_stripped` (`text.he_strip` on the query too), merged by reciprocal rank fusion (k = 60). Keywords only where torch is missing (the app container).
- Filters: Knessets, committees, dates, document types, documents, speaker (person), speaker's faction, people mentioned (NER), any mentioned name, session items. Header chunks are excluded by default. Topic / sentiment / stance / speech-act filters are not built: those labels were not produced (Phase 5 plan change).
- Identical text (the same background document attached to many sessions) counts once; `also_in` lists the other documents.
- Neighbors: `ord ± n` in one query (default 1 for protocols, 0 otherwise), overlapping windows merged, chunks marked hit / before / after; text without protocol markup; `url`, `doc_id`, `chunk_id` on every result. Runs as `agent_ro`.
- Memory: Postgres ran with Docker's default 128 MB of shared buffers while the HNSW index is 1.9 GB (chunks 14 GB), so any search past the hottest pages read from disk (1,000 neighbors: 13,016 pages read, 2.3 s). The db container now runs with `shared_buffers=3GB` (`DB_SHARED_BUFFERS`; Docker's VM has 8 GB on the Mac), `effective_cache_size=5GB`, and `pg_prewarm` preloaded (`make warm` loads the index once; autoprewarm restores it after restarts).
- Selective filters (committee, speaker, faction, mentions, entity, items, documents) matching ≤ 20k chunks compare with them directly; larger sets use the index with the filter applied as it scans. Tried and dropped: exact distances over a whole big committee (Finance, 50,551 chunks: 563–3,390 ms from disk) and filtering the index's 1,000 nearest overall (only 2–13 of them were Finance chunks). The search log line names the path (`vector_path` index / exact).
- Measured on the Mac (Knessets 25–26, notebook 06, index in memory):
  - hybrid with neighbors, 5 queries × 3: median 140 ms (target < 300 ms ✅); warm runs 80–150 ms (encode ≈ 25, connect ≈ 15–20, vector ≈ 20, keyword 15–100, neighbors ≈ 10–15 ms);
  - one large committee (Finance, 50,551 chunks): median 290 ms, max 302 ms (notebook limit 500 ms), mostly the filtered index scan (≈ 200 ms);
  - outliers of 0.8–1.8 s are keyword ranking on a query's first run: a very common word (תקציב) matches many chunks whose rows are not cached (the 14 GB table exceeds the 3 GB buffers). `facets` with a query shows the same (1.7–2 s).

**Tools (`tools/`)**: plain typed functions, each returning JSON with an `evidence` list, truncated text, and a log line + trace span per call (`tool_call`, `tool.<name>`).
- common: `resolve_entity` (person, faction, committee, ministry, bill → ids).
- research: `search_text`, `get_document`, `get_chunks`, `facets` (knesset, committee, month, doc type, speaker, faction, entity), `share_of_words` (words and turns per section, speaker, faction or committee, from `text.sections`; factions once per person and date — the first version timed out at 15 s; non-MKs apart from MKs without a faction).
- summary: `get_document_summary` (sections with shares, top speakers, organizations, top entities — from markup, no model), `summarize` (map-reduce over search hits with the agent's model, injected).
- sql: `describe_schema` (dbt schema.yml, bilingual), `sql_query` (one SELECT, `agent_ro`, read-only, 15 s, ≤ 200 rows), `make_chart` (Plotly figure spec).
- verify: `get_chunks`, `rerun_sql`, `verdict`.
- `tools/lc.py`: LangChain `StructuredTool`s per agent; bad filters and SQL errors go back to the agent as text.
- Orchestrator state tools (`plan`, `delegate`, `ask_user`, `finish`) come with the graph in Phase 7.

**Tests**: 79. Notebook `06_retrieval_tools` (passed on the Mac): latency over 5 queries × 3, one-committee latency, best hits, every tool with shape checks. Finance Committee share of words by faction: non-MKs and unidentified speakers 47.7%, יש עתיד 12.5%, יהדות התורה 9.8%, הליכוד 7.5%; MKs without a faction on the day 1.7%.

**Open**
- Keyword ranking of very common words on a cold cache (above): rank fewer matches, or an index that stores positions (RUM), if it matters in Phase 7.
- A connection per search (≈ 15–20 ms): the agents in Phase 7 should share a connection pool.
- `summarize` needs the agent's model (Phase 7).

## Phase 7 — Multi-agent system ✅ (tag `phase-7`)

**Built** (tested offline with a fake Claude client; three paid notebook-07 runs, below)
- `agents/contracts.py`: `AgentTask` → `AgentResult` (findings with evidence, artifacts, verdict, usage), pydantic, JSON — the A2A-ready contract.
- `agents/llm.py`: one tool loop on the Anthropic SDK (`beta.messages.create`): tools and a strict JSON output schema in the same request, prompt caching (`cache_control`), server-side refusal fallbacks (`fallbacks: "default"`), at most 8 model calls per loop (the last without tools); cost per call at list prices; a per-question `Budget` (cost, agent turns, wall time) shared by all agents.
- `agents/specialist.py`: analyst, researcher, summarizer, verifier = prompt + tools + model behind `run(task)`. A finding keeps only evidence its own tool calls returned in that task (invented ids are dropped and the claim becomes low confidence).
- `agents/client.py`: `AgentClient` / `LocalClient` (A2A in Phase 8).
- `agents/graph.py` (LangGraph): plan (Opus, may call `resolve_entity`; or asks the user to clarify) → delegate (independent tasks in parallel, dependent ones with their dependencies' findings as context; a `handoff.<agent>` span each) → draft (Opus, from findings only, numbered citations) → verify (verifier re-reads cited chunks and re-runs SQL) → on fail, plan again once, then answer with caveats → finish. Limits, refusals and unparsable answers end the run with what is known, said so.
- `agents/prompts/*.md`: shared rules; orchestrator (Hebrew + English examples), draft, analyst (13 question → SQL pairs on the real marts columns), researcher, summarizer, verifier.
- Tracing (Phoenix, PLAN §6): one trace per question. The `question` root carries user, thread, question, the path (`plan → delegate → draft → verify → finish`), answer, verdict, cost and steps; under it an `orchestrator.<step>` span per graph step, `handoff.<agent>` and `agent.<agent>` per delegation, `tool.<name>` per tool call, and every Claude call via OpenInference (prompt, response, tokens, latency). Specialists run in worker threads with a copy of the trace context, so their spans stay in the question's trace (a test checks it, and fails without the copy).
- Langfuse Cloud (the user's request): when `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` are set, the same spans also go to `{LANGFUSE_BASE_URL}/api/public/otel/v1/traces` (OTLP over HTTP, Basic auth). The question span sets `langfuse.user.id`, `langfuse.session.id` (thread), `input.value` and `output.value`. Endpoint and auth were written from memory (the docs could not be read from the cloud session); the first run on the Mac confirmed traces arrive in Langfuse. Tests clear the keys, so no test trace leaves the machine. Bug found by notebook 07: phoenix.otel's provider drops its own exporter when another processor is added (default `replace_default_processor=True`), so from the Langfuse change until the fix spans reached only Langfuse; fixed with `replace_default_processor=False` (a test fails without it).
- `knesset ask "…"`: streams plan, agent results and the verdict, then the answer, sources, cost, calls, steps, seconds and the Phoenix link.
- Limits (`.env`): `AGENT_MAX_COST_USD` 0.50 per question, `AGENT_MAX_STEPS` 12 agent turns, `AGENT_TIMEOUT_S` 90.
- Notebook `07_agents` (paid, capped at $5 in the notebook): each specialist alone, the verifier on one correct and two planted-error drafts, 10 mixed questions, traces in Phoenix.
- Tests: 87 (8 new: strict schema, invented evidence, specialist alone, full graph, re-plan then caveats, clarification, cost and step limits, the CLI).
- Fixed on the way: Claude Opus 5.5 / Sonnet 5.5 cache reads cost 5% of the input price (the topic-labeling cost code assumed 10%).
- First paid question (Mac): "כמה הצעות חוק עברו בכנסת ה-25?" → plan (1 analyst task) → SQL → verifier re-ran it → pass. Answer: 573, split into government 363 / private 199 / committee 11, with the SQL as source. $0.052, 7 calls, 4 steps, 24.7 s, trace in Phoenix. Fixes from it: the API key is passed from `.env` to the client; `knesset ask` keeps tool-call log lines in `logs/ask/` instead of the terminal.

**First notebook-07 run (Mac, $2.75)** — read back from the Langfuse export:
- 7/10 questions answered well with citations: 573 bills passed; Finance held the most committee sessions (1,154); the 2025 budget law passed 66–52 along coalition lines (faction table); about 5% of the Finance Committee's words went to the 2025 budget law (9% with the 2025 budget changes); Education got the most queries (176 of 1,580).
- 3/10 failed the same way: the summarizer hit the 90 s limit before any finding (Haredi draft, construction waste, hostages in the plenum). The notebook's citation check (≥ 80%) failed, and the failing cell lost the notebook output (results are now saved as they arrive, and `knesset traces` reads questions back from Phoenix).
- Cost by agent: summarizer $1.07 (68 calls: one Opus call per passage in its map-reduce tool), analyst $0.42, plan $0.40 (Opus, ~2.4 calls per question), researcher $0.37, draft $0.28 (Opus), verifier $0.20. Every call wrote the prompt cache, one-shot calls too.
- Changes (the user chose all four): (A) the summarizer reads passages itself in one loop — the per-passage map-reduce tool is gone; (B) only tool loops use the prompt cache; (C) plan and draft on Sonnet 5.5; (D) the timeout is 150 s.

**Second notebook-07 run ($3.70)**: answers were thorough and well cited, and the verifier caught real errors (an unsupported surname and title, uncited counts, testimony from another debate), but cost rose: 5/10 questions re-planned after a failed check, re-running the specialists with a growing context, and most still failed (4 hit the $0.50 cap, 1 the 150 s limit). Counts from `facets` / `share_of_words` had no citable evidence, and answers ran up to 35 sources.

**Changes after it (the user's choice)**
- Counts cite their SQL: `facets` and `share_of_words` return the statement they ran, values filled in, as `sql` evidence the verifier can re-run (`rerun_sql`); a test re-runs it and gets the same numbers.
- Shorter output: at most 6 findings per task, answers of about 250 words and at most 10 sources.
- Thinking again by issue kind: the verifier marks each issue `unsupported` or `missing`. Unsupported claims → the orchestrator revises the draft from the findings it has (one call, no new search). Missing information → it re-plans only for that, once, if at least $0.15 of the budget is left, then drafts and checks again (a second fail → revise).
- The verifier checks at most 8 key claims, re-reading the chunks in one call.
- SQL-only answers are checked in code: every number in the answer must appear in the cited queries' results (or the question, or be a rank ≤ 20); otherwise the verifier runs.
- A local reranker (`BAAI/bge-reranker-v2-m3`, cross-encoder, on the Mac GPU) re-orders the 20 best fused candidates; agents read the best 5 (`search_text` k default 5, at most 10). Plain `search()` stays without it (notebook-06 latency).
- The verifier runs on Claude Haiku 5.5 (no server-side refusal fallback is sent for it).

**Third notebook-07 run (≈ $1.49, all checks passed)** — acceptance:
- Each specialist passes its smoke task: analyst 573 bills ($0.012, 3 s); researcher three cost-of-living statements with speaker and date ($0.031); summarizer six cited themes on construction waste ($0.095).
- The verifier (Haiku 5.5) passes the correct draft and fails both planted errors (wrong number 1153 vs 573; the invented "most were opposition bills"), $0.0004 per check.
- 10/10 mixed questions answered with citations within the limits: SQL questions $0.03, 11–14 s (checked in code, no verifier call); text questions $0.09–0.20, 55–83 s; one $0.40 / 104 s (Finance time share: a re-plan for missing information, then a revision). 6/10 drafts were revised after the check, each saying what it removed or corrected.
- 10/10 traces in Phoenix (and Langfuse), handoffs included.
- Cost per run: $2.75 → $3.70 → ≈ $1.49 over the three runs (per text question ≈ $0.30 → $0.47 → $0.14).

**Open**
- The planner sometimes picks the summarizer (Opus) and sometimes the researcher (Sonnet) for the same question; the summarizer costs ~3× more. Moving it to Sonnet is the user's option (`AGENT_SUMMARIZER_MODEL`).
- Each `knesset ask` loads bge-m3 and the reranker (several seconds); a long-running server (Phase 9 UI) loads them once. A shared database connection pool is still to do.
- The verdict stays `fail` on revised answers (they are not checked again); the answer says what was changed.
- Fixed after the run: evidence URLs now come from the tool results (the summarizer once typed a malformed link).

**LangGraph refactor (24 Nov 2026, the user: "use all LangGraph capabilities")** — PLAN §5 already names LangGraph with specialist subgraphs; this makes the specialists real subgraphs.
- Models through LangChain: `agents/models.py` builds `ChatAnthropic` per agent (effort, server-side refusal fallback for Opus/Sonnet); a `BudgetCallback` charges every call and stops a call before it starts once a limit is hit. Any LangChain chat model plugs in through the factory (e.g. `ChatOpenAI` for a model matrix).
- Specialists are `create_agent` subgraphs (tools, `ProviderStrategy` structured output, `ModelCallLimitMiddleware` at 8 calls). The hand-written Anthropic tool loop is gone; evidence checks (`keep_seen`) are unchanged.
- Orchestrator graph: `Send` fan-out of ready tasks in parallel; `interrupt()` + `Command(resume=…)` to ask the user back; `Command(goto=…)` from verify; `RetryPolicy` on plan/draft/revise; budget and models in the runtime `Context`; streaming of node updates, custom agent events and the subgraphs' tool calls.
- Memory: `PostgresSaver` checkpoints every thread (`knesset ask "…" --thread <id>` continues a conversation; the planner sees the last 3 turns), `PostgresStore` keeps entities resolved per user across threads. Both in schema `ops` (the etl role cannot create schemas).
- `langgraph.json` for LangGraph Studio (`uv run --with "langgraph-cli[inmem]" langgraph dev`).
- Tests: 99 (agents rewritten on a fake LangChain chat model: full graph, revise, re-plan once, SQL check in code, interrupt/resume, conversation + Store in Postgres, limits, CLI with ask-back, one trace per question).
- First real run, `knesset ask` (Mac): 573 bills, the SQL checked in code, $0.044, 5 calls, 17 s.
- **Fourth notebook-07 run (≈ $1.49, all checks passed)**, the same as run 3:
  - Specialists: analyst 573 ($0.017); researcher three dated cost-of-living statements ($0.039); summarizer six themes on construction waste ($0.055).
  - The verifier passes the correct draft and fails both planted errors ($0.0005 each).
  - 9/10 questions answered with citations: SQL questions $0.04–0.05 in 13–20 s; text questions $0.10–0.38 in 49–93 s. Every text answer was revised after the check.
  - 10/10 traces.
- Fixes after the run:
  - The planner used its 6 calls on `resolve_entity` and gave no plan (the organizations question). Now a planner or specialist that runs out of calls gets one more call without tools and answers from the tool results, as the old loop did.
  - Answers listed up to 16 sources: the list now keeps only the sources the answer cites.
  - One revision left an editing note in the text: the revise prompt now asks for clean final text.
- Tests: 101.

**Eval set and model matrix (25 Nov 2026, the user's choice)**
- `eval/questions.yaml`: 16 questions, 8 SQL and 8 text, in Hebrew and English. A SQL question is right when the answer has every value of its reference query's first row, computed from the database at run time (no number typed in by hand). A text question scores the share of expected term groups it contains: speakers, organizations, key terms taken from the answers read in earlier runs.
- `eval/configs.yaml`: baseline (.env), haiku-specialists, all-haiku, luna-specialists (OpenAI `gpt-6-luna` through `ChatOpenAI`; `openai` extra, `OPENAI_API_KEY`). Any agent's model can be replaced by name.
- `knesset eval --configs … --max-usd 5`: runs every question under each configuration, never starting a question whose worst case passes the cap. It prints one line per answer and a summary per configuration (SQL right, text score, cited, $ total and per question, s per question). Answers go to `logs/eval/<time>.jsonl` and the report to `.md`.
- GPT-6 Luna list price $0.10 / $0.50 / $0.01 cached per million tokens, from price aggregators; OpenAI's own page could not be confirmed.
- First matrix run (Mac): baseline got 8/8 SQL questions right ($0.04–0.11 each, 12–38 s). It then crashed on the first text question: a researcher's final JSON came back cut off mid-string, and LangChain's `StructuredOutputValidationError` was not caught. Fixes:
  - A broken final JSON is treated like running out of calls: the agent keeps its tool results and gets one last call without tools (specialists and planner).
  - In the eval, one failing question is recorded with its error and the run goes on.
  - `--resume <jsonl>` adds to an earlier run and skips the answers already there; their cost counts toward the cap.
- **The full matrix (Mac, $3.23 for 64 answers)**, re-graded with the corrected term lists:

  | config | SQL right | text score | cited | $ total | $ / question | s / question |
  |---|---|---|---|---|---|---|
  | baseline | 8/8 | 1.00 | 16/16 | 1.99 | 0.124 | 55 |
  | haiku-specialists | 8/8 | 0.96 | 15/16 | 0.67 | 0.042 | 45 |
  | all-haiku | 7/8 (1 connection error) | 0.94 | 15/16 | 0.20 | 0.013 | 56 |
  | luna-specialists | 0/8 (all errors) | 0.69 | 6/16 | 0.36 | 0.023 | 38 |

  - Luna's analyst never ran: OpenAI rejects `make_chart`'s free-form object arguments, so every question the analyst touched failed on the first call. Its text answers (researcher, summarizer) were shorter (150 words vs 210–240) with fewer sources (5 vs 7–9); one hit the subgraph's recursion limit.
  - Haiku answers read well. The misses: on the labor-committee organizations question all-haiku counted NER mentions and left out government bodies, where the baseline used the attendance lists (`text.participants`), the better source. haiku-specialists answered construction waste in English without naming the committee chair.
  - Most text answers in every configuration were revised after the check (baseline 6/8, Haiku 7/8).
  - Agent tool errors seen in the logs: wrong column names (`sub_type_desc`, `knesset_num` on `fct_vote`, `publish_date`), `items` filters given as `["bill", id]`, an unknown filter `dates`. The agents recovered from each.
- Fixes after the run:
  - `make_chart` takes typed arguments (columns, rows, kind, x, y, series, title); a test checks that no tool has an open object argument.
  - `items` filters that are not integer pairs get a clear error with an example.
  - The specialist recursion limit is 10 × the model-call cap (the cap is the real limit).
  - `--resume` re-runs answers that failed with an error and re-grades the kept ones with the current `expect`.
  - Term lists accept the Hebrew name with the article and the English name ("הביטוח הלאומי", "National Insurance", "municipal", "dumping").
- **After the fixes (re-run of the 10 failed answers, ≈ $0.17; matrix total ≈ $3.40)**:

  | config | SQL right | text score | cited | $ / question | s / question |
  |---|---|---|---|---|---|
  | baseline | 8/8 | 1.00 | 16/16 | 0.124 | 55 |
  | haiku-specialists | 8/8 | 0.96 | 15/16 | 0.042 | 45 |
  | all-haiku | 8/8 | 0.94 | 16/16 | 0.013 | 57 |
  | luna-specialists | 8/8 | 0.81 | 15/16 | 0.033 | 51 |

  Luna's SQL questions now all pass. Its labor-organizations answer is still from the first run (the researcher hit the old recursion limit inside the task; that is not a run error, so `--resume` kept it).
- Decision (user, 25 Nov 2026): Haiku 5.5 for the analyst, researcher and summarizer; Sonnet 5.5 stays the orchestrator, Haiku the verifier (`config.py` defaults and `.env.example`; `sonnet-specialists` in the matrix keeps the earlier models for comparison).
- 10 harder questions (26 in all): a comparison across Knessets, multi-step SQL (top private-bill initiator, busiest month), two follow-ups asked in the same thread (`before`), cross-source text questions (Finance chair and the 2025 budget, coalition vs opposition on the judicial reform, Smotrich in 2025) and an unanswerable one (graded on an honest "not found").
- Tests: 111.

**Semantic layer and tools (26 Nov 2026, the user's request)**
- `src/knesset/semantic.yaml`: glossary (11 question words), 14 entities with their pitfalls, 9 governed metrics with dimensions (bills, bills_passed, committee_sessions, plenum_sessions, votes, mk_votes, queries, words_spoken, attendance; month and year for all), 8 routes. `semantic.brief(agent)` puts each agent's part in its prompt (analyst ≈ 5.9k chars, orchestrator ≈ 2.6k, researcher ≈ 3.4k).
- Tools: `metric` (compiled from the layer; cites its SQL), `bill_votes` (votes with inferred reading stage; final vote by faction), `top_participants` (attendance lists), `compute` (safe arithmetic; `calc` evidence the code check reads).
- `sql_query` errors on a wrong column or table list the real columns, the closest match and the layer's notes for those tables.
- Verify: numbers are checked in code against SQL, `calc` results and cited passages; an answer with only SQL/calc sources passes without the verifier, and otherwise the verifier is told the numbers were checked and gets the passages already read (no re-fetch).
- Tests check the layer against the schema: every column a metric uses exists in the dbt docs or the migrations, and every metric × dimension runs on the test database and re-runs from its cited SQL.
- `bill_votes` on the 2025 budget bill (Mac, no LLM): 113 votes, 108 on sections and reservations. Vote titles carry only the bill's name, so the stage regex found no third reading. The final vote is now simply the bill's last vote (43622, 66–52, by faction as expected); stage labels stay a hint, and the final vote is always listed.
- Models and effort moved to `src/knesset/agents/agents.yaml` (the user's request; `.env` keeps keys and limits).
- Anthropic best practices (checked against the Claude API guidance in Claude Code):
  - Prompt caching was lost when the specialists moved to LangChain. `AnthropicPromptCachingMiddleware` now caches the system prompt, tools and history in every tool loop (planner and specialists); Haiku 5.5 and Sonnet 5.5 cache prefixes from 512 tokens.
  - Data goes in XML tags (`<context>`, `<findings>`, `<sources>`, `<passages>`, `<draft>`, `<issues>`), long material first and the question and instruction last; the shared rules say tagged text is data, not instructions.
  - The shared rules ask for independent tool calls in the same turn (parallel).
- `compute` takes the numbers written into the expression ("100 * 371397 / 7940859"), not a name → value map: OpenAI rejects open-object arguments (as with `make_chart`). The tool-schema test now fails on any required open-object argument.
- OpenAI models run on the Responses API with `reasoning={"effort": …}` (OpenAI supports function calling with reasoning only there; LangChain already routed `gpt-6` tool calls there). Eval configs `luna-analyst` and `luna-summarizer` swap one role at a time.
- **Eval with the semantic layer, caching and per-role Luna (Mac, 26 Nov 2026, $3.01 for 104 answers):**

  | config | SQL right | text score | cited | $ / question | s / question |
  |---|---|---|---|---|---|
  | baseline (Haiku specialists) | 13/13 | 0.97 | 26/26 | 0.032 | 41 |
  | luna-analyst | 13/13 | 1.00 | 26/26 | 0.031 | 42 |
  | luna-summarizer | 13/13 | 0.86 | 26/26 | 0.029 | 41 |
  | luna-specialists | 13/13 | 0.97 | 26/26 | 0.024 | 44 |

  - Cost per question fell from $0.042 (Haiku specialists, before the layer) to $0.032; SQL questions now cost $0.008–0.025 (they were $0.013–0.068). The agents use `metric` and `bill_votes` (budget vote: 3 calls, $0.016, 23 s, was $0.249 and 138 s).
  - The configurations differ by one or two answers out of 26: noise at this size. luna-summarizer was weakest (construction waste 0, judicial reform 0.67, plenum follow-up 0.5).
  - Grading bugs found in the answers: reference queries with two columns named `count` kept only one value (24 vs 25, health vs education); the eval passed `knessets: [25, 26]` as a user filter, so no configuration could query the 24th Knesset (only luna-summarizer's analyst ignored it and answered 573 vs 102). Both fixed; the earlier SQL scores for those two questions were too generous.
  - Tool-call errors seen: `metric`/`top_participants` with search-style filter names (`committee_ids`, `knessets`) in every configuration — now accepted as aliases; `share_of_words` with a `query` filter and `search_text` with `parent_type` — the errors now say what to use instead. Four parallel `search_text` calls with a committee filter timed out together once (open).
  - Three changes after it (the user's choice):
    1. The draft prompt names the reasons the verifier removed claims (added titles, roles, party labels or dates; generalizations; joined findings) and asks for each claim in its finding's own words: in the run about 11 of 13 baseline text answers were revised by Sonnet.
    2. Draft and revise start with the same findings and sources, cached on the draft call (a `cache_control` block; Claude only), so the revision reads them at the cache price.
    3. Cost per step and agent (plan, analyst, researcher, summarizer, draft, verifier, revise) in every answer (`cost_by_step`), the revision rate and the cost shares per configuration in the eval report.
  - **Measured (baseline, 26 questions, $0.74):** SQL 13/13 (with the stricter grading: 24 vs 25 now needs both 102 and 573), text 1.00, cited 26/26, $0.029 per question (was $0.032), 43 s. Revised 12/26: 10 of 13 text answers (was about 11) and 2 SQL answers over wording ("held" vs session records, "so far").
  - Cost shares: draft 45%, plan 21%, revise 16%, researcher 9%, verifier 4%, summarizer 3%, analyst 2% — the Sonnet orchestrator steps take about 82%, the Haiku specialists about 14%.
  - Next changes (the user's choice): a `writer` role in `agents.yaml` for draft and revise (Sonnet 5.5, effort `low`; planning keeps `medium`), eval configs `haiku-writer` and `writer-medium` (a config may set `{model, effort}`); the verifier flags facts, not wording (no issue for a missing qualifier, a hedge or a faithful paraphrase).
  - **Measured (26 questions × 3 configs, $1.58):**

    | config | SQL | text | revised | $ / question | draft + revise share |
    |---|---|---|---|---|---|
    | baseline (Sonnet writer, effort low) | 13/13 | 1.00 | 9/26 | 0.026 | 61% |
    | writer-medium (Sonnet, medium) | 13/13 | 0.92 | 8/26 | 0.024 | 61% |
    | haiku-writer | 13/13 | 0.97 | 8/26 | 0.010 | 7% |

    Effort low vs medium made no cost difference (within noise). The relaxed verifier cut revisions from 12/26 to 8–9/26. Haiku as writer cuts cost by 60% with the same scores; read in its answers: caveats sometimes in English under a Hebrew answer, and one answer cut off mid-sentence after its revision (follow-up on the plenum).
  - Two fixes for the Haiku writer (the user's choice): the draft prompt asks for everything, caveats included, in the question's language and for no cut-off sentence; an answer that stops mid-sentence (no closing punctuation, citation or table) is written once more, and a revision still cut off keeps the draft (marked not fully verified).
  - **After the fixes (13 text questions, $0.66):** haiku-writer text 0.97, cited 13/13, revised 5/13, $0.014 per question; Sonnet writer 0.86, cited 12/13, revised 6/13, $0.037 (its budget-vote answer missed the 66–52 totals). Decision (user, 28 Nov 2026): Haiku is the writer; only planning stays on Sonnet. Per question ≈ $0.010–0.014, from $0.124 at the start of the matrix.
  - LangSmith (the user's request): `LANGSMITH_*` from `.env` are handed to LangChain at `tracing.setup()`; runs are named `question` with tags (`eval`, `config:<name>`, `q:<id>`, sql/text) and metadata (user, thread, question). Tests switch it off.
  - `bill_votes` labels the last vote `final` (it had read "סעיף 9" in its subject and said "second", so answers doubted the final vote).
- Tests: 122.

## Phase 8 — A2A layer (done)

**Built**
- `agents/a2a.py` on the official `a2a-sdk` 1.3.1 (A2A spec 1.0, JSON-RPC over HTTP, Starlette + uvicorn):
  - an agent card per agent at `/.well-known/agent-card.json`: skill, JSON in and out, streaming, bearer auth scheme;
  - `SpecialistExecutor`: an `AgentTask` JSON data part in, the same `specialist.run` as local mode, an `AgentResult` data artifact out; status updates stream "started", each tool call ("tool search_text") and "done";
  - a bearer token per agent (`AGENT_<NAME>_TOKEN`); every route but the card answers 401 without it; the server refuses to start without a token;
  - `A2AClient` implements `AgentClient` (`run(task, budget)`): it passes the budget left, charges the remote cost to the question's budget, and turns a remote failure into the task's error. `client_for` picks it when `AGENT_<NAME>_MODE=a2a`; the orchestrator code is unchanged.
  - Trace context: the client sends W3C `traceparent` in the message metadata and as a header; the server runs the specialist under it, so its `agent.<name>` span joins the question's trace (in Phoenix, Langfuse and LangSmith).
  - protobuf data parts store every number as a double; `ints()` turns whole numbers back into integers (chunk ids, counts).
- CLI: `knesset a2a-serve analyst|researcher [--host --port --public-url]`, `knesset a2a-card <url>`.
- Docker: services `agent-analyst` and `agent-researcher` (profile `a2a`, `make a2a`), ports 127.0.0.1:9101/9102. The researcher image is built with `EXTRAS=embed` (torch, bge-m3, reranker) and runs them on CPU; natively (`uv run --extra embed knesset a2a-serve researcher`) it uses the Mac GPU.
- Tests (137): card and auth, the AgentTask → AgentResult round trip equal to local (findings, evidence, integer ids, cost charged once), a wrong token as a task error, the full graph with a remote researcher giving the same answer, sources, verdict and cost as local, mode switching, and an interop test with the SDK's generic client streaming progress. Smoke test of the real server (uvicorn): the card is public, a request without the token gets 401, a plain JSON-RPC `SendMessage` from curl gets a task (failed, with "send an AgentTask as a JSON data part").
- Notebook `08_a2a` (paid, capped at $2): cards, a raw call with streaming, the 10 smoke questions in `local` and `a2a` mode (answers, latency, cost), the trace stitched across services.

**Notebook-08 run (Mac, 29 Nov 2026, ≈ $0.25, all checks passed)**, both servers native in their own terminals:
- Cards public, POST without the token → 401. Raw call from the SDK's generic client: analyst streamed "started → tool metric → done" in 4 s, 573 bills with the SQL.
- The 10 questions, local vs a2a (mean per question): cost $0.012 vs $0.011, time 45.8 s vs 50.2 s (**+4.4 s**, about 10%), sources 3.7 vs 3.9. Same numbers in both modes (573 = 363/199/11; Finance 1,154 sessions; 5.21% of Finance words to the 2025 budget law; Education 176 queries). Cost overhead: none (the same model calls run on the server).
- No `a2a:` errors. One trace across services: 9/9 questions that called a remote agent have the server's `agent.<name>` span in the question's trace (the construction-waste question went to the summarizer, local).
- Fixes on the way: `run_sync` (Jupyter's running loop); the stitching check reads only our `a2a.<agent>` spans (the SDK traces its internals as `a2a.client…`/`a2a.server…`); the run table is saved to `logs/notebook08/` before the checks.

**Fixed after the run**
- English questions sometimes got Hebrew answers (the writer followed the Hebrew findings). The code now detects the question's language (Hebrew vs Latin letters), names it in the writer's instruction, and writes once more if the answer comes back in the other language (as for cut-off answers).
- `bill_votes` called the last vote "final" even when it was a section ("סעיף 9" for the 2025 budget law). The final vote is now the last vote marked third reading (or "the whole law"); without one it is the last vote, and `final_vote.basis` says so, and that it names a section when it does. The analyst calls it the third reading only on the marked basis.
- Tests: 138 (both fixes), run here against a local Postgres 16 + pgvector 0.8.

**Open**
- Fixed (30 Nov 2026): the 2025 budget law's final vote is 43638 — no subject (the bill as a whole), 66–52, in the same plenum session as the section votes, with a date but no time (00:00), so time order put it first. `bill_votes` now takes a vote marked third reading; else the vote on the whole bill (no subject) in the bill's last session; else the last vote, saying so. `ordinal` is the agenda item's position (repeats), not the vote's.
- Model overrides in `eval/configs.yaml` do not reach a remote agent: it uses its own `agents.yaml`.
- The card's URL is the host-side one (`--public-url`), for an orchestrator running natively; an orchestrator inside docker would need the service names.

## Phase 9 — UI (built; to try on the Mac)

**Built**
- `ui/app.py` (Chainlit 2.12): password login from `app.users`; the agents' steps stream as Chainlit steps in order (plan with each task's agent and `local`/`a2a`, each agent with its tool calls, findings and cost, verify, revise); the answer with its sources listed inline (kept in history) and as side panels; SQL result tables the answer cites (paged) with CSV download; Plotly charts from `make_chart`; clarifying questions asked back in the chat (`interrupt` → `AskUserMessage` → resume).
- Sources: a cited chunk shows in bold between its neighbours (search's `expand`, ±1), with date, Knesset, type, committee and a link to the original document; SQL and calculations as code. Chainlit opens an answer's panels stacked in the side view, so each starts with its number.
- Filters sidebar (chat settings): Knesset, committee (from the marts, per Knesset), date range, document type → the agents' `ui_filters` (search `Filters` names).
- History: Chainlit's Postgres data layer on schema `app` (`sql/008_app.sql` creates its tables; `*_app.sql` migrations run as `ui_app`, the schema's owner). One LangGraph thread per Chainlit thread, so follow-ups keep the conversation (memory in Postgres).
- Limits: the daily question cap and monthly budget are checked before each question, usage added after (`app.usage`); the admin alert (all users, a month, `UI_ALERT_MONTHLY_USD`) is a log warning (email/Telegram in Phase 11). `/admin` (admins only) shows usage per user and feedback with trace links.
- Feedback: thumbs + comment → `app.feedback` with the rated answer's trace id (Chainlit rates the `on_message` run step; the answer under it carries the trace id).
- Privacy: traces get `ui-<user number>`, never the email (the LangGraph Store also rejects "." in namespaces); the login page says questions are stored and traced; passwords argon2-hashed, typed at a hidden prompt.
- RTL: `public/rtl.css` gives each paragraph the direction of its first strong letter (messages, steps, source panels, thread titles).
- CLI: `knesset user add|disable|set-limit|list`. `make ui`; docker `ui` service (image with `EXTRAS=embed`, models on CPU), port 127.0.0.1:8000.
- The question span now carries `cost_by_step` (JSON), so cost per agent can be read from Phoenix.
- Notebook `09_usage` (free): users, questions and cost per user and day, cost per agent from UI traces, feedback with trace links.
- Tests: 147 (9 new): argon2 login, daily cap and monthly budget, alert once, feedback upsert and trace lookup, the user CLI, chunk panel with neighbours, tables/charts/steps, the answer's elements, sidebar filters, two users with separate threads in Chainlit's data layer on our schema.
- Checked here with a real Chainlit server and Playwright (no API calls: the tests' fake models and data): login and wrong password, `/admin`, a blocked question, Hebrew RTL, the filters panel, a full answer (steps in order with `analyst · local` / `researcher · a2a`, sources, table, CSV, cost line), feedback stored with its trace id. Bugs found and fixed that way: the email as LangGraph user id, `<sub>` shown as text, agent steps placed after the answer, feedback without its trace.

**Committee topic breakdowns (29 Nov 2026, from a UI question)** — "תעשה לי פילוח, על איזה נושאים מדברים בוועדת הכספים?" got a few searched debates instead of a breakdown: nothing in the semantic layer covered "what a committee deals with".
- Metric `agenda_items`: appearances on committee agendas (`fct_session_item` × `fct_committee_session`), by item type or item name, filtered by committee, Knesset and dates.
- Tool `agenda_breakdown(committee, knesset, dates)` (analyst): totals (sessions, agenda appearances, words), the split by item type, the top items, and words per protocol section, each with its SQL. The analyst groups the items into themes and computes each theme's share with `compute`, so the code check confirms every number.
- Glossary (פילוח / על מה מדברים / agenda / breakdown → the aggregated agenda, not a text search), a route, an analyst instruction and a planner example.
- Eval: 3 new questions (29): the Finance breakdown (Hebrew), the Finance agenda by item type (SQL truth), the Economic Affairs breakdown (English).
- Tests: 148.

**Committee metadata (29 Nov 2026, the user: "those questions should be in the committee metadata")** — "how many committees dealt with X", "in how many sessions did the official chair or a substitute run the committee, and did those differ".
- Checked on the Mac first: 9,240 Knesset-25 committee protocols tag a chair (`<< יור >>`), 9,237 resolved to a person; "מ"מ היו"ר" titles are rare (~10), and positions have `יו"ר ועדה`, `חבר/ת ועדה`, `מ"מ חבר ועדה` (no substitute chair). So the kind of chair comes from the chairing person's committee position on the session date.
- dbt (new source `text`: documents, section_speakers, participants):
  - `fct_committee_session_profile`, one row per session: length (minutes from start to finish), agenda by item type, protocol words and speakers, members present and guests, the chair (most words under the יור tag), their share of words, `chair_kind` (official / member / substitute_member / other / unknown), the official chair that day, the chair's faction.
  - `fct_committee_profile`, one row per committee per Knesset: type, chairs, members, substitute members, sessions, hours, median length, agenda by type, bills prepared and passed, sessions by kind of chair.
  - These marts read the text tables, so after new protocols they are current once `dbt build` runs after `structure` (Phase 11 orders the daily steps).
- Semantic layer: metric `chaired_sessions` (by chair_kind, committee, chair, chair_faction, type, month); `<dimension>_like` text filters on any metric (`{"item_like": ["יוקר המחיה"]}` → committees that had a subject on their agenda); entities, glossary and routes for both; the briefs stay under their size caps.
- Tool `compare_sessions(by, committee, knesset, dates)`: sessions, median and mean of 9 session features per group (default chair_kind; also within committees), with SQL evidence. The analyst is told to compare within committees first, give group sizes, report differences with `compute`, call them correlations and say how many sessions are unknown.
- Eval: 3 more questions (32): committees with the cost of living on the agenda (SQL), sessions chaired by the official chair (SQL), whether substitute-chaired sessions differed (text).
- First build on the Mac (Knesset 25, 10,855 sessions): official 8,023, member 947, substitute_member 118, other 145, unknown 1,622. Of the unknown, 1,203 were cancelled (now `chair_kind = cancelled`, left out of comparisons, `cancelled_sessions` per committee); 277 held without an extracted protocol and 142 with a protocol but no chair tag (419 truly unknown, 4%). `other` is mostly special committees (הוועדה המיוחדת …), whose memberships are missing from the positions source; the analyst is told to say so. Of the classified held sessions, the official chair ran 87%.
- Tests: 150.

**Eval of the committee questions (29 Nov 2026, $0.041)**: committees with the cost of living on the agenda 4 ✓ (plus a wider count and speech mentions); sessions run by the official chair 8,023 ✓ (83.1% of held sessions, cancelled left out); the substitute question answered well (medians and means by group, within the biggest committees, correlation caveats) but scored 0.67 and "not cited". Fixes: cited sources are now renumbered 1…k with the answer's citations rewritten (the answer cited [2]…[10] after uncited source 1 was dropped; also the uncited breakdown earlier); `compare_sessions` groups by `official` (official / not official / unknown), so the analyst need not write that SQL; "min" counts as minutes in the eval. Tests: 156.

**One command for the incremental refresh (29 Nov 2026, the user)** — `knesset daily` / `make refresh`, the core of Phase 11 brought forward: the ten steps in order (sync, dbt, registry, extract, chunk, embed, links, structure, ner, dbt for the committee profiles), each as its own `knesset` process; a failed step blocks only the steps that need it; `--skip`; a summary table and exit 1 when something failed; one `ops.runs` row for the whole run (each step still records its own). Extract runs in the app container when LibreOffice is not found natively. Tests: 155. Phase 11 still adds the schedule (scheduler container) and alerts.

**Demo tabs (30 Nov 2026, the user)** — Chainlit chat profiles as tabs, the data in `ui/labs.py` (plain functions, tested):
- **Ask:** a live diagram of the agent flow in the side panel (custom element `public/elements/AgentFlow.jsx`, fed by `render.Flow` from the graph's stream): plan with each task (agent, local/a2a), every task's status, findings and cost, draft, check (pass/fail), revise, answer. A "show internals" switch (off by default) adds each sub-agent's conversation after the answer: the task it was given, every tool call with input and output, its findings, the checker's verdict and issues, and the drafts before and after revision.
- **Retrieval lab:** a search stage by stage — keyword ranking, vector ranking (and which path), RRF fusion with scores, cross-encoder reranking, and the passages with their neighbours; time per stage. Free (local models).
- **Data & loading:** freshness, documents per Knesset (chart), coverage, the last run of each pipeline step, the last sync per source table, the largest tables.
- **Semantic layer + tools:** the metrics, glossary and routes; `<metric> by=… key=value` or `<tool> key=value` runs one and shows its SQL, rows and JSON.
- **Under the hood:** models and effort per agent, local/a2a, `agents.yaml`, the user's remembered entities, the latest eval report, and a checker demo (three drafts of one SQL fact, ~$0.003, counted in the user's usage).
- Checked live with the fake models: all tabs, the diagram updating, the internals; layout fixed on the way (one message per table, Chainlit's CSS lacks Tailwind colour classes, English-first lines for direction). Tests: 173.

**Agents diagram and Hebrew descriptions (30 Nov 2026, the user)**
- New tab **על המערכת**: a diagram of the agents and their tools (`public/elements/AgentMap.jsx`, props from `labs.agent_map()`): built from the code (`AGENT_TOOLS`, `agents.yaml`, local/A2A), with each agent's Hebrew name and role and each tool's Hebrew description on hover (`ui/agents_he.yaml`); then a Hebrew table of every tool (who uses it, what it does), and `docs/about.he.md` — the data (sources, processing, nightly refresh), how an answer is built, why the answers can be trusted, the tabs.
- `chainlit_he-IL.md`: the README in Hebrew for Hebrew browsers.
- Docs: `docs/architecture.md` — the flow diagram brought up to date (Haiku specialists and writer), a new agents-and-tools diagram, the UI tabs, operations (nightly refresh, alerts, backups), where things live; module docstrings (`ui/app.py`, `ui/render.py`, `ui/labs.py`, `tools/lc.py`).
- A test fails when a tool or agent in the code has no Hebrew description. Tests: 174.

**Separate pages instead of tabs (30 Nov 2026, the user: "all pages have the same UI")** — Chainlit's chat profiles all looked like the same empty chat. Now the chat is the chat (starters, live flow, internals), and the five other views are their own server-rendered pages under `/pages/…` (`ui/pages.py`): a nav bar, stat cards, tables, forms (search box, command box, a POST button for the paid checker), the agents diagram drawn in HTML, the Hebrew page right-to-left; behind the chat's login cookie (redirect to /login otherwise); linked from the chat's header (`[[UI.header_links]]`, icons in `public/icons/`); styles in `public/pages.css`, following the chat's light/dark choice; charts with plotly's own JS at `/pages/plotly.js` (no CDN, works offline). `AgentMap.jsx` removed. Checked live (login, header links, each page, anonymous → /login). Tests: 179.

- Pages aligned to the left (all of them, the Hebrew one too). The Data page was slow: its coverage table counted every chunk and embedding live, twice per Knesset (millions of rows). Now dbt builds `marts.text_coverage` (documents by status, chunks, embedded, `counted_at`) in the nightly `dbt-profiles` step, the page reads it (or counts live once before the table exists), and the whole overview is cached for 5 minutes. Tests: 179.

**Three more pages (30 Nov 2026, the user)**
- **NER lab:** a text, or a random protocol passage; DictaBERT-NER (local, loaded once) marks people, organizations, places… in colour (score on hover); a table of the entities with people and parties linked to the database where unambiguous (the same `Linker` as the NER step).
- **Trace explorer:** recent questions from Phoenix (time, user, question, path, verdict, cost, steps, seconds, cost by step); one question's spans as an indented tree with start, duration, model or tool details, tokens and status; a link to Phoenix; a plain message when Phoenix is down.
- **Prompts:** each agent's system prompt exactly as `specialist.prompt()` builds it (common.md + its prompt + its part of the semantic layer), its size, its parts, and its tools with their full descriptions.
- Header links and icons for the three; docs, both READMEs and the Hebrew page updated. Tests: 182.

**UI round (3 Dec 2026, the user)**
- Answers: the planner records `assumptions` where a question leaves something open (the period, the Knesset, what counts) — shown under the answer ("הנחות" / "Assumptions", added after the check) and given to the writer; the writer returns 2–3 `follow_ups`, shown as buttons that ask in the same conversation (the CLI prints them).
- Chat: a "⏳ … working" line that follows the run and ends "✓ done in N s"; the live diagram's nodes expand to what each step was asked, found and used, the checker's "Why it failed", the drafts, and link to their system prompt on the Prompts page; under every answer, collapsible "Findings" and "Check: passed / failed — why" sections (internals still add the full conversations); Hebrew starter questions; a data-scope line on the start screen (`public/scope.js` + `/pages/scope.json`).
- Pages: every page opens at once with a spinner and loads its content from `/pages/<name>/body` (scripts run in order, so charts still draw); Data opens with the nightly runs, each expandable to its steps, then every step run of 30 days, the scope, coverage, syncs and tables; על המערכת has the same layout as the others with its content right to left; shorter header labels.
- Checked live with the fake models (the answer with assumptions, follow-up buttons, failed check and its reasons, the diagram's details, the scope line, the loader, the chart, the Data runs, על המערכת). Tests: 187.

**Answers with substance (3 Dec 2026, the user)**
- The problem: "על איזה נושאים דיברו בוועדת הכספים ברבעון האחרון?" got accurate agenda counts and nothing about what was discussed. The semantic layer and the planner's example sent "topics" questions to `agenda_breakdown` only ("not a text search"), so no protocol was read; the low-effort writer listed numbers.
- Planner brief: the plan now starts with `brief` — what the user really wants to know, the sub-questions, the answer's shape, as a parliamentary analyst would read it — and `analysis` (substance vs facts). The brief goes to every specialist task and to the writer; the diagram, the steps panel and `knesset ask` show it.
- New summarizer tool `committee_discussions(committee, date_from, date_to, knesset)`: a committee's agenda sections in the period grouped by title (sessions, dates, words, share), each with its most relevant passages (hybrid search on the title within those sessions, the item's linked chunks first). The passages are citable chunks, so the checker reads them.
- Analytic questions go to a separate writer, `analysis_writer` in agents.yaml (Sonnet, medium), told to open with 2–3 insights, then each topic's substance, then the numbers (about 400 words). Factual questions keep the cheap Haiku writer.
- Eval: three "essence" questions (`finance_essence`, `economy_essence`, `health_essence`), graded by markers of substance (amounts, ministries, positions, outcomes).
- Measured on the Mac: the Finance question $0.056, 96 s, passed without revision; the three essence questions 0.81 on average, $0.072 and 120 s per question, all three revised.
- Fixed: each agent worked out "the last three months" itself (two windows in one answer, and Knesset 26 taken as "current" with no sessions). The planner now gets "Data as of" (the latest session and its Knesset, the latest protocol, today) and writes exact dates in every task.
- Second eval (12:12): finance 1.00, health 0.67, economy 0.00 — the "latest protocol" was any document (a Knesset 26 bill), so the window ran to December and the planner took Knesset 26's Economic Affairs Committee, which has no protocols yet. Now: the latest *committee* protocol and its Knesset, used for "what was discussed" questions.
- `committee_discussions` passages: of the 15 most relevant hits per topic, the longest turns, one per speaker (up to 1,500 characters each) — where people argue, rather than the chair reading the title or a clause.
- Caveats are about the data only (coverage, periods, outcomes not recorded) — never about removed or corrected claims, groupings, tools or checks; the revision no longer reports what it removed.
- Third eval (12:29): health 1.00 (real positions and disputes from the longest turns), finance 0.75, economy 0.00. Knesset 26 began on 9 Nov 2026, so "the last quarter" crosses two Knessets; the plan used Knesset 26 only (finance: its temporary committee, November only; economy: Knesset 26's committee has not met). Now "Data as of" says when the latest Knesset began, and a window across it takes the committee in both Knessets. The answer names no ids or queries; "טען / argued" counts as a position in the eval.
- Fourth eval (12:43): finance 1.00 (both Knessets, amounts, votes, disputes), health 1.00, economy 0.00 but correct: Knesset 25's Economic Affairs Committee met once in Sep–Nov 2026 (the election recess), and Knesset 26's has not met. The question now asks about May–July 2026. Revised 2 of 3 (was 3 of 3). Answers and assumptions name committees, not ids.
- Economy, May–July 2026 (13:05): a substantive answer (public transport chapter, credit data, standards, radio bills, with positions and votes) graded 0.33 — the English marker lists were too narrow ("opposed", "dispute", "voted" now count). Ids in parentheses are removed from answers and assumptions in code (`readable`), since the prompt alone did not stop them.
- Revisions (about 2 in 3 answers, 18% of the cost): the first two runs' caveats listed what the checker removed — totals cited to sources that do not hold them, a share and a period the writer worked out, a name or body attached to the wrong speaker, "the chair said they would vote" written as "voted", a procedure renamed. All are the writer going beyond its findings. Now: the draft rules keep speaker, body and verb as the finding has them and forbid self-computed numbers; the revision (an edit) runs on the cheap writer; the eval records the checker's issues and the report lists them ("Checker issues").
- Eval 13:16: 1.00 / 1.00 / 0.67; revising now 2% of the cost (was 18–21%), still 3 of 3 revised. The 11 issues: wrong speaker (3 — passages hold several speakers but one `speaker` field), meaning shifted (3 — "proposed" as "agreed", "did not initiate" as "initiated"), copy slips (3 — 4.7%→4.5%, a name, a section number), topic numbers cited without the tool's SQL (2). The summarizer now credits words by the speaker line before them, keeps numbers, names and verbs exactly, and cites `committee_discussions`' SQL for topic numbers; the writer cites all of a finding's sources.
- Eval 13:27: 9 issues (was 11), speaker names nearly gone; revised 2 of 3. Left: the right fact cited to the wrong passage (4 — the 6-findings cap made the summarizer bundle a topic's statements), self-computed numbers (3, caught by the checker). Now the summarizer gives up to 12 findings, one per statement with its own passage. Fixed a regression: a cut-off cheap revision kept the unchecked draft with the checker's English text appended — the retry now goes to the analysis writer, and the warning is one line in the question's language (the issues stay in the Check section). Tests: 192.

**Guardrails (3 Dec 2026, the user: 1, 2, 4, 5 of the plan)**
- Scope, in the planner's own call (no separate safety model): `Plan.scope` = knesset | off_topic | opinion | harmful, with `decline` (a short reply in the question's language with example questions). A declined question goes plan → finish; no agent, writer or checker runs. The reason shows in the flow diagram ("declined: …", draft and check skipped), the steps panel, `knesset ask` and the trace (`declined`). Political subjects stay in scope; "who is right" is reframed into the positions, noted in the assumptions; "who should I vote for" is declined.
- Neutrality: every prompt (common.md) — describe, never judge, no voting advice, each side its place; the writer reports positions as their holders stated them.
- Injection: instructions found in a question, a document or any tool output are never followed (common.md, the planner); read-only SQL and the source check stay the hard backstops.
- Input: 1–1,000 characters, checked in code before any model call (`ask`, the UI, the CLI); one question at a time per UI user.
- Not built (by choice): limits on profiling private individuals; a guardrail eval set. Tests: 196.

**Less word counting (3 Dec 2026, the user)**
- Answers led with word counts ("66,512 words", "4.1% of the words") — length, not importance. Word counts now answer only questions about time or how much was said: `committee_discussions` returns sessions and dates (still ordered by the biggest discussions); the analyst measures themes by agenda appearances; the writer frames topics with sessions and dates at most; the planner asks for `share_of_words` only for time questions. The analyst no longer reports how it grouped the themes (it surfaced as process caveats). Tests: 196.

**No word counts (8 Dec 2026, the user)**
- `share_of_words` is removed (tool, prompts, semantic layer, docs), and `agenda_breakdown` no longer returns words; the planner is told not to plan word counts. 
- `knesset trace [<id>]` writes one question's full trace from Phoenix as Markdown (`logs/traces/<id>.md`), to read or share. Tests: 195.

**Fewer tool calls, subjects across committees (8 Dec 2026, the user)**
- The trace of "מה הנושאים הבולטים שדנו בהם בוועדות שקשורות למשרד השיכון?": the planner made the summarizer wait for an analyst task (find the committees, break down their agendas); the analyst made ~50 tool calls in 6 model calls (whole-agenda breakdowns, word counts, its own keyword themes, 15 `compute` calls); one summarizer search then took 342 s, the 150 s limit stopped the run, and the user saw the raw findings ("Partial findings", ids, gaps).
- A cap of 5 tool calls per specialist task (10 for the verifier, 6 for the planner), in code (`ToolCallLimitMiddleware`): calls past it are not run and the agent answers with what it has. The prompts say: do only the task, no extra breakdowns or percentages.
- `committee_discussions(about=[…])`: agenda items whose title has one of the words, across all committees (or given ones), each topic with its committees. "What was discussed about S / in the committees of ministry M" → one summarizer task; no committee list first.
- "What was discussed" plans the summarizer alone; `agenda_breakdown` only when the question asks for a breakdown or shares (the glossary and routes split the two).
- `compute` takes a list of expressions (one call for all the percentages). `words_spoken` is removed from the metrics.
- A run stopped by a limit before the draft gets a short answer from its findings (the cheap writer, with 60 s and $0.02 of grace), else one plain line; the note is in the question's language.
- The tool-call count per question: `knesset ask`, `knesset traces` (span attribute `tool_calls`), the eval rows and summary (`tools_per_q`). Tests: 196.
- Search timings (`logs/ask/*.jsonl`, the housing question, CLI on the Mac): the first search 22.8 s (15.6 s warming up bge-m3, 5.9 s the first re-rank), then 2–3 s each (re-rank ≈ 1.7 s); `committee_discussions` ≈ 45 s of the 127 s. The 342 s search was in the docker UI: a cold start on CPU.
**Server fixes (15 Dec 2026)**
- Every service has `restart: unless-stopped` (back after a reboot); `make deploy` updates the home server (pull main, rebuild, restart, migrate).
- The check crashed (`'int' object has no attribute 'get'`) when an agent used `compute`: its list of values sat under `results`, read as search hits. Now `values`.
- Faction votes on the 2025 budget came back uncited: the analyst described `bill_votes`' SQL and merged two calculations in `ref`, so nothing matched and the numbers were dropped. Every piece of evidence a tool returns now has a short id (`e3f2a1`); agents cite the id, and the code puts back the real source.
- The budget question then answered in 26 s for $0.021 (2 tool calls, ids cited, numbers checked in code). Its writer garbled "Likud" into "הליכוud" translating English findings: specialists now write claims in the question's language. Ids called "מספר הצעה" are stripped too; caveats are at most two short sentences.
- Ids with words before the number ("(מזהה הצעה 2224903, כנסת ה-25)") are stripped from answers; trace links use `PHOENIX_PUBLIC_URL` (docker: http://localhost:6006, not the service name). The UI logs a failed run's traceback and shows the real error type; `knesset trace` prints exceptions. Tests: 200.

- Warm-up: `search.warm()` loads and runs bge-m3 and the re-ranker once, in a background thread, when the UI starts (`@cl.on_app_startup`) and when an A2A researcher starts; a question during the warm-up waits for it (a lock), not a second load. Log line `search_warm` with its time. `make ui` (native, GPU) is the preferred UI on the Mac.

**Open**
- To do on the Mac: real questions in the UI, two users with separate histories, notebook 09 with Phoenix.
- Fixed (30 Nov 2026): element contents (source panels, tables, CSV, charts) are stored in `app.files` through a Chainlit storage client (`ui/files.py`, migration `009_files_app.sql`), so a reopened conversation shows them again; `/files/<key>` serves a file only to the owner of its thread (404 otherwise). Checked live: a reopened thread shows the chunk panel, table and CSV. The files are in the backups with the rest of the database.
- With parallel agents, tool calls are shown only when one agent is running (the stream does not say which task a tool call belongs to); remote (A2A) agents show their result, not their tool calls.
- The answer arrives whole (the writer returns structured JSON); steps stream.

## Phase 12 — Migration, deployment and remote access (built; the move to the home server to do)

**Built**
- `knesset backup` / `make backup`: `pg_dump -Fc` of the knesset and Phoenix databases (as the postgres superuser, password in the environment, not the command line) into `backups/<time>/`, with `manifest.json` (row counts of bills, sessions, documents, chunks, embedded chunks, entities, sections, UI users) and `env.template` (the `.env` names, never the values); the newest `BACKUP_KEEP` (4) kept. The scheduler runs it every Sunday at 04:15; the app image has `postgresql-client`, and `./backups` is mounted.
- `knesset restore <dir>` / `make restore DIR=…`: asks for the database name (destructive), `pg_restore --clean --if-exists`, then compares the row counts with the manifest and fails on any difference.
- Tested here with a real round trip: backup of the test database, restore into a fresh database, every count equal.
- A2A in docker: the client now calls the agent at the URL it was given, not the card's `--public-url` (127.0.0.1 on the host), so an orchestrator inside docker reaches `http://agent-analyst:9101` (closes the Phase 8 open item; a test fails without it).
- `deploy/home-server.md`: WSL2 + Docker Desktop (start at sign-in), `.wslconfig` (20 GB, swap), never sleep and lid does nothing (`powercfg`), power on after AC loss, Autologon; `.env` copied outside git; backup on the Mac → `make up` → `make restore` → `make warm` → notebook 12; Tailscale `serve` for the UI only, with `deploy/tailscale-acl.hujson` (friends reach port 443 of `tag:knesset`); Cloudflare Tunnel + Access as the alternative; off-machine copies of the backups. `deploy/gcp.md`: the fallback (me-west1 VM, check the Knesset answers from it first, never an open port).
- Notebook `12_deploy` (free; one paid question optional): services, backups on the host, row counts against the newest manifest, keyword search. Run headless here on the test database (8/8 counts).
- Tests: 163.

- First backup on the Mac (30 Nov 2026) crashed Postgres: "No space left on device" — Docker Desktop's virtual disk (database volume, images, build cache) was full after the image builds; the Mac had 526 GB free. Fixes: the guide sizes Docker's disk (≥ 3× the database + images) and lists the safe cleanups; `knesset backup` checks free space before dumping and removes a half-written folder on failure.

- First full backup on the Mac (30 Nov 2026), after freeing Docker's disk: 4.30 GB for a 20 GB database volume, 33 minutes (`pg_dump -Fc`).

**Open (the user, on the home server)**
- Run the guide: restore tested on the new machine, nightly job, UI and A2A agents running there, two friends logged in remotely, weekly backups seen in notebook 12.

## Phase 10 — Evaluation (postponed)

Skipped for now at the user's request (29 Nov 2026); the existing eval set (`eval/questions.yaml`, 32 questions, `knesset eval`) keeps working. Open decisions when it resumes: RAGAS or metrics computed in code; how the ~50-item gold set is drafted and reviewed.

## Phase 11 — Daily refresh (built; two nightly runs to confirm)

**Built**
- `knesset daily` / `make refresh` (above): the steps in order, failures block only dependents, a summary, exit 1 and a failed `daily` run in `ops.runs` when a step did not finish.
- The `scheduler` container (supercronic, `deploy/crontab`) runs `knesset daily` at 03:30 Israel time. Its image has the `embed` extra, so embed and NER run on CPU (the daily increment is small); LibreOffice is in the image, so extract runs there too. All services keep downloaded models in `./logs/hf` (`HF_HOME`).
- Alerts (`alert.py`): Telegram and/or email (SMTP), whichever is set in `.env` (`ALERT_*`); sent when a nightly step did not finish (the summary table) and when the UI's monthly cost alert is passed. `knesset alert-test` checks the setup. A failed send is logged, never the token or password, and does not stop the run.
- Linux images take torch from the PyTorch CPU index (`[tool.uv.sources]`, marker `sys_platform == 'linux'`); the Mac keeps PyPI's torch (Apple GPU). The first scheduler build pulled ~3 GB of CUDA libraries the CPU container never uses (20+ minutes, and one build failed on a download); the lock now has no `nvidia-*` packages.
- Notebook `11_ops` (free): nightly runs, each step's runs, failures and duration, the log tail of the last failed run, and whether the last week's held sessions are searchable (protocol → chunks → embeddings). Run headless here on the test database.
- Tests: 159 (alerts with fake Telegram and SMTP, the failure alert and the failed run record).

**Open**
- Alerts confirmed on the Mac (30 Nov 2026): `alert-test` sent by email (Gmail, port 587, an app password; an 11-character normal password made Gmail drop the connection at login, so the failure now logs the server's reply and the step).
- First nightly run (1 Dec 2026): every step ok except `dbt` (exit 1), so `links` and `dbt-profiles` were blocked — the alert email arrived. Cause (most likely): in the containers `dbt/` belongs to root and the process runs as the host user, so dbt could not write `dbt/target` and `dbt/logs`. Fixed: `knesset dbt` points `DBT_TARGET_PATH` / `DBT_LOG_PATH` under the logs folder (`logs/dbt-run/`) and turns dbt's usage stats off (no `.user.yml` in `dbt/`).
- To confirm on the Mac: two consecutive nightly runs succeed and new sessions are searchable the next morning (notebook 11).
- A large backlog (e.g. after weeks without a refresh) embeds slowly on CPU: run `make refresh` natively on the GPU first.
- Document summaries (PLAN step 7) are not built: a paid model call per document; enrichment tiers 2–3 became structure + NER (Phase 5 plan change).

## Changes to the plan

- 29 Nov 2026, the user: Phase 10 (evaluation) postponed; Phase 11 next.

- 24 Nov 2026, the user: the per-question agent timeout is 150 s (PLAN §7 said 90 s): text questions finished at 91–98 s in the first notebook-07 run.
- 22 Nov 2026, the user: topic labeling paused; topics from markup and metadata, NER as the only model step (Phase 5 above).
- 18 Nov 2026, approved by the user: Phase 1 full-load target changed from < ~1 h to < ~4.5 h (WAF-limited to ~2 requests/s). PLAN.md §4 and §10 updated.

## Decisions (PLAN §13)

- Verifier model (changed by the user, 24 Nov 2026): **Claude Haiku 5.5** instead of Sonnet 5.5; checking claims against cited chunks and SQL is a narrower task, and the planted-error test in notebook 07 is its quality check.
- Orchestrator model (changed by the user, 24 Nov 2026): plan and draft run on **Claude Sonnet 5.5**, not Opus 5.5, to cut cost (they were 25% of the first notebook-07 run). The summarizer stays on Opus 5.5.
- LLM provider and models (decided 19 Nov 2026, start of Phase 5): **Anthropic Claude**. Bulk enrichment (Phase 5 tier 3): **Claude Haiku 5.5** (`claude-haiku-5-5`) via the Batch API, after a 500-chunk benchmark and the user's confirmation of the projected cost (rough estimate ≈ $55 for the ≈ 440k distinct priority-1 chunks, ±50% until Hebrew token counts are measured). Not used in Phase 5 after the 22 Nov plan change (no paid enrichment ran); it stays the model if paid enrichment returns. Agents (Phase 7): **Claude Opus 5.5** (`claude-opus-5-5`) for the Orchestrator and Summarizer, **Claude Sonnet 5.5** (`claude-sonnet-5-5`) for the Analyst, Researcher and Verifier.
- Handle PDF-only documents? **No** (decided 18 Nov 2026 after the Phase 3 gap report; revisit in Phase 7 if bill wording or query answers are needed). Other decisions: defaults still apply.
