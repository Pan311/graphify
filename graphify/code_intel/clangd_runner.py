"""clangd subprocess wrapper.

Spawns clangd, drives the LSP handshake, exposes the queries we need:
  - document_symbols(file)
  - prepare_call_hierarchy(file, line, col)
  - incoming_calls(item) / outgoing_calls(item)

Why call hierarchy and not just `references`:
  - Call hierarchy returns *callable* relationships only (functions calling
    functions). References match every textual mention, including comments
    and string literals. For impact analysis we want the former.
  - Call hierarchy is what IDEs use for "find all callers" — clangd has been
    optimised for it specifically.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .lsp_client import LspClient, LspError


@dataclass(frozen=True)
class CallHierarchyItem:
    """A subset of LSP CallHierarchyItem we care about."""
    name: str
    kind: int            # LSP SymbolKind: 12=Function 6=Method 9=Constructor ...
    uri: str
    range_start_line: int
    range_start_char: int
    detail: str | None = None
    raw: dict | None = None  # original LSP payload (round-trip)

    @classmethod
    def from_lsp(cls, item: dict) -> "CallHierarchyItem":
        rng = item.get("selectionRange") or item.get("range") or {}
        start = rng.get("start") or {}
        return cls(
            name=item.get("name") or "",
            kind=int(item.get("kind") or 0),
            uri=item.get("uri") or "",
            range_start_line=int(start.get("line") or 0),
            range_start_char=int(start.get("character") or 0),
            detail=item.get("detail"),
            raw=item,
        )


def find_clangd() -> str | None:
    """Locate clangd on PATH or in common Windows install spots.

    Returns the absolute path to clangd, or None if not found.
    """
    p = shutil.which("clangd")
    if p:
        return p
    candidates = []
    if os.name == "nt":
        candidates += [
            r"C:\Program Files\LLVM\bin\clangd.exe",
            r"C:\LLVM\bin\clangd.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\LLVM\bin\clangd.exe"),
            r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Tools\Llvm\x64\bin\clangd.exe",
            r"C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Tools\Llvm\x64\bin\clangd.exe",
            r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Tools\Llvm\x64\bin\clangd.exe",
        ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


class Clangd:
    """Context-managed clangd session.

    Usage:
        with Clangd(project_root="path/to/repo") as cd:
            cd.open_document("path/to/file.cpp")
            items = cd.prepare_call_hierarchy("path/to/file.cpp", line=10, character=5)
            callers = cd.incoming_calls(items[0])
    """

    def __init__(
        self,
        project_root: str | os.PathLike,
        *,
        clangd_path: str | None = None,
        extra_args: list[str] | None = None,
        request_timeout: float = 60.0,
        log_to_stderr: bool = False,
    ) -> None:
        clangd_path = clangd_path or find_clangd()
        if not clangd_path:
            raise FileNotFoundError(
                "clangd not found. Install LLVM (https://releases.llvm.org/) or run "
                "setup-clangd.ps1 in the Graphify repo, then ensure clangd.exe is on PATH."
            )
        self._clangd_path = clangd_path
        self._project_root = Path(project_root).resolve()
        self._extra_args = list(extra_args or [])
        self._request_timeout = request_timeout
        self._log_to_stderr = log_to_stderr
        self._proc: subprocess.Popen | None = None
        self._client: LspClient | None = None
        self._opened: set[str] = set()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def __enter__(self) -> "Clangd":
        args = [self._clangd_path,
                "--background-index",
                "--clang-tidy=false",
                "--header-insertion=never",
                "--limit-results=2000",
                "--log=error"]
        args.extend(self._extra_args)
        # On Windows we need binary stdio to preserve LSP framing exactly.
        self._proc = subprocess.Popen(
            args,
            cwd=str(self._project_root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=(sys.stderr if self._log_to_stderr else subprocess.DEVNULL),
            bufsize=0,
        )
        self._client = LspClient(self._proc, request_timeout=self._request_timeout)
        self._initialize()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._client:
            try:
                self._client.shutdown()
            finally:
                self._client = None
        if self._proc:
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None

    def _initialize(self) -> None:
        assert self._client is not None
        root_uri = LspClient.path_to_uri(self._project_root)
        params = {
            "processId": os.getpid(),
            "rootUri": root_uri,
            "capabilities": {
                "textDocument": {
                    "callHierarchy": {"dynamicRegistration": False},
                    "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "synchronization": {"didSave": False},
                },
            },
            "workspaceFolders": [{"uri": root_uri, "name": self._project_root.name}],
        }
        self._client.request("initialize", params, timeout=30.0)
        self._client.notify("initialized", {})

    # ------------------------------------------------------------------
    # Document lifecycle
    # ------------------------------------------------------------------

    def open_document(self, path: str | os.PathLike) -> str:
        """Send didOpen for `path`. Returns the URI used."""
        assert self._client is not None
        path = str(Path(path).resolve())
        if path in self._opened:
            return LspClient.path_to_uri(path)
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        uri = LspClient.path_to_uri(path)
        language_id = _language_id_for(path)
        self._client.notify("textDocument/didOpen", {
            "textDocument": {
                "uri": uri,
                "languageId": language_id,
                "version": 1,
                "text": text,
            }
        })
        self._opened.add(path)
        return uri

    def close_document(self, path: str | os.PathLike) -> None:
        assert self._client is not None
        path = str(Path(path).resolve())
        if path not in self._opened:
            return
        self._client.notify("textDocument/didClose", {
            "textDocument": {"uri": LspClient.path_to_uri(path)}
        })
        self._opened.discard(path)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def document_symbols(self, path: str | os.PathLike) -> list[dict]:
        """Return DocumentSymbol[] (hierarchical) for the file."""
        assert self._client is not None
        uri = self.open_document(path)
        result = self._client.request("textDocument/documentSymbol", {
            "textDocument": {"uri": uri},
        })
        return result or []

    def prepare_call_hierarchy(
        self, path: str | os.PathLike, line: int, character: int
    ) -> list[CallHierarchyItem]:
        """Resolve a position into a CallHierarchyItem (the entry-point of impact queries)."""
        assert self._client is not None
        uri = self.open_document(path)
        result = self._client.request("textDocument/prepareCallHierarchy", {
            "textDocument": {"uri": uri},
            "position": {"line": line, "character": character},
        })
        return [CallHierarchyItem.from_lsp(it) for it in (result or [])]

    def incoming_calls(self, item: CallHierarchyItem) -> list[CallHierarchyItem]:
        """Callers of `item`. Each result is a CallHierarchyItem (the caller)."""
        assert self._client is not None
        if item.raw is None:
            raise LspError("CallHierarchyItem.raw is None — cannot query incoming calls")
        result = self._client.request("callHierarchy/incomingCalls", {"item": item.raw})
        return [CallHierarchyItem.from_lsp(r["from"]) for r in (result or []) if "from" in r]

    def outgoing_calls(self, item: CallHierarchyItem) -> list[CallHierarchyItem]:
        """Callees of `item`."""
        assert self._client is not None
        if item.raw is None:
            raise LspError("CallHierarchyItem.raw is None — cannot query outgoing calls")
        result = self._client.request("callHierarchy/outgoingCalls", {"item": item.raw})
        return [CallHierarchyItem.from_lsp(r["to"]) for r in (result or []) if "to" in r]


def _language_id_for(path: str) -> str:
    ext = Path(path).suffix.lower()
    return {
        ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".c++": "cpp",
        ".hpp": "cpp", ".hxx": "cpp", ".h++": "cpp",
        ".c": "c",
        ".h": "cpp",   # treat .h as C++ — matches clangd default for C++ projects
        ".m": "objective-c", ".mm": "objective-cpp",
    }.get(ext, "cpp")
