"""graphify.code_intel — code-intelligence layer on top of Graphify graphs.

Phase 1: SQLite-backed persistence + impact / context / find tools.
Phase 2 (planned): clangd-backed type-resolved C++ call graph.
Phase 3 (planned): hybrid BM25 + local embeddings search.

This subpackage is additive — nothing else in graphify depends on it. If a
graph.db is missing, the existing JSON pipeline keeps working unchanged.
"""

from .db import open_db, schema_version
from .loader import build_db_from_graph
from .queries import find_symbol, get_context, impact

__all__ = [
    "open_db",
    "schema_version",
    "build_db_from_graph",
    "find_symbol",
    "get_context",
    "impact",
]
