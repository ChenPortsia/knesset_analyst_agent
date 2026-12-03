"""The UI's pages besides the chat (/pages/…): Retrieval lab, Data & loading, Semantic layer +
tools, Under the hood, and על המערכת. Server-rendered HTML with the chat's login (Chainlit's
cookie); the data comes from ui/labs.py. Each `render_*` returns the page body, so the pages are
testable without a server."""

import asyncio
import json
from html import escape
from pathlib import Path
from typing import Any

import pandas as pd
from chainlit.auth import authenticate_user, reuseable_oauth
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from markdown_it import MarkdownIt

from knesset.ui import labs, users

PLOTLY_JS = "/pages/plotly.js"  # plotly's own copy, so charts need no CDN (home server, offline)
# the chat's light/dark choice (Chainlit keeps it in localStorage), else the system's
THEME = (
    "<script>try{const t=localStorage.getItem('vite-ui-theme');"
    "if(t==='dark'||t==='light')document.documentElement.dataset.theme=t}catch(e){}</script>"
)
PAGES = {"retrieval": "Retrieval lab", "data": "Data & loading",
         "semantic": "Semantic layer + tools", "hood": "Under the hood",
         "ner": "NER lab", "traces": "Trace explorer", "prompts": "Prompts",
         "about": "על המערכת"}  # fmt: skip
ENTITY_COLORS = {"person": "#2563eb", "org": "#059669", "place": "#d97706", "facility": "#7c3aed",
                 "event": "#db2777", "product": "#0891b2", "work": "#65a30d", "language": "#9333ea",
                 "misc": "#6b7280"}  # fmt: skip
COLORS = {"orchestrator": "#7c3aed", "analyst": "#0891b2", "researcher": "#059669",
          "summarizer": "#d97706", "writer": "#2563eb", "verifier": "#dc2626"}  # fmt: skip


def table(df: Any) -> str:
    df = pd.DataFrame(df)
    if df.empty:
        return '<p class="lead">(nothing yet)</p>'
    for col in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[col]):
            df[col] = df[col].dt.strftime("%Y-%m-%d %H:%M")
    df = df.astype(object).where(df.notna(), "")  # empty cells blank, not "None"
    return f'<div class="scroll">{df.to_html(index=False, escape=True, na_rep="", border=0)}</div>'


def section(title: str, inner: str) -> str:
    return f"<h2>{escape(title)}</h2>{inner}"


def layout(active: str, title: str, lead: str, body: str, rtl: bool = False) -> str:
    links = ['<a href="/">Ask</a>'] + [
        f'<a href="/pages/{key}" class="{"on" if key == active else ""}">{escape(name)}</a>'
        for key, name in PAGES.items()]  # fmt: skip
    head = (f'<meta charset="utf-8"><meta name="viewport" content="width=device-width, '
            f'initial-scale=1"><title>{escape(title)} · Knesset analyst</title>'
            f'<link rel="stylesheet" href="/public/pages.css">{THEME}')  # fmt: skip
    nav = "".join(links)
    inner = f'<h1>{escape(title)}</h1><p class="lead">{lead}</p>{body}'
    if rtl:  # the same layout as every page; only the Hebrew content reads right to left
        inner = f'<div dir="rtl" lang="he">{inner}</div>'
    return (f'<!doctype html><html lang="en"><head>{head}</head>'
            f"<body><nav>{nav}</nav><main>{inner}</main></body></html>")  # fmt: skip


LOADER = """<div id="content"><div class="loading"><span class="spinner"></span> Loading…</div>
</div>
<script>
fetch({src}, {{credentials: "same-origin"}})
  .then(r => r.text())
  .then(async html => {{
    const box = document.getElementById("content");
    box.innerHTML = html;
    // innerHTML does not run scripts (charts): run them in order, waiting for each library
    for (const old of [...box.querySelectorAll("script")]) {{
      const s = document.createElement("script");
      [...old.attributes].forEach(a => s.setAttribute(a.name, a.value));
      s.textContent = old.textContent;
      const loaded = s.src ? new Promise(ok => {{ s.onload = s.onerror = ok; }}) : null;
      old.replaceWith(s);
      if (loaded) await loaded;
    }}
    if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
  }})
  .catch(e => {{ document.getElementById("content").textContent = "Failed to load: " + e; }});
</script>"""


