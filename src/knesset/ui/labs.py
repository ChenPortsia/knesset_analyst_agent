"""Data for the UI's pages (ui/pages.py), as plain functions (no Chainlit, so they are testable):
the retrieval pipeline stage by stage, the data and its loading, the semantic layer and tools,
and what runs under the hood."""

import json
import shlex
import time
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from knesset import search as s
from knesset import semantic
from knesset.agents.models import agents
from knesset.config import settings
from knesset.db import connect
from knesset.embed import plain
from knesset.tools.common import resolve_entity
from knesset.tools.metrics import (
    agenda_breakdown,
    bill_votes,
    compare_sessions,
    metric,
    top_participants,
)
from knesset.ui import render

TOOLS = {"metric": metric, "agenda_breakdown": agenda_breakdown,
         "compare_sessions": compare_sessions, "bill_votes": bill_votes,
         "top_participants": top_participants, "resolve_entity": resolve_entity}  # fmt: skip
LIST_ARGS = {"by", "committee", "knesset", "types"}  # always lists, even with one value


def retrieval(query: str, k: int = 5, encode: Any = True, reranker: Any = True,
              filters: s.Filters | None = None) -> dict:  # fmt: skip
    """The search pipeline stage by stage: keyword ranking, vector ranking, the fused ranking
    (reciprocal rank fusion), the reranked top k, and the final passages with their neighbors;
    with the time of each stage in ms."""
    filters = filters or s.Filters()
    where, p = filters.where()
    timings: dict[str, int] = {}
    last = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal last
        now = time.perf_counter()
        timings[name] = round((now - last) * 1000)
        last = now

    encoder = s.default_encoder() if encode is True else encode or None
    vec = encoder([query])[0] if encoder else None
    lap("encode")
    with connect("agent_ro") as conn, conn.transaction():
        by_vector, path = (s.vector_ids(conn, vec, where, p, filters.selective)
                           if vec is not None else ([], "none"))  # fmt: skip
        lap("vector")
        by_keyword = s.keyword_ids(conn, query, where, p)
        lap("keyword")
        fused = s.fuse(by_vector, by_keyword)
        model = s.default_reranker() if reranker is True else reranker or None
        top, _ = s.dedupe(conn, fused, max(k, s.RERANK_POOL) if model else k)
        reranked = s.rerank(conn, query, top, k, model) if model and top else None
        lap("rerank" if model else "fuse")
        final = reranked or dict(list(top.items())[:k])
        windows = s.expand(conn, final, None)
        lap("expand")
        ids = set(by_vector[:10]) | set(by_keyword[:10]) | set(fused) | set(final)
        info = {r[0]: r[1:] for r in conn.execute(
            """select c.chunk_id, c.speaker_raw, c.doc_id, d.doc_date::date::text, c.text
               from text.chunks c join text.documents d using (doc_id)
               where c.chunk_id = any(%s)""", (list(ids),)).fetchall()}  # fmt: skip

    def table(ranked: list[tuple[int, float | None]]) -> pd.DataFrame:
        return pd.DataFrame([{"rank": i + 1, "chunk": cid,
                              "score": None if sc is None else round(sc, 4),
                              "speaker": info.get(cid, ("",) * 4)[0],
                              "date": info.get(cid, ("",) * 4)[2],
                              "text": plain(info.get(cid, ("",) * 4)[3] or "")[:140]}
                             for i, (cid, sc) in enumerate(ranked)])  # fmt: skip

    by_fused = sorted(fused.items(), key=lambda x: -x[1])[:10]
    return {
        "timings": timings, "vector_path": path,
        "keyword": table([(c, None) for c in by_keyword[:10]]),
        "vector": table([(c, None) for c in by_vector[:10]]),
        "fused": table(by_fused),
        "reranked": table(list(reranked.items())) if reranked else None,
        "windows": windows,
        "counts": {"keyword": len(by_keyword), "vector": len(by_vector), "fused": len(fused)},
    }  # fmt: skip


def frame(sql: str) -> pd.DataFrame:
    with connect() as conn:
        cur = conn.execute(sql)
        return pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])


COVERAGE_LIVE = """
    select d.knesset_num as knesset, count(*) as documents,
           count(*) filter (where d.status = 'done') as extracted,
           count(*) filter (where d.status = 'pending') as pending,
           count(*) filter (where d.status = 'failed') as failed,
           count(*) filter (where d.status like 'skipped%') as skipped,
           count(c.chunk_id) as chunks, count(c.embedding) as embedded
    from text.documents d left join text.chunks c using (doc_id)
    where d.knesset_num is not null group by 1 order by 1 desc limit 8"""


