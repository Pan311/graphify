"""C++ project indexer: clangd -> Graphify SQLite.

Drives clangd over the files listed in `compile_commands.json`, extracts
function/method symbols + call edges via the LSP call-hierarchy API, and
writes the result into the same `graph.db` used by Phase 1.

Design choices:
- We extract only function-like symbols (Function, Method, Constructor).
  Classes/structs are stored as containers but produce no edges directly;
  call edges are between functions, which is what `impact` actually traverses.
- Edges are tagged `extractor='clangd'` so a tree-sitter graph and a
  clangd graph can coexist in the same DB and downstream tools can filter.
- Confidence is hardcoded `EXTRACTED` / score 0.95 because clangd has
  semantic understanding (heritage, this/self, types) — these are not
  pattern-matched edges.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .clangd_runner import CallHierarchyItem, Clangd
from .db import open_db
from .lsp_client import LspClient


# LSP SymbolKind values we treat as "callable"
_CALLABLE_KINDS = {12, 6, 9}   # Function, Method, Constructor


@dataclass
class IndexStats:
    files_processed: int = 0
    files_failed: int = 0
    symbols_added: int = 0
    edges_added: int = 0


# ---------------------------------------------------------------------------
# Schema additions (additive — won't disturb Phase 1 data)
# ---------------------------------------------------------------------------

_SCHEMA_ADDITIONS = """
-- Optional columns, added if missing. SQLite allows ALTER TABLE ADD COLUMN
-- but does not gate it on existence, so we guard with a query.
"""


def _ensure_extra_columns(conn: sqlite3.Connection) -> None:
    """Add `kind` to nodes and `extractor` to edges if not present."""
    node_cols = {r["name"] for r in conn.execute("PRAGMA table_info(nodes)").fetchall()}
    if "kind" not in node_cols:
        conn.execute("ALTER TABLE nodes ADD COLUMN kind TEXT")
    edge_cols = {r["name"] for r in conn.execute("PRAGMA table_info(edges)").fetchall()}
    if "extractor" not in edge_cols:
        conn.execute("ALTER TABLE edges ADD COLUMN extractor TEXT")
    conn.commit()


# ---------------------------------------------------------------------------
# Compile-database discovery
# ---------------------------------------------------------------------------

def _read_compile_db(path: Path) -> list[str]:
    """Return the list of source files in compile_commands.json."""
    if not path.exists():
        raise FileNotFoundError(
            f"compile_commands.json not found at {path}.\n"
            f"For Unreal Engine: run UnrealBuildTool with -mode=GenerateClangDatabase.\n"
            f"For CMake projects:  add -DCMAKE_EXPORT_COMPILE_COMMANDS=ON.\n"
            f"For everything else: bear, intercept-build, or compiledb -n make."
        )
    entries = json.loads(path.read_text(encoding="utf-8"))
    files = []
    seen: set[str] = set()
    for e in entries:
        f = e.get("file")
        if not f:
            continue
        # Resolve relative to compile_commands.json's `directory` if present.
        if not Path(f).is_absolute():
            d = e.get("directory")
            if d:
                f = str(Path(d) / f)
        f = str(Path(f).resolve())
        if f not in seen:
            seen.add(f)
            files.append(f)
    return files


# ---------------------------------------------------------------------------
# Indexer
# ---------------------------------------------------------------------------

def index_cpp_project(
    project_root: str | Path,
    db_path: str | Path,
    *,
    compile_db: str | Path | None = None,
    max_files: int | None = None,
    progress: Any = None,
) -> IndexStats:
    """Index a C++ project's call graph into SQLite via clangd.

    Args:
        project_root:  directory containing the source
        db_path:       SQLite db path (Phase 1 graph.db is fine; this is additive)
        compile_db:    path to compile_commands.json. Defaults to <project_root>/compile_commands.json.
        max_files:     optional cap (useful for smoke tests on giant projects)
        progress:      optional callable(int, int, str) -> None invoked per file
    """
    project_root = Path(project_root).resolve()
    db_path = Path(db_path)
    cdb = Path(compile_db) if compile_db else (project_root / "compile_commands.json")
    files = _read_compile_db(cdb)
    if max_files is not None:
        files = files[:max_files]

    conn = open_db(db_path)
    _ensure_extra_columns(conn)
    stats = IndexStats()
    try:
        with Clangd(project_root) as cd:
            for i, file in enumerate(files, 1):
                if progress:
                    progress(i, len(files), file)
                try:
                    n_syms, n_edges = _index_one_file(cd, conn, file)
                    stats.symbols_added += n_syms
                    stats.edges_added += n_edges
                    stats.files_processed += 1
                except Exception as exc:  # pragma: no cover (depends on clangd)
                    stats.files_failed += 1
                    if progress:
                        progress(i, len(files), f"{file}  [SKIP: {exc}]")
                # Free clangd memory: close the doc once we've harvested it
                cd.close_document(file)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('cpp_index_files', ?)",
            (str(stats.files_processed),),
        )
        conn.commit()
    finally:
        conn.close()
    return stats


def _index_one_file(cd: Clangd, conn: sqlite3.Connection, file: str) -> tuple[int, int]:
    """Index one C++ source file. Returns (symbols_added, edges_added)."""
    syms = cd.document_symbols(file)
    callable_positions = list(_walk_callables(syms))
    if not callable_positions:
        return (0, 0)

    n_syms = 0
    n_edges = 0

    # First pass: insert callable nodes.
    for sym in callable_positions:
        node_id = _node_id_for(file, sym)
        n_syms += _insert_node(
            conn,
            node_id=node_id,
            label=sym["name"],
            kind=_kind_name(sym["kind"]),
            source_file=_relpath(file),
            source_location=f"{sym['range']['start']['line']}:{sym['range']['start']['character']}",
        )

    # Second pass: for each callable, ask clangd for incoming + outgoing calls.
    for sym in callable_positions:
        node_id = _node_id_for(file, sym)
        sel = sym.get("selectionRange") or sym["range"]
        line = int(sel["start"]["line"])
        col = int(sel["start"]["character"])
        try:
            items = cd.prepare_call_hierarchy(file, line, col)
        except Exception:
            continue
        if not items:
            continue
        chi = items[0]

        # Outgoing edges (this -> callee)
        try:
            for callee in cd.outgoing_calls(chi):
                callee_path = LspClient.uri_to_path(callee.uri)
                callee_id = _node_id_for(callee_path, _chi_to_sym(callee))
                _insert_node_minimal(conn, callee_id, callee.name,
                                     _kind_name(callee.kind), _relpath(callee_path),
                                     f"{callee.range_start_line}:{callee.range_start_char}")
                if _insert_edge(conn, source=node_id, target=callee_id, file=file):
                    n_edges += 1
        except Exception:
            pass

        # Incoming edges (caller -> this). We'd discover most of these via
        # outgoing scans on the callers, but a small project may not visit
        # every caller, so we record them too. Duplicates are OK because of
        # the (source, target, relation, source_file) uniqueness check.
        try:
            for caller in cd.incoming_calls(chi):
                caller_path = LspClient.uri_to_path(caller.uri)
                caller_id = _node_id_for(caller_path, _chi_to_sym(caller))
                _insert_node_minimal(conn, caller_id, caller.name,
                                     _kind_name(caller.kind), _relpath(caller_path),
                                     f"{caller.range_start_line}:{caller.range_start_char}")
                if _insert_edge(conn, source=caller_id, target=node_id, file=caller_path):
                    n_edges += 1
        except Exception:
            pass

    conn.commit()
    return n_syms, n_edges


# ---------------------------------------------------------------------------
# Symbol walking
# ---------------------------------------------------------------------------

def _walk_callables(syms: Iterable[dict]) -> Iterable[dict]:
    """Yield every Function / Method / Constructor in the (possibly nested) symbol tree."""
    for s in syms:
        kind = int(s.get("kind") or 0)
        if kind in _CALLABLE_KINDS:
            yield s
        for child in s.get("children") or []:
            yield from _walk_callables([child])


def _kind_name(kind: int) -> str:
    return {12: "function", 6: "method", 9: "constructor",
            5: "class", 23: "struct"}.get(kind, f"kind_{kind}")


def _chi_to_sym(item: CallHierarchyItem) -> dict:
    """Make a CallHierarchyItem look like a DocumentSymbol for _node_id_for."""
    return {
        "name": item.name,
        "kind": item.kind,
        "range": {"start": {"line": item.range_start_line, "character": item.range_start_char}},
    }


def _node_id_for(file: str, sym: dict) -> str:
    """Stable id: <file-stem>_<symbol-name>_<line>. Lowercase, alnum + underscore."""
    import re
    stem = Path(file).stem
    name = sym.get("name") or "anon"
    line = (sym.get("range", {}).get("start", {}) or {}).get("line", 0)
    raw = f"{stem}_{name}_{line}"
    return re.sub(r"[^a-z0-9_]+", "_", raw.lower()).strip("_")


def _relpath(path: str) -> str:
    """Best-effort relative path for storage. Falls back to absolute."""
    try:
        return str(Path(path).relative_to(Path.cwd()))
    except ValueError:
        return path


# ---------------------------------------------------------------------------
# DB writes
# ---------------------------------------------------------------------------

def _insert_node(conn: sqlite3.Connection, *, node_id: str, label: str, kind: str,
                 source_file: str, source_location: str) -> int:
    """INSERT OR IGNORE a node. Returns 1 if inserted, 0 if it already existed."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO nodes(id, label, file_type, source_file, source_location, kind) "
        "VALUES (?, ?, 'code', ?, ?, ?)",
        (node_id, label, source_file, source_location, kind),
    )
    if cur.rowcount > 0:
        conn.execute(
            "INSERT INTO nodes_fts(id, label, source_file) VALUES (?, ?, ?)",
            (node_id, label, source_file),
        )
        return 1
    return 0


def _insert_node_minimal(conn: sqlite3.Connection, node_id: str, label: str, kind: str,
                         source_file: str, source_location: str) -> None:
    """Like _insert_node but tolerant of pre-existing rows from another extractor."""
    _insert_node(conn, node_id=node_id, label=label, kind=kind,
                 source_file=source_file, source_location=source_location)


def _insert_edge(conn: sqlite3.Connection, *, source: str, target: str, file: str) -> bool:
    """Insert a CALLS edge unless a duplicate already exists. Returns True if inserted."""
    existing = conn.execute(
        "SELECT 1 FROM edges WHERE source=? AND target=? AND relation='calls' AND extractor='clangd' "
        "LIMIT 1",
        (source, target),
    ).fetchone()
    if existing:
        return False
    conn.execute(
        "INSERT INTO edges(source, target, relation, confidence, confidence_score, source_file, "
        "weight, extractor) VALUES (?, ?, 'calls', 'EXTRACTED', 0.95, ?, 1.0, 'clangd')",
        (source, target, _relpath(file)),
    )
    return True
