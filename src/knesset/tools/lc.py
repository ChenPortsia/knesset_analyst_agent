"""The tools as LangChain tools, grouped by agent (PLAN.md §7). Results are compact JSON
strings; a ValueError (bad filter, bad SQL, …) is returned to the agent as text to fix."""

import hashlib
import json
from collections.abc import Callable

import psycopg
from langchain_core.tools import StructuredTool, ToolException

from knesset.tools.common import resolve_entity
from knesset.tools.metrics import (
    agenda_breakdown,
    bill_votes,
    compare_sessions,
    compute,
    metric,
    top_participants,
)
from knesset.tools.research import facets, get_document, search_text
from knesset.tools.sql import describe_schema, make_chart, sql_query
from knesset.tools.summary import committee_discussions, get_document_summary
from knesset.tools.verify import get_chunks, rerun_sql

# The orchestrator's plan / delegate / ask_user / finish are steps of the graph (agents/graph.py).
# A new tool also needs a Hebrew line in ui/agents_he.yaml (the UI's agents diagram; a test checks).
AGENT_TOOLS: dict[str, list[Callable[..., dict]]] = {
    "orchestrator": [resolve_entity],
    "analyst": [
        metric,
        bill_votes,
        agenda_breakdown,
        compare_sessions,
        sql_query,
        describe_schema,
        compute,
        resolve_entity,
        make_chart,
    ],
    "researcher": [
        search_text,
        get_document,
        facets,
        top_participants,
        compute,
        resolve_entity,
    ],  # fmt: skip
    "summarizer": [
        committee_discussions,
        search_text,
        facets,
        get_document_summary,
        get_document,
    ],
    "verifier": [get_chunks, rerun_sql],  # its verdict is its structured answer
}


def evidence_id(e: dict) -> str:
    """A short, stable id for one piece of evidence: agents cite it instead of copying a long
    SQL query or calculation (they paraphrase those, and a paraphrase matches nothing)."""
    return "e" + hashlib.sha1(f"{e['type']}:{e['ref']}".encode()).hexdigest()[:6]


def as_tool(fn: Callable[..., dict]) -> StructuredTool:
    schema = StructuredTool.from_function(fn).args_schema

    def run(**kwargs: object) -> str:
        try:
            result = fn(**kwargs)
        except (ValueError, psycopg.Error) as e:  # the agent's mistake: tell it, so it retries
            raise ToolException(str(e)) from e
        for e in result.get("evidence", []):
            e["id"] = evidence_id(e)
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    return StructuredTool(
        name=fn.__name__,
        description=(fn.__doc__ or "").strip(),
        args_schema=schema,
        func=run,
        handle_tool_error=True,
    )


def tools_for(agent: str) -> list[StructuredTool]:
    return [as_tool(fn) for fn in AGENT_TOOLS[agent]]
