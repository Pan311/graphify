"""SQLite schema + connection management for the code-intel layer.

Design notes:
- One DB per graph (default `graphify-out/graph.db`, sits next to graph.json).
- WAL mode so reads don't block while we rebuild.
- FTS5 over node labels + source_file for fast symbol lookup.
- raw_json columns preserve fields we don't model explicitly so we can
  round-trip back to graph.json without information loss.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    label TEXT,
    file_type TEXT,
    source_file TEXT,
    source_location TEXT,
    captured_at TEXT,
    author TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_nodes_source_file ON nodes(source_file);
CREATE INDEX IF NOT EXISTS idx_nodes_file_type ON nodes(file_type);

CREATE TABLE IF NOT EXISTS edges (
    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    relation TEXT,
    confidence TEXT,
    confidence_score REAL,
    source_file TEXT,
    weight REAL,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source);
CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target);
CREATE INDEX IF NOT EXISTS idx_edges_relation ON edges(relation);
CREATE INDEX IF NOT EXISTS idx_edges_target_relation ON edges(target, relation);
CREATE INDEX IF NOT EXISTS idx_edges_source_relation ON edges(source, relation);

CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    id UNINDEXED,
    label,
    source_file,
    tokenize='unicode61 remove_diacritics 1'
);
"""


def open_db(path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open (and initialise on first use) a code-intel SQLite database."""
    p = Path(path)
    if read_only:
        if not p.exists():
            raise FileNotFoundError(
                f"code-intel db not found: {p}. "
                f"Run `python -m graphify.code_intel build {p.parent}` to create it."
            )
        # Read-only via URI so concurrent writers don't lock us out.
        uri = f"file:{p.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p))
        conn.executescript(_SCHEMA)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return int(row["value"]) if row else 0
