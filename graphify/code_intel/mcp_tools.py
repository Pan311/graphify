"""MCP tool surface for the code-intel layer.

Imported lazily by graphify.serve. If `graph.db` doesn't exist, the
registration step prints a hint and skips — the existing MCP tools keep
working unchanged.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .db import open_db
from .queries import find_symbol, get_context, impact


def tool_definitions(types_module) -> list:
    """Return MCP Tool descriptors for the code-intel tools.

    Takes the `types` module from mcp at call time so we don't import mcp
    eagerly (this module is imported by serve.py inside an mcp-already-loaded
    context).
    """
    return [
        types_module.Tool(
            name="impact",
            description=(
                "Blast-radius analysis. Find what depends on (or is depended on by) a "
                "symbol, grouped by graph distance. Use upstream before editing to see "
                "what might break; downstream to see what a symbol relies on."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Target symbol id, label, or search term"},
                    "direction": {
                        "type": "string",
                        "enum": ["upstream", "downstream", "both"],
                        "default": "upstream",
                    },
                    "max_depth": {"type": "integer", "default": 3, "minimum": 1, "maximum": 8},
                    "min_confidence_score": {"type": "number", "description": "Filter edges by confidence_score >= this"},
                    "relations": {
                        "type": "array", "items": {"type": "string"},
                        "description": "Optional whitelist of relation types (e.g. ['calls','imports'])",
                    },
                },
                "required": ["symbol"],
            },
        ),
        types_module.Tool(
            name="context",
            description="360-degree view of a symbol: incoming and outgoing edges grouped by relation.",
            inputSchema={
                "type": "object",
                "properties": {"symbol": {"type": "string"}},
                "required": ["symbol"],
            },
        ),
        types_module.Tool(
            name="find_symbol",
            description="FTS5 symbol search. Use to disambiguate before calling impact/context.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "default": 10, "minimum": 1, "maximum": 100},
                },
                "required": ["query"],
            },
        ),
    ]


def make_handlers(db_path: str | Path) -> dict[str, Callable[[dict], str]]:
    """Build the {tool_name: handler} dict that serve.py merges into _handlers.

    Each call opens a fresh read-only connection — sqlite3 connections aren't
    safe to share across asyncio tasks, and these queries are short.
    """
    db_path = Path(db_path)

    def _impact(args: dict) -> str:
        with open_db(db_path, read_only=True) as conn:
            result = impact(
                conn,
                args["symbol"],
                direction=args.get("direction", "upstream"),
                max_depth=int(args.get("max_depth", 3)),
                min_confidence_score=args.get("min_confidence_score"),
                relations=args.get("relations"),
            )
        return _format_impact(result)

    def _context(args: dict) -> str:
        with open_db(db_path, read_only=True) as conn:
            result = get_context(conn, args["symbol"])
        return _format_context(result)

    def _find(args: dict) -> str:
        with open_db(db_path, read_only=True) as conn:
            rows = find_symbol(conn, args["query"], top_k=int(args.get("top_k", 10)))
        if not rows:
            return f"(no matches for {args['query']!r})"
        lines = []
        for r in rows:
            loc = f" -- {r['source_file']}" if r.get("source_file") else ""
            lines.append(f"  {r['label'] or r['id']}{loc}")
        return "\n".join(lines)

    return {"impact": _impact, "context": _context, "find_symbol": _find}


# ---------- formatters --------------------------------------------------

def _format_impact(result: dict) -> str:
    if result.get("warning"):
        return result["warning"]
    label = result.get("target_label") or result["target_id"]
    out = [f"TARGET: {label}  ({result['target_id']})",
           f"DIRECTION: {result['direction']}   max_depth={result['max_depth']}"]
    if not result["hits"]:
        out.append("(no impact found)")
        return "\n".join(out)
    by_depth: dict[int, list[dict]] = {}
    for h in result["hits"]:
        by_depth.setdefault(h["depth"], []).append(h)
    for d in sorted(by_depth):
        out.append(f"\nDepth {d}:")
        for h in by_depth[d]:
            rel = h["via_relation"] or "?"
            conf = h["via_confidence"] or "?"
            score = h["via_confidence_score"]
            score_s = f" {score:.2f}" if isinstance(score, (int, float)) else ""
            file_s = f" -> {h['source_file']}" if h["source_file"] else ""
            out.append(f"  {h['label'] or h['node_id']} [{rel} {conf}{score_s}]{file_s}")
    return "\n".join(out)


def _format_context(result: dict) -> str:
    if result.get("warning"):
        return result["warning"]
    label = result.get("target_label") or result["target_id"]
    out = [f"SYMBOL: {label}  ({result['target_id']})"]
    for direction in ("incoming", "outgoing"):
        groups = result.get(direction, {})
        if not groups:
            continue
        out.append(f"\n{direction.upper()}:")
        for rel, items in groups.items():
            out.append(f"  [{rel}]  ({len(items)})")
            for it in items[:25]:
                file_s = f" -- {it['source_file']}" if it["source_file"] else ""
                out.append(f"    {it['label'] or it['node_id']}{file_s}")
            if len(items) > 25:
                out.append(f"    ... and {len(items) - 25} more")
    return "\n".join(out)
