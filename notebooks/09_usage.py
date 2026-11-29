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
# # 09 · UI usage
# Free (reads the database and Phoenix). UI users and their limits, questions and cost per user
# and day, cost per agent from the traces of UI questions, and feedback with links to traces.
# Run: `uv run jupytext --to ipynb --execute notebooks/09_usage.py` (Phoenix and the db up).

# %% tags=["parameters"]
N_TRACES = 300  # recent questions read from Phoenix

# %%
import json

import httpx
import pandas as pd

from knesset.tracing import recent_questions, trace_link
from knesset.ui import users

pd.set_option("display.max_colwidth", 120)

# %% [markdown]
# ## Users this month: questions, cost, limits, feedback

# %%
per_user = pd.DataFrame(users.usage_report())
per_user

# %% [markdown]
# ## Questions and cost per day

# %%
daily = pd.DataFrame(users.rows(
    """select g.day, u.email, g.questions, g.cost_usd from app.usage g
       join app.users u using (user_id) order by g.day desc, u.email limit 200"""
))  # fmt: skip
daily

# %% [markdown]
# ## Cost per agent (UI questions in Phoenix)
# Each question's trace carries its cost per step (`cost_by_step`: plan, the specialists,
# draft, verifier, revise). UI questions have `user_id` = `ui-<user number>`.

# %%
emails = {
    f"ui-{r['user_id']}": r["email"] for r in users.rows("select user_id, email from app.users")
}
try:
    recent = recent_questions(N_TRACES)
except httpx.HTTPError as e:
    print(f"Phoenix not reachable ({type(e).__name__}): no cost per agent")
    recent = []
traces = [q for q in recent if str(q.get("user_id", "")).startswith("ui-")]
rows = [
    {"user": emails.get(q["user_id"], q["user_id"]), "step": step, "usd": usd}
    for q in traces
    for step, usd in json.loads(q.get("cost_by_step") or "{}").items()
]
by_agent = pd.DataFrame(rows, columns=["user", "step", "usd"])
print(f"{len(traces)} UI questions in the last {N_TRACES} traces")
by_agent.pivot_table(
    index="user", columns="step", values="usd", aggfunc="sum", margins=True, fill_value=0
).round(4) if len(by_agent) else by_agent

# %% [markdown]
# ## Feedback, newest first, with the trace of each rated answer

# %%
fb = pd.DataFrame(users.feedback_report(100))
if len(fb):
    fb["trace"] = fb["trace_id"].map(lambda t: trace_link(t) if t else "")
    print(
        f"{(fb['rating'] > 0).sum()} up, {(fb['rating'] < 0).sum()} down; "
        f"{fb['trace_id'].notna().mean():.0%} linked to a trace"
    )
fb

# %% [markdown]
# ## Checks

# %%
assert len(per_user), "no UI users: add one with `knesset user add`"
assert (per_user["questions"] >= 0).all()
assert set(by_agent["step"]) <= {"plan", "analyst", "researcher", "summarizer", "draft",
                                 "verifier", "revise"}  # fmt: skip
