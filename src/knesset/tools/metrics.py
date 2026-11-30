"""Tools on the semantic layer: governed metrics, a bill's votes, attendance lists, and
arithmetic the code can check. Each returns the exact SQL (or calculation) it used as
evidence, so the verifier — or the code check — can confirm every number."""

import ast
import operator
import re
from typing import Any

from knesset.semantic import compile_metric
from knesset.tools.common import query, tool

STAGES = [  # (pattern in the vote's title or subject, stage); first match wins
    (r"שלישית|החוק כולו|הצעת החוק כולה", "third"),
    (r"ראשונה", "first"),
    (r"טרומית", "preliminary"),
    (r"שנייה|סעיף|הסתייגו", "second"),
]
FEATURES = ("duration_min", "n_items", "n_bill_items", "n_topic_items", "words", "n_speakers",
            "n_members_present", "n_guests", "chair_word_share")  # fmt: skip
GROUPS = {"chair_kind": "chair_kind", "committee": "committee_name", "type": "type_desc",
          "chair_faction": "chair_faction", "knesset": "knesset_num",
          "chair": "chair_name",
          "official": "case when chair_kind in ('official', 'unknown') then chair_kind"
                      " else 'not official' end",
          }  # fmt: skip
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.USub: operator.neg}  # fmt: skip


@tool
def metric(
    name: str, by: list[str] | None = None, filters: dict[str, Any] | None = None, limit: int = 25
) -> dict:
    """A governed metric from the semantic layer (bills, bills_passed, committee_sessions,
    plenum_sessions, votes, mk_votes, queries, words_spoken, attendance), grouped `by`
    dimensions (e.g. ["committee"], ["month"]) and filtered by dimension values or ids, e.g.
    {"knesset": [25], "committee": [4186], "date_from": "2025-01-01", "date_to": "2025-12-31"}."""
    sql, params = compile_metric(name, by, filters, limit)
    rows, literal = query(sql, params)
    return {"metric": name, "rows": rows, "evidence": [{"type": "sql", "ref": literal}]}


def stage(vote: dict) -> str:
    text = f"{vote.get('vote_title') or ''} {vote.get('vote_subject') or ''}"
    found = next((s for pattern, s in STAGES if re.search(pattern, text)), None)
    # no subject: a vote on the bill as a whole, not on a section or reservation
    return found or ("whole bill" if not (vote.get("vote_subject") or "").strip() else "other")


@tool
def bill_votes(bill_id: int) -> dict:
    """Every plenum vote on a bill in time order, each with its reading stage as far as the title
    and subject show it (preliminary, first, second = sections and reservations, third, whole
    bill = no subject, or other), and how each faction voted in the final vote: the last vote
    marked third reading; else the vote on the whole bill in the bill's last session; else the
    last vote (`final_vote.basis` says which). Some votes carry a date without a time
    (00:00), so time order alone does not find the final vote."""
    votes, votes_sql = query(
        """select v.vote_id, v.vote_datetime, v.plenum_session_id, ps.knesset_num, b.bill_name,
                  v.vote_title, v.vote_subject, v.vote_status_desc, v.n_for, v.n_against,
                  v.n_abstain
           from marts.fct_vote v join marts.fct_plenum_session ps using (plenum_session_id)
           left join marts.fct_bill b on b.bill_id = v.item_id
           where v.item_id = %(b)s order by v.vote_datetime, v.ordinal""",
        {"b": bill_id},
    )
    if not votes:
        return {"bill_id": bill_id, "votes": [], "evidence": [{"type": "sql", "ref": votes_sql}]}
    for v in votes:
        v["stage"] = stage(v)
    third = [v for v in votes if v["stage"] == "third"]
    last_session = votes[-1]["plenum_session_id"]
    whole = [v for v in votes if v["stage"] == "whole bill"
             and v["plenum_session_id"] == last_session]  # fmt: skip
    if third:
        final, basis = third[-1], "marked third reading"
    elif whole:
        final = max(whole, key=lambda v: v["vote_id"])
        basis = ("the vote on the whole bill (no section or reservation) in its last session; "
                 "the data does not label it third reading")  # fmt: skip
    else:
        final = votes[-1]
        basis = "the bill's last vote; the data does not mark its third reading"
        if final["stage"] == "second":
            named = final["vote_subject"] or final["vote_title"]
            basis += (f"; it names a section or reservation ({named}), so it may be a "
                      "second-reading vote")  # fmt: skip
    by_faction, faction_sql = query(
        """select faction_name, result_desc, count(*) as mks from marts.fct_vote_result
           where vote_id = %(v)s and result_desc in ('בעד', 'נגד', 'נמנע')
           group by 1, 2 order by 1, 3 desc""",
        {"v": final["vote_id"]},
    )
    rest = [v for v in votes if v is not final]
    second = [v for v in rest if v["stage"] == "second"]
    shown = [v for v in rest if v["stage"] != "second"][-29:] + [final]  # sections: counted
    return {
        "bill_id": bill_id,
        "bill_name": votes[0]["bill_name"],  # in the cited SQL too: the name goes with the id
        "n_votes": len(votes),
        "second_reading_votes": {"count": len(second), "first": second[0]["vote_datetime"],
                                 "last": second[-1]["vote_datetime"]} if second else None,
        "votes": shown[:30],
        "final_vote": {"vote_id": final["vote_id"], "title": final["vote_title"],
                       "basis": basis, "vote_datetime": final["vote_datetime"],
                       "n_for": final["n_for"], "n_against": final["n_against"],
                       "n_abstain": final["n_abstain"], "by_faction": by_faction},
        "evidence": [{"type": "sql", "ref": votes_sql}, {"type": "sql", "ref": faction_sql}],
    }  # fmt: skip


