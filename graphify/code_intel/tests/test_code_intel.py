"""End-to-end smoke tests for the code-intel layer.

Builds a tiny synthetic graph, runs the loader, exercises every public query.
Run with: python -m unittest graphify.code_intel.tests.test_code_intel -v
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from graphify.code_intel import (
    build_db_from_graph,
    find_symbol,
    get_context,
    impact,
    open_db,
)
from graphify.code_intel.queries import resolve_symbol


# ---------------------------------------------------------------------------
# Fixture: a tiny "auth subsystem" graph
#
#   handle_login   ──CALLS──>  validate_user
#   handle_register──CALLS──>  validate_user
#   user_controller──CALLS──>  validate_user
#   validate_user  ──CALLS──>  check_password
#   validate_user  ──CALLS──>  create_session
#   auth_router    ──IMPORTS─> handle_login
#
# Plus a doc node referencing validate_user.
# ---------------------------------------------------------------------------

def _fixture() -> dict:
    nodes = [
        {"id": "auth_validate_user",   "label": "validate_user",   "file_type": "code",
         "source_file": "src/auth/validate.py"},
        {"id": "auth_handle_login",    "label": "handle_login",    "file_type": "code",
         "source_file": "src/api/auth.py"},
        {"id": "auth_handle_register", "label": "handle_register", "file_type": "code",
         "source_file": "src/api/auth.py"},
        {"id": "ctrl_user_controller", "label": "UserController",  "file_type": "code",
         "source_file": "src/controllers/user.py"},
        {"id": "auth_check_password",  "label": "check_password",  "file_type": "code",
         "source_file": "src/auth/password.py"},
        {"id": "auth_create_session",  "label": "create_session",  "file_type": "code",
         "source_file": "src/auth/session.py"},
        {"id": "routes_auth_router",   "label": "auth_router",     "file_type": "code",
         "source_file": "src/routes/auth.py"},
        {"id": "doc_auth_design",      "label": "Auth Design Notes", "file_type": "document",
         "source_file": "docs/auth.md"},
    ]
    edges = [
        {"source": "auth_handle_login",    "target": "auth_validate_user",
         "relation": "calls", "confidence": "EXTRACTED", "confidence_score": 0.9},
        {"source": "auth_handle_register", "target": "auth_validate_user",
         "relation": "calls", "confidence": "EXTRACTED", "confidence_score": 0.9},
        {"source": "ctrl_user_controller", "target": "auth_validate_user",
         "relation": "calls", "confidence": "EXTRACTED", "confidence_score": 0.85},
        {"source": "auth_validate_user",   "target": "auth_check_password",
         "relation": "calls", "confidence": "EXTRACTED", "confidence_score": 0.95},
        {"source": "auth_validate_user",   "target": "auth_create_session",
         "relation": "calls", "confidence": "EXTRACTED", "confidence_score": 0.95},
        {"source": "routes_auth_router",   "target": "auth_handle_login",
         "relation": "imports", "confidence": "EXTRACTED", "confidence_score": 1.0},
        {"source": "doc_auth_design",      "target": "auth_validate_user",
         "relation": "references", "confidence": "INFERRED", "confidence_score": 0.6},
    ]
    return {"nodes": nodes, "edges": edges}


class CodeIntelSmoke(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.graph = self.root / "graph.json"
        self.graph.write_text(json.dumps(_fixture()), encoding="utf-8")
        self.db_path = build_db_from_graph(self.graph)
        self.conn = open_db(self.db_path, read_only=True)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    # ---- loader ------------------------------------------------------------

    def test_loader_inserts_all_nodes_and_edges(self) -> None:
        n = self.conn.execute("SELECT COUNT(*) AS c FROM nodes").fetchone()["c"]
        e = self.conn.execute("SELECT COUNT(*) AS c FROM edges").fetchone()["c"]
        self.assertEqual(n, 8)
        self.assertEqual(e, 7)

    def test_loader_rebuilds_idempotently(self) -> None:
        """Calling build twice on the same graph.json should not double rows."""
        # Drop the read-only connection from setUp so Windows lets us unlink.
        self.conn.close()
        build_db_from_graph(self.graph)
        self.conn = open_db(self.db_path, read_only=True)
        n = self.conn.execute("SELECT COUNT(*) AS c FROM nodes").fetchone()["c"]
        e = self.conn.execute("SELECT COUNT(*) AS c FROM edges").fetchone()["c"]
        self.assertEqual((n, e), (8, 7))

    # ---- find_symbol -------------------------------------------------------

    def test_find_by_label(self) -> None:
        rows = find_symbol(self.conn, "validate_user")
        self.assertTrue(rows)
        self.assertEqual(rows[0]["id"], "auth_validate_user")

    def test_find_falls_back_when_fts_query_is_empty(self) -> None:
        self.assertEqual(find_symbol(self.conn, "   "), [])

    # ---- resolve_symbol ----------------------------------------------------

    def test_resolve_by_id_label_or_search(self) -> None:
        self.assertEqual(resolve_symbol(self.conn, "auth_validate_user"), "auth_validate_user")
        self.assertEqual(resolve_symbol(self.conn, "validate_user"),     "auth_validate_user")
        self.assertEqual(resolve_symbol(self.conn, "validate"),          "auth_validate_user")
        self.assertIsNone(resolve_symbol(self.conn, "totally_nonexistent_xyz"))

    # ---- impact ------------------------------------------------------------

    def test_impact_upstream_finds_three_callers_at_depth_1(self) -> None:
        result = impact(self.conn, "validate_user", direction="upstream", max_depth=1)
        ids = {h["node_id"] for h in result["hits"]}
        self.assertEqual(ids, {"auth_handle_login", "auth_handle_register",
                               "ctrl_user_controller", "doc_auth_design"})
        for h in result["hits"]:
            self.assertEqual(h["depth"], 1)

    def test_impact_upstream_depth2_reaches_the_router(self) -> None:
        result = impact(self.conn, "validate_user", direction="upstream", max_depth=2)
        ids = {h["node_id"] for h in result["hits"]}
        self.assertIn("routes_auth_router", ids)
        depths = {h["node_id"]: h["depth"] for h in result["hits"]}
        self.assertEqual(depths["auth_handle_login"], 1)
        self.assertEqual(depths["routes_auth_router"], 2)

    def test_impact_downstream_finds_callees(self) -> None:
        result = impact(self.conn, "validate_user", direction="downstream", max_depth=1)
        ids = {h["node_id"] for h in result["hits"]}
        self.assertEqual(ids, {"auth_check_password", "auth_create_session"})

    def test_impact_relations_filter_excludes_doc_reference(self) -> None:
        result = impact(self.conn, "validate_user", direction="upstream",
                        max_depth=1, relations=["calls"])
        ids = {h["node_id"] for h in result["hits"]}
        self.assertNotIn("doc_auth_design", ids)
        self.assertIn("auth_handle_login", ids)

    def test_impact_min_confidence_filters_inferred(self) -> None:
        result = impact(self.conn, "validate_user", direction="upstream",
                        max_depth=1, min_confidence_score=0.7)
        ids = {h["node_id"] for h in result["hits"]}
        self.assertNotIn("doc_auth_design", ids)  # 0.6 INFERRED — filtered out

    def test_impact_unknown_symbol_returns_warning(self) -> None:
        result = impact(self.conn, "no_such_symbol_xyz")
        self.assertIsNone(result["target_id"])
        self.assertIn("not found", result["warning"])
        self.assertEqual(result["hits"], [])

    def test_impact_validates_direction_and_depth(self) -> None:
        with self.assertRaises(ValueError):
            impact(self.conn, "validate_user", direction="sideways")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            impact(self.conn, "validate_user", max_depth=0)

    # ---- context -----------------------------------------------------------

    def test_context_returns_grouped_in_and_out(self) -> None:
        ctx = get_context(self.conn, "validate_user")
        self.assertIn("calls", ctx["incoming"])
        self.assertIn("references", ctx["incoming"])
        self.assertIn("calls", ctx["outgoing"])
        in_calls = {h["node_id"] for h in ctx["incoming"]["calls"]}
        out_calls = {h["node_id"] for h in ctx["outgoing"]["calls"]}
        self.assertEqual(in_calls, {"auth_handle_login", "auth_handle_register",
                                    "ctrl_user_controller"})
        self.assertEqual(out_calls, {"auth_check_password", "auth_create_session"})


if __name__ == "__main__":
    unittest.main()