def render_retrieval(q: str) -> str:
    examples = ["יוקר המחיה", 'גיוס חרדים לצה"ל', "פסולת בניין והטמנה", "החטופים בעזה"]
    chips = "".join(f'<a href="?q={escape(e)}">{escape(e)}</a>' for e in examples)
    form = (f'<form><input type="text" name="q" value="{escape(q)}" dir="auto" '
            f'placeholder="Search the protocols…"><button>Search</button></form>'
            f'<div class="chips">{chips}</div>')  # fmt: skip
    if not q.strip():
        return form
    r = labs.retrieval(q)
    c, times = r["counts"], " · ".join(f"{k} {v} ms" for k, v in r["timings"].items())
    total = f"{sum(r['timings'].values())} ms"
    figures = [
        ("keyword candidates", c["keyword"]),
        ("vector candidates", c["vector"]),
        ("distinct after fusion", c["fused"]),
        ("total time", total),
    ]
    stats = "".join(f'<div class="card stat"><b>{v}</b><span>{k}</span></div>' for k, v in figures)
    parts = [form, f'<div class="grid">{stats}</div><p class="lead">{escape(times)}</p>']
    stages = [
        ("1 · Keyword ranking", "Full-text match with Hebrew prefixes stripped.", r["keyword"]),
        ("2 · Vector ranking", f"bge-m3 embeddings, nearest by cosine ({r['vector_path']}).",
         r["vector"]),
        ("3 · Fused", "Reciprocal rank fusion: each list adds 1 / (60 + rank).", r["fused"]),
    ]  # fmt: skip
    if r["reranked"] is not None:
        stages.append(("4 · Reranked", f"The cross-encoder scores the best {labs.s.RERANK_POOL} "
                                       "fused against the query: what the agent reads.",
                       r["reranked"]))  # fmt: skip
    for title, about, df in stages:
        parts.append(section(title, f'<p class="lead">{escape(about)}</p>'
                                    + table(df.dropna(axis=1, how="all"))))  # fmt: skip
    cards = []
    for w in r["windows"]:
        text = "".join(f'<p class="{"hit" if ch.mark == "hit" else "ctx"}" dir="auto">'
                       f"{escape(ch.text.strip()[:600])}</p>" for ch in w.chunks)  # fmt: skip
        cards.append(f'<div class="card"><b>{escape(str(w.date))} · {escape(w.doc_type)}</b> '
                     f'<a href="{escape(w.url)}">document</a>{text}</div>')  # fmt: skip
    parts.append(section("5 · The passages with the text around them", "".join(cards)))
    return "".join(parts)


def render_data() -> str:
    d = labs.data_overview_cached()
    fresh = d["freshness"].iloc[0].to_dict() if len(d["freshness"]) else {}
    stats = "".join(f'<div class="card stat"><b>{escape(str(v)[:16]) if pd.notna(v) else "—"}'
                    f"</b><span>{escape(k.replace('_', ' '))}</span></div>"
                    for k, v in fresh.items())  # fmt: skip
    chart = ""
    cov = d["coverage"]
    if len(cov):
        import plotly.express as px

        fig = px.bar(cov.assign(knesset=cov["knesset"].astype(str)), x="knesset",
                     y=["extracted", "pending", "failed", "skipped"], labels={"value": "documents"},
                     title="Documents per Knesset")  # fmt: skip
        fig.update_layout(
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font_color="#888",
            title=None,
        )  # sits on the light or dark page
        chart = fig.to_html(full_html=False, include_plotlyjs=PLOTLY_JS)  # served below
    return (runs_html() + section("Scope", scope_html())
            + f'<div class="grid">{stats}</div>' + section("Documents per Knesset", chart)
            + section("Coverage per Knesset", table(cov))
            + section("Source tables: last sync", table(d["sync"]))
            + section("Largest tables", table(d["tables"])))  # fmt: skip


