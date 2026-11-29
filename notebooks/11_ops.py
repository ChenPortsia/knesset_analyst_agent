# ---
# jupyter:
#   jupytext:
#     formats: ipynb,py:percent
#     text_representation:
#       extension: .py
#       format_name: percent
#   kernelspec:
#     display_name: Python 3
#     language: python
#     name: python3
# ---

# %% [markdown]
# # 11 · Ops: the nightly refresh
# Free (reads the database and the logs). The runs of `knesset daily` and of each step, their
# durations and failures, a log tail by run id, and whether new sessions are searchable.
# Run: `uv run jupytext --to ipynb --execute notebooks/11_ops.py`.

# %% tags=["parameters"]
DAYS = 14  # history shown
NEW_SESSIONS_DAYS = 7  # "new" committee sessions for the searchable check

# %%
import json

import pandas as pd

from knesset.config import settings
from knesset.nb import failures, q, runs

pd.set_option("display.max_colwidth", 120)

# %% [markdown]
# ## The nightly runs (`knesset daily`)

# %%
daily = q("""select run_id, started_at, finished_at, status,
                    round(extract(epoch from finished_at - started_at) / 60, 1) as minutes,
                    params, error
             from ops.runs where step = 'daily' and started_at > now() - %(d)s * interval '1 day'
             order by started_at desc""", {"d": DAYS})  # fmt: skip
daily

# %% [markdown]
# ## Each step: runs, failures and duration over the period

# %%
steps = q("""select step, count(*) as runs, count(*) filter (where status = 'ok') as ok,
                    count(*) filter (where status <> 'ok') as failed,
                    round(avg(extract(epoch from finished_at - started_at))::numeric, 1) as avg_s,
                    max(started_at) as last_run, sum(rows_out) as rows_out
             from ops.runs where started_at > now() - %(d)s * interval '1 day'
             group by step order by max(started_at) desc""", {"d": DAYS})  # fmt: skip
steps

# %% [markdown]
# ## Failures (per item, e.g. a document that did not extract)

# %%
failures(n=30)

# %% [markdown]
# ## Log tail of the last failed run

# %%
failed = runs(n=200)
failed = failed[failed["status"] != "ok"]
if failed.empty:
    print("no failed runs")
else:
    run_id, step = failed.iloc[0][["run_id", "step"]]
    lines = []
    for path in sorted((settings().log_dir / step).glob("*.jsonl"))[-3:]:
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("run_id") == run_id:
                lines.append(event)
    print(f"{step} {run_id}: {len(lines)} lines")
    for e in lines[-20:]:
        print(e.get("timestamp", "")[:19], e.get("level"), e.get("event"),
              {k: v for k, v in e.items() if k not in ("timestamp", "level", "event",
                                                        "run_id", "step")})  # fmt: skip

# %% [markdown]
# ## Are new sessions searchable?
# Committee sessions of the last days: protocol registered, extracted, chunked and embedded.

# %%
fresh = q("""select s.committee_session_id, s.start_date::date as day, s.committee_name,
                    d.status as protocol, count(c.chunk_id) as chunks,
                    count(c.chunk_id) filter (where c.embedding is not null) as embedded
             from marts.fct_committee_session s
             left join text.documents d on d.parent_type = 'committee_session'
                  and d.parent_id = s.committee_session_id and d.group_type = 'פרוטוקול ועדה'
             left join text.chunks c on c.doc_id = d.doc_id
             where s.start_date > now() - %(d)s * interval '1 day' and s.start_date < now()
               and s.status_desc <> 'מבוטלת'
             group by 1, 2, 3, 4 order by 2 desc, 3""", {"d": NEW_SESSIONS_DAYS})  # fmt: skip
searchable = fresh[fresh["embedded"] > 0]
print(f"{len(fresh)} held sessions in the last {NEW_SESSIONS_DAYS} days; "
      f"{len(searchable)} searchable; {fresh['protocol'].isna().sum()} without a protocol yet "
      "(the Knesset publishes protocols days to weeks later)")  # fmt: skip
fresh

# %% [markdown]
# ## Checks

# %%
assert set(daily["status"]) <= {"ok", "failed"}
nightly_ok = daily[daily["status"] == "ok"]
print(f"{len(nightly_ok)} successful nightly runs in {DAYS} days")
if len(daily):
    last = daily.iloc[0]
    print(f"last run {last['started_at']:%Y-%m-%d %H:%M}: {last['status']}")
