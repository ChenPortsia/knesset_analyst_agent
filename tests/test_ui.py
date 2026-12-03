"""Phase 9 UI: users and limits, feedback, the user CLI, what an answer shows (sources with
neighbors, tables, charts, steps), the sidebar filters, and separate histories per user in
Chainlit's data layer on our schema."""

import asyncio

import pytest
from chainlit.types import Pagination, ThreadFilter
from chainlit.user import User
from test_search import chunks, encode  # noqa: F401
from test_tools import data  # noqa: F401
from typer.testing import CliRunner

from knesset.cli import app as cli
from knesset.config import settings
from knesset.db import connect
from knesset.ui import render, users


def test_login_limits_and_usage(db, monkeypatch):
    monkeypatch.setenv("UI_DAILY_QUESTIONS", "2")
    settings.cache_clear()
    uid = users.add("Dana@Example.com", "Dana", "s3cret")
    with connect("ui_app") as conn:
        stored = conn.execute("select password_hash from app.users").fetchone()[0]
    assert stored.startswith("$argon2") and "s3cret" not in stored
    assert users.login("dana@example.com", "s3cret")["user_id"] == uid
    assert users.login("dana@example.com", "wrong") is None
    assert "password_hash" not in users.login("dana@example.com", "s3cret")

    assert users.blocked(uid) is None
    users.record(uid, {"cost_usd": 0.02, "tokens_in": 100, "tokens_out": 10})
    users.record(uid, {"cost_usd": 0.03})
    assert "daily limit" in users.blocked(uid)  # 2 questions today
    users.update("dana@example.com", daily_question_limit=10, monthly_budget_usd=0.05)
    assert "budget" in users.blocked(uid)  # $0.05 spent this month
    users.update("dana@example.com", monthly_budget_usd=5)
    assert users.blocked(uid) is None
    row = users.usage_report()[0]
    assert (row["questions"], float(row["cost_usd"])) == (2, 0.05)

    users.update("dana@example.com", active=False)
    assert users.login("dana@example.com", "s3cret") is None
    assert not users.update("nobody@example.com", active=False)
    with pytest.raises(ValueError):
        users.update("dana@example.com", password_hash="x")


def test_monthly_alert_warns_once(db, monkeypatch):
    monkeypatch.setenv("UI_ALERT_MONTHLY_USD", "0.05")
    settings.cache_clear()
    from knesset import alert

    sent = []
    monkeypatch.setattr(alert, "send", lambda subject, body: sent.append(subject) or [])
    uid = users.add("a@x.com", "A", "pw")
    for _ in range(3):
        users.record(uid, {"cost_usd": 0.03})
    assert sent == ["knesset UI: monthly cost alert"]  # once, when the total passes $0.05


def test_feedback_keeps_the_trace_and_the_last_rating(db):
    uid = users.add("a@x.com", "A", "pw")
    users.feedback(uid, "thread1", "msg1", "trace1", -1, "wrong number")
    users.feedback(uid, "thread1", "msg1", "trace1", 1, "")
    [row] = users.feedback_report()
    assert (row["rating"], row["comment"], row["trace_id"]) == (1, None, "trace1")
    assert users.usage_report()[0]["feedback"] == 1


def test_user_cli(db):
    run = CliRunner().invoke
    out = run(cli, ["user", "add", "b@x.com", "--name", "B", "--role", "admin"], input="pw\npw\n")
    assert out.exit_code == 0 and "admin" in out.output, out.output
    assert users.login("b@x.com", "pw")["role"] == "admin"
    assert run(cli, ["user", "set-limit", "b@x.com", "--daily", "3"]).exit_code == 0
    assert "3/day" in run(cli, ["user", "list"]).output
    assert run(cli, ["user", "disable", "b@x.com"]).exit_code == 0
    assert users.login("b@x.com", "pw") is None
    assert run(cli, ["user", "disable", "nobody@x.com"]).exit_code == 1
    assert run(cli, ["user", "set-limit", "b@x.com"]).exit_code == 2


