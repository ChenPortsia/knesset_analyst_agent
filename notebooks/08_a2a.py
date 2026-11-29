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
# # 08 · A2A layer
# The analyst and researcher as A2A servers. Start them first, with `AGENT_ANALYST_TOKEN` and
# `AGENT_RESEARCHER_TOKEN` set in `.env`:
# natively (researcher on the GPU) — `uv run knesset a2a-serve analyst` and
# `uv run --extra embed knesset a2a-serve researcher` in two terminals — or `make a2a` (docker).
# Then: agent cards, a raw A2A call from the SDK's generic client, streaming progress, the
# same questions in `local` and `a2a` mode (answers, latency, cost), and one trace across
# services. **Paid** (Claude API), capped at `MAX_NOTEBOOK_USD`.

# %% tags=["parameters"]
MAX_NOTEBOOK_USD = 2.0
QUESTIONS = [
    "כמה הצעות חוק עברו בכנסת ה-25?",
    "Which committees held the most sessions in the 25th Knesset?",
    "מה נאמר בוועדת החוץ והביטחון על גיוס חרדים?",
    "How did the factions vote on the 2025 state budget law?",
    "כמה מזמן הדיונים של ועדת הכספים הוקדש לחוק התקציב לשנת 2025?",
    "Which MKs spoke most about the cost of living (יוקר המחיה)?",
    "אילו ארגונים הופיעו הכי הרבה בוועדת העבודה והרווחה?",
    "What were the main arguments in the debate on construction waste (פסולת בניין)?",
    "אילו משרדי ממשלה קיבלו הכי הרבה שאילתות בכנסת ה-25?",
    "מה אמרו חברי הכנסת על החטופים בעזה במליאה?",
]

# %%
import os
import time

import httpx
import pandas as pd
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_data_parts, new_data_message
from a2a.types import Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict

from knesset import tracing
from knesset.agents import a2a
from knesset.agents.graph import ask
from knesset.config import settings

tracing.setup()
tracing.instrument_llm()
s = settings()
URLS = {"analyst": s.agent_analyst_url, "researcher": s.agent_researcher_url}
TOKENS = {"analyst": s.agent_analyst_token, "researcher": s.agent_researcher_token}
assert all(TOKENS.values()), "set AGENT_ANALYST_TOKEN and AGENT_RESEARCHER_TOKEN in .env"
spent = 0.0

# %% [markdown]
# ## 1 · Agent cards (public, at the spec's well-known path)

# %%
cards = {a: httpx.get(u + a2a.CARD_PATH, timeout=10).json() for a, u in URLS.items()}
pd.DataFrame([{"agent": a, "name": c["name"], "skill": c["skills"][0]["id"],
               "streaming": c["capabilities"]["streaming"],
               "auth": list(c["securitySchemes"]), "url": c["supportedInterfaces"][0]["url"]}
              for a, c in cards.items()])  # fmt: skip

# %% [markdown]
# ## 2 · A raw A2A call from the SDK's generic client, streaming
# Not our orchestrator: an AgentTask as a JSON data part, the progress updates as they come,
# the AgentResult artifact at the end. A wrong token is refused.

# %%
assert httpx.post(URLS["analyst"], json={}, timeout=10).status_code == 401


async def raw_call(agent: str, task: dict) -> tuple[list[str], dict]:
    headers = {"Authorization": f"Bearer {TOKENS[agent]}"}
    async with httpx.AsyncClient(headers=headers, timeout=200) as http:
        card = await A2ACardResolver(httpx_client=http, base_url=URLS[agent]).get_agent_card()
        client = await create_client(card, ClientConfig(streaming=True, httpx_client=http))
        message = new_data_message(task, role=Role.ROLE_USER)
        updates, result = [], {}
        async for event in client.send_message(SendMessageRequest(message=message)):
            if event.HasField("status_update"):
                parts = MessageToDict(event.status_update.status.message).get("parts", [])
                updates += [f"{time.strftime('%X')} {p.get('text', '')}" for p in parts]
            if event.HasField("artifact_update"):
                result = a2a.ints(get_data_parts(event.artifact_update.artifact.parts)[0])
        await client.close()
        return updates, result


