"""Rebuild db.sqlite3 from the CSV files in data/v2/csv.

    python build_db.py

Needs Python 3.11+ and nothing else (no uv, make or Docker):

  1. creates .venv and installs the dependencies listed in pyproject.toml
  2. runs migrate and build_all against a temporary database file
  3. checks the result, then swaps it in as db.sqlite3

If anything fails, the existing db.sqlite3 is left untouched.
"""

import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import tomllib

HERE = Path(__file__).resolve().parent
TARGET = HERE / "db.sqlite3"
BUILDING = HERE / "db.sqlite3.building"
VENV = HERE / ".venv"

SETTINGS_MODULE = "build_db_settings"
# config.local with only the database path replaced
SETTINGS_SOURCE = """\
import os

from config.local import *  # noqa: F403

DATABASES["default"]["NAME"] = os.environ["BUILD_DB_PATH"]  # noqa: F405
"""
# The build is considered failed if any of these is empty
REQUIRED_TABLES = [
    "pokemon_v2_pokemon",
    "pokemon_v2_pokemonspecies",
    "pokemon_v2_move",
    "pokemon_v2_pokemonmove",
    "pokemon_v2_ability",
    "pokemon_v2_typeefficacy",
]


def run(cmd: list[str | Path], env: dict[str, str] | None = None) -> None:
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=HERE, env=env)


def ensure_venv() -> Path:
    """Return a Python interpreter that has the project dependencies."""
    python = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    with open(HERE / "pyproject.toml", "rb") as f:
        deps = tomllib.load(f)["project"]["dependencies"]
    stamp = VENV / ".build-db-deps"
    digest = hashlib.sha256("\n".join(deps).encode()).hexdigest()
    if not python.exists():
        run([sys.executable, "-m", "venv", VENV])
    if not stamp.exists() or stamp.read_text() != digest:
        run([python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *deps])
        stamp.write_text(digest)
    return python


def verify(db: Path) -> None:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    tables = [
        row[0]
        for row in con.execute("select name from sqlite_master where type = 'table' and name like 'pokemon_v2_%'")
    ]
    counts = {table: con.execute(f'select count(*) from "{table}"').fetchone()[0] for table in tables}
    con.close()
    missing = [table for table in REQUIRED_TABLES if not counts.get(table)]
    if missing:
        raise SystemExit(f"Build failed, empty tables: {', '.join(missing)}")
    for table in REQUIRED_TABLES:
        print(f"  {table}: {counts[table]:,} rows")
    empty = sorted(table for table, count in counts.items() if not count)
    print(f"  {len(tables)} tables, {len(empty)} empty" + (f": {', '.join(empty)}" if empty else ""))


def remove_building() -> None:
    BUILDING.unlink(missing_ok=True)
    Path(f"{BUILDING}-journal").unlink(missing_ok=True)


def main() -> None:
    started = time.time()
    python = ensure_venv()
    remove_building()

    with tempfile.TemporaryDirectory() as settings_dir:
        Path(settings_dir, f"{SETTINGS_MODULE}.py").write_text(SETTINGS_SOURCE)
        env = {
            **os.environ,
            "PYTHONPATH": settings_dir,
            "PYTHONUTF8": "1",
            "BUILD_DB_PATH": str(BUILDING),
        }
        settings = f"--settings={SETTINGS_MODULE}"
        try:
            run([python, "manage.py", "migrate", settings, "--verbosity=0"], env=env)
            # Pass the code with -c: piping it in from PowerShell prepends a BOM,
            # which makes the shell do nothing and still exit with code 0.
            run(
                [
                    python,
                    "manage.py",
                    "shell",
                    settings,
                    "-c",
                    "from data.v2.build import build_all; build_all()",
                ],
                env=env,
            )
            print("Verifying...")
            verify(BUILDING)
        except BaseException:
            remove_building()
            raise

    try:
        os.replace(BUILDING, TARGET)
    except PermissionError:
        raise SystemExit(
            f"Cannot replace {TARGET.name} because another program has it open."
            f" Close it, then rename {BUILDING.name} to {TARGET.name}."
        ) from None
    minutes = (time.time() - started) / 60
    print(f"Done: {TARGET} ({TARGET.stat().st_size / 1e6:.0f} MB, {minutes:.1f} min)")


if __name__ == "__main__":
    main()
