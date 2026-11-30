"""`knesset daily`: the incremental refresh in order; a failed step blocks only what needs it."""

from types import SimpleNamespace

from typer.testing import CliRunner

from knesset import daily
from knesset.cli import app


def fake(failing: set[str] = frozenset()):
    calls = []

    def runner(cmd, cwd):
        step = cmd[cmd.index("knesset") + 1] if "knesset" in cmd else cmd[3]
        calls.append(cmd)
        return SimpleNamespace(returncode=1 if step in failing else 0)

    return runner, calls


def test_all_steps_run_in_order():
    runner, calls = fake()
    rows = daily.run(runner=runner)
    assert [r["step"] for r in rows] == [name for name, *_ in daily.STEPS]
    assert {r["status"] for r in rows} == {"ok"} and len(calls) == len(daily.STEPS)
    assert calls[-1][-4:] == [
        "build",
        "--select",
        "fct_committee_session_profile+",
        "text_coverage",
    ]


def test_a_failed_step_blocks_only_what_needs_it():
    runner, _ = fake({"extract"})
    status = {r["step"]: r["status"] for r in daily.run(runner=runner)}
    assert status["extract"] == "failed"
    assert status["sync"] == status["dbt"] == status["registry"] == "ok"
    for step in ("chunk", "embed", "links", "structure", "ner", "dbt-profiles"):
        assert status[step] == "blocked", step


def test_skipped_steps_do_not_block():
    runner, calls = fake()
    rows = daily.run({"sync", "ner"}, runner=runner)
    status = {r["step"]: r["status"] for r in rows}
    assert status["sync"] == status["ner"] == "skipped" and status["dbt"] == "ok"
    assert len(calls) == len(daily.STEPS) - 2


def test_extract_runs_in_the_app_container_without_libreoffice(monkeypatch):
    monkeypatch.setenv("SOFFICE", "/no/such/soffice")
    from knesset.config import settings

    settings.cache_clear()
    assert daily.command("extract", ["extract"])[:5] == ["docker", "compose", "exec", "-T", "app"]
    assert daily.command("chunk", ["chunk"])[1:] == ["-m", "knesset", "chunk"]


def test_cli_prints_a_summary_and_fails_when_a_step_failed(db, monkeypatch):
    rows = [{"step": "sync", "status": "ok", "seconds": 1.0, "note": ""},
            {"step": "dbt", "status": "failed", "seconds": 2.0, "note": "exit 1"}]  # fmt: skip
    monkeypatch.setattr(daily, "run", lambda skip: rows)
    from knesset import alert

    sent = []
    monkeypatch.setattr(alert, "send", lambda subject, body: sent.append((subject, body)) or [])
    out = CliRunner().invoke(app, ["daily", "--skip", "ner"])
    assert out.exit_code == 1 and "dbt           failed" in out.output
    assert sent and "dbt: failed exit 1" in sent[0][1]  # the admin is alerted
    from knesset.nb import runs

    assert runs("daily").iloc[0]["status"] == "failed"  # recorded as a failed run
    assert CliRunner().invoke(app, ["daily", "--skip", "nope"]).exit_code == 2
