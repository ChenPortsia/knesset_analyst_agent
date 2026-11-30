"""Backup and restore: a real pg_dump / pg_restore round trip into a fresh database, row counts
checked against the manifest, old backups pruned, no secret in the env template."""

import json
import shutil
import subprocess
from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

from knesset import backup
from knesset.cli import app
from knesset.config import Settings, settings
from knesset.db import connect

pytestmark = pytest.mark.skipif(not shutil.which("pg_dump"), reason="needs pg_dump")
TARGET = "knesset_restore_test"


def fresh(name: str) -> None:
    s = Settings()
    url = f"postgresql://postgres:{s.postgres_password}@{s.db_host}:{s.db_port}/postgres"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f"drop database if exists {name} with (force)")
        conn.execute(f"create database {name}")


def test_backup_then_restore_into_a_fresh_database(db, tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    settings.cache_clear()
    with connect() as conn:
        conn.execute("""insert into text.documents (doc_id, source_table, parent_type, url, status)
                        values ('committee_session:1', 'x', 'committee_session', 'u', 'done')""")
        conn.execute("""insert into text.chunks (doc_id, ord, text, n_tokens, chunk_hash)
                        values ('committee_session:1', 0, 'שלום', 1, 'h')""")
    folder = backup.backup()
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["counts"]["chunks"] == 1 and manifest["counts"]["bills"] is None
    assert (folder / "knesset_test.dump").stat().st_size > 0

    fresh(TARGET)
    result = backup.restore(folder, target=TARGET)
    assert result["mismatches"] == {} and result["counts"]["documents_done"] == 1
    fresh(TARGET)  # leave nothing behind


def test_old_backups_are_pruned_and_secrets_never_copied(db, tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    settings.cache_clear()
    for old in ("2020-01-01_0000", "2020-01-02_0000"):  # two earlier backups
        (tmp_path / old).mkdir()
        (tmp_path / old / "manifest.json").write_text("{}")
    monkeypatch.setattr(backup, "env_names", lambda: ["ANTHROPIC_API_KEY", "DB_NAME"])
    folder = backup.backup(keep=2, runner=lambda cmd, env, check: Path(cmd[-1]).write_bytes(b"x"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2020-01-02_0000", folder.name]
    assert (folder / "env.template").read_text() == "ANTHROPIC_API_KEY=\nDB_NAME=\n"


def test_no_backup_without_room_for_it(db, tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    settings.cache_clear()
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda p: type("U", (), {"free": 1})())
    with pytest.raises(RuntimeError, match="not enough disk space"):
        backup.backup(runner=lambda *a, **k: pytest.fail("must not dump"))
    assert list(tmp_path.iterdir()) == []


def test_a_failed_dump_leaves_no_folder(db, tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    settings.cache_clear()

    def crash(cmd, env, check):
        Path(cmd[-1]).write_bytes(b"half")
        raise subprocess.CalledProcessError(1, cmd)

    with pytest.raises(subprocess.CalledProcessError):
        backup.backup(runner=crash)
    assert list(tmp_path.iterdir()) == []


def test_restore_asks_for_the_database_name(db, tmp_path):
    out = CliRunner().invoke(app, ["restore", str(tmp_path)], input="wrong\n")
    assert out.exit_code == 1 and "cancelled" in out.output