def scope_html() -> str:
    sc = labs.scope()
    return f'<div class="card" dir="rtl">{escape(sc["text"])}</div>'


def runs_html() -> str:
    """The nightly runs, each opening to its steps, then every step run of the last 30 days."""
    h = labs.run_history()
    daily, steps = h["daily"], h["steps"]
    cards = []
    for _, r in daily.iterrows():
        end = r["finished_at"] if pd.notna(r["finished_at"]) else pd.Timestamp.now(tz="UTC")
        inside = steps[(steps["started_at"] >= r["started_at"]) & (steps["started_at"] <= end)]
        mark = "ok" if r["status"] == "ok" else "bad"
        failed = int((inside["status"] != "ok").sum()) if len(inside) else 0
        summary = (f'{r["started_at"]:%Y-%m-%d %H:%M} · <span class="{mark}">{escape(r["status"])}'
                   f"</span> · {r['minutes'] if pd.notna(r['minutes']) else '—'} min · "
                   f"{len(inside)} steps{f', {failed} not ok' if failed else ''}")  # fmt: skip
        detail = table(inside.drop(columns=["run_id"]).iloc[::-1])  # in the order they ran
        if pd.notna(r["error"]) and r["error"]:
            detail = f"<pre>{escape(r['error'])}</pre>" + detail
        cards.append(f'<details class="card"><summary>{summary}</summary>{detail}</details>')
    nightly = "".join(cards) or '<p class="lead">No nightly runs yet.</p>'
    return section("Nightly runs (knesset daily) — open one for its steps", nightly) + section(
        "All step runs, last 30 days", table(steps.head(80))
    )


def render_semantic(cmd: str) -> str:
    examples = ["bills_passed by=initiator knesset=25 limit=5", "committee_sessions by=committee "
                "knesset=25 limit=10", "compare_sessions by=official knesset=25",
                'resolve_entity name="ועדת הכספים"']  # fmt: skip
    chips = "".join(f'<a href="?cmd={escape(e)}">{escape(e)}</a>' for e in examples)
    form = (f'<form><input type="text" name="cmd" value="{escape(cmd)}" dir="auto" '
            f'placeholder="metric by=… key=value  or  tool key=value"><button>Run</button></form>'
            f'<div class="chips">{chips}</div>')  # fmt: skip
    out = [form]
    if cmd.strip():
        try:
            name, result = labs.run_command(cmd)
            sqls = "".join(f"<pre>{escape(e['ref'])}</pre>" for e in result.get("evidence", [])
                           if e.get("type") == "sql")  # fmt: skip
            rows = result.get("rows") or result.get("groups") or result.get("candidates")
            out.append(section(name, sqls + (table(rows) if isinstance(rows, list) else "")
                               + f"<details><summary>JSON</summary><pre>"
                                 f"{escape(labs.jsonable(result))}</pre></details>"))  # fmt: skip
        except Exception as e:  # noqa: BLE001 — shown on the page
            out.append(f'<p class="bad">{escape(type(e).__name__)}: {escape(str(e)[:400])}</p>')
    c = labs.semantic_catalog()
    out += [section("Metrics", table(c["metrics"])), section("Glossary", table(c["glossary"])),
            section("Routes", table(c["routes"]))]  # fmt: skip
    return "".join(out)


def render_hood(user_id: str | None, checker: list[dict] | None = None) -> str:
    h = labs.under_hood(user_id)
    out = [section("Models and effort per agent", table(h["models"]))]
    out.append(section("Checker demo", '<p class="lead">The verifier on three drafts of one SQL '
                       'fact: correct, a wrong number, an invented claim (~$0.003, counted in your '
                       'usage).</p><form method="post" action="/pages/hood/checker">'
                       "<button>Run the checker</button></form>"
                       + (table(checker) if checker else "")))  # fmt: skip
    if len(h["memory"]):
        out.append(section("Your remembered entities", table(h["memory"])))
    out.append(section("agents.yaml", f"<pre>{escape(h['agents_yaml'])}</pre>"))
    if h["eval"]:
        md = MarkdownIt("commonmark").enable("table").render(h["eval"][1])
        out.append(section(f"Latest eval: {h['eval'][0]}", f'<div class="md scroll">{md}</div>'))
    return "".join(out)


