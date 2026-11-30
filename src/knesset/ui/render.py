"""What the UI shows, as plain data (no Chainlit here, so it is testable): agent step labels,
source panels (a chunk with its neighbors, SQL, a calculation), result tables and chart specs,
the live flow diagram's state (`Flow`, fed by the graph's stream) and the sub-agent
conversations shown with "show internals" (`conversations`)."""

import json
import time
from typing import Any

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


class Flow:
    """The agent's flow for the live diagram (public/elements/AgentFlow.jsx): the graph's steps
    and the plan's tasks, each waiting, running, done, failed or skipped, with a short detail."""

    def __init__(self) -> None:
        self.nodes = [self.node("plan", "plan · orchestrator", "running"),
                      self.node("draft", "draft · writer"), self.node("verify", "check · verifier"),
                      self.node("finish", "answer")]  # fmt: skip
        self.started = time.monotonic()

    @staticmethod
    def node(id_: str, label: str, status: str = "waiting", **extra: Any) -> dict:
        return {"id": id_, "label": label, "status": status, "detail": "", **extra}

    def get(self, id_: str) -> dict | None:
        return next((n for n in self.nodes if n["id"] == id_), None)

    def set(self, id_: str, status: str, detail: str = "") -> None:
        if n := self.get(id_):
            n["status"], n["detail"] = status, detail or n["detail"]

    def insert_after(self, after: str, new: dict) -> None:
        if not self.get(new["id"]):
            i = next(i for i, n in enumerate(self.nodes) if n["id"] == after)
            while i + 1 < len(self.nodes) and self.nodes[i + 1].get("indent"):
                i += 1  # after the tasks already there
            self.nodes.insert(i + 1, new)

    def apply(self, node: str, update: dict) -> bool:
        """Take one streamed update; True when the diagram changed."""
        if node == "plan":
            tasks = update.get("plan", [])
            self.set("plan", "done", f"{len(tasks)} task(s)" if tasks else "no tasks")
            for t in tasks:
                label = f"{t['id']} · {t['agent']} ({mode(t['agent'])})"
                task = self.node(t["id"], label, detail=t["instruction"][:90], indent=True)
                self.insert_after("plan", task)
        elif node == "interrupt":
            question = update.get("question", "")[:90]
            self.insert_after("plan", self.node("clarify", "asks you back", "running",
                                                detail=question))  # fmt: skip
        elif node == "event" and update.get("status") == "started":
            self.set(update["task"], "running")
        elif node == "event" and update.get("status") == "done":
            failed = bool(update.get("error"))
            found = f"{update['findings']} findings · ${update['cost_usd']:.3f}"
            detail = update["error"][:80] if failed else found
            self.set(update["task"], "failed" if failed else "done", detail)
            if not any(
                n["status"] in ("waiting", "running") for n in self.nodes if n.get("indent")
            ):
                self.set("draft", "running")
        elif node == "draft":
            self.set("draft", "done")
            self.set("verify", "running")
        elif node == "verify":
            v = update.get("verdict") or {}
            status = v.get("status") or "done"
            self.set("verify", "done" if status == "pass" else "failed",
                     f"{status}{' · ' + v['checked'] if v.get('checked') else ''}")  # fmt: skip
            if status != "pass":
                self.insert_after("verify", self.node("revise", "revise · writer", "running"))
        elif node == "revise":
            self.set("revise", "done", "flagged claims fixed")
        elif node == "finish":
            for n in self.nodes:
                if n["status"] in ("waiting", "running") and n["id"] != "finish":
                    n["status"] = "skipped"
            self.set("finish", "done")
        else:
            return False
        return True

    def props(self, footer: str = "") -> dict:
        return {"title": "Agent flow", "nodes": self.nodes,
                "footer": footer or f"{time.monotonic() - self.started:.0f} s"}  # fmt: skip


def short(value: Any, n: int = 400) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= n else text[:n] + " …"


def conversations(done: dict, plan: list[dict], drafts: list[dict]) -> list[tuple[str, str, str]]:
    """The full exchange with each sub-agent, for "show internals": (title, what it was asked,
    what it did and answered), then the checker's verdict and the drafts before and after."""
    asked = {t["id"]: t["instruction"] for t in plan}
    out = []
    for r in done.get("results", []):
        calls = [f"**{a['tool']}** `{short(a.get('input'), 200)}`\n→ {short(a.get('output'))}"
                 for a in r.get("artifacts", [])]  # fmt: skip
        found = [f"- {f['claim']} ({f['confidence']}, {len(f['evidence'])} sources)"
                 for f in r.get("findings", [])]  # fmt: skip
        body = "\n\n".join(calls) or "(no tool calls)"
        body += "\n\n**Findings**\n" + ("\n".join(found) or "(none)")
        if r.get("error"):
            body += f"\n\n**Error** {r['error']}"
        cost = (r.get("usage") or {}).get("cost_usd", 0)
        out.append((f"{r['task_id']} · {r['agent']} · ${cost:.3f}",
                    asked.get(r["task_id"], ""), body))  # fmt: skip
    if v := done.get("verdict"):
        issues = "\n".join(f"- [{i['kind']}] {i['problem']}" for i in v.get("issues", []))
        out.append(("checker", "Check every claim against its cited source.",
                    f"**{v.get('status')}** {v.get('checked', '')}\n{issues}"))  # fmt: skip
    for i, d in enumerate(drafts):
        title = "first draft" if i == 0 else "revised draft"
        out.append((title, "Write the answer from the findings.",
                    f"{d.get('answer', '')}\n\n_caveats:_ {d.get('caveats', '')}"))  # fmt: skip
    return out
