"""The UI's pages (/pages/…): each renders its sections from the data, carries the shared nav,
and needs the chat's login; the routes sit ahead of Chainlit's catch-all page."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_search import chunks, encode  # noqa: F401
from test_semantic import marts  # noqa: F401
from test_tools import data  # noqa: F401

from knesset import search
from knesset.ui import pages


def test_the_loader_fetches_the_body_with_the_query():
    html = pages.LOADER.format(src=json.dumps("/pages/retrieval/body?q=x"))
    assert 'fetch("/pages/retrieval/body?q=x"' in html and "Loading…" in html


def test_layout_marks_the_page_and_links_all_of_them():
    html = pages.layout("data", "Data & loading", "lead", "<p>body</p>")
    assert html.count("<a href=") == len(pages.PAGES) + 1  # + the chat
    assert 'href="/pages/data" class="on"' in html and "/public/pages.css" in html
    assert 'dir="rtl"' in pages.layout("about", "על המערכת", "", "", rtl=True)


def test_retrieval_page(data, monkeypatch):  # noqa: F811
    monkeypatch.setattr(search, "default_reranker", lambda: lambda q, t: [len(x) for x in t])
    assert "<form" in pages.render_retrieval(
        ""
    ) and "Keyword ranking" not in pages.render_retrieval("")
    html = pages.render_retrieval("הרכבת לירושלים")
    for part in ("1 · Keyword ranking", "2 · Vector ranking", "3 · Fused", "4 · Reranked",
                 "5 · The passages", 'class="hit"', "fs.knesset.gov.il"):  # fmt: skip
        assert part in html, part


def test_data_semantic_and_about_pages(marts):  # noqa: F811
    data_html = pages.render_data()
    assert "Coverage per Knesset" in data_html and "Nightly runs" in data_html
    assert "היקף הנתונים" in data_html
    html = pages.render_semantic("bills_passed by=initiator knesset=25 limit=5")
    assert "metric bills_passed" in html and "<pre>select" in html and "דוד ביטן" in html
    assert 'class="bad"' in pages.render_semantic("nothing")  # an error, shown on the page
    about = pages.render_about()
    assert "אנליסט" in about and "search_text" in about and "<h2>הנתונים</h2>" in about


def test_hood_page(db):
    html = pages.render_hood("ui-1", checker=[{"draft": "correct", "verdict": "pass"}])
    assert "Models and effort per agent" in html and "/pages/hood/checker" in html
    assert "<td>pass</td>" in html


def test_pages_need_the_login_and_come_before_the_catch_all():
    app = FastAPI()

    @app.get("/{full_path:path}")
    def catch_all(full_path: str) -> dict:
        return {"page": "chat"}

    pages.register(app)
    client = TestClient(app)
    response = client.get("/pages/data", follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == "/login"
    assert client.post("/pages/hood/checker", follow_redirects=False).status_code == 303
    assert client.get("/anything").json() == {"page": "chat"}
    assert client.get("/pages/data/body").status_code == 401  # the content needs the login too
    assert client.get("/pages/scope.json").status_code == 401
    assert client.get("/pages/plotly.js").headers["content-type"].startswith("text/javascript")


def test_prompts_page_shows_each_agent_with_its_tools():
    html = pages.render_prompts()
    for part in ("Orchestrator (plan)", "Analyst", "Writer (draft and revise)", "Verifier",
                 "common.md — shared rules", "The full system prompt, as sent",
                 "<code>agenda_breakdown</code>", "<code>rerun_sql</code>"):  # fmt: skip
        assert part in html, part


def test_trace_explorer(monkeypatch):
    import pandas as pd

    from knesset.ui import labs

    monkeypatch.setattr(labs, "traces", lambda n=30: pd.DataFrame([{
        "trace": "abc123", "time": "2026-11-30 10:00", "user": "ui-1", "question": "כמה?",
        "path": "plan → finish", "verdict": "pass", "cost": 0.01, "steps": 3, "seconds": 9.5,
        "cost by step": "plan 0.005"}]))  # fmt: skip
    listing = pages.render_traces("")
    assert 'href="?trace=abc123"' in listing and "<td>כמה?</td>" in listing
    monkeypatch.setattr(labs, "trace_spans", lambda t: pd.DataFrame([
        {"span": "question", "kind": "CHAIN", "start ms": 0, "ms": 9500},
        {"span": "· agent.analyst", "kind": "AGENT", "start ms": 100, "ms": 3000}]))  # fmt: skip
    detail = pages.render_traces("abc123")
    assert "2 steps" in detail and "· agent.analyst" in detail and "open in Phoenix" in detail
    monkeypatch.setattr(labs, "traces", lambda n=30: pd.DataFrame())
    assert "No questions" in pages.render_traces("")
    import httpx

    def down(n=30):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(labs, "traces", down)
    assert "Phoenix is not reachable" in pages.render_traces("")


def test_ner_lab(db):
    from test_ner import PEOPLE

    from knesset.db import connect
    from knesset.ui import labs

    with connect() as conn:  # the people and factions the linker matches names against
        conn.execute("""create table marts.dim_person (person_id bigint, full_name text,
                            name_variants text[], first_name text, last_name text)""")
        conn.execute(PEOPLE)
        conn.execute("""create table marts.fct_person_position as
            select p::bigint person_id, 10::bigint faction_id, 'הליכוד'::text faction_name,
                   '2022-11-15'::timestamp start_date, null::timestamp finish_date
            from generate_series(1, 6) p""")
    text = "בנימין נתניהו דיבר עם נציגי הליכוד בירושלים."
    found = [{"entity_group": "PER", "score": 0.99, "start": 0, "end": 13},
             {"entity_group": "ORG", "score": 0.95, "start": 28, "end": 34},
             {"entity_group": "GPE", "score": 0.97, "start": 35, "end": 44},
             {"entity_group": "TIMEX", "score": 0.9, "start": 14, "end": 18}]  # fmt: skip
    labs._ner.clear()
    r = labs.ner_demo(text, tagger=lambda texts: [found])
    assert [s[2] for s in r["spans"]] == ["person", "org", "place"]  # dates are skipped
    linked = dict(zip(r["entities"]["surface"], r["entities"]["linked to"], strict=True))
    assert linked["בנימין נתניהו"] == "dim_person" and linked["הליכוד"] == "dim_faction"
    html = pages.highlight(text, r["spans"])
    assert html.count("<mark") == 3 and 'title="person · 0.99"' in html
    labs._ner.clear()
