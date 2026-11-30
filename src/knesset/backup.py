"""Backup and restore (Phase 12): `pg_dump -Fc` of the knesset and Phoenix databases into
backups/<time>/, a manifest of row counts to check a restore against, and the .env variable
names (never their values). Vectors and enrichments move with the dump; nothing is recomputed."""

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import psycopg

from knesset.config import ROOT, settings

COUNTED = [  # (name, SQL): what a restore must bring back
    ("bills", "select count(*) from marts.fct_bill"),
    ("committee_sessions", "select count(*) from marts.fct_committee_session"),
    ("documents_done", "select count(*) from text.documents where status = 'done'"),
    ("chunks", "select count(*) from text.chunks"),
    ("chunks_embedded", "select count(*) from text.chunks where embedding is not null"),
    ("entities", "select count(*) from text.chunk_entities"),
    ("sections", "select count(*) from text.sections"),
    ("ui_users", "select count(*) from app.users"),
]


def admin(db: str) -> tuple[list[str], dict[str, str]]:
    """pg_dump / pg_restore connection arguments as the postgres superuser; the password goes
    in the environment, not on the command line."""
    s = settings()
    args = ["-h", s.db_host, "-p", str(s.db_port), "-U", "postgres", "-d", db]
    return args, os.environ | {"PGPASSWORD": s.postgres_password}


def databases() -> dict[str, int]:
    """The knesset database, and Phoenix's when it exists on the same server, with sizes."""
    s = settings()
    url = f"postgresql://postgres:{s.postgres_password}@{s.db_host}:{s.db_port}/{s.db_name}"
    with psycopg.connect(url, connect_timeout=5) as conn:
        rows = conn.execute(
            "select datname, pg_database_size(datname) from pg_database"
            " where datname = any(%s)", ([s.db_name, "phoenix"],)
        ).fetchall()  # fmt: skip
    sizes = dict(rows)
    return {db: sizes[db] for db in (s.db_name, "phoenix") if db in sizes}


def counts(db: str | None = None) -> dict[str, int | None]:
    """Row counts of COUNTED in a database (None for a table that does not exist)."""
    s = settings()
    url = f"postgresql://postgres:{s.postgres_password}@{s.db_host}:{s.db_port}/{db or s.db_name}"
    out: dict[str, int | None] = {}
    with psycopg.connect(url, connect_timeout=5, autocommit=True) as conn:
        for name, sql in COUNTED:
            try:
                out[name] = conn.execute(sql).fetchone()[0]
            except psycopg.errors.UndefinedTable:
                out[name] = None
    return out


def env_names() -> list[str]:
    path = ROOT / ".env"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [
        ln.split("=", 1)[0].strip() for ln in lines if "=" in ln and not ln.lstrip().startswith("#")
    ]


def backup(keep: int | None = None, runner=subprocess.run) -> Path:
    """Dump the databases into a new folder, write the manifest and the .env names, and keep
    only the newest `keep` backups (BACKUP_KEEP)."""
    s = settings()
    root = s.backup_dir if s.backup_dir.is_absolute() else ROOT / s.backup_dir
    folder = root / datetime.now().strftime("%Y-%m-%d_%H%M")
    sizes = databases()
    root.mkdir(parents=True, exist_ok=True)
    free, need = shutil.disk_usage(root).free, sum(sizes.values())
    if free < need:  # embeddings barely compress: a dump can be close to the database's size
        raise RuntimeError(f"not enough disk space in {root}: {free / 1e9:.1f} GB free, the "
                           f"databases take {need / 1e9:.1f} GB; free space first")  # fmt: skip
    folder.mkdir(parents=True, exist_ok=True)
    dbs = list(sizes)
    try:
        for db in dbs:
            args, env = admin(db)
            runner(["pg_dump", "-Fc", *args, "-f", str(folder / f"{db}.dump")], env=env,
                   check=True)  # fmt: skip
    except BaseException:
        shutil.rmtree(folder)  # no half backup left behind
        raise
    manifest = {"created": datetime.now().isoformat(timespec="seconds"), "databases": dbs,
                "counts": counts()}  # fmt: skip
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))
    (folder / "env.template").write_text("".join(f"{n}=\n" for n in env_names()))
    old = sorted(p for p in root.iterdir() if (p / "manifest.json").exists())
    for stale in old[: max(len(old) - (keep or s.backup_keep), 0)]:
        shutil.rmtree(stale)
    return folder


def restore(folder: Path, target: str | None = None, runner=subprocess.run) -> dict:
    """Replace the database's contents with the backup's (destructive: the CLI asks first) and
    compare row counts with the manifest. Returns {"mismatches": {name: (expected, found)}}."""
    s = settings()
    manifest = json.loads((folder / "manifest.json").read_text())
    for db in manifest["databases"]:
        dest = (target or s.db_name) if db == manifest["databases"][0] else db
        args, env = admin(dest)
        # --clean drops each object before recreating it; warnings about objects that are not
        # there yet are expected on a fresh server, so the counts below are the check
        runner(["pg_restore", "--clean", "--if-exists", *args, str(folder / f"{db}.dump")],
               env=env)  # fmt: skip
    found = counts(target)
    mismatches = {k: (v, found.get(k)) for k, v in manifest["counts"].items() if found.get(k) != v}
    return {"mismatches": mismatches, "counts": found}
