"""LSP client framing + dispatch tests.

These run without clangd. We use a fake subprocess: a thread that reads
encoded LSP messages off our stdin pipe and replies according to a script.
"""
from __future__ import annotations

import io
import json
import threading
import unittest
from queue import Queue

from graphify.code_intel.lsp_client import LspClient, LspError


# ---------------------------------------------------------------------------
# Fake subprocess: bidirectional pipes + a scripted server thread
# ---------------------------------------------------------------------------

class _FakePipe:
    """Bytes-buffer pipe with blocking semantics on read."""
    def __init__(self) -> None:
        self._buf = bytearray()
        self._closed = False
        self._cond = threading.Condition()

    def write(self, data: bytes) -> int:
        with self._cond:
            self._buf.extend(data)
            self._cond.notify_all()
        return len(data)

    def flush(self) -> None: pass

    def read(self, n: int) -> bytes:
        with self._cond:
            while len(self._buf) < n and not self._closed:
                self._cond.wait()
            if len(self._buf) < n:
                out = bytes(self._buf); self._buf.clear(); return out
            out = bytes(self._buf[:n]); del self._buf[:n]; return out

    def readline(self) -> bytes:
        with self._cond:
            while True:
                idx = self._buf.find(b"\n")
                if idx >= 0:
                    line = bytes(self._buf[:idx + 1]); del self._buf[:idx + 1]; return line
                if self._closed:
                    out = bytes(self._buf); self._buf.clear(); return out
                self._cond.wait()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class _FakeProcess:
    def __init__(self, stdin: _FakePipe, stdout: _FakePipe) -> None:
        self.stdin = stdin
        self.stdout = stdout


def _encode(payload: dict) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _decode_one(stream: _FakePipe) -> dict:
    cl = None
    while True:
        line = stream.readline()
        if not line: return {}
        if line in (b"\r\n", b"\n"): break
        if line.lower().startswith(b"content-length:"):
            cl = int(line.split(b":", 1)[1].strip())
    body = stream.read(cl)
    return json.loads(body)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class LspClientFraming(unittest.TestCase):

    def setUp(self) -> None:
        # Client reads from `to_client`, writes to `from_client`.
        self.to_client = _FakePipe()        # server -> client
        self.from_client = _FakePipe()      # client -> server
        self.proc = _FakeProcess(stdin=self.from_client, stdout=self.to_client)
        self.notifications: list[tuple[str, dict]] = []
        self.client = LspClient(
            self.proc,  # type: ignore[arg-type]
            notification_handler=lambda m, p: self.notifications.append((m, p)),
        )

    def tearDown(self) -> None:
        self.client._closed = True
        self.from_client.close()
        self.to_client.close()

    def test_request_response_round_trip(self) -> None:
        # Server thread: read one request, reply with matching id.
        def server() -> None:
            req = _decode_one(self.from_client)
            self.assertEqual(req["method"], "initialize")
            self.assertEqual(req["params"], {"x": 1})
            reply = {"jsonrpc": "2.0", "id": req["id"], "result": {"capabilities": {}}}
            self.to_client.write(_encode(reply))

        t = threading.Thread(target=server); t.start()
        result = self.client.request("initialize", {"x": 1}, timeout=2.0)
        t.join(2.0)
        self.assertEqual(result, {"capabilities": {}})

    def test_notification_is_fire_and_forget(self) -> None:
        self.client.notify("textDocument/didOpen", {"uri": "file:///x"})
        msg = _decode_one(self.from_client)
        self.assertEqual(msg["method"], "textDocument/didOpen")
        self.assertNotIn("id", msg)

    def test_server_initiated_notification_calls_handler(self) -> None:
        self.to_client.write(_encode({"jsonrpc": "2.0", "method": "$/progress",
                                      "params": {"token": "t1", "value": "indexing"}}))
        # Give reader thread time to dispatch
        import time
        for _ in range(50):
            if self.notifications:
                break
            time.sleep(0.01)
        self.assertEqual(self.notifications[0][0], "$/progress")

    def test_error_response_raises(self) -> None:
        def server() -> None:
            req = _decode_one(self.from_client)
            self.to_client.write(_encode({
                "jsonrpc": "2.0", "id": req["id"],
                "error": {"code": -32601, "message": "Method not found"},
            }))
        t = threading.Thread(target=server); t.start()
        with self.assertRaises(LspError) as ctx:
            self.client.request("nope/method", timeout=2.0)
        t.join(2.0)
        self.assertIn("Method not found", str(ctx.exception))

    def test_request_timeout(self) -> None:
        # No server reply -> timeout
        with self.assertRaises(LspError) as ctx:
            self.client.request("never_returns", timeout=0.2)
        self.assertIn("timeout", str(ctx.exception).lower())

    def test_concurrent_requests_dispatch_by_id(self) -> None:
        # Two requests, server replies in reverse order.
        def server() -> None:
            req1 = _decode_one(self.from_client)
            req2 = _decode_one(self.from_client)
            self.to_client.write(_encode({"jsonrpc": "2.0", "id": req2["id"], "result": "second"}))
            self.to_client.write(_encode({"jsonrpc": "2.0", "id": req1["id"], "result": "first"}))

        t = threading.Thread(target=server); t.start()
        results: dict[str, object] = {}

        def call(label: str, method: str) -> None:
            results[label] = self.client.request(method, timeout=2.0)

        a = threading.Thread(target=call, args=("a", "method_a"))
        b = threading.Thread(target=call, args=("b", "method_b"))
        a.start(); b.start()
        a.join(2.0); b.join(2.0); t.join(2.0)
        self.assertEqual(results["a"], "first")
        self.assertEqual(results["b"], "second")


class UriRoundTrip(unittest.TestCase):

    def test_windows_drive_path(self) -> None:
        uri = LspClient.path_to_uri(r"E:\Work\foo\bar.cpp")
        self.assertTrue(uri.startswith("file:///E:/"))
        self.assertTrue(uri.endswith("/bar.cpp"))

    def test_uri_to_path_roundtrip_windows(self) -> None:
        import os
        if os.sep != "\\":
            self.skipTest("windows-only round-trip")
        uri = "file:///E:/Work/foo/bar.cpp"
        self.assertEqual(LspClient.uri_to_path(uri), r"E:\Work\foo\bar.cpp")


if __name__ == "__main__":
    unittest.main()
