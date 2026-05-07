"""Tiny synchronous LSP client.

LSP is JSON-RPC 2.0 framed with a `Content-Length` header. This client speaks
exactly enough of the protocol to drive clangd for symbol + call-hierarchy
queries:

  - send Request, wait for matching response by id
  - send Notification (fire and forget)
  - drain server-initiated notifications/requests on the side without
    blocking the user's request flow

Why hand-rolled instead of pulling pylspclient/multilspy:
  - Zero new dependencies in graphify's dependency tree
  - LSP-over-stdio is ~200 lines of code; not worth a transitive dep
  - We only need ~6 LSP methods; full clients are heavyweight
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from queue import Empty, Queue
from typing import Any, Callable


class LspError(RuntimeError):
    """Raised when the server returns an error or the protocol breaks."""


class LspClient:
    """Synchronous request/notification client over an already-spawned LSP process.

    The caller owns the subprocess. We only read/write its stdio. Background
    reader thread pulls messages off stdout so a slow request can't deadlock.
    """

    def __init__(
        self,
        process: subprocess.Popen,
        *,
        notification_handler: Callable[[str, dict], None] | None = None,
        request_timeout: float = 60.0,
    ) -> None:
        if process.stdin is None or process.stdout is None:
            raise ValueError("process must have stdin and stdout pipes")
        self._proc = process
        self._stdin = process.stdin
        self._stdout = process.stdout
        self._next_id = 1
        self._lock = threading.Lock()
        self._responses: dict[int, Queue] = {}
        self._notification_handler = notification_handler
        self._request_timeout = request_timeout
        self._closed = False

        self._reader = threading.Thread(target=self._read_loop, daemon=True, name="lsp-reader")
        self._reader.start()

    # ------------------------------------------------------------------
    # Protocol framing
    # ------------------------------------------------------------------

    @staticmethod
    def _encode(payload: dict) -> bytes:
        body = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        return header + body

    def _send(self, payload: dict) -> None:
        if self._closed:
            raise LspError("client is closed")
        data = self._encode(payload)
        with self._lock:
            self._stdin.write(data)
            self._stdin.flush()

    def _read_message(self) -> dict | None:
        """Read one framed JSON-RPC message from stdout. Returns None on EOF."""
        # Header lines, terminated by an empty line
        content_length: int | None = None
        while True:
            line = self._stdout.readline()
            if not line:
                return None
            if line in (b"\r\n", b"\n", b""):
                break
            if line.lower().startswith(b"content-length:"):
                try:
                    content_length = int(line.split(b":", 1)[1].strip())
                except ValueError:
                    raise LspError(f"bad Content-Length header: {line!r}")
        if content_length is None:
            raise LspError("missing Content-Length header")
        body = self._stdout.read(content_length)
        if len(body) != content_length:
            raise LspError(f"short read: expected {content_length} got {len(body)}")
        try:
            return json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise LspError(f"invalid JSON from server: {exc}") from exc

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                msg = self._read_message()
                if msg is None:
                    break
                # Response (has id, no method)
                if "id" in msg and "method" not in msg:
                    rid = msg["id"]
                    if isinstance(rid, int):
                        q = self._responses.get(rid)
                        if q is not None:
                            q.put(msg)
                    continue
                # Notification (no id) or server-initiated request (has id and method)
                method = msg.get("method")
                params = msg.get("params") or {}
                if self._notification_handler:
                    try:
                        self._notification_handler(method, params)
                    except Exception:  # pragma: no cover
                        pass
                # Auto-acknowledge server-initiated requests so clangd doesn't stall
                if "id" in msg:
                    self._send({
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": None,
                    })
        except Exception:  # pragma: no cover - reader-thread errors silenced on shutdown
            pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def request(self, method: str, params: dict | None = None, *, timeout: float | None = None) -> Any:
        """Send a request and block until the response arrives."""
        rid = self._next_id
        self._next_id += 1
        q: Queue = Queue(maxsize=1)
        self._responses[rid] = q
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
            try:
                msg = q.get(timeout=timeout if timeout is not None else self._request_timeout)
            except Empty:
                raise LspError(f"timeout waiting for {method!r} response (id={rid})")
        finally:
            self._responses.pop(rid, None)
        if "error" in msg:
            err = msg["error"]
            raise LspError(f"{method} -> {err.get('code')}: {err.get('message')}")
        return msg.get("result")

    def notify(self, method: str, params: dict | None = None) -> None:
        """Fire-and-forget notification."""
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def shutdown(self) -> None:
        """Send shutdown + exit, then close the streams. Idempotent."""
        if self._closed:
            return
        try:
            self.request("shutdown", timeout=5.0)
        except Exception:
            pass
        try:
            self.notify("exit")
        except Exception:
            pass
        self._closed = True
        try:
            self._stdin.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Helpers for common LSP shapes
    # ------------------------------------------------------------------

    @staticmethod
    def path_to_uri(path: str | os.PathLike) -> str:
        """Convert a filesystem path to a `file://` URI in the form clangd accepts.

        On Windows we encode `C:\\foo\\bar.cpp` -> `file:///C:/foo/bar.cpp` (note
        triple slash + forward slashes + drive letter preserved).
        """
        from pathlib import Path
        p = Path(path).resolve()
        s = str(p).replace("\\", "/")
        if s.startswith("/"):
            return f"file://{s}"
        return f"file:///{s}"

    @staticmethod
    def uri_to_path(uri: str) -> str:
        """Inverse of `path_to_uri`."""
        if not uri.startswith("file://"):
            return uri
        s = uri[len("file://"):]
        if s.startswith("/") and len(s) > 2 and s[2] == ":":
            s = s[1:]  # strip leading slash from `/C:/...`
        return s.replace("/", os.sep) if os.sep == "\\" else s