def highlight(text: str, spans: list[tuple[int, int, str, float]]) -> str:
    """The text with each entity marked in its type's colour (score on hover)."""
    out, last = [], 0
    for start, end, kind, score in sorted(spans):
        if start < last:
            continue  # overlapping spans: keep the first
        color = ENTITY_COLORS.get(kind, "#6b7280")
        out += [escape(text[last:start]),
                f'<mark style="background:{color}33;border-bottom:2px solid {color};color:inherit"'
                f' title="{kind} · {score:.2f}">{escape(text[start:end])}</mark>']  # fmt: skip
        last = end
    out.append(escape(text[last:]))
    return "".join(out).replace("\n", "<br>")


def render_ner(text: str, random: bool) -> str:
    form = ('<form method="get" style="flex-direction:column"><textarea name="text" rows="5" '
            'dir="auto" style="width:100%;padding:10px;border-radius:10px;border:1px solid '
            f'var(--line);background:var(--bg);color:var(--fg);font-size:15px">{escape(text)}'
            '</textarea><div style="display:flex;gap:8px"><button>Find entities</button>'
            '<a href="?random=1" class="chips" style="align-self:center">a random protocol '
            "passage</a></div></form>")  # fmt: skip
    if not text.strip() and not random:
        return form
    r = labs.ner_demo(text)
    legend = " ".join(f'<span class="tool" style="border-color:{c}">{k}</span>'
                      for k, c in ENTITY_COLORS.items())  # fmt: skip
    return (form + f'<p class="lead">From {escape(str(r["source"]))} · {legend}</p>'
            f'<div class="card" dir="auto" style="line-height:2">{highlight(r["text"], r["spans"])}'
            "</div>" + section("Entities (people and parties linked to the database when "
                               "unambiguous)", table(r["entities"])))  # fmt: skip


def render_traces(trace_id: str) -> str:
    import httpx

    from knesset.config import settings
    from knesset.tracing import trace_link

    try:
        return trace_page(trace_id, trace_link)
    except httpx.HTTPError as e:
        return (
            f'<p class="bad">Phoenix is not reachable at {escape(settings().phoenix_url)} '
            f"({escape(type(e).__name__)}). Start it with <code>make up</code>.</p>"
        )


def trace_page(trace_id: str, trace_link: Any) -> str:
    if trace_id:
        spans = labs.trace_spans(trace_id)
        head = (f'<p><a href="/pages/traces">← all questions</a> · '
                f'<a href="{escape(trace_link(trace_id))}">open in Phoenix</a></p>')  # fmt: skip
        if spans.empty:
            return head + '<p class="lead">No spans for this trace (yet).</p>'
        return head + section(f"{len(spans)} steps", table(spans))
    t = labs.traces()
    if t.empty:
        return '<p class="lead">No questions in Phoenix yet.</p>'
    rows = "".join(
        "<tr>" + f'<td><a href="?trace={escape(str(r["trace"]))}">{escape(r["time"])}</a></td>'
        + "".join(f"<td>{escape(str(r[c]))}</td>" for c in t.columns if c not in ("trace", "time"))
        + "</tr>" for _, r in t.iterrows())  # fmt: skip
    head = "".join(f"<th>{escape(c)}</th>" for c in t.columns if c != "trace")
    return (f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody>'
            "</table></div>")  # fmt: skip


def render_prompts() -> str:
    cards = []
    for p in labs.prompts():
        model = p["model"] if isinstance(p["model"], dict) else {"model": p["model"]}
        tools = "".join(f"<tr><td><code>{escape(n)}</code></td><td>{escape(d)}</td></tr>"
                        for n, d in p["tools"])  # fmt: skip
        parts = "".join(f'<details><summary>{escape(t)}</summary><pre dir="auto">'
                        f"{escape(x)}</pre></details>" for t, x in p["parts"])  # fmt: skip
        cards.append(
            f'<div class="card" id="{escape(p["name"])}"><h2 style="margin-top:0">'
            f"{escape(p['title'])}</h2>"
            f'<p class="lead">{escape(model.get("model", ""))} · effort '
            f'{escape(model.get("effort", "") or "—")} · system prompt ≈ {p["tokens"]:,} tokens '
            f'({p["chars"]:,} characters)</p>'
            f'<details><summary><b>The full system prompt, as sent</b></summary>'
            f'<pre dir="auto">{escape(p["full"])}</pre></details>{parts}'
            + (f"<h3>Tools</h3><table>{tools}</table>" if tools else "") + "</div>")  # fmt: skip
    return "".join(cards)