@tool
def agenda_breakdown(
    committee: list[int],
    knesset: list[int] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 150,
) -> dict:
    """What a committee deals with: totals (sessions, agenda appearances, words spoken), its
    agenda appearances by item type (bill, query, general subject …), its top agenda items, and
    the words spoken per protocol section. Committee ids from resolve_entity (one per Knesset).
    Group the items into themes yourself and compute each theme's share with `compute`."""
    filters: dict[str, Any] = {"committee": committee}
    if knesset:
        filters["knesset"] = knesset
    filters |= {k: v for k, v in {"date_from": date_from, "date_to": date_to}.items() if v}
    limit = min(max(limit, 10), 200)
    parts = {
        "sessions": metric("committee_sessions", None, filters),
        "appearances": metric("agenda_items", None, filters),
        "words": metric("words_spoken", None, filters),
        "by_type": metric("agenda_items", ["item_type"], filters, 20),
        "top_items": metric("agenda_items", ["item"], filters, limit),
        "words_by_section": metric("words_spoken", ["section"], filters, limit),
    }
    evidence = [e for p in parts.values() for e in p["evidence"]]
    totals = {k: next(iter(parts[k]["rows"][0].values())) if parts[k]["rows"] else 0
              for k in ("sessions", "appearances", "words")}  # fmt: skip
    return {
        "totals": totals,
        "by_type": parts["by_type"]["rows"],
        "top_items": parts["top_items"]["rows"],
        "words_by_section": parts["words_by_section"]["rows"],
        "evidence": evidence,
    }


@tool
def compare_sessions(
    by: list[str] | None = None,
    committee: list[int] | None = None,
    knesset: list[int] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 40,
) -> dict:
    """Compare committee sessions between groups — by default who chaired them (chair_kind:
    official, member, substitute_member, other, unknown; cancelled sessions are left out), or
    "official" (official vs not official vs unknown); also committee, chair_faction, type,
    knesset or chair, or several (e.g. ["committee", "official"] to compare within each
    committee). Per group: sessions, and the median and mean of each feature: length in
    minutes, agenda items, bill items, general subjects, words, speakers, members present,
    guests, the chair's share of words. Protocol features cover sessions with a protocol.
    By committee, the committees with most sessions come first; `truncated` says rows were cut
    (filter by committee rather than raising the limit)."""
    by = by or ["chair_kind"]
    if bad := [b for b in by if b not in GROUPS]:
        raise ValueError(f"cannot group by {bad}; groups: {sorted(GROUPS)}")
    where, params = ["chair_kind <> 'cancelled'"], {}  # cancelled sessions have nothing to compare
    for name, col, value in (("committee", "committee_id", committee),
                             ("knesset", "knesset_num", knesset)):  # fmt: skip
        if value:
            where.append(f"{col} = any(%({name})s)")
            params[name] = value
    if date_from:
        where.append("start_date >= %(date_from)s")
        params["date_from"] = date_from
    if date_to:
        where.append("start_date < %(date_to)s::date + 1")
        params["date_to"] = date_to
    groups = [f"{GROUPS[b]} as {b}" for b in by]
    stats = [f"round(percentile_cont(0.5) within group (order by {f})::numeric, 2) as {f}_median, "
             f"round(avg({f})::numeric, 2) as {f}_mean" for f in FEATURES]  # fmt: skip
    keys = ", ".join(str(i + 1) for i in range(len(by)))
    order = keys
    if "committee" in by:  # biggest committees first
        order = f"sum(count(*)) over (partition by {GROUPS['committee']}) desc, {keys}"
    limit = min(max(limit, 1), 200)
    rows, sql = query(
        f"select {', '.join(groups)}, count(*) as sessions, {', '.join(stats)} "
        f"from marts.fct_committee_session_profile where {' and '.join(where)} "
        f"group by {keys} order by {order} limit {limit + 1}",
        params,
    )
    return {"by": by, "groups": rows[:limit], "truncated": len(rows) > limit,
            "evidence": [{"type": "sql", "ref": sql}]}  # fmt: skip


@tool
def top_participants(
    by: str = "organization", filters: dict[str, Any] | None = None, limit: int = 25
) -> dict:
    """Who attended most, from the protocols' attendance lists: sessions per `by` value
    (organization, person or group = the list heading, e.g. מוזמנים). Filters as in `metric`
    (knesset, committee ids, group, date_from, date_to). Use it for "which organizations
    appeared" — mentions in speech are a different thing."""
    if by not in ("organization", "person", "group"):
        raise ValueError("by must be organization, person or group")
    result = metric("attendance", [by], filters, limit)
    return {"by": by, "rows": result["rows"], "evidence": result["evidence"]}


def evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return evaluate(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](evaluate(node.left), evaluate(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
        return OPS[type(node.op)](evaluate(node.operand))
    raise ValueError("only numbers, + - * / and parentheses are allowed")


def plain(x: float) -> str:
    """1234.0 → '1234', 4.677 → '4.677' (no exponent: the code check reads these numbers)."""
    return str(int(x)) if float(x).is_integer() else str(x)


@tool
def compute(expression: str) -> dict:
    """Arithmetic on numbers you found, written out, e.g. "100 * 371397 / 7940859" for a
    percent. Cite the result: the code checks it, not the model."""
    try:
        result = round(evaluate(ast.parse(expression.replace(",", ""), mode="eval")), 4)
    except ZeroDivisionError as e:
        raise ValueError("division by zero") from e
    except SyntaxError as e:
        raise ValueError(f"not an arithmetic expression: {expression!r}") from e
    ref = f"{expression} = {plain(result)}"
    return {"result": result, "evidence": [{"type": "calc", "ref": ref}]}