def test_a_cited_chunk_shows_with_its_neighbors(data):  # noqa: F811
    with connect() as conn:
        cid = conn.execute("select chunk_id from text.chunks where text like 'אני מבקש%'"
                           ).fetchone()[0]  # fmt: skip
    panel = render.source_panel({"n": 1, "type": "chunk", "ref": str(cid)})
    assert panel.startswith("#### [1]")
    assert "**אני מבקש להעביר כסף לבתי הספר.**" in panel  # the hit
    assert "*בוקר טוב, נפתח את הדיון.*" in panel  # its neighbors
    assert "ועדת הכספים" in panel and "Knesset 25" in panel and "fs.knesset.gov.il" in panel
    assert render.source_panel({"n": 2, "type": "sql", "ref": "select 1"}) == (
        "#### [2]\n\n```sql\nselect 1\n```"
    )


def test_tables_charts_and_steps(monkeypatch):
    sql = "select committee, count(*) from x group by 1"
    results = [{"artifacts": [
        {"tool": "sql_query", "error": False,
         "output": {"columns": ["committee", "n"], "rows": [["כספים", 3]],
                    "evidence": [{"type": "sql", "ref": sql}]}},
        {"tool": "metric", "error": False,  # not cited: not shown
         "output": {"rows": [{"a": 1}], "evidence": [{"type": "sql", "ref": "other"}]}},
        {"tool": "make_chart", "error": False, "output": {"chart": {"data": [{"type": "bar"}]}}},
    ]}]  # fmt: skip
    [(title, df)] = render.frames(results, [{"n": 2, "type": "sql", "ref": sql}])
    assert title == "Table [2] (sql_query)" and df.to_dict("records") == [{"committee": "כספים",
                                                                            "n": 3}]  # fmt: skip
    assert render.charts(results) == [{"data": [{"type": "bar"}]}]

    monkeypatch.setenv("AGENT_RESEARCHER_MODE", "a2a")
    settings.cache_clear()
    plan = {"plan": [{"id": "t1", "agent": "researcher", "instruction": "find"},
                     {"id": "t2", "agent": "summarizer", "instruction": "sum"}]}  # fmt: skip
    assert render.step_lines("plan", plan) == ("t1 → researcher (a2a): find\n"
                                               "t2 → summarizer (local): sum")  # fmt: skip
    assert render.step_lines("verify", {"verdict": {"status": "pass"}}) == "verdict: pass"
    assert render.step_lines("draft", {}) is None


def test_an_answer_gets_side_panels_a_table_its_csv_and_a_chart(data):  # noqa: F811
    from chainlit.context import init_http_context

    from knesset.ui.app import elements

    with connect() as conn:
        cid = conn.execute("select chunk_id from text.chunks where text like 'אני מבקש%'"
                           ).fetchone()[0]  # fmt: skip
    sql = "select 1 as n"
    done = {"sources": [{"n": 1, "type": "chunk", "ref": str(cid)},
                        {"n": 2, "type": "sql", "ref": sql}],
            "results": [{"artifacts": [
                {"tool": "sql_query", "error": False, "output": {
                    "columns": ["n"], "rows": [[1]], "evidence": [{"type": "sql", "ref": sql}]}},
                {"tool": "make_chart", "error": False, "output": {"chart": {
                    "data": [{"type": "bar", "x": ["a"], "y": [1]}]}}}]}]}  # fmt: skip

    async def build() -> list:  # as in the app: a Chainlit context, built in a worker thread
        init_http_context()
        return await asyncio.to_thread(elements, done)

    els = asyncio.run(build())
    kinds = [(type(e).__name__, e.name) for e in els]
    assert kinds == [("Text", "[1]"), ("Text", "[2]"), ("Dataframe", "Table [2] (sql_query)"),
                     ("File", "Table [2] (sql_query).csv"), ("Plotly", "chart 1")]  # fmt: skip
    assert "**אני מבקש" in els[0].content and "```sql" in els[1].content
    assert els[3].content == b"n\n1\n"


