"""Standalone CLI for the code-intel layer.

Usage:
    python -m graphify.code_intel build [graphify-out-dir]
    python -m graphify.code_intel impact <symbol> [--direction upstream|downstream|both]
                                                  [--max-depth N]
                                                  [--min-confidence F]
                                                  [--db PATH]
    python -m graphify.code_intel context <symbol> [--db PATH]
    python -m graphify.code_intel find <query> [--top-k N] [--db PATH]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .db import open_db, schema_version
from .loader import build_db_from_graph
from .queries import find_symbol, get_context, impact


def _default_db(supplied: str | None) -> Path:
    if supplied:
        return Path(supplied)
    return Path("graphify-out") / "graph.db"


def _default_graph(supplied: str | None) -> Path:
    if supplied:
        p = Path(supplied)
        return p / "graph.json" if p.is_dir() else p
    return Path("graphify-out") / "graph.json"


def _cmd_build(args: argparse.Namespace) -> int:
    graph = _default_graph(args.path)
    db = build_db_from_graph(graph, db_path=args.db)
    conn = open_db(db, read_only=True)
    nc = conn.execute("SELECT COUNT(*) AS c FROM nodes").fetchone()["c"]
    ec = conn.execute("SELECT COUNT(*) AS c FROM edges").fetchone()["c"]
    print(f"built {db}  --  {nc} nodes, {ec} edges, schema v{schema_version(conn)}")
    return 0


def _cmd_impact(args: argparse.Namespace) -> int:
    db = _default_db(args.db)
    conn = open_db(db, read_only=True)
    result = impact(
        conn,
        args.symbol,
        direction=args.direction,
        max_depth=args.max_depth,
        min_confidence_score=args.min_confidence,
    )
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    return _print_impact_human(result)


def _cmd_context(args: argparse.Namespace) -> int:
    db = _default_db(args.db)
    conn = open_db(db, read_only=True)
    result = get_context(conn, args.symbol)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    return _print_context_human(result)


def _cmd_find(args: argparse.Namespace) -> int:
    db = _default_db(args.db)
    conn = open_db(db, read_only=True)
    rows = find_symbol(conn, args.query, top_k=args.top_k)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print(f"(no matches for {args.query!r})")
        return 1
    for r in rows:
        loc = f" -- {r['source_file']}" if r.get("source_file") else ""
        print(f"  {r['label'] or r['id']}{loc}")
    return 0


def _cmd_cpp_index(args: argparse.Namespace) -> int:
    from .cpp_indexer import index_cpp_project
    project = Path(args.path).resolve()
    db = Path(args.db) if args.db else project / "graphify-out" / "graph.db"
    db.parent.mkdir(parents=True, exist_ok=True)

    def _progress(i: int, n: int, file: str) -> None:
        print(f"  [{i}/{n}] {file}")

    print(f"[cpp-index] project: {project}")
    print(f"[cpp-index] db:      {db}")
    stats = index_cpp_project(
        project_root=project,
        db_path=db,
        compile_db=args.compile_db,
        max_files=args.max_files,
        progress=_progress,
    )
    print()
    print(f"  files processed: {stats.files_processed}")
    print(f"  files failed:    {stats.files_failed}")
    print(f"  symbols added:   {stats.symbols_added}")
    print(f"  call edges:      {stats.edges_added}")
    return 0 if stats.files_failed == 0 else 1


def _print_impact_human(result: dict) -> int:
    if result.get("warning"):
        print(result["warning"])
        return 1
    label = result.get("target_label") or result["target_id"]
    print(f"TARGET: {label}  ({result['target_id']})")
    print(f"DIRECTION: {result['direction']}   max_depth={result['max_depth']}")
    if not result["hits"]:
        print("  (no impact found)")
        return 0
    by_depth: dict[int, list[dict]] = {}
    for h in result["hits"]:
        by_depth.setdefault(h["depth"], []).append(h)
    for d in sorted(by_depth):
        print(f"\nDepth {d}:")
        for h in by_depth[d]:
            rel = h["via_relation"] or "?"
            conf = h["via_confidence"] or "?"
            score = h["via_confidence_score"]
            score_s = f" {score:.2f}" if isinstance(score, (int, float)) else ""
            file_s = f" -> {h['source_file']}" if h["source_file"] else ""
            label = h["label"] or h["node_id"]
            print(f"  {label} [{rel} {conf}{score_s}]{file_s}")
    return 0


def _print_context_human(result: dict) -> int:
    if result.get("warning"):
        print(result["warning"])
        return 1
    label = result.get("target_label") or result["target_id"]
    print(f"SYMBOL: {label}  ({result['target_id']})")
    for direction in ("incoming", "outgoing"):
        groups = result.get(direction, {})
        if not groups:
            continue
        print(f"\n{direction.upper()}:")
        for rel, items in groups.items():
            print(f"  [{rel}]  ({len(items)})")
            for it in items[:25]:
                file_s = f" -- {it['source_file']}" if it["source_file"] else ""
                print(f"    {it['label'] or it['node_id']}{file_s}")
            if len(items) > 25:
                print(f"    ... and {len(items) - 25} more")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m graphify.code_intel")
    sub = p.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build", help="(re)build SQLite db from graph.json")
    pb.add_argument("path", nargs="?", help="graph.json path or graphify-out dir")
    pb.add_argument("--db", help="output db path (default: <graph dir>/graph.db)")
    pb.set_defaults(func=_cmd_build)

    pi = sub.add_parser("impact", help="blast-radius analysis")
    pi.add_argument("symbol", help="target symbol id, label, or search term")
    pi.add_argument("--direction", choices=["upstream", "downstream", "both"], default="upstream")
    pi.add_argument("--max-depth", type=int, default=3)
    pi.add_argument("--min-confidence", type=float, default=None,
                    help="filter edges by confidence_score >= F")
    pi.add_argument("--db", help="db path (default: graphify-out/graph.db)")
    pi.add_argument("--json", action="store_true")
    pi.set_defaults(func=_cmd_impact)

    pc = sub.add_parser("context", help="360-degree view: incoming + outgoing edges")
    pc.add_argument("symbol")
    pc.add_argument("--db")
    pc.add_argument("--json", action="store_true")
    pc.set_defaults(func=_cmd_context)

    pf = sub.add_parser("find", help="FTS5 symbol search")
    pf.add_argument("query")
    pf.add_argument("--top-k", type=int, default=10)
    pf.add_argument("--db")
    pf.add_argument("--json", action="store_true")
    pf.set_defaults(func=_cmd_find)

    pcpp = sub.add_parser("cpp-index", help="Index a C++ project's call graph via clangd (Phase 2)")
    pcpp.add_argument("path", nargs="?", default=".", help="project root (default: cwd)")
    pcpp.add_argument("--db", help="output db (default: graphify-out/graph.db)")
    pcpp.add_argument("--compile-db", help="path to compile_commands.json (default: <project>/compile_commands.json)")
    pcpp.add_argument("--max-files", type=int, default=None, help="cap files indexed (smoke testing)")
    pcpp.set_defaults(func=_cmd_cpp_index)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