def agent_card(b: dict) -> str:
    color = COLORS.get(b["id"], "#6b7280")
    tools = "".join(f'<span class="tool" title="{escape(t["about"])}">{escape(t["name"])}</span>'
                    for t in b["tools"])  # fmt: skip
    meta = " · ".join(x for x in (b["model"], b["effort"], b["mode"] if b["mode"] != "local"
                                  else "") if x)  # fmt: skip
    return (f'<div class="agent" style="border-color:{color};background:{color}14">'
            f'<div style="display:flex;justify-content:space-between;gap:8px">'
            f'<b style="color:{color}">{escape(b["name"])}</b><span class="meta">{escape(meta)}'
            f'</span></div><div>{escape(b["role"])}</div><div>{tools}</div></div>')  # fmt: skip


def render_about() -> str:
    m = labs.agent_map()
    arrow = '<div class="arrow">↓ {}</div>'.format
    diagram = (agent_card(m["orchestrator"]) + arrow("משימות — במקביל כשאפשר")
               + '<div class="grid">' + "".join(agent_card(b) for b in m["specialists"]) + "</div>"
               + arrow("ממצאים, כל אחד עם המקור שלו") + agent_card(m["writer"]) + arrow("טיוטה")
               + agent_card(m["verifier"])
               + arrow("תשובה עם מקורות — או תיקון של מה שלא נמצא במקור")
               + '<p class="lead">מעבר עם העכבר על כלי מציג מה הוא עושה.</p>')  # fmt: skip
    about = MarkdownIt("commonmark").enable("table").render(labs.ABOUT.read_text(encoding="utf-8"))
    about = about.split("</h1>", 1)[-1]  # the page has its own title
    return (section("היקף הנתונים", scope_html()) + section("הסוכנים והכלים שלהם", diagram)
            + section("הכלים — מי משתמש בכל כלי ומה הוא עושה", table(labs.tools_he()))
            + f'<div class="md">{about}</div>')  # fmt: skip


LEADS = {
    "retrieval": "A search through the protocols, stage by stage: what each ranking finds, how "
                 "fusion and reranking reorder it, and the passages an agent reads.",
    "data": "OData (the Knesset API) → raw → dbt marts; Word protocols → text → chunks → "
            "embeddings, structure and entities; refreshed nightly.",
    "semantic": "What question words mean in the data, the governed metrics, and the tools — run "
                "one and see its SQL.",
    "hood": "A Sonnet orchestrator plans; Haiku specialists work in parallel (locally or over "
            "A2A); a Haiku writer drafts; a checker verifies every claim against its source.",
    "ner": "Named entities in Hebrew text with DictaBERT-NER (local, free): people, "
           "organizations, places — and which names match an MK or a party.",
    "traces": "Recent questions from Phoenix: path, verdict, cost and time; open one to see "
              "every step — agents, tools and model calls — with its duration.",
    "prompts": "Each agent's system prompt exactly as sent — shared rules + its own prompt + its "
               "part of the semantic layer — and the tools it gets.",
    "about": "הסוכנים, הכלים והנתונים — ואיך נבנית תשובה.",
}  # fmt: skip


async def current_user(request: Request) -> Any:
    """The logged-in user from the chat's cookie, or None."""
    token = await reuseable_oauth(request)
    if not token:
        return None
    try:
        return await authenticate_user(token)
    except HTTPException:
        return None


