"""The Chainlit UI (PLAN.md §8): password login, chat with the agents' steps streamed, sources
with their neighbors, tables, charts and CSV, filters, feedback with the trace, history per
user (element files in app.files), limits, and an admin view (`/admin`).

Tabs (chat profiles): Ask — the agents, with a live flow diagram in the side panel
(public/elements/AgentFlow.jsx) and a "show internals" switch; Retrieval lab, Data & loading,
Semantic layer + tools, Under the hood, and על המערכת (the agents and tools diagram,
public/elements/AgentMap.jsx, and the Hebrew description) — their data comes from ui/labs.py.

Run: `uv run --extra embed chainlit run src/knesset/ui/app.py` (or `make ui`)."""

import asyncio
import contextlib
import contextvars
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import chainlit as cl
from chainlit.auth import get_current_user
from chainlit.data import get_data_layer
from chainlit.data.chainlit_data_layer import ChainlitDataLayer
from chainlit.input_widget import Select, Switch, TextInput
from chainlit.server import app as server
from chainlit.utils import utc_now
from fastapi import Depends, HTTPException, Response

from knesset import tracing
from knesset.agents.graph import ask, build, persistence
from knesset.config import settings
from knesset.db import connect
from knesset.ui import files, labs, render, users

ALL = "all"
DOC_TYPES = {"all": ALL, "committee protocols": "committee_session",
             "plenum protocols": "plenum_session", "bills": "bill"}  # fmt: skip
_graph: dict[str, Any] = {}
ASK, RETRIEVAL, DATA, SEMANTIC, HOOD, ABOUT = (
    "Ask", "Retrieval lab", "Data & loading", "Semantic layer + tools", "Under the hood",
    "על המערכת")  # fmt: skip


TAB_INFO = {  # tab: (description, [(starter label, message)])
    ASK: ("Ask the agents.", [
        ("Bills passed in Knesset 25", "כמה הצעות חוק עברו בכנסת ה-25?"),
        ("Finance Committee topics", "תעשה לי פילוח, על איזה נושאים מדברים בוועדת הכספים?"),
        ("Factions on the 2025 budget",
         "How did the factions vote on the 2025 state budget law?"),
        ("Who chaired sessions", "In how many committee sessions in the 25th Knesset did "
                                 "someone other than the official chair run the session?"),
    ]),
    RETRIEVAL: ("A search, stage by stage.", [
        ("יוקר המחיה", "יוקר המחיה"), ("גיוס חרדים", "גיוס חרדים לצה\"ל"),
        ("Construction waste", "פסולת בניין והטמנה"), ("Hostages", "החטופים בעזה"),
    ]),
    DATA: ("The data and how it is loaded.", [("Show the overview", "overview")]),
    SEMANTIC: ("Metrics, the glossary and the tools.", [
        ("The catalog", "catalog"),
        ("Passed bills by initiator", "bills_passed by=initiator knesset=25 limit=5"),
        ("Sessions by who chaired", "compare_sessions by=official knesset=25"),
        ("Resolve a name", 'resolve_entity name="ועדת הכספים"'),
    ]),
    HOOD: ("Models, memory, checks and evals.", [
        ("What runs where", "show"), ("Checker demo (~$0.003)", "checker demo"),
    ]),
    ABOUT: ("הסוכנים, הכלים והנתונים — בעברית.", [
        ("תרשים הסוכנים והכלים", "תרשים"), ("הנתונים ואיך נבנית תשובה", "הסבר"),
    ]),
}  # fmt: skip


@cl.set_chat_profiles
async def profiles(user: cl.User | None = None) -> list[cl.ChatProfile]:
    """The UI's tabs: the agent, and four views of how its parts work."""
    return [cl.ChatProfile(name=tab, markdown_description=about, default=tab == ASK,
                           starters=[cl.Starter(label=label, message=message)
                                     for label, message in starters])
            for tab, (about, starters) in TAB_INFO.items()]  # fmt: skip


