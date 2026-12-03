# How the Knesset analyst agent is built

One question goes through an **orchestrator graph** (LangGraph). The orchestrator plans,
hands tasks to **specialist agents**, a writer drafts a cited answer from their findings, and a
checker verifies it before you see it. Every step is traced in Phoenix and Langfuse (and
LangSmith when configured). A Hebrew description for users: `docs/about.he.md` (shown in the
UI's "על המערכת" tab).

## The flow of one question

```mermaid
flowchart LR
    Q([Question]) --> P[Plan<br/><i>orchestrator · Sonnet</i>]
    P -->|unclear: interrupt| C([Ask the user]) -->|resume| P
    P --> D{{Dispatch<br/>parallel where independent}}
    D --> A[Analyst<br/><i>metrics, SQL · Haiku</i>]
    D --> R[Researcher<br/><i>protocol search · Haiku</i>]
    D --> S[Summarizer<br/><i>main arguments · Haiku</i>]
    A & R & S -->|findings + evidence| W[Draft<br/><i>writer · Haiku</i>]
    W --> V{Verify}
    V -->|all sources SQL or calc:<br/>numbers checked in code| F([Answer + sources])
    V -->|otherwise| H[Verifier<br/><i>Haiku</i>]
    H -->|pass| F
    H -->|unsupported claims| RV[Revise<br/><i>writer, no new search</i>] --> F
    H -->|missing information<br/>once, if budget left| P
```

**Limits per question:** $0.50, 12 agent turns, 150 s. When one is hit, the answer says
what it has and that it stopped.

## The agents and their tools

Each specialist is a LangChain `create_agent` subgraph with the tools in
`src/knesset/tools/lc.py` (`AGENT_TOOLS`); models and effort in
`src/knesset/agents/agents.yaml`. The UI's "על המערכת" tab draws the same picture from the code
(`ui/labs.py` `agent_map()`, drawn by `ui/pages.py`), with a Hebrew line per agent
and tool (`ui/agents_he.yaml`; a test fails when a tool has none).

```mermaid
flowchart TB
    O["<b>Orchestrator</b> · Sonnet<br/>plans, resolves names<br/><code>resolve_entity</code>"]
    O --> AN & RE & SU
    AN["<b>Analyst</b> · Haiku<br/><code>metric · bill_votes · agenda_breakdown<br/>compare_sessions · sql_query · describe_schema<br/>compute · resolve_entity · make_chart</code>"]
    RE["<b>Researcher</b> · Haiku<br/><code>search_text · get_document · facets<br/>share_of_words · top_participants<br/>compute · resolve_entity</code>"]
    SU["<b>Summarizer</b> · Haiku<br/><code>search_text · facets · share_of_words<br/>get_document_summary · get_document</code>"]
    AN & RE & SU -->|findings with evidence| WR["<b>Writer</b> · Haiku, effort low<br/>draft and revise"]
    WR --> VE["<b>Verifier</b> · Haiku<br/><code>get_chunks · rerun_sql</code><br/>+ numbers checked in code"]
    AN -. "A2A (optional)" .- X[(agent-analyst)]
    RE -. "A2A (optional)" .- Y[(agent-researcher)]
```

## The layers underneath

```mermaid
flowchart TB
    subgraph Agents["agents/ (LangGraph: orchestrator graph + specialist subgraphs)"]
      G[graph.py · StateGraph] --> SP[specialist.py · create_agent] --> L[models.py · ChatAnthropic]
    end
    subgraph Tools["tools/ (plain typed functions, JSON + evidence)"]
      T1[search_text · get_document · get_chunks]
      T2[facets · share_of_words · get_document_summary]
      T3[metric · bill_votes · sql_query · describe_schema · make_chart]
      T5[agenda_breakdown · compare_sessions · top_participants · compute]
      T4[resolve_entity · rerun_sql]
    end
    subgraph Retrieval["search.py"]
      VEC[bge-m3 vectors<br/>HNSW] --- KW[Hebrew keywords<br/>prefix-stripped]
      VEC & KW --> RRF[rank fusion] --> RR[bge-reranker<br/>local GPU]
    end
    subgraph Data["PostgreSQL 17 + pgvector"]
      M[(marts<br/>dbt: bills, votes,<br/>sessions, people)]
      TX[(text<br/>documents, chunks,<br/>sections, entities)]
    end
    Agents --> Tools --> Retrieval --> Data
    Tools --> M
```

## The semantic layer

`src/knesset/semantic.yaml` says what the data means, once, for every agent:

| Part | What it holds | Who reads it |
|---|---|---|
| Glossary | question words → their meaning in the data ("עברו" = `is_passed`, "כמה זמן" = spoken words, "ארגונים שהופיעו" = attendance lists) | every agent |
| Entities | each table: key, columns, pitfalls (`fct_vote` has no `knesset_num`; committee ids change per Knesset) | analyst; text tables for researcher and summarizer |
| Metrics | governed counts and sums (`bills_passed`, `committee_sessions`, `queries`, `mk_votes`, `words_spoken`, `attendance`, …) with their dimensions | analyst, through the `metric` tool |
| Routes | which kind of question goes to which agent and tool | orchestrator, researcher |

`knesset/semantic.py` puts each agent's part into its prompt and compiles a metric with its
dimensions and filters into SQL; that SQL is the evidence the verifier (or the code check)
re-runs. SQL errors on a wrong column list the table's real columns, the closest match and the
layer's notes on that table.

Tools built on it: `metric`, `bill_votes` (every vote on a bill with its reading stage, and the
final vote by faction), `top_participants` (attendance lists), `compute` (arithmetic the code
checks). The verifier gets the passages the specialists already read, and is told when every
number was already checked in code.

## A2A (Phase 8)

The analyst and researcher can run as separate A2A services (official `a2a-sdk`, spec 1.0,
JSON-RPC). The orchestrator talks to every specialist through `AgentClient`; `LocalClient`
calls it in process, `A2AClient` over HTTP — chosen per agent by `AGENT_<NAME>_MODE`.

```mermaid
flowchart LR
    O[Orchestrator graph] -->|AgentTask JSON data part<br/>Bearer token · traceparent| A[agent-analyst :9101]
    O -->|same| R[agent-researcher :9102]
    A -->|status: started · tool … · done<br/>AgentResult artifact| O
    R -->|same| O
    X[Any A2A client] -.->|GET /.well-known/agent-card.json| A
```

The question stays one trace: the server runs the task under the caller's `traceparent`.

## UI (Phase 9)

Chainlit (`src/knesset/ui/app.py`) runs the same graph as `knesset ask`, one LangGraph thread
per Chainlit thread (conversation memory in Postgres).

```mermaid
flowchart LR
    U[Browser] -->|password login| C[Chainlit app]
    C -->|limits, usage, feedback| A[(app.users / usage / feedback)]
    C -->|threads, steps| H[(app: Chainlit history)]
    C -->|ask: question, ui-&lt;id&gt;, thread, sidebar filters| G[Orchestrator graph]
    G -->|steps: plan · agent · local/a2a · tools · verify| C
    G -->|answer, sources, results, trace id| C
    C -->|side panels: chunk ± neighbors, SQL · tables + CSV · charts| U
```

- Login: `app.users` with argon2 hashes (`knesset user add|disable|set-limit|list`); roles admin and member.
- Before each question: the daily cap and the monthly budget (`app.usage`); after it, the usage is added. The admin's alert (all users, a month) is a log warning; `/admin` shows usage and feedback.
- Feedback (thumbs and a comment) goes to `app.feedback` with the trace id of the rated answer.
- Traces carry `ui-<user number>`, never the email.
- Hebrew: `public/rtl.css` gives each paragraph the direction of its first letter; the README
  page has a Hebrew version (`chainlit_he-IL.md`) for Hebrew browsers.
- Element contents (source panels, tables, charts) are kept in `app.files` (`ui/files.py`) and
  served only to the conversation's owner, so reopened conversations show them.

**Pages.** The chat, and five server-rendered pages under `/pages/…` (`ui/pages.py`, behind the
chat's login cookie; their data in `ui/labs.py`, plain functions), linked from the chat's
header (`[[UI.header_links]]` in `.chainlit/config.toml`) and from a nav bar on each page.
Charts use plotly's own JS, served at `/pages/plotly.js` (no CDN).

| Page | Shows |
|---|---|
| Ask (the chat) | the agents, with a "working…" line, collapsible findings and check sections, the plan's assumptions under the answer and follow-up questions as buttons; a live diagram of the flow in the side panel (`AgentFlow.jsx`, fed by `render.Flow` from the graph's stream); "show internals" adds each sub-agent's task, tool calls, findings, the checker and the drafts |
| Retrieval lab | a search stage by stage: keyword and vector rankings, RRF fusion, reranking, passages with neighbours, time per stage |
| Data & loading | freshness, coverage per Knesset, last run per pipeline step, last sync per source table, largest tables |
| Semantic layer + tools | metrics, glossary and routes; run a metric or tool and see its SQL and result |
| Under the hood | models and effort, local/A2A, remembered entities, latest eval report, a checker demo |
| NER lab | named entities in a text or a random protocol passage (DictaBERT-NER, local), highlighted by type, people and parties linked to the database |
| Trace explorer | recent questions from Phoenix (path, verdict, cost by step, time); one question's spans as a tree with their durations, models and tools |
| Prompts | each agent's system prompt as sent (common.md + its prompt + its semantic-layer part), its parts, and its tools with their descriptions |
| על המערכת | the agents-and-tools diagram, what each tool does, and the Hebrew description of the data and the flow |

## Operations

- **Nightly refresh:** `knesset daily` (`make refresh`; the `scheduler` container at 03:30):
  sync → dbt → registry → extract → chunk → embed, links, structure, NER → dbt committee
  profiles. Each step is its own process; a failed step blocks only the steps that need it.
- **Alerts:** a failed nightly step and the UI's monthly cost alert go to the admin by email
  and/or Telegram (`alert.py`, `ALERT_*` in `.env`).
- **Backups:** `knesset backup` (weekly from the scheduler, `make backup`): `pg_dump` of both
  databases, a row-count manifest, the `.env` names; `knesset restore` checks the counts.
  Deployment to the home server: `deploy/home-server.md`.

## What runs where

| Part | Technology |
|---|---|
| Orchestrator graph | **LangGraph** `StateGraph`: start → plan → dispatch ⇉ specialists → draft → verify → revise / finish |
| Specialists | **LangChain `create_agent`** subgraphs: their tools, a strict output schema (`ProviderStrategy`), a model-call limit middleware |
| Models | **`ChatAnthropic`** (`agents/models.py`) with effort and server-side refusal fallback (Opus/Sonnet); any LangChain chat model plugs in through the factory in the runtime context |
| Models (`src/knesset/agents/agents.yaml`) | Orchestrator (plan): Claude Sonnet 5.5, effort medium · Writer (draft, revise): Haiku 5.5 · Analyst, researcher, summarizer, verifier: Haiku 5.5 |
| Contract | `AgentTask` → `AgentResult` (pydantic, JSON) through `AgentClient` — in process now, A2A in Phase 8 |
| Tools | Plain Python functions (`tools/`), each returning JSON with an `evidence` list; `langchain-core` builds their schemas |
| Database | PostgreSQL 17 + pgvector (Docker), read-only role `agent_ro` for agents |
| Structured data | dbt models in schema `marts`, from the Knesset OData API |
| Text | Word protocols → chunks by speaker turn; sections and attendance lists from the markup |
| Local models (Mac GPU) | bge-m3 (embeddings), bge-reranker-v2-m3 (reranking), DictaBERT-NER (entities) |
| Observability | OpenTelemetry → **Phoenix** (local) and **Langfuse Cloud**; OpenInference traces every Claude call; structlog JSON logs |
| UI | **Chainlit** 2.12 (`make ui`), its Postgres data layer on schema `app`; argon2 passwords |
| Services (`docker-compose.yml`) | db, phoenix, app, ui, scheduler |
| CLI | `knesset ask` (streams steps, asks back, `--thread` for follow-ups), `knesset traces`, `knesset search` |
| Studio | `langgraph.json` → `uv run --with "langgraph-cli[inmem]" langgraph dev` opens the graph in LangGraph Studio |

## LangGraph features used

| Feature | Where |
|---|---|
| `Send` fan-out | `dispatch` sends every ready task to `specialist` in parallel; dependent tasks wait for the next round |
| Subgraphs | each specialist is a `create_agent` graph; its tool calls stream to the CLI (`subgraphs=True`) |
| `interrupt()` / `Command(resume=…)` | `clarify` pauses an unclear question; the CLI prompts and resumes the same thread |
| `Command(goto=…)` | `verify` routes to finish, revise or a re-plan |
| Checkpointer | `PostgresSaver` (schema `ops`) keeps each thread: follow-up questions see the earlier turns |
| Store | `PostgresStore` remembers entities resolved for a user, across threads |
| Runtime context | budget and model factory per run (`Context`), not in the state |
| `RetryPolicy` | plan, draft and revise retry transient API errors |
| Streaming | `updates` per node + `custom` events (agent started/done, cost) |

## Where things live

| What | Where |
|---|---|
| **System prompts** | `src/knesset/agents/prompts/*.md` — `common.md` (shared rules) + one per agent: `orchestrator.md`, `draft.md`, `analyst.md` (13 question → SQL examples), `researcher.md`, `summarizer.md`, `verifier.md`. Versioned with the code. |
| Graph and routing | `src/knesset/agents/graph.py` |
| Models, cost callback | `src/knesset/agents/models.py` |
| Budget and limits | `src/knesset/agents/llm.py` |
| Specialists and evidence checks | `src/knesset/agents/specialist.py` |
| Tools per agent | `src/knesset/tools/lc.py` (`AGENT_TOOLS`) |
| **Semantic layer** | `src/knesset/semantic.yaml` (glossary, entities, metrics, routes); `knesset/semantic.py` |
| Models and effort | `src/knesset/agents/agents.yaml` |
| UI, its pages and their data | `src/knesset/ui/app.py` (chat), `ui/pages.py` (pages), `ui/labs.py`, `ui/render.py`; `public/elements/AgentFlow.jsx`, `public/pages.css`, `public/icons/` |
| Hebrew descriptions | `docs/about.he.md` (data, flow, reliability), `src/knesset/ui/agents_he.yaml` (agents and tools), `chainlit_he-IL.md` (README) |
| Committee metadata | dbt `marts.fct_committee_session_profile`, `marts.fct_committee_profile` |
| Text coverage (the Data page) | dbt `marts.text_coverage`, rebuilt nightly after `structure` |
| Nightly refresh, alerts, backups | `src/knesset/daily.py`, `alert.py`, `backup.py`; `deploy/crontab` |
| Limits | `.env` (`AGENT_MAX_COST_USD`, `AGENT_MAX_STEPS`, `AGENT_TIMEOUT_S`) |

## Safeguards against wrong answers

- A finding may cite only chunks, documents or SQL that its own tools returned; invented ids
  are dropped, and evidence links come from the tool results, not from the model.
- Counts cite the exact SQL they ran, so the verifier can re-run them.
- SQL-only answers are checked in code: every number must appear in the query results.
- The verifier re-reads cited chunks and re-runs cited SQL; unsupported claims are removed
  or qualified, and the answer says what was changed.
