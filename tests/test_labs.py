"""The data behind the UI's pages: retrieval stage by stage, the data overview, the semantic
layer and tools, under the hood; the live flow diagram and the sub-agent conversations."""

import pytest
from test_search import chunks, encode  # noqa: F401
from test_semantic import marts  # noqa: F401
from test_tools import data  # noqa: F401

from knesset.ui import labs, render


def test_retrieval_shows_every_stage(data):  # noqa: F811
    rerank = lambda q, texts: [len(t) for t in texts]  # noqa: E731  (longest first)
    r = labs.retrieval("הרכבת לירושלים", k=2, encode=encode, reranker=rerank)
    assert r["counts"]["keyword"] >= 1 and r["counts"]["vector"] >= 1
    assert list(r["keyword"].columns) == ["rank", "chunk", "score", "speaker", "date", "text"]
    assert r["fused"]["score"].is_monotonic_decreasing and len(r["reranked"]) == 2
    assert r["windows"] and set(r["timings"]) == {"encode", "vector", "keyword", "rerank",
                                                  "expand"}  # fmt: skip
    keywords_only = labs.retrieval("הרכבת", encode=False, reranker=False)
    assert keywords_only["vector_path"] == "none" and keywords_only["reranked"] is None


def test_data_overview(marts, monkeypatch):  # noqa: F811
    d = labs.data_overview()
    assert set(d) == {"tables", "coverage", "sync", "runs", "freshness"}
    assert d["coverage"].iloc[0]["chunks"] >= 1 and len(d["tables"]) > 0  # counted live
    from knesset.db import connect

    with connect() as conn:  # once dbt built it, the page reads the small table
        conn.execute("""create table marts.text_coverage as select 25 knesset_num, 9 documents,
                        9 extracted, 0 pending, 0 failed, 0 skipped, 99 chunks, 98 embedded,
                        now() counted_at""")  # fmt: skip
    row = labs.coverage().iloc[0]
    assert (row["knesset"], row["chunks"], row["embedded"]) == (25, 99, 98)
    calls = []
    monkeypatch.setattr(labs, "data_overview", lambda: calls.append(1) or {"x": 1})
    labs._overview.update(value=None, at=0.0)
    assert labs.data_overview_cached() == labs.data_overview_cached() == {"x": 1}
    assert len(calls) == 1  # computed once, then served from the cache
    labs._overview.update(value=None, at=0.0)  # leave no fake value for other tests


def test_semantic_catalog_and_commands(marts):  # noqa: F811
    c = labs.semantic_catalog()
    assert "bills_passed" in set(c["metrics"]["metric"]) and len(c["glossary"]) > 5
    name, result = labs.run_command("bills_passed by=initiator knesset=25 limit=5")
    assert name == "metric bills_passed" and result["rows"][0]["initiator"] == "דוד ביטן"
    name, result = labs.run_command("compare_sessions by=official committee=7")
    assert name == "compare_sessions" and result["groups"]
    for bad in ("", "nothing", "bills_passed initiator"):
        with pytest.raises(ValueError):
            labs.run_command(bad)


def test_a_tool_by_name(data):  # noqa: F811
    _, result = labs.run_command('resolve_entity name="ועדת הכספים"')
    assert result["candidates"][0]["type"] == "committee"


def test_under_hood_without_memory_yet(db):
    h = labs.under_hood("ui-1")
    assert {"orchestrator", "analyst", "writer"} <= set(h["models"]["agent"])
    assert h["memory"].empty and "orchestrator" in h["agents_yaml"]


def test_flow_follows_the_stream():
    flow = render.Flow()
    plan = [{"id": "t1", "agent": "analyst", "instruction": "count"},
            {"id": "t2", "agent": "researcher", "instruction": "search"}]  # fmt: skip
    steps = [("plan", {"plan": plan}), ("tool", {"name": "x"}),
             ("event", {"task": "t1", "status": "started"}),
             ("event", {"task": "t1", "status": "done", "findings": 2, "error": None,
                        "cost_usd": 0.01}),
             ("event", {"task": "t2", "status": "done", "findings": 0, "error": "a2a: down",
                        "cost_usd": 0}),
             ("draft", {}), ("verify", {"verdict": {"status": "fail"}}), ("revise", {}),
             ("finish", {})]  # fmt: skip
    changed = [flow.apply(node, update) for node, update in steps]
    assert changed[1] is False  # a tool call does not change the diagram
    status = {n["id"]: n["status"] for n in flow.nodes}
    assert [n["id"] for n in flow.nodes] == ["plan", "t1", "t2", "draft", "verify", "revise",
                                             "finish"]  # fmt: skip
    assert status == {"plan": "done", "t1": "done", "t2": "failed", "draft": "done",
                      "verify": "failed", "revise": "done", "finish": "done"}  # fmt: skip
    assert flow.get("t1")["detail"] == "2 findings · $0.010" and flow.props()["nodes"]