def graph() -> Any:
    """One graph for the app, with the conversation memory in Postgres (opened once)."""
    if "g" not in _graph:
        stack = contextlib.ExitStack()
        saver, store = stack.enter_context(persistence())
        _graph.update(g=build(saver, store), stack=stack)
        tracing.setup()
        tracing.instrument_llm()
    return _graph["g"]


@cl.data_layer
def data_layer() -> ChainlitDataLayer:
    # element contents in app.files: a reopened conversation shows its panels and tables again
    return ChainlitDataLayer(f"{settings().dsn('ui_app')}?search_path=app",
                             storage_client=files.PostgresStorage())  # fmt: skip


CURRENT_USER = Depends(get_current_user)


async def serve_file(object_key: str, user: Any = CURRENT_USER) -> Response:
    """An element file, for the owner of its conversation only (404 for anyone else)."""
    thread_id, layer = files.thread_of(object_key), get_data_layer()
    if not (user and thread_id and layer):
        raise HTTPException(404)
    try:
        owner = await layer.get_thread_author(thread_id)
    except ValueError:
        owner = None
    found = await asyncio.to_thread(files.read, object_key) if owner == user.identifier else None
    if not found:
        raise HTTPException(404)
    return Response(found[0], media_type=found[1], headers={"Cache-Control": "private"})


server.add_api_route(files.PREFIX + "{object_key:path}", serve_file, methods=["GET"])
server.router.routes.insert(0, server.router.routes.pop())  # ahead of Chainlit's catch-all page


@cl.password_auth_callback
async def auth(email: str, password: str) -> cl.User | None:
    user = await asyncio.to_thread(users.login, email, password)
    if not user:
        return None
    return cl.User(identifier=user["email"], display_name=user["display_name"],
                   metadata={"user_id": user["user_id"], "role": user["role"]})  # fmt: skip


def committees() -> dict[str, str]:
    knessets = settings().knessets
    with connect("agent_ro") as conn:
        found = conn.execute(
            """select distinct c.committee_id, c.committee_name, s.knesset_num
               from marts.fct_committee_session s join marts.dim_committee c using (committee_id)
               where s.knesset_num = any(%s) order by 3 desc, 2""",
            (knessets,),
        ).fetchall()
    return {ALL: ALL} | {f"{name} (K{k})": str(cid) for cid, name, k in found}


async def show_settings() -> None:
    knessets = [ALL] + [str(k) for k in sorted(settings().knessets, reverse=True)]
    names = await asyncio.to_thread(committees)
    cl.user_session.set("committees", names)
    await cl.ChatSettings([
        Select(id="knesset", label="Knesset", values=knessets, initial_value=ALL),
        Select(id="committee", label="Committee", values=list(names), initial_value=ALL),
        TextInput(id="date_from", label="From (YYYY-MM-DD)", initial=""),
        TextInput(id="date_to", label="To (YYYY-MM-DD)", initial=""),
        Select(id="doc_type", label="Documents", values=list(DOC_TYPES), initial_value=ALL),
        Switch(id="internals", label="Show internals: each sub-agent's task, tool calls and "
                                     "findings, the checker and the drafts", initial=False),
    ]).send()  # fmt: skip


def filters(values: dict, names: dict[str, str]) -> dict:
    """The sidebar's choices as the agents' filters (search.Filters names)."""
    out: dict[str, Any] = {}
    if values.get("knesset", ALL) != ALL:
        out["knessets"] = [int(values["knesset"])]
    if (cid := names.get(values.get("committee", ALL), ALL)) != ALL:
        out["committee_ids"] = [int(cid)]
    for key in ("date_from", "date_to"):
        if (values.get(key) or "").strip():
            out[key] = values[key].strip()
    if (kind := DOC_TYPES.get(values.get("doc_type", ALL), ALL)) != ALL:
        out["doc_types"] = [kind]
    return out


@cl.on_chat_start
async def start() -> None:
    cl.user_session.set("filters", {})
    if cl.user_session.get("chat_profile", ASK) == ASK:
        await show_settings()


@cl.on_chat_resume
async def resume(thread: dict) -> None:
    cl.user_session.set("filters", {})
    await show_settings()