def coverage() -> pd.DataFrame:
    """Documents, chunks and embeddings per Knesset: from `marts.text_coverage` (dbt, nightly),
    or counted live before that table exists (slow on the full archive)."""
    if frame("select to_regclass('marts.text_coverage') is null as missing")["missing"][0]:
        return frame(COVERAGE_LIVE)
    return frame("""select knesset_num as knesset, documents, extracted, pending, failed, skipped,
                           chunks, embedded, counted_at from marts.text_coverage
                    order by knesset_num desc limit 8""")  # fmt: skip


_overview: dict[str, Any] = {"at": 0.0, "value": None}


def data_overview_cached(seconds: float = 300) -> dict[str, pd.DataFrame]:
    """`data_overview`, computed at most every `seconds` (the Data page loads instantly)."""
    if _overview["value"] is None or time.monotonic() - _overview["at"] > seconds:
        _overview.update(value=data_overview(), at=time.monotonic())
    return _overview["value"]


def data_overview() -> dict[str, pd.DataFrame]:
    """Tables and sizes, coverage per Knesset, the last sync per source table, the last run of
    each pipeline step, and how fresh the data is."""
    return {
        "tables": frame("""
            select schemaname as schema, relname as "table", n_live_tup as rows,
                   pg_size_pretty(pg_total_relation_size(relid)) as size
            from pg_stat_user_tables where schemaname in ('raw', 'marts', 'text', 'app')
            order by pg_total_relation_size(relid) desc limit 30"""),
        "coverage": coverage(),
        "sync": frame("""select table_name, watermark, updated_at from ops.sync_state
                         order by updated_at desc nulls last limit 40"""),
        "runs": frame("""
            select distinct on (step) step, started_at, status,
                   round(extract(epoch from finished_at - started_at)) as seconds, rows_out, error
            from ops.runs order by step, started_at desc"""),
        "freshness": frame("""
            select (select max(start_date) from marts.fct_committee_session
                    where start_date < now()) as last_committee_session,
                   (select max(start_date) from marts.fct_plenum_session
                    where start_date < now()) as last_plenum_session,
                   (select max(extracted_at) from text.documents) as last_extraction,
                   (select max(started_at) from ops.runs where step = 'daily') as last_nightly"""),
    }


def semantic_catalog() -> dict[str, pd.DataFrame]:
    lay = semantic.layer()
    glossary = pd.DataFrame([{"terms": " / ".join(g["terms"]), "means": g["means"]}
                             for g in lay["glossary"]])  # fmt: skip
    metrics = pd.DataFrame([{"metric": n, "describe": m["describe"],
                             "dimensions": ", ".join(semantic.dims(n))}
                            for n, m in lay["metrics"].items()])  # fmt: skip
    routes = pd.DataFrame(lay["routes"])
    return {"glossary": glossary, "metrics": metrics, "routes": routes}


def value(text: str) -> Any:
    items = [int(x) if x.lstrip("-").isdigit() else x for x in text.split(",") if x]
    return items if len(items) != 1 else items[0]


def run_command(text: str) -> tuple[str, dict]:
    """`<metric or tool> key=value …`, e.g. `bills_passed by=initiator knesset=25 limit=5` or
    `compare_sessions by=official knesset=25`. Metric filters are the other keys."""
    words = shlex.split(text)
    if not words:
        raise ValueError("write a metric or tool name, then key=value pairs")
    name, args = words[0], {}
    for w in words[1:]:
        if "=" not in w:
            raise ValueError(f"expected key=value, got {w!r}")
        key, raw = w.split("=", 1)
        args[key] = value(raw)
    for key in LIST_ARGS & set(args):
        args[key] = args[key] if isinstance(args[key], list) else [args[key]]
    if name in semantic.layer()["metrics"]:
        by, limit = args.pop("by", None), args.pop("limit", 25)
        filters = {k: v if isinstance(v, list) else [v] if k not in ("date_from", "date_to")
                   else v for k, v in args.items()}  # fmt: skip
        return f"metric {name}", metric(name, by, filters, limit)
    if name in TOOLS:
        return name, TOOLS[name](**args)
    raise ValueError(f"unknown {name!r}: metrics {sorted(semantic.layer()['metrics'])}, "
                     f"tools {sorted(TOOLS)}")  # fmt: skip