# Jupyter already runs an event loop: run_sync runs the call in its own thread
updates, result = a2a.run_sync(lambda: raw_call("analyst", {
    "task_id": "nb08", "agent": "analyst",
    "instruction": "How many bills passed in Knesset 25? One number, with the SQL."}))  # fmt: skip
spent += result["usage"]["cost_usd"]
print("\n".join(updates))
assert result.get("error") is None and result["findings"], f"analyst error: {result.get('error')}"
print(result["findings"][0]["claim"], "|", result["findings"][0]["evidence"][0]["ref"])

# %% [markdown]
# ## 3 · The same questions, local vs a2a
# Only `AGENT_<NAME>_MODE` changes; the orchestrator code is the same.


# %%
def run_mode(mode: str) -> list[dict]:
    global spent
    os.environ["AGENT_ANALYST_MODE"] = os.environ["AGENT_RESEARCHER_MODE"] = mode
    settings.cache_clear()
    rows = []
    for question in QUESTIONS:
        if spent + s.agent_max_cost_usd > MAX_NOTEBOOK_USD:
            print(f"skipped: ${spent:.2f} spent, cap ${MAX_NOTEBOOK_USD}")
            break
        *_, (_, r) = ask(question, user_id=f"notebook-08-{mode}", tags=["nb08", mode])
        spent += r["usage"]["cost_usd"]
        rows.append({"mode": mode, "question": question, "answer": r["answer"],
                     "sources": len(r["sources"]), "verdict": (r["verdict"] or {}).get("status"),
                     "cost": r["usage"]["cost_usd"], "seconds": r["usage"]["seconds"],
                     "trace_id": r["trace_id"]})  # fmt: skip
    return rows


runs = pd.DataFrame(run_mode("local") + run_mode("a2a"))
saved = s.log_dir / "notebook08" / f"{time.strftime('%Y-%m-%d_%H%M')}.csv"
saved.parent.mkdir(parents=True, exist_ok=True)
runs.to_csv(saved, index=False)  # a failing check later never loses the paid runs
print(f"runs saved to {saved}")
os.environ["AGENT_ANALYST_MODE"] = os.environ["AGENT_RESEARCHER_MODE"] = "local"
settings.cache_clear()
both = runs.pivot(index="question", columns="mode", values=["cost", "seconds", "sources"])
print(f"spent ${spent:.2f}")
both

# %%
summary = runs.groupby("mode")[["cost", "seconds", "sources"]].mean().round(3)
summary.loc["a2a − local"] = summary.loc["a2a"] - summary.loc["local"]
summary

# %% [markdown]
# Answers side by side (the models are not deterministic, so wording differs; the numbers and
# sources should agree).

# %%
pd.set_option("display.max_colwidth", 400)
runs.pivot(index="question", columns="mode", values="answer")

# %%
errors = runs[(runs["mode"] == "a2a") & runs["answer"].str.contains("a2a:", regex=False)]
assert errors.empty, errors
assert (runs.groupby("mode")["sources"].apply(lambda x: (x > 0).mean()) >= 0.8).all()

# %% [markdown]
# ## 4 · One trace across services
# Where the orchestrator called a remote agent (`a2a.<agent>` span), that server's
# `agent.<agent>` span (another process) must be in the same trace. Questions routed only to
# local agents (summarizer, verifier) have no A2A call.

# %%
tracing.flush()
stitched = []
for question, trace_id in runs.loc[runs["mode"] == "a2a", ["question", "trace_id"]].values:
    names = tracing.span_names(trace_id)
    # our spans only: the SDK traces its own internals as a2a.client… / a2a.server…
    remote = sorted(a for a in a2a.AGENTS if f"a2a.{a}" in names)
    served = sorted(a for a in a2a.AGENTS if f"agent.{a}" in names)
    stitched.append({"question": question[:60], "remote calls": remote,
                     "server spans": [a for a in served if a in remote],
                     "trace": tracing.trace_link(trace_id)})  # fmt: skip
stitched = pd.DataFrame(stitched)
print(stitched.to_string())
called = stitched[stitched["remote calls"].str.len() > 0]
assert len(called), "no question called a remote agent"
missing = called[called["remote calls"] != called["server spans"]]
assert missing.empty, f"server spans missing from these traces:\n{missing.to_string()}"
stitched
