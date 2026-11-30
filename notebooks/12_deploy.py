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
# # 12 · Deploy: post-restore checks
# On the target host after `make restore`: row counts match the backup's manifest, the
# services answer, keyword search works, backups are listed. Free, unless `ASK_AGENTS` is on
# (one paid question, a few cents).
# Run: `uv run jupytext --to ipynb --execute notebooks/12_deploy.py`.

# %% tags=["parameters"]
ASK_AGENTS = False  # one real question through the agents (paid, ~$0.01–0.05)
UI_URL = "http://localhost:8000"

# %%
import json

import httpx
import pandas as pd

from knesset import backup
from knesset.cli import check_agent_ro, check_db, check_phoenix
from knesset.config import ROOT, settings
from knesset.search import search

s = settings()
root = s.backup_dir if s.backup_dir.is_absolute() else ROOT / s.backup_dir

# %% [markdown]
# ## Services

# %%
services = {}
for name, check in (("database", check_db), ("agent_ro", check_agent_ro),
                    ("phoenix", check_phoenix)):  # fmt: skip
    try:
        services[name] = check()
    except Exception as e:  # noqa: BLE001 — shown in the table
        services[name] = f"FAILED {type(e).__name__}: {e}"[:120]
try:
    services["ui"] = f"HTTP {httpx.get(UI_URL, timeout=5).status_code}"
except httpx.HTTPError as e:
    services["ui"] = f"FAILED {type(e).__name__}"
pd.Series(services, name="status").to_frame()

# %% [markdown]
# ## Backups on this host

# %%
manifests = sorted(root.glob("*/manifest.json")) if root.exists() else []
listed = pd.DataFrame([{
    "backup": m.parent.name,
    "created": json.loads(m.read_text())["created"],
    "databases": ", ".join(json.loads(m.read_text())["databases"]),
    "GB": round(sum(f.stat().st_size for f in m.parent.iterdir()) / 1e9, 2),
} for m in manifests])  # fmt: skip
listed

# %% [markdown]
# ## Row counts against the newest backup's manifest

# %%
now = backup.counts()
expected = json.loads(manifests[-1].read_text())["counts"] if manifests else {}
compare = pd.DataFrame({"backup": expected, "here": now})
compare["same"] = (compare["backup"] == compare["here"]) | (
    compare["backup"].isna() & compare["here"].isna()
)  # a table neither has counts as the same
compare

# %% [markdown]
# ## Keyword search (no models needed)

# %%
hits = search("תקציב המדינה", k=3, encode=False)
pd.DataFrame([{"doc": w.doc_id, "date": w.date, "text": w.chunks[0].text[:120]} for w in hits])

# %% [markdown]
# ## One question through the agents (only with `ASK_AGENTS = True`)

# %%
if ASK_AGENTS:
    from knesset import tracing
    from knesset.agents.graph import ask

    tracing.setup()
    *_, (_, result) = ask("כמה הצעות חוק עברו בכנסת ה-25?", user_id="notebook-12")
    print(result["answer"][:500], f"\n${result['usage']['cost_usd']:.3f}")

# %% [markdown]
# ## Checks

# %%
assert not services["database"].startswith("FAILED"), services["database"]
if manifests:  # right after a restore, every count matches; later the nightly refresh adds rows
    print(f"{compare['same'].sum()}/{len(compare)} counts as in {manifests[-1].parent.name}")
assert hits or not now.get("chunks"), "keyword search found nothing in a database with chunks"