def test_conversations_show_each_sub_agent():
    done = {
        "results": [
            {
                "task_id": "t1",
                "agent": "analyst",
                "usage": {"cost_usd": 0.002},
                "artifacts": [
                    {"tool": "metric", "input": {"name": "bills"}, "output": {"rows": [{"n": 3}]}}
                ],
                "findings": [{"claim": "3 bills", "confidence": "high", "evidence": [{}]}],
            }
        ],
        "verdict": {"status": "fail", "issues": [{"kind": "unsupported", "problem": "x"}]},
    }
    out = render.conversations(
        done,
        [{"id": "t1", "instruction": "count bills"}],
        [{"answer": "a", "caveats": ""}, {"answer": "b", "caveats": ""}],
    )
    titles = [t for t, _, _ in out]
    assert titles == ["t1 · analyst · $0.002", "checker", "first draft", "revised draft"]
    assert out[0][1] == "count bills" and "**metric**" in out[0][2] and "3 bills" in out[0][2]
    assert "[unsupported] x" in out[1][2]


def test_the_agent_map_comes_from_the_code_and_every_tool_has_hebrew():
    from knesset.tools.lc import AGENT_TOOLS

    m = labs.agent_map()
    shown = [m["orchestrator"], *m["specialists"], m["writer"], m["verifier"]]
    for box in shown:
        assert box["name"] and box["role"] and box["model"]
        assert [t["name"] for t in box["tools"]] == [f.__name__ for f in
                                                     AGENT_TOOLS.get(box["id"], [])]  # fmt: skip
    he = labs.hebrew()
    names = {f.__name__ for fns in AGENT_TOOLS.values() for f in fns}
    assert names <= set(he["tools"]), names - set(he["tools"])  # a new tool needs a Hebrew line
    assert set(AGENT_TOOLS) <= set(he["agents"])
    tools = labs.tools_he()
    assert set(tools["כלי"]) == names and "על המערכת" in labs.ABOUT.read_text(encoding="utf-8")


def test_flow_details_say_what_each_step_was_asked_and_why_the_check_failed():
    flow = render.Flow()
    plan = [{"id": "t1", "agent": "analyst", "instruction": "count bills"}]
    flow.apply("plan", {"plan": plan, "assumptions": ["No period given: Knesset 25."]})
    assert flow.status().startswith("⏳") and flow.get("t1")["prompt"] == "analyst"
    flow.apply("event", {"task": "t1", "status": "done", "findings": 1, "error": None,
                         "cost_usd": 0.01, "claims": ["573 bills passed"],
                         "tools": ["metric", "compute"]})  # fmt: skip
    flow.apply("draft", {"draft": {"answer": "573 bills [1]."}})
    flow.apply("verify", {"verdict": {"status": "fail", "issues": [
        {"kind": "unsupported", "problem": "the 12% is not in any source"}]}})  # fmt: skip
    flow.apply("finish", {})
    titles = {n["id"]: [d["title"] for d in n["details"]] for n in flow.nodes}
    assert titles["plan"] == ["Tasks", "Assumptions"] and titles["t1"] == ["Asked", "Found",
                                                                          "Tools used"]  # fmt: skip
    why = flow.get("verify")["details"][0]
    assert why["title"] == "Why it failed" and "12% is not in any source" in why["text"]
    assert flow.get("revise")["prompt"] == "draft" and flow.status().startswith("✓ done")


def test_findings_and_check_sections():
    done = {"results": [{"task_id": "t1", "agent": "analyst", "findings": [
        {"claim": "573 bills", "confidence": "high", "evidence": [{}, {}]}]}],
        "verdict": {"status": "fail", "issues": [{"kind": "unsupported", "problem": "x"}]},
        "revised": True}  # fmt: skip
    assert "**t1 · analyst**" in render.findings_md(done) and "2 source(s)" in render.findings_md(
        done
    )
    title, body = render.check_md(done)
    assert title == "Check: failed — 1 issue(s)" and "**unsupported**: x" in body
    assert "revised the answer" in body
    assert render.check_md({"verdict": {"status": "pass"}})[0] == "Check: passed"
    assert render.check_md({}) is None


def test_scope_and_run_history(marts):  # noqa: F811
    from knesset import log

    with log.run("daily"), log.run("sync"):
        pass
    sc = labs.scope()
    assert sc["text"].startswith("היקף הנתונים:") and "25" in sc["texts"]
    h = labs.run_history()
    assert list(h["daily"]["status"]) == ["ok"] and "sync" in set(h["steps"]["step"])