@cl.on_settings_update
async def settings_update(values: dict) -> None:
    cl.user_session.set("filters", filters(values, cl.user_session.get("committees") or {}))
    cl.user_session.set("internals", bool(values.get("internals")))


async def in_thread(make: Callable[[], Iterator]) -> AsyncIterator:
    """Iterate a blocking generator (the graph) in a worker thread, with the trace context."""
    loop, queue = asyncio.get_running_loop(), asyncio.Queue()
    end = object()

    def work() -> None:
        try:
            for item in make():
                loop.call_soon_threadsafe(queue.put_nowait, item)
        except Exception as e:  # noqa: BLE001 — shown to the user below
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"error": repr(e)}))
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, end)

    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(work,), daemon=True).start()
    while (item := await queue.get()) is not end:
        yield item


async def run(question: str, resume: str | None, user: cl.User) -> dict:
    """One graph run with its steps shown as they come; returns the final result."""
    thread_id, ui_filters = cl.context.session.thread_id, cl.user_session.get("filters") or {}
    agents: dict[str, cl.Step] = {}
    done: dict = {}
    run_step = cl.context.current_step  # agent steps nest under it, in time order
    # the user's number, not the email: no full emails in traces, and Store namespaces allow no "."
    user_id = f"ui-{user.metadata['user_id']}"
    stream = in_thread(lambda: ask(question, user_id=user_id, thread_id=thread_id,
                                   filters=ui_filters, graph=graph(), resume=resume))  # fmt: skip
    flow = render.Flow()
    diagram = cl.CustomElement(name="AgentFlow", props=flow.props(), display="side")
    await cl.Message("Live view of the agents: AgentFlow", elements=[diagram]).send()
    plan, drafts = [], []
    async for node, update in stream:
        if flow.apply(node, update):
            diagram.props = flow.props()
            await diagram.update()
        if node == "plan":
            plan = update.get("plan", plan)
        elif node in ("draft", "revise") and update.get("draft"):
            drafts.append(update["draft"])
        if node == "done":
            done = update
        elif node == "error":
            raise RuntimeError(update["error"])
        elif node == "event" and update.get("status") == "started":
            agent = update["agent"]
            step = cl.Step(name=f"{agent} · {render.mode(agent)}", type="tool", show_input=False,
                           parent_id=run_step.id if run_step else None)  # fmt: skip
            step.start, step.output = utc_now(), f"task {update['task']}"
            await step.send()
            agents[update["task"]] = step
        elif node == "event" and update.get("status") == "done":
            step = agents.pop(update["task"], None)
            if step:
                status = update["error"] or f"{update['findings']} findings"
                step.output += f"\n{status} · ${update['cost_usd']:.3f}"
                step.end = utc_now()
                await step.update()
        elif node == "tool" and len(agents) == 1:  # with parallel agents the owner is unclear
            step = next(iter(agents.values()))
            step.output += f"\n`{update['name']}` {str(update['args'])[:160]}"
            await step.update()
        elif line := render.step_lines(node, update):
            async with cl.Step(name=f"orchestrator · {node}", type="llm", show_input=False) as s:
                s.output = line
    done["plan"], done["drafts"] = plan, drafts
    return done


def elements(done: dict) -> list:
    """Side panels: each source (chunks with their neighbors), tables with CSV, charts."""
    out: list = []
    for s in done["sources"]:
        out.append(cl.Text(name=f"[{s['n']}]", content=render.source_panel(s), display="side"))
    for title, df in render.frames(done["results"], done["sources"]):
        out.append(cl.Dataframe(name=title, data=df, display="inline"))
        out.append(cl.File(name=f"{title}.csv", content=df.to_csv(index=False).encode(),
                           mime="text/csv", display="inline"))  # fmt: skip
    import plotly.io as pio

    for i, spec in enumerate(render.charts(done["results"])):
        out.append(cl.Plotly(name=f"chart {i + 1}", figure=pio.from_json(pio.to_json(spec)),
                             display="inline"))  # fmt: skip
    return out


