"""Summarizer tools: a document's structure at a glance, and what a committee discussed."""

from dataclasses import replace

from knesset.search import Filters, Window, search
from knesset.tools.common import query, rows, tool, truncate
from knesset.tools.research import shape


@tool
def get_document_summary(doc_id: str) -> dict:
    """A protocol or document at a glance, from its markup (no model): agenda sections with
    their share of the words, top speakers, invited organizations and most-mentioned names."""
    meta = rows(
        """select doc_id, group_type as doc_type, knesset_num as knesset, committee_id,
                  doc_date::date as date, replace(url, '\\', '/') as url
           from text.documents where doc_id = %(d)s""",
        {"d": doc_id},
    )
    if not meta:
        raise ValueError(f"no document {doc_id}")
    p = {"d": doc_id}
    sections = rows(
        """select ord, title, item_type_id, item_id, n_words, n_turns,
                  round(100.0 * n_words / nullif(sum(n_words) over (), 0), 1) as pct
           from text.sections where doc_id = %(d)s order by ord""",
        p,
    )
    speakers = rows(
        """select speaker_raw as speaker, person_id, sum(n_words) as words, sum(n_turns) as turns
           from text.section_speakers where doc_id = %(d)s
           group by 1, 2 order by 3 desc limit 10""",
        p,
    )
    organizations = rows(
        """select organization, count(*) as people from text.participants
           where doc_id = %(d)s and organization is not null group by 1 order by 2 desc limit 10""",
        p,
    )
    entities = rows(
        """select e.type, e.normalized as name, count(*) as mentions
           from text.chunk_entities e join text.chunks c using (chunk_id)
           where c.doc_id = %(d)s and e.source = 'ner' and e.type in ('person', 'org', 'place')
           group by 1, 2 order by 3 desc limit 15""",
        p,
    )
    for s in sections:
        s["title"] = truncate(s["title"], 200)
    return {
        "document": meta[0],
        "sections": sections,
        "top_speakers": speakers,
        "organizations": organizations,
        "top_entities": entities,
        "evidence": [{"type": "doc", "ref": doc_id, "url": meta[0]["url"]}],
    }


POOL = 15  # relevant passages per topic to choose the longest turns from


def longest_turns(pool: list[Window], k: int) -> list[Window]:
    """The k longest hits, each as its own window, at most one per speaker."""
    hits = [replace(w, chunks=[c]) for w in pool for c in w.chunks if c.mark == "hit"]
    seen, out = set(), []
    for w in sorted(hits, key=lambda w: -len(w.chunks[0].text)):
        who = w.chunks[0].person_id or w.chunks[0].speaker
        if who in seen and who is not None:
            continue
        seen.add(who)
        out.append(w)
        if len(out) == k:
            break
    return out


@tool
def committee_discussions(
    committee: list[int] | None = None,
    about: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    knesset: list[int] | None = None,
    topics: int = 8,
    per_topic: int = 3,
) -> dict:
    """What a committee actually discussed in a period: its protocols' agenda sections grouped
    by title, biggest discussions first (sessions, dates), each with the most relevant passages of
    the discussion: the longest relevant turns, one per speaker (speaker, date, text) — read
    the concrete issues, amounts, positions, disputes and outcomes from them. Committee ids
    from resolve_entity (one per Knesset). `about`: keep only agenda items whose title has one
    of these words (short stems and variants: דיור, שיכון, דירה, משכנתא); without `committee`
    it looks across all committees and names each topic's committees."""
    if not committee and not about:
        raise ValueError("give committee ids, `about` words, or both")
    cond, p = ["d.committee_id is not null", "s.title is not null"], {}
    if committee:
        cond.append("d.committee_id = any(%(cm)s)")
        p["cm"] = committee
    if about:
        cond.append("s.title ilike any(%(about)s)")
        p["about"] = [f"%{w.strip()}%" for w in about if w.strip()]
    if knesset:
        cond.append("d.knesset_num = any(%(k)s)")
        p["k"] = knesset
    if date_from:
        cond.append("d.doc_date >= %(from)s")
        p["from"] = date_from
    if date_to:
        cond.append("d.doc_date < %(to)s::date + 1")
        p["to"] = date_to
    p["n"] = min(max(topics, 1), 12)
    groups, sql = query(
        f"""select s.title, array_agg(distinct cm.committee_name) as committees,
                   count(distinct s.doc_id) as sessions,
                   min(d.doc_date)::date as first_date, max(d.doc_date)::date as last_date,
                   array_agg(distinct s.doc_id) as doc_ids,
                   array_agg(distinct s.item_type_id || ':' || s.item_id)
                       filter (where s.item_id is not null) as items
            from text.sections s join text.documents d using (doc_id)
                 left join marts.dim_committee cm on cm.committee_id = d.committee_id
            where {" and ".join(cond)}
            group by s.title order by sum(s.n_words) desc limit %(n)s""",
        p,
    )
    results, evidence = [], [{"type": "sql", "ref": sql}]
    for g in groups:
        docs, items = g.pop("doc_ids"), g.pop("items") or []
        pairs = [tuple(map(int, x.split(":"))) for x in items]
        # relevant passages of this agenda item (its linked chunks, else its sessions) ...
        pool = search(g["title"], Filters(doc_ids=docs, items=pairs or None), POOL, 0,
                      reranker=True) if pairs else []  # fmt: skip
        pool = pool or search(g["title"], Filters(doc_ids=docs), POOL, 0, reranker=True)
        # ... and of those, the longest turns, one per speaker: where people argue, rather
        # than the chair reading out the title or a clause
        windows = longest_turns(pool, min(max(per_topic, 1), 5))
        found = shape(windows, hit_chars=1500)
        results += [r | {"topic": truncate(g["title"], 200)} for r in found["results"]]
        evidence += found["evidence"]
        g["title"] = truncate(g["title"], 200)
    return {"topics": groups, "results": results, "evidence": evidence}
