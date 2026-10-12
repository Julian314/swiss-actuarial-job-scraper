"""Schema creation and forward-only migrations keyed on PRAGMA user_version."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 1


def _v1(conn: sqlite3.Connection) -> None:
    conn.executescript(resources.files("actjobs.db").joinpath("schema.sql").read_text("utf-8"))


# Append future migrations here: version -> function. Never edit a released migration.
MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {1: _v1}


def connect(path: Path | str, *, readonly: bool = False) -> sqlite3.Connection:
    path = Path(path)
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")  # lets the Discord bot read during a scrape
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema v{current} is newer than this code (v{SCHEMA_VERSION}); upgrade actjobs"
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        with conn:
            MIGRATIONS[version](conn)
            conn.execute(f"PRAGMA user_version={version}")
    return SCHEMA_VERSION