@cl.on_message
async def message(msg: cl.Message) -> None:
    user = cl.user_session.get("user")
    if msg.content.strip() == "/admin":
        await admin(user)
        return
    tab = cl.user_session.get("chat_profile", ASK)
    if tab != ASK:
        try:
            await TABS[tab](msg.content.strip(), user)
        except Exception as e:  # noqa: BLE001 — a demo tab says what failed and goes on
            await cl.Message(f"⚠ {type(e).__name__}: {str(e)[:300]}").send()
        return
    if why := await asyncio.to_thread(users.blocked, user.metadata["user_id"]):
        await cl.Message(why).send()
        return
    question, resume = msg.content, None
    try:
        while True:
            done = await run(question, resume, user)
            if not done.get("interrupt"):
                break
            reply = await cl.AskUserMessage(done["interrupt"]["question"], timeout=600).send()
            if not reply:
                await cl.Message("No reply; ask again when ready.").send()
                return
            question, resume = "", reply["output"]
    except Exception as e:  # noqa: BLE001 — the user sees a short message; the trace has it
        await cl.Message(f"Something went wrong: {type(e).__name__}. Please try again.").send()
        raise
    await asyncio.to_thread(users.record, user.metadata["user_id"], done["usage"])
    cited = "\n".join(f"[{s['n']}] {s['type']}: {(s.get('url') or s['ref'])[:140]}"
                      for s in done["sources"])  # fmt: skip
    link = tracing.trace_link(done["trace_id"])
    text = f"{done['answer']}\n\n{cited}\n\n*{render.summary(done, link)}*"
    els = await asyncio.to_thread(elements, done)
    if cl.user_session.get("internals"):
        for title, asked, did in render.conversations(done, done["plan"], done["drafts"]):
            async with cl.Step(name=title, type="tool", show_input=False) as step:
                step.output = f"**Asked:** {asked}\n\n{did}" if asked else did
    await cl.Message(text, elements=els, metadata={"trace_id": done["trace_id"]}).send()


@cl.on_feedback
async def feedback(fb: cl.types.Feedback) -> None:
    user = cl.user_session.get("user")
    trace_id = await asyncio.to_thread(users.trace_of, fb.forId)
    await asyncio.to_thread(users.feedback, user.metadata["user_id"] if user else None,
                            fb.threadId or "", fb.forId, trace_id, 1 if fb.value else -1,
                            fb.comment)  # fmt: skip


async def admin(user: cl.User) -> None:
    if user.metadata.get("role") != "admin":
        await cl.Message("The admin view is for admins.").send()
        return
    import pandas as pd

    usage = pd.DataFrame(await asyncio.to_thread(users.usage_report))
    fb = pd.DataFrame(await asyncio.to_thread(users.feedback_report))
    if not fb.empty:
        fb["trace"] = fb["trace_id"].map(lambda t: tracing.trace_link(t) if t else "")
    month = await asyncio.to_thread(users.month_total)
    alert = settings().ui_alert_monthly_usd
    note = " — **over the alert**" if month >= alert else ""
    await cl.Message(f"**This month:** ${month:.2f} of the ${alert:.0f} alert{note}", elements=[
        cl.Dataframe(name="usage per user", data=usage, display="inline")]).send()  # fmt: skip
    if fb.empty:
        await cl.Message("No feedback yet.").send()
    else:
        await cl.Message("**Feedback** (newest first)", elements=[
            cl.Dataframe(name="feedback", data=fb, display="inline")]).send()  # fmt: skip


def table(name: str, df: Any) -> cl.Dataframe:
    import pandas as pd

    df = pd.DataFrame(df).copy()
    for col in df.columns:  # dates to the minute
        if pd.api.types.is_datetime64_any_dtype(df[col]):
            df[col] = df[col].dt.strftime("%Y-%m-%d %H:%M")
    return cl.Dataframe(name=name, data=df, display="inline")


async def tables(parts: list[tuple[str, Any]]) -> None:
    """One message per table, headed by its title (Chainlit lays inline tables side by side)."""
    for title, df in parts:
        await cl.Message(f"**{title}**", elements=[table(title, df)]).send()


