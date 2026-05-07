"""graph.json -> SQLite loader.

Idempotent: rebuilds the DB from scratch each call (cheap; graph.json is small
and rebuild is bounded by node + edge count, both < 1M for any reasonable
corpus). Incremental updates can come later if rebuild time becomes a problem.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .db import open_db


_NODE_FIELDS = (
    "id", "label", "file_type", "source_file", "source_location",
    "captured_at", "author",
)
_EDGE_FIELDS = (
    "source", "target", "relation", "confidence", "confidence_score",
    "source_file", "weight",
)


def _split_known_unknown(d: dict[str, Any], known: tuple[str, ...]) -> tuple[dict, dict]:
    known_d, extra = {}, {}
    for k, v in d.items():
        (known_d if k in known else extra)[k] = v
    return known_d, extra


def build_db_from_graph(
    graph_path: str | Path,
    db_path: str | Path | None = None,
) -> Path:
    """Read graph.json and (re)build a SQLite db beside it.

    Returns the path to the DB. Default location is graph.json's directory + /graph.db.
    """
    graph_path = Path(graph_path)
    if not graph_path.exists():
        raise FileNotFoundError(
            f"graph.json not found at {graph_path}. "
            f"Run `/graphify .` or `graphify extract` first."
        )
    db_path = Path(db_path) if db_path else graph_path.with_name("graph.db")

    # Wipe any existing DB so we never serve stale data.
    if db_path.exists():
        db_path.unlink()

    with graph_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    nodes = data.get("nodes", [])
    edges = data.get("edges") or data.get("links") or []

    conn = open_db(db_path)
    try:
        _insert_nodes(conn, nodes)
        _insert_edges(conn, edges)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('source_graph', ?)",
            (str(graph_path),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('node_count', ?)",
            (str(len(nodes)),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('edge_count', ?)",
            (str(len(edges)),),
        )
        conn.commit()
    finally:
        conn.close()

    return db_path


def _insert_nodes(conn: sqlite3.Connection, nodes: list[dict]) -> None:
    rows = []
    fts_rows = []
    seen: set[str] = set()
    for n in nodes:
        nid = n.get("id")
        if not nid or nid in seen:
            continue
        seen.add(nid)
        known, extra = _split_known_unknown(n, _NODE_FIELDS)
        rows.append((
            known.get("id"),
            known.get("label"),
            known.get("file_type"),
            known.get("source_file"),
            _stringify(known.get("source_location")),
            known.get("captured_at"),
            known.get("author"),
            json.dumps(extra) if extra else None,
        ))
        fts_rows.append((
            known.get("id"),
            known.get("label") or "",
            known.get("source_file") or "",
        ))
    conn.executemany(
        "INSERT OR REPLACE INTO nodes("
        "id,label,file_type,source_file,source_location,captured_at,author,raw_json"
        ") VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.executemany(
        "INSERT INTO nodes_fts(id,label,source_file) VALUES (?,?,?)",
        fts_rows,
    )


def _insert_edges(conn: sqlite3.Connection, edges: list[dict]) -> None:
    rows = []
    for e in edges:
        src = e.get("source")
        tgt = e.get("target")
        if not src or not tgt:
            continue
        known, extra = _split_known_unknown(e, _EDGE_FIELDS)
        rows.append((
            src,
            tgt,
            known.get("relation"),
            known.get("confidence"),
            _to_float(known.get("confidence_score")),
            known.get("source_file"),
            _to_float(known.get("weight")),
            json.dumps(extra) if extra else None,
        ))
    conn.executemany(
        "INSERT INTO edges("
        "source,target,relation,confidence,confidence_score,source_file,weight,raw_json"
        ") VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )


def _stringify(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    return json.dumps(v)


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