def under_hood(user_id: str | None = None) -> dict[str, Any]:
    """Models and effort per agent, where each agent runs, the user's remembered entities, and
    the latest eval report."""
    models = pd.DataFrame([{"agent": a, "model": c["model"] if isinstance(c, dict) else c,
                            "effort": c.get("effort", "") if isinstance(c, dict) else "",
                            "runs": render.mode(a)}
                           for a, c in agents().items()])  # fmt: skip
    memory = pd.DataFrame()
    if user_id and not frame("select to_regclass('ops.store') is null as missing")["missing"][0]:
        memory = frame(f"""select key as name, value::text as resolved, updated_at
                           from ops.store where prefix = 'entities.{user_id.replace("'", "")}'
                           order by updated_at desc limit 20""")  # fmt: skip
    eval_dir = settings().log_dir / "eval"
    reports = sorted(eval_dir.glob("*.md")) if eval_dir.exists() else []
    latest = (reports[-1].name, reports[-1].read_text(encoding="utf-8")) if reports else None
    config = yaml.safe_dump(agents(), allow_unicode=True, sort_keys=False)
    return {"models": models, "memory": memory, "eval": latest, "agents_yaml": config}


def checker_drafts() -> tuple[str, list[tuple[str, str, str]]]:
    """A free SQL fact and three drafts for the checker demo: correct, a wrong number, and a
    claim no source supports. Returns (sql, [(name, draft, expected verdict)])."""
    sql = "select count(*) as passed from marts.fct_bill where knesset_num = 25 and is_passed"
    with connect("agent_ro") as conn:
        n = conn.execute(sql).fetchone()[0]
    return sql, [
        ("correct", f"{n} bills passed in Knesset 25 [1].", "pass"),
        ("wrong number", f"{n * 2 + 7} bills passed in Knesset 25 [1].", "fail"),
        ("invented claim", f"{n} bills passed in Knesset 25 [1], most of them proposed by the "
                           "opposition.", "fail"),
    ]  # fmt: skip


def jsonable(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, default=str, indent=1)[:6000]


__all__ = ["agent_map", "checker_drafts", "tools_he", "data_overview", "retrieval", "run_command",
           "semantic_catalog", "under_hood"]  # fmt: skip


HEBREW = Path(__file__).with_name("agents_he.yaml")
ABOUT = Path(__file__).resolve().parents[3] / "docs" / "about.he.md"


def hebrew() -> dict:
    return yaml.safe_load(HEBREW.read_text(encoding="utf-8"))


def agent_map() -> dict:
    """The agents and their tools for the diagram on the על המערכת page, from the code:
    the tools each agent has (tools/lc.py), its model and effort (agents.yaml), where it runs
    (local or A2A), with the Hebrew names and roles (agents_he.yaml)."""
    from knesset.tools.lc import AGENT_TOOLS

    he, config = hebrew(), agents()

    def box(agent: str) -> dict:
        c = config.get(agent, {})
        c = c if isinstance(c, dict) else {"model": c}
        about = he["agents"][agent]
        return {"id": agent, "name": about["name"], "role": about["role"],
                "model": c.get("model", "").replace("claude-", ""), "effort": c.get("effort", ""),
                "mode": render.mode(agent),
                "tools": [{"name": f.__name__, "about": he["tools"][f.__name__]}
                          for f in AGENT_TOOLS.get(agent, [])]}  # fmt: skip

    return {"orchestrator": box("orchestrator"),
            "specialists": [box(a) for a in ("analyst", "researcher", "summarizer")],
            "writer": box("writer"), "verifier": box("verifier")}  # fmt: skip


def tools_he() -> pd.DataFrame:
    """Every tool, the agents that use it, and what it does (in Hebrew)."""
    from knesset.tools.lc import AGENT_TOOLS

    used: dict[str, list[str]] = {}
    for agent, fns in AGENT_TOOLS.items():
        for f in fns:
            used.setdefault(f.__name__, []).append(hebrew()["agents"][agent]["name"])
    tools = hebrew()["tools"]
    return pd.DataFrame([{"כלי": name, "סוכנים": ", ".join(who), "מה הוא עושה": tools[name]}
                         for name, who in used.items()])  # fmt: skip


# --- NER lab ---------------------------------------------------------------------------------

_ner: dict[str, Any] = {}  # the tagger and the name linker, loaded once