def test_sidebar_filters():
    from knesset.ui.app import ALL, filters

    names = {ALL: ALL, "ועדת הכספים (K25)": "7"}
    chosen = {"knesset": "25", "committee": "ועדת הכספים (K25)", "date_from": " 2025-01-01 ",
              "date_to": "", "doc_type": "committee protocols"}  # fmt: skip
    assert filters(chosen, names) == {"knessets": [25], "committee_ids": [7],
                                      "date_from": "2025-01-01",
                                      "doc_types": ["committee_session"]}  # fmt: skip
    assert filters({"knesset": ALL, "committee": ALL, "doc_type": ALL}, names) == {}


def test_each_user_sees_only_their_threads(db):
    """Chainlit's own data layer on our app schema: two users, separate histories."""
    from chainlit.data.chainlit_data_layer import ChainlitDataLayer

    async def go() -> tuple[list, list]:
        layer = ChainlitDataLayer(f"{settings().dsn('ui_app')}?search_path=app")
        create_step = ChainlitDataLayer.create_step.__wrapped__  # outside a websocket session
        a = await layer.create_user(User(identifier="a@x.com"))
        b = await layer.create_user(User(identifier="b@x.com"))
        for user, thread in ((a, "ta"), (b, "tb")):
            await layer.update_thread(thread, name=f"question of {user.identifier}",
                                      user_id=user.id)  # fmt: skip
            await create_step(layer, {"id": f"s-{thread}", "threadId": thread, "type":
                                     "assistant_message", "output": "573 [1]",
                                     "metadata": {"trace_id": "abc"}})  # fmt: skip
        mine = await layer.list_threads(Pagination(first=10), ThreadFilter(userId=a.id))
        theirs = await layer.list_threads(Pagination(first=10), ThreadFilter(userId=b.id))
        # feedback is given on the on_message run step; the answer under it has the trace
        await create_step(layer, {"id": "run-ta", "threadId": "ta", "type": "run"})
        await create_step(
            layer,
            {
                "id": "msg-ta",
                "threadId": "ta",
                "parentId": "run-ta",
                "type": "assistant_message",
                "metadata": {"trace_id": "t9"},
            },
        )
        await layer.close()
        return mine.data, theirs.data

    mine, theirs = asyncio.run(go())
    assert [t["id"] for t in mine] == ["ta"] and [t["id"] for t in theirs] == ["tb"]
    assert users.trace_of("run-ta") == "t9" and users.trace_of("s-ta") == "abc"
    assert users.trace_of("nothing") is None


def test_element_files_are_kept_and_served_only_to_the_owner(db, monkeypatch):
    from fastapi import HTTPException

    from knesset.ui import app, files

    store = files.PostgresStorage()
    key = "threads/t1/files/e1"
    saved = asyncio.run(store.upload_file(key, "#### [1]\n\nשלום", "text/plain"))
    assert saved["url"] == "/files/threads/t1/files/e1"
    assert files.read(key) == ("#### [1]\n\nשלום".encode(), "text/plain")
    assert files.thread_of(key) == "t1" and files.thread_of("files/e1") is None

    class Layer:
        async def get_thread_author(self, thread_id):
            if thread_id != "t1":
                raise ValueError("no thread")
            return "dana@example.com"

    monkeypatch.setattr(app, "get_data_layer", lambda: Layer())
    owner, other = User(identifier="dana@example.com"), User(identifier="eve@example.com")
    response = asyncio.run(app.serve_file(key, owner))
    assert response.body == "#### [1]\n\nשלום".encode() and response.media_type == "text/plain"
    for bad_key, user in ((key, other), ("files/e1", owner), ("threads/t9/files/e1", owner),
                          (key, None)):  # fmt: skip
        with pytest.raises(HTTPException):
            asyncio.run(app.serve_file(bad_key, user))
    asyncio.run(store.delete_file(key))
    assert files.read(key) is None


def test_a_declined_question_shows_why():
    flow = render.Flow()
    assert flow.apply("plan", {"declined": "off_topic", "plan": []})
    assert flow.get("plan")["detail"] == "declined: outside the Knesset and its data"
    assert flow.get("draft")["status"] == flow.get("verify")["status"] == "skipped"
    assert render.step_lines("plan", {"declined": "opinion"}) == (
        "declined: asks for a political opinion or voting advice"
    )