async def retrieval_tab(text: str, user: cl.User) -> None:
    """A search, stage by stage: what each ranking finds, how fusion and reranking reorder it,
    and the passages an agent would read."""
    r = await asyncio.to_thread(labs.retrieval, text)
    t, c = r["timings"], r["counts"]
    times = " · ".join(f"{k} {v} ms" for k, v in t.items())
    await cl.Message(f"Query: **{text}**\n\nTime: {times}").send()
    stages = [
        ("1 · Keyword ranking", f"full-text match, Hebrew prefixes stripped: {c['keyword']} "
                                "candidates (top 10 shown)", r["keyword"]),
        ("2 · Vector ranking", f"bge-m3 embeddings, nearest by cosine ({r['vector_path']}): "
                               f"{c['vector']} candidates", r["vector"]),
        ("3 · Fused", "reciprocal rank fusion: each list adds 1 / (60 + rank); "
                      f"{c['fused']} distinct chunks", r["fused"]),
    ]  # fmt: skip
    if r["reranked"] is not None:
        stages.append(("4 · Reranked", f"the cross-encoder (bge-reranker-v2-m3) scores the best "
                                       f"{labs.s.RERANK_POOL} fused against the query: what the "
                                       "agent reads", r["reranked"]))  # fmt: skip
    for title, about, df in stages:
        df = df.dropna(axis=1, how="all")  # keyword and vector lists carry ranks, not scores
        await cl.Message(f"**{title}** — {about}", elements=[table(title, df)]).send()
    passages = []
    for w in r["windows"]:
        lines = [f"**{w.date} · {w.doc_type}** [document]({w.url})"]
        lines += [f"**{c.text.strip()}**" if c.mark == "hit" else f"*{c.text.strip()[:300]}*"
                  for c in w.chunks]  # fmt: skip
        passages.append("\n\n".join(lines))
    await cl.Message("**5 · The passages with the text around them** (bold: the hit)\n\n"
                     + "\n\n---\n\n".join(passages)).send()  # fmt: skip


async def data_tab(text: str, user: cl.User) -> None:
    """Tables and sizes, coverage per Knesset, syncs, pipeline runs and freshness."""
    d = await asyncio.to_thread(labs.data_overview)
    import plotly.express as px

    await cl.Message("**The data and its loading.** OData (the Knesset API) → raw → dbt marts; "
                     "Word protocols → text → chunks → embeddings, structure and entities; "
                     "refreshed nightly (`knesset daily`).").send()  # fmt: skip
    cov = d["coverage"].assign(knesset=lambda x: x["knesset"].astype(str))
    if len(cov):
        chart = px.bar(cov, x="knesset", y=["extracted", "pending", "failed", "skipped"],
                       title="Documents per Knesset", labels={"value": "documents"})  # fmt: skip
        await cl.Message(
            "**Documents per Knesset**",
            elements=[cl.Plotly(name="documents per Knesset", figure=chart, display="inline")],
        ).send()
    await tables(
        [
            ("Freshness", d["freshness"]),
            ("Coverage per Knesset", cov),
            ("Pipeline steps: last run", d["runs"]),
            ("Source tables: last sync", d["sync"]),
            ("Largest tables", d["tables"]),
        ]
    )


async def semantic_tab(text: str, user: cl.User) -> None:
    """The catalog, or one metric or tool run with its SQL and result."""
    if text.lower() in ("catalog", "help", ""):
        c = await asyncio.to_thread(labs.semantic_catalog)
        await cl.Message("**The semantic layer** (`semantic.yaml`): what question words mean in "
                         "the data, the governed metrics, and which agent and tool answers what. "
                         "Run one: `<metric> by=<dims> <filter>=<value> limit=<n>` or "
                         "`<tool> key=value …`.").send()  # fmt: skip
        await tables(
            [("Metrics", c["metrics"]), ("Glossary", c["glossary"]), ("Routes", c["routes"])]
        )
        return
    name, result = await asyncio.to_thread(labs.run_command, text)
    sql = "\n\n".join(f"```sql\n{e['ref']}\n```" for e in result.get("evidence", [])
                       if e.get("type") == "sql")  # fmt: skip
    rows = result.get("rows") or result.get("groups") or result.get("candidates")
    els = [table(name, rows)] if isinstance(rows, list) and rows else []
    await cl.Message(f"**{name}**\n\n{sql}", elements=els).send()
    await cl.Message(f"```json\n{labs.jsonable(result)}\n```").send()