def register(app: FastAPI) -> None:
    """Add the pages to Chainlit's server, ahead of its catch-all page route."""

    async def body(request: Request, key: str) -> Any:
        """A page's content, loaded by the page after its loading indicator shows."""
        user = await current_user(request)
        if not user:
            raise HTTPException(401)
        if key not in PAGES:
            raise HTTPException(404)
        user_id = f"ui-{user.metadata.get('user_id')}"
        q = request.query_params.get
        renders = {"retrieval": lambda: render_retrieval(q("q", "")), "data": render_data,
                   "semantic": lambda: render_semantic(q("cmd", "")),
                   "hood": lambda: render_hood(user_id), "about": render_about,
                   "ner": lambda: render_ner(q("text", ""), q("random") == "1"),
                   "traces": lambda: render_traces(q("trace", "")),
                   "prompts": render_prompts}  # fmt: skip
        try:
            html = await asyncio.to_thread(renders[key])
        except Exception as e:  # noqa: BLE001 — a demo page says what failed
            html = f'<p class="bad">{escape(type(e).__name__)}: {escape(str(e)[:400])}</p>'
        return HTMLResponse(html)

    async def show(request: Request, key: str) -> Any:
        """The page at once, with a loading indicator; its content follows (`body`)."""
        if not await current_user(request):
            return RedirectResponse("/login")
        if key not in PAGES:
            raise HTTPException(404)
        src = f"/pages/{key}/body" + (f"?{request.url.query}" if request.url.query else "")
        loader = LOADER.format(src=json.dumps(src))
        return HTMLResponse(layout(key, PAGES[key], LEADS[key], loader, rtl=key == "about"))

    async def scope_json(request: Request) -> Any:
        if not await current_user(request):
            raise HTTPException(401)
        return JSONResponse({"text": (await asyncio.to_thread(labs.scope))["text"]})

    async def checker(request: Request) -> Any:
        user = await current_user(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        uid = user.metadata.get("user_id")
        if why := await asyncio.to_thread(users.blocked, uid):
            body = f'<p class="bad">{escape(why)}</p>'
        else:
            rows, cost = await asyncio.to_thread(run_checker)
            await asyncio.to_thread(users.record, uid, {"cost_usd": cost})
            body = await asyncio.to_thread(render_hood, f"ui-{uid}", rows)
        return HTMLResponse(layout("hood", PAGES["hood"], LEADS["hood"], body))

    async def plotly_js() -> FileResponse:
        import plotly

        path = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
        return FileResponse(path, media_type="text/javascript",
                            headers={"Cache-Control": "public, max-age=86400"})  # fmt: skip

    app.add_api_route(PLOTLY_JS, plotly_js, methods=["GET"])
    app.add_api_route("/pages/scope.json", scope_json, methods=["GET"])
    app.add_api_route("/pages/{key}/body", body, methods=["GET"])
    app.add_api_route("/pages/{key}", show, methods=["GET"])
    app.add_api_route("/pages/hood/checker", checker, methods=["POST"])
    for _ in range(5):  # all five ahead of Chainlit's catch-all
        app.router.routes.insert(0, app.router.routes.pop())


def run_checker() -> tuple[list[dict], float]:
    """The verifier on three drafts of one SQL fact; rows for the table, and the cost."""
    from knesset.agents import specialist
    from knesset.agents.contracts import AgentTask
    from knesset.agents.llm import Budget
    from knesset.agents.models import chat_model

    sql, drafts = labs.checker_drafts()
    rows, cost = [], 0.0
    for name, draft, expected in drafts:
        task = AgentTask(task_id=name.replace(" ", "-"), agent="verifier",
                         instruction="Check this draft answer against its sources.",
                         context=f"Question: How many bills passed in Knesset 25?\n\nDraft:\n"
                                 f"{draft}\n\nSources:\n[1] sql {sql}")  # fmt: skip
        r = specialist.run(task, Budget.from_settings(), chat_model)
        v = r.verdict or {}
        cost += r.usage.cost_usd
        rows.append({"draft": name, "text": draft, "expected": expected, "verdict": v.get("status"),
                     "issues": "; ".join(i["problem"] for i in v.get("issues", []))})  # fmt: skip
    return rows, cost
