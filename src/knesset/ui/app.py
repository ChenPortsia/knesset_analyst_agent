"""The Chainlit UI (PLAN.md §8): password login, chat with the agents' steps streamed, sources
with their neighbors, tables, charts and CSV, filters, feedback with the trace, history per
user (element files in app.files), limits, and an admin view (`/admin`).

The chat shows a live diagram of the agent flow in the side panel (public/elements/
AgentFlow.jsx) and, with the "show internals" switch, each sub-agent's conversation. The other
pages — Retrieval lab, Data & loading, Semantic layer + tools, Under the hood, על המערכת — are
server-rendered under /pages/… (ui/pages.py, data from ui/labs.py), linked from the header.

Run: `uv run --extra embed chainlit run src/knesset/ui/app.py` (or `make ui`)."""

import asyncio
import contextlib
import contextvars
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import chainlit as cl
import structlog
from chainlit.auth import get_current_user
from chainlit.data import get_data_layer
from chainlit.data.chainlit_data_layer import ChainlitDataLayer
from chainlit.input_widget import Select, Switch, TextInput
from chainlit.server import app as server
from chainlit.utils import utc_now
from fastapi import Depends, HTTPException, Response

from knesset import tracing
from knesset.agents.graph import MAX_QUESTION_CHARS, ask, build, persistence
from knesset.config import settings
from knesset.db import connect
from knesset.ui import files, pages, render, users

log = structlog.get_logger()

ALL = "all"
DOC_TYPES = {"all": ALL, "committee protocols": "committee_session",
             "plenum protocols": "plenum_session", "bills": "bill"}  # fmt: skip
_graph: dict[str, Any] = {}
STARTERS = [  # (label, question) on the empty chat
    ("הצעות חוק שעברו בכנסת ה-25", "כמה הצעות חוק עברו בכנסת ה-25?"),
    ("על מה מדברים בוועדת הכספים", "תעשה לי פילוח, על איזה נושאים מדברים בוועדת הכספים?"),
    ("איך הצביעו הסיעות על התקציב", "איך הצביעו הסיעות על חוק התקציב לשנת 2025?"),
    ("מי ניהל את ישיבות הוועדות", "בכמה ישיבות ועדה בכנסת ה-25 ניהל את הישיבה מי שאינו יו\"ר "
                                 "הוועדה הרשמי, והאם הישיבות האלה היו שונות?"),
]  # fmt: skip


@cl.on_app_startup
def warm_search() -> None:
    """Load the search models when the server starts, not on the first question."""
    from knesset.search import warm_in_background

    warm_in_background()


@cl.set_starters
async def starters(user: cl.User | None = None) -> list[cl.Starter]:
    return [cl.Starter(label=label, message=question) for label, question in STARTERS]


pages.register(server)  # the other pages: /pages/retrieval, data, semantic, hood, about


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
    await show_settings()


@cl.on_chat_resume
async def resume(thread: dict) -> None:
    cl.user_session.set("filters", {})
    await show_settings()


@cl.on_settings_update
async def settings_update(values: dict) -> None:
    cl.user_session.set("filters", filters(values, cl.user_session.get("committees") or {}))
    cl.user_session.set("internals", bool(values.get("internals")))


class AskFailed(Exception):
    """The graph failed in its worker thread: `kind` is the original error's type."""

    def __init__(self, kind: str, error: str):
        super().__init__(error)
        self.kind = kind


async def in_thread(make: Callable[[], Iterator]) -> AsyncIterator:
    """Iterate a blocking generator (the graph) in a worker thread, with the trace context."""
    loop, queue = asyncio.get_running_loop(), asyncio.Queue()
    end = object()

    def work() -> None:
        try:
            for item in make():
                loop.call_soon_threadsafe(queue.put_nowait, item)
        except Exception as e:  # noqa: BLE001 — shown to the user below; the traceback in the log
            log.exception("ask_failed", error=repr(e)[:500])
            failure = {"error": repr(e), "kind": type(e).__name__}
            loop.call_soon_threadsafe(queue.put_nowait, ("error", failure))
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
    working = cl.Message(f"{flow.status()} — AgentFlow", elements=[diagram])  # "⏳ …"
    await working.send()
    plan, drafts = [], []
    async for node, update in stream:
        if flow.apply(node, update):
            diagram.props = flow.props()
            await diagram.update()
            working.content = f"{flow.status()} — AgentFlow"
            await working.update()
        if node == "plan":
            plan = update.get("plan", plan)
        elif node in ("draft", "revise") and update.get("draft"):
            drafts.append(update["draft"])
        if node == "done":
            done = update
        elif node == "error":
            raise AskFailed(update["kind"], update["error"])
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
    await answer(msg.content, user)


@cl.action_callback("follow_up")
async def follow_up(action: cl.Action) -> None:
    """A suggested question, clicked: asked in the same conversation as if typed."""
    question = action.payload.get("question", "")
    await cl.Message(
        question, type="user_message", author=cl.user_session.get("user").identifier
    ).send()
    await answer(question, cl.user_session.get("user"))


RUNNING: set[str] = set()  # users with a question in progress (one at a time each)


def too_long_or_empty(question: str) -> str:
    """Why a question is refused before any model call, or ""."""
    if not question.strip():
        return "Please write a question."
    if len(question.strip()) > MAX_QUESTION_CHARS:
        return f"Please keep the question under {MAX_QUESTION_CHARS} characters."
    return ""


async def answer(question: str, user: cl.User) -> None:
    """Run the agents on a question (asking back when unclear) and show the answer: the text
    with its sources, the findings and the check (collapsible), the internals when switched
    on, the side panels, and the suggested next questions as buttons."""
    if why := await asyncio.to_thread(users.blocked, user.metadata["user_id"]):
        await cl.Message(why).send()
        return
    if why := too_long_or_empty(question):
        await cl.Message(why).send()
        return
    if user.identifier in RUNNING:  # one question at a time per user
        await cl.Message("Your previous question is still running; ask when it is done.").send()
        return
    RUNNING.add(user.identifier)
    resume = None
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
        kind = e.kind if isinstance(e, AskFailed) else type(e).__name__
        await cl.Message(f"Something went wrong ({kind}). Please try again.").send()
        raise
    finally:
        RUNNING.discard(user.identifier)
    await asyncio.to_thread(users.record, user.metadata["user_id"], done["usage"])
    if findings := render.findings_md(done):
        async with cl.Step(name="Findings", type="tool", show_input=False) as step:
            step.output = findings
    if check := render.check_md(done):
        async with cl.Step(name=check[0], type="tool", show_input=False) as step:
            step.output = check[1]
    if cl.user_session.get("internals"):
        for title, asked, did in render.conversations(done, done["plan"], done["drafts"]):
            async with cl.Step(name=title, type="tool", show_input=False) as step:
                step.output = f"**Asked:** {asked}\n\n{did}" if asked else did
    cited = "\n".join(f"[{s['n']}] {s['type']}: {(s.get('url') or s['ref'])[:140]}"
                      for s in done["sources"])  # fmt: skip
    link = tracing.trace_link(done["trace_id"])
    text = f"{done['answer']}\n\n{cited}\n\n*{render.summary(done, link)}*"
    els = await asyncio.to_thread(elements, done)
    actions = [cl.Action(name="follow_up", payload={"question": q}, label=q)
               for q in done.get("follow_ups", [])[:3]]  # fmt: skip
    await cl.Message(text, elements=els, actions=actions,
                     metadata={"trace_id": done["trace_id"]}).send()  # fmt: skip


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