def ner_demo(text: str = "", tagger: Any = None) -> dict:
    """Named entities in a text (or a random protocol chunk when empty): the spans to highlight
    and a table of entities, with person and party names linked to the database where
    unambiguous. DictaBERT-NER runs locally (free)."""
    from knesset.config import detect_device
    from knesset.enrich import ner

    source, when = "your text", None
    with connect("agent_ro") as conn:
        if not text.strip():
            row = conn.execute("""select c.text, c.doc_id, d.doc_date from text.chunks c
                                  join text.documents d using (doc_id)
                                  where c.meta->>'kind' = 'turns' and length(c.text) > 300
                                  order by random() limit 1""").fetchone()  # fmt: skip
            if row:
                text, source, when = ner.ner_text(row[0]), row[1], row[2]
        if tagger is None:
            if "tagger" not in _ner:
                _ner["tagger"] = ner.load_tagger(detect_device(settings().device))
            tagger = _ner["tagger"]
        if "linker" not in _ner:
            _ner["linker"] = ner.Linker(conn)
        found = tagger([text])[0] if text.strip() else []
        rows = ner.entities(text, found, _ner["linker"], when)
    spans = [
        (e["start"], e["end"], ner.TYPES.get(e["entity_group"], "misc"), e["score"])
        for e in found
        if e["score"] >= ner.MIN_SCORE and e["entity_group"] in ner.TYPES
    ]
    table = pd.DataFrame(rows, columns=["type", "surface", "normalized", "linked to", "id",
                                        "score"])  # fmt: skip
    return {"text": text, "source": source, "spans": spans, "entities": table}


# --- Trace explorer --------------------------------------------------------------------------


def traces(n: int = 30) -> pd.DataFrame:
    """Recent questions from Phoenix: when, who, the question, path, verdict, cost, steps, time,
    and the cost by step."""
    from knesset.tracing import recent_questions

    out = []
    for q in recent_questions(n):
        start, end = q.get("start_time") or "", q.get("end_time") or ""
        seconds = None
        if start and end:
            seconds = round((pd.Timestamp(end) - pd.Timestamp(start)).total_seconds(), 1)
        by_step = json.loads(q.get("cost_by_step") or "{}")
        steps_cost = ", ".join(f"{k} {v:.3f}" for k, v in by_step.items())
        out.append({"trace": q.get("trace_id"), "time": start[:16].replace("T", " "),
                    "user": q.get("user_id", ""), "question": str(q.get("question", ""))[:120],
                    "path": q.get("path", ""), "verdict": q.get("verdict", ""),
                    "cost": round(float(q.get("cost_usd") or 0), 4), "steps": q.get("steps"),
                    "seconds": seconds,
                    "cost by step": steps_cost})  # fmt: skip
    return pd.DataFrame(out)


def trace_spans(trace_id: str) -> pd.DataFrame:
    """Every span of one trace, in time order and indented under its parent: name, kind,
    start (ms after the first span), duration (ms), and the model or tool details."""
    import httpx

    from knesset.tracing import PROJECT, flatten

    url = f"{settings().phoenix_url}/v1/projects/{PROJECT}/spans"
    resp = httpx.get(url, params={"trace_id": trace_id, "limit": 1000}, timeout=15)
    resp.raise_for_status()
    spans = resp.json()["data"]
    if not spans:
        return pd.DataFrame()
    by_id = {sp["context"]["span_id"]: sp for sp in spans}

    def depth(span: dict) -> int:
        d, parent = 0, span.get("parent_id")
        while parent in by_id and d < 20:
            d, parent = d + 1, by_id[parent].get("parent_id")
        return d

    t0 = min(pd.Timestamp(sp["start_time"]) for sp in spans)
    rows = []
    for sp in sorted(spans, key=lambda x: x["start_time"]):
        a = flatten(sp.get("attributes") or {})
        start, end = pd.Timestamp(sp["start_time"]), pd.Timestamp(sp["end_time"])
        detail = a.get("llm.model_name") or a.get("tool.args") or a.get("task_id") or ""
        tokens = a.get("llm.token_count.total")
        rows.append({"span": "· " * depth(sp) + sp["name"], "kind": sp.get("span_kind", ""),
                     "start ms": round((start - t0).total_seconds() * 1000),
                     "ms": round((end - start).total_seconds() * 1000),
                     "detail": str(detail)[:120], "tokens": tokens,
                     "status": (sp.get("status_code") or "").replace("UNSET", "")})  # fmt: skip
    return pd.DataFrame(rows)


