"""The incremental refresh in one command (`knesset daily`): every step only handles what is new
since the last run. Each step runs as its own `knesset …` process; a failed step skips only the
steps that need it, and the run ends with a summary. Sync and extract need an Israeli IP;
embed and ner need the `embed` extra (run as `uv run --extra embed knesset daily`)."""

import shutil
import subprocess
import sys
import time
from pathlib import Path

from knesset.config import ROOT, settings

# (name, `knesset` arguments, the steps it needs)
STEPS: list[tuple[str, list[str], list[str]]] = [
    ("sync", ["sync"], []),
    ("dbt", ["dbt", "build"], ["sync"]),
    ("registry", ["registry"], ["sync"]),
    ("extract", ["extract"], ["registry"]),
    ("chunk", ["chunk"], ["extract"]),
    ("embed", ["embed"], ["chunk"]),
    ("links", ["links"], ["chunk", "dbt"]),
    ("structure", ["structure"], ["chunk"]),
    ("ner", ["ner"], ["chunk"]),
    # the committee profiles and text coverage read what `structure` and `embed` just wrote
    (
        "dbt-profiles",
        ["dbt", "build", "--select", "fct_committee_session_profile+", "text_coverage"],
        ["dbt", "structure"],
    ),  # fmt: skip
]


def command(name: str, args: list[str]) -> list[str]:
    """The process for a step: this Python's `knesset`; extract in the app container when
    LibreOffice is not installed here (it converts old .doc files)."""
    if name == "extract" and not (
        shutil.which(settings().soffice) or Path(settings().soffice).exists()
    ):
        return ["docker", "compose", "exec", "-T", "app", "knesset", *args]
    return [sys.executable, "-m", "knesset", *args]


def run(skip: set[str] = frozenset(), runner=subprocess.run) -> list[dict]:
    """Run the steps in order; returns one row per step: ok, failed or skipped, and seconds."""
    status: dict[str, str] = {}
    rows = []
    for name, args, needs in STEPS:
        blocked = [n for n in needs if status.get(n) not in ("ok", "skipped")]
        if name in skip:
            status[name] = "skipped"
            rows.append({"step": name, "status": "skipped", "seconds": 0, "note": "--skip"})
            continue
        if blocked:
            status[name] = "blocked"
            rows.append({"step": name, "status": "blocked", "seconds": 0,
                         "note": f"needs {', '.join(blocked)}"})  # fmt: skip
            continue
        print(f"\n=== {name}: knesset {' '.join(args)}", flush=True)
        started = time.monotonic()
        code = runner(command(name, args), cwd=ROOT).returncode
        status[name] = "ok" if code == 0 else "failed"
        rows.append({"step": name, "status": status[name],
                     "seconds": round(time.monotonic() - started, 1),
                     "note": "" if code == 0 else f"exit {code}"})  # fmt: skip
    return rows