async def hood_tab(text: str, user: cl.User) -> None:
    """Models and where each agent runs, the user's memory, the latest eval; or the checker."""
    if "checker" in text.lower():
        await checker_demo(user)
        return
    h = await asyncio.to_thread(labs.under_hood, f"ui-{user.metadata['user_id']}")
    els = [cl.Text(name="agents.yaml", content=h["agents_yaml"], language="yaml",
                   display="side")]  # fmt: skip
    if h["eval"]:
        els.append(cl.Text(name=f"latest eval: {h['eval'][0]}", content=h["eval"][1],
                           display="side"))  # fmt: skip
    note = " The configuration: agents.yaml."
    note += f" The latest eval report: latest eval: {h['eval'][0]}." if h["eval"] else ""
    await cl.Message("**Under the hood.** A Sonnet orchestrator plans; Haiku specialists "
                     "(analyst: SQL and metrics, researcher: protocol search, summarizer) work "
                     "in parallel, locally or over A2A; a Haiku writer drafts; a checker "
                     "verifies every claim against its source, and numbers are checked in code."
                     + note, elements=els).send()  # fmt: skip
    parts = [("Models and effort per agent", h["models"])]
    if len(h["memory"]):
        parts.append(("Your remembered entities (names the agents resolved)", h["memory"]))
    await tables(parts)


async def checker_demo(user: cl.User) -> None:
    """The verifier on three drafts of one SQL fact: correct, a wrong number, an invented claim."""
    from knesset.agents import specialist
    from knesset.agents.contracts import AgentTask
    from knesset.agents.llm import Budget
    from knesset.agents.models import chat_model

    if why := await asyncio.to_thread(users.blocked, user.metadata["user_id"]):
        await cl.Message(why).send()
        return
    sql, drafts = await asyncio.to_thread(labs.checker_drafts)
    rows, cost = [], 0.0
    for name, draft, expected in drafts:
        task = AgentTask(task_id=name.replace(" ", "-"), agent="verifier",
                         instruction="Check this draft answer against its sources.",
                         context=f"Question: How many bills passed in Knesset 25?\n\nDraft:\n"
                                 f"{draft}\n\nSources:\n[1] sql {sql}")  # fmt: skip
        r = await asyncio.to_thread(specialist.run, task, Budget.from_settings(), chat_model)
        v = r.verdict or {}
        cost += r.usage.cost_usd
        rows.append({"draft": name, "text": draft, "expected": expected, "verdict": v.get("status"),
                     "issues": "; ".join(i["problem"] for i in v.get("issues", []))})  # fmt: skip
    await asyncio.to_thread(users.record, user.metadata["user_id"],
                            {"cost_usd": cost, "tokens_in": 0, "tokens_out": 0})  # fmt: skip
    import pandas as pd

    await cl.Message(
        f"**The checker** re-runs the cited SQL and compares every claim with it. "
        f"Cost ${cost:.4f}.",
        elements=[table("verdicts", pd.DataFrame(rows))],
    ).send()


async def about_tab(text: str, user: cl.User) -> None:
    """The agents and their tools as a diagram built from the code, what each tool does, and
    the data and how an answer is built — in Hebrew."""
    m = await asyncio.to_thread(labs.agent_map)
    await cl.Message("**הסוכנים והכלים שלהם**", elements=[
        cl.CustomElement(name="AgentMap", props=m, display="inline")]).send()  # fmt: skip
    await tables([("הכלים — מי משתמש בכל כלי ומה הוא עושה", labs.tools_he())])
    await cl.Message(labs.ABOUT.read_text(encoding="utf-8")).send()


TABS = {RETRIEVAL: retrieval_tab, DATA: data_tab, SEMANTIC: semantic_tab, HOOD: hood_tab,
        ABOUT: about_tab}  # fmt: skip
