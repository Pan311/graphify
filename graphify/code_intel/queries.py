"""Query primitives: impact, context, find_symbol.

These are the foundation of the GitNexus-replacement tool surface. They run
directly off the SQLite db; no graph.json reload, no in-memory NetworkX.
"""
from __future__ import annotations

import sqlite3
from collections import deque
from dataclasses import dataclass
from typing import Iterable, Literal


Direction = Literal["upstream", "downstream", "both"]


@dataclass
class ImpactHit:
    node_id: str
    label: str | None
    source_file: str | None
    depth: int
    via_relation: str | None
    via_confidence: str | None
    via_confidence_score: float | None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class ContextEntry:
    node_id: str
    label: str | None
    source_file: str | None
    relation: str | None
    confidence: str | None
    confidence_score: float | None


# ---------------------------------------------------------------------------
# Symbol resolution
# ---------------------------------------------------------------------------

def resolve_symbol(conn: sqlite3.Connection, query: str) -> str | None:
    """Best-effort: turn a user-supplied string into a node id.

    Order: exact id -> exact label -> FTS top hit. Returns None if nothing matches.
    """
    if not query:
        return None
    row = conn.execute("SELECT id FROM nodes WHERE id = ?", (query,)).fetchone()
    if row:
        return row["id"]
    row = conn.execute(
        "SELECT id FROM nodes WHERE label = ? ORDER BY id LIMIT 1", (query,)
    ).fetchone()
    if row:
        return row["id"]
    hits = find_symbol(conn, query, top_k=1)
    return hits[0]["id"] if hits else None


def find_symbol(conn: sqlite3.Connection, query: str, *, top_k: int = 10) -> list[dict]:
    """FTS5 search over node labels + source_file. Falls back to LIKE if FTS
    rejects the query (e.g. malformed quoting).
    """
    if not query.strip():
        return []
    fts_q = _to_fts_query(query)
    try:
        rows = conn.execute(
            "SELECT n.id, n.label, n.file_type, n.source_file, "
            "       bm25(nodes_fts) AS rank "
            "FROM nodes_fts JOIN nodes n ON nodes_fts.id = n.id "
            "WHERE nodes_fts MATCH ? "
            "ORDER BY rank LIMIT ?",
            (fts_q, top_k),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            "SELECT id, label, file_type, source_file, NULL AS rank "
            "FROM nodes WHERE label LIKE ? OR id LIKE ? "
            "LIMIT ?",
            (f"%{query}%", f"%{query}%", top_k),
        ).fetchall()
    return [dict(r) for r in rows]


def _to_fts_query(q: str) -> str:
    # Quote each token to keep `:` `-` `.` from being read as FTS operators.
    tokens = [t for t in q.split() if t]
    return " ".join(f'"{t.replace(chr(34), "")}"' for t in tokens) or '""'


# ---------------------------------------------------------------------------
# Impact / blast radius
# ---------------------------------------------------------------------------

def impact(
    conn: sqlite3.Connection,
    target: str,
    *,
    direction: Direction = "upstream",
    max_depth: int = 3,
    min_confidence_score: float | None = None,
    relations: Iterable[str] | None = None,
) -> dict:
    """BFS from `target` to find affected / depended-on nodes.

    direction:
        upstream   = follow incoming edges  (who depends on this; what breaks if I change it)
        downstream = follow outgoing edges  (what this depends on)
        both       = symmetric

    Returns: {target, target_label, direction, max_depth, hits: list[ImpactHit dict]}
    """
    if direction not in ("upstream", "downstream", "both"):
        raise ValueError(f"direction must be upstream|downstream|both, got {direction!r}")
    if max_depth < 1:
        raise ValueError("max_depth must be >= 1")

    target_id = resolve_symbol(conn, target)
    if target_id is None:
        return {
            "target": target, "target_label": None, "target_id": None,
            "direction": direction, "max_depth": max_depth,
            "hits": [], "warning": f"symbol {target!r} not found",
        }

    target_label = _label_of(conn, target_id)

    relations_set = {r.lower() for r in relations} if relations else None
    visited: dict[str, ImpactHit] = {}
    queue: deque[tuple[str, int]] = deque([(target_id, 0)])

    while queue:
        node, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for hit in _step(conn, node, direction, relations_set, min_confidence_score):
            if hit.node_id == target_id:
                continue
            existing = visited.get(hit.node_id)
            if existing is None or depth + 1 < existing.depth:
                hit.depth = depth + 1
                visited[hit.node_id] = hit
                queue.append((hit.node_id, depth + 1))

    hits = sorted(
        visited.values(),
        key=lambda h: (h.depth, -(h.via_confidence_score or 0), h.label or h.node_id),
    )
    return {
        "target": target,
        "target_id": target_id,
        "target_label": target_label,
        "direction": direction,
        "max_depth": max_depth,
        "hits": [h.as_dict() for h in hits],
    }


