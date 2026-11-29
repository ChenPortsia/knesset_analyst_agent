"""What the UI shows for an answer, as plain data (no Chainlit here, so it is testable): agent
step labels, source panels (a chunk with its neighbors, SQL, a calculation), result tables and
chart specs."""

import pandas as pd

from knesset.config import settings
from knesset.db import connect
from knesset.search import expand

REMOTE = ("analyst", "researcher")  # the agents that can run over A2A


def mode(agent: str) -> str:
    """Where an agent runs: local, or a2a (its server)."""
    return getattr(settings(), f"agent_{agent}_mode", "local") if agent in REMOTE else "local"


def chunk_panel(chunk_id: int, neighbors: int = 1) -> str:
    """The cited chunk in bold between its neighbors, with the document's details and link."""
    with connect("agent_ro") as conn:
        windows = expand(conn, {chunk_id: 1.0}, neighbors)
        if not windows:
            return f"Chunk {chunk_id} is no longer in the archive."
        w = windows[0]
        committee = None
        if w.committee_id:
            sql = "select committee_name from marts.dim_committee where committee_id = %s"
            row = conn.execute(sql, (w.committee_id,)).fetchone()
            committee = row and row[0]
    knesset = f"Knesset {w.knesset}" if w.knesset else None
    details = " · ".join(str(x) for x in (w.date, knesset, w.doc_type) if x)
    lines = [f"**{details}**", "", f"**{committee}**", ""] if committee else [f"**{details}**", ""]
    for c in w.chunks:
        text = c.text.strip().replace("\n", "  \n")
        lines += [f"**{text}**" if c.mark == "hit" else f"*{text}*", ""]
    lines.append(f"[Original document]({w.url})")
    return "\n".join(lines)


def source_panel(source: dict) -> str:
    """One numbered source as markdown, headed by its number (Chainlit stacks an answer's
    panels in the side view): a chunk with its neighbors, the SQL, a document or a calculation."""
    kind, ref = source["type"], source["ref"]
    if kind == "chunk" and ref.isdigit():
        body = chunk_panel(int(ref))
    elif kind == "sql":
        body = f"```sql\n{ref}\n```"
    elif kind == "doc" and source.get("url"):
        body = f"[Document {ref}]({source['url']})"
    else:
        body = f"`{ref}`"
    return f"#### [{source['n']}]\n\n{body}"


def frames(results: list[dict], sources: list[dict]) -> list[tuple[str, pd.DataFrame]]:
    """Result tables of the SQL the answer cites, as (title, DataFrame), at most 200 rows."""
    cited = {s["ref"] for s in sources if s["type"] == "sql"}
    out, seen = [], set()
    for r in results:
        for a in r.get("artifacts", []):
            output = a.get("output")
            if a.get("error") or not isinstance(output, dict) or not output.get("rows"):
                continue
            refs = [e["ref"] for e in output.get("evidence", []) if e.get("type") == "sql"]
            ref = next((x for x in refs if x in cited), None)
            if ref is None or ref in seen:
                continue
            seen.add(ref)
            rows = output["rows"]
            df = pd.DataFrame(rows, columns=output.get("columns")) if isinstance(
                rows[0], list) else pd.DataFrame(rows)  # fmt: skip
            n = next(s["n"] for s in sources if s["ref"] == ref)
            out.append((f"Table [{n}] ({a['tool']})", df))
    return out


def charts(results: list[dict]) -> list[dict]:
    """The analyst's chart specs (Plotly figure dicts)."""
    return [a["output"]["chart"] for r in results for a in r.get("artifacts", [])
            if not a.get("error") and isinstance(a.get("output"), dict)
            and a["output"].get("chart")]  # fmt: skip


def step_lines(node: str, update: dict) -> str | None:
    """One streamed graph step as a line for the steps panel, or None."""
    if node == "plan":
        return "\n".join(f"{t['id']} → {t['agent']} ({mode(t['agent'])}): {t['instruction']}"
                         for t in update.get("plan", [])) or None  # fmt: skip
    if node == "verify":
        v = update.get("verdict") or {}
        issues = "".join(f"\n- [{i['kind']}] {i['problem']}" for i in v.get("issues", []))
        return f"verdict: {v.get('status')}{issues}"
    if node == "revise":
        return "draft rewritten from the findings, flagged claims fixed"
    if update.get("limit"):
        return f"limit: {update['limit']}"
    return None


def summary(done: dict, trace_url: str) -> str:
    u = done["usage"]
    return (f"${u['cost_usd']:.3f} · {u['calls']} calls · {u['seconds']} s · "
            f"[trace]({trace_url})")  # fmt: skip
