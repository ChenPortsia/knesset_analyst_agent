"""The UI's pages (/pages/…): each renders its sections from the data, carries the shared nav,
and needs the chat's login; the routes sit ahead of Chainlit's catch-all page."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_search import chunks, encode  # noqa: F401
from test_semantic import marts  # noqa: F401
from test_tools import data  # noqa: F401

from knesset import search
from knesset.ui import pages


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
    assert "Coverage per Knesset" in pages.render_data()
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
    assert client.get("/pages/plotly.js").headers["content-type"].startswith("text/javascript")