def _step(
    conn: sqlite3.Connection,
    node: str,
    direction: Direction,
    relations: set[str] | None,
    min_score: float | None,
) -> list[ImpactHit]:
    """One BFS hop from `node` in the requested direction(s)."""
    out: list[ImpactHit] = []

    def _row_to_hit(row: sqlite3.Row, neighbor_id: str) -> ImpactHit:
        return ImpactHit(
            node_id=neighbor_id,
            label=row["label"],
            source_file=row["source_file"],
            depth=0,  # filled in by caller
            via_relation=row["relation"],
            via_confidence=row["confidence"],
            via_confidence_score=row["confidence_score"],
        )

    if direction in ("upstream", "both"):
        # incoming: edges where target = node, neighbor = source
        rows = conn.execute(
            "SELECT e.source AS neighbor, e.relation, e.confidence, e.confidence_score, "
            "       n.label, n.source_file "
            "FROM edges e LEFT JOIN nodes n ON e.source = n.id "
            "WHERE e.target = ?",
            (node,),
        ).fetchall()
        for r in rows:
            if relations and (r["relation"] or "").lower() not in relations:
                continue
            if min_score is not None and (r["confidence_score"] or 0) < min_score:
                continue
            out.append(_row_to_hit(r, r["neighbor"]))

    if direction in ("downstream", "both"):
        rows = conn.execute(
            "SELECT e.target AS neighbor, e.relation, e.confidence, e.confidence_score, "
            "       n.label, n.source_file "
            "FROM edges e LEFT JOIN nodes n ON e.target = n.id "
            "WHERE e.source = ?",
            (node,),
        ).fetchall()
        for r in rows:
            if relations and (r["relation"] or "").lower() not in relations:
                continue
            if min_score is not None and (r["confidence_score"] or 0) < min_score:
                continue
            out.append(_row_to_hit(r, r["neighbor"]))

    return out


# ---------------------------------------------------------------------------
# Context (360-degree)
# ---------------------------------------------------------------------------

def get_context(conn: sqlite3.Connection, target: str) -> dict:
    """Incoming + outgoing edges grouped by relation."""
    target_id = resolve_symbol(conn, target)
    if target_id is None:
        return {"target": target, "target_id": None, "warning": f"symbol {target!r} not found"}
    label = _label_of(conn, target_id)

    incoming_rows = conn.execute(
        "SELECT e.source AS node_id, n.label, n.source_file, e.relation, "
        "       e.confidence, e.confidence_score "
        "FROM edges e LEFT JOIN nodes n ON e.source = n.id "
        "WHERE e.target = ? "
        "ORDER BY e.relation, n.label",
        (target_id,),
    ).fetchall()

    outgoing_rows = conn.execute(
        "SELECT e.target AS node_id, n.label, n.source_file, e.relation, "
        "       e.confidence, e.confidence_score "
        "FROM edges e LEFT JOIN nodes n ON e.target = n.id "
        "WHERE e.source = ? "
        "ORDER BY e.relation, n.label",
        (target_id,),
    ).fetchall()

    return {
        "target": target,
        "target_id": target_id,
        "target_label": label,
        "incoming": _group_by_relation(incoming_rows),
        "outgoing": _group_by_relation(outgoing_rows),
    }


def _group_by_relation(rows: list[sqlite3.Row]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in rows:
        rel = r["relation"] or "(unknown)"
        out.setdefault(rel, []).append({
            "node_id": r["node_id"],
            "label": r["label"],
            "source_file": r["source_file"],
            "confidence": r["confidence"],
            "confidence_score": r["confidence_score"],
        })
    return out


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _label_of(conn: sqlite3.Connection, node_id: str) -> str | None:
    row = conn.execute("SELECT label FROM nodes WHERE id = ?", (node_id,)).fetchone()
    return row["label"] if row else None