# --- Prompts ---------------------------------------------------------------------------------

PROMPTED = {"orchestrator": "Orchestrator (plan)", "analyst": "Analyst",
            "researcher": "Researcher", "summarizer": "Summarizer",
            "draft": "Writer (draft and revise)", "verifier": "Verifier"}  # fmt: skip


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def prompts() -> list[dict]:
    """Each agent's system prompt as sent, and its parts: the shared rules (common.md), its
    own prompt, its part of the semantic layer; with the tools it gets and their descriptions."""
    from knesset.agents.specialist import PROMPTS, prompt
    from knesset.semantic import brief
    from knesset.tools.lc import AGENT_TOOLS

    out = []
    for name, title in PROMPTED.items():
        full = prompt(name)
        agent = "writer" if name == "draft" else name
        tools = [(f.__name__, " ".join((f.__doc__ or "").split()))
                 for f in AGENT_TOOLS.get(name, [])]  # fmt: skip
        out.append({"name": name, "title": title, "model": agents().get(agent, {}),
                    "full": full, "chars": len(full), "tokens": len(full) // 4,
                    "parts": [("common.md — shared rules", read(PROMPTS / "common.md")),
                              (f"{name}.md — its own prompt", read(PROMPTS / f"{name}.md")),
                              ("its part of the semantic layer", brief(name) or "(none)")],
                    "tools": tools})  # fmt: skip
    return out


# --- Scope -------------------------------------------------------------------------------------


def scope() -> dict:
    """What the data covers, in a few numbers: the Knessets of the structured data and of the
    protocol texts, protocols and chunks, the last nightly refresh. Cheap (no chunk scan)."""
    s = settings()

    def one(sql: str) -> Any:
        try:
            with connect(autocommit=True) as conn:
                return conn.execute(sql).fetchone()[0]
        except Exception:  # noqa: BLE001 — a table not there yet: leave the number out
            return None

    first, last = (one("select min(knesset_num) from marts.fct_bill"),
                   one("select max(knesset_num) from marts.fct_bill"))  # fmt: skip
    texts = ", ".join(str(k) for k in sorted(s.knessets))
    span = (f"{first}–{last}" if first != last else str(first)) if first and last else ""
    out = {"structured": span, "texts": texts,
           "documents": one("select count(*) from text.documents where status = 'done'"),
           "chunks": one("select n_live_tup from pg_stat_user_tables where schemaname = 'text' "
                         "and relname = 'chunks'"),
           "refreshed": one("select max(started_at)::date from ops.runs where step = 'daily'")
           or one("select max(updated_at)::date from ops.sync_state")}  # fmt: skip
    parts = ["נתונים מובנים (הצעות חוק, הצבעות, ישיבות, שאילתות, תפקידים)"
             + (f" מהכנסות {out['structured']}" if "–" in out["structured"]
                else f" מהכנסת {out['structured']}" if out["structured"] else ""),
             f"טקסט הפרוטוקולים מהכנסות {texts}"]  # fmt: skip
    if out["documents"]:
        parts.append(f"{out['documents']:,} מסמכים, {out['chunks'] or 0:,} קטעים")
    if out["refreshed"]:
        parts.append(f"עודכן לאחרונה {out['refreshed']}")
    out["text"] = "היקף הנתונים: " + " · ".join(parts)
    return out


def run_history(n_daily: int = 14, n_runs: int = 80) -> dict[str, pd.DataFrame]:
    """The nightly runs (`knesset daily`) and the pipeline step runs of the last 30 days: when,
    how long, status, rows and errors (ops.runs). Cheap; not cached."""
    daily = frame(f"""
        select run_id, started_at, finished_at, status,
               round(extract(epoch from finished_at - started_at) / 60, 1) as minutes,
               params->'skip' as skipped, left(error, 300) as error
        from ops.runs where step = 'daily' order by started_at desc limit {int(n_daily)}""")
    steps = frame(f"""
        select run_id, step, started_at, finished_at, status,
               round(extract(epoch from finished_at - started_at)) as seconds, rows_in, rows_out,
               left(error, 300) as error
        from ops.runs where step <> 'daily' and started_at > now() - interval '30 days'
        order by started_at desc limit {int(n_runs) * 5}""")  # fmt: skip
    return {"daily": daily, "steps": steps}
