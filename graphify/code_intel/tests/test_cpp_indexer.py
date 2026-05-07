"""End-to-end clangd integration test.

Skipped automatically when clangd is not on PATH. When it is, this test
spins up clangd against a 3-file C++ fixture, indexes the call graph,
and checks the result via the same SQL queries Phase 1 uses.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from graphify.code_intel.clangd_runner import find_clangd
from graphify.code_intel.cpp_indexer import index_cpp_project
from graphify.code_intel.queries import find_symbol, impact, resolve_symbol
from graphify.code_intel.db import open_db


_HEADER = """\
#pragma once
namespace svc {
class UserService {
public:
    int validate_user(int id);
};
int check_password(int id);
int create_session(int id);
}
"""

_VALIDATE_CPP = """\
#include "userservice.h"
namespace svc {
int UserService::validate_user(int id) {
    int ok = check_password(id);
    if (ok) return create_session(id);
    return 0;
}
int check_password(int id) { return id > 0 ? 1 : 0; }
int create_session(int id) { return id * 100; }
}
"""

_CALLER_CPP = """\
#include "userservice.h"
int handle_login(int id) {
    svc::UserService svc;
    return svc.validate_user(id);
}
"""


def _write_fixture(root: Path) -> None:
    (root / "userservice.h").write_text(_HEADER, encoding="utf-8")
    (root / "userservice.cpp").write_text(_VALIDATE_CPP, encoding="utf-8")
    (root / "caller.cpp").write_text(_CALLER_CPP, encoding="utf-8")
    cdb = [
        {"directory": str(root), "command": "clang++ -std=c++17 -c userservice.cpp",
         "file": "userservice.cpp"},
        {"directory": str(root), "command": "clang++ -std=c++17 -c caller.cpp",
         "file": "caller.cpp"},
    ]
    (root / "compile_commands.json").write_text(json.dumps(cdb), encoding="utf-8")


@unittest.skipUnless(find_clangd(), "clangd not installed; integration test skipped")
class CppIndexerIntegration(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _write_fixture(self.root)
        self.db = self.root / "graphify-out" / "graph.db"

    def tearDown(self) -> None:
        # Best-effort: clangd holds file locks on Windows briefly after close.
        try:
            self.tmp.cleanup()
        except (PermissionError, OSError):
            pass

    def test_indexer_extracts_call_graph(self) -> None:
        stats = index_cpp_project(
            project_root=self.root,
            db_path=self.db,
            compile_db=self.root / "compile_commands.json",
        )
        self.assertGreater(stats.files_processed, 0)
        self.assertGreater(stats.symbols_added, 0)
        self.assertGreater(stats.edges_added, 0)

        conn = open_db(self.db, read_only=True)
        try:
            # validate_user should be discoverable by name
            hits = find_symbol(conn, "validate_user")
            self.assertTrue(any("validate_user" in (h["label"] or "") for h in hits))

            # validate_user upstream should include handle_login
            sym = resolve_symbol(conn, "validate_user")
            self.assertIsNotNone(sym)
            up = impact(conn, sym, direction="upstream", max_depth=2)
            up_labels = {h["label"] for h in up["hits"] if h["label"]}
            self.assertIn("handle_login", up_labels)

            # validate_user downstream should include check_password and create_session
            down = impact(conn, sym, direction="downstream", max_depth=1)
            down_labels = {h["label"] for h in down["hits"] if h["label"]}
            self.assertIn("check_password", down_labels)
            self.assertIn("create_session", down_labels)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
