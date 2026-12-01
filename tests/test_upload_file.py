"""Upload tests against a local HTTP server, so no request reaches Google."""

import email.parser
import email.policy
import os
import tempfile
import threading
import types
import importlib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from curl_cffi.requests import AsyncSession

# gemini_webapi.utils re-exports a function named upload_file, which hides the submodule.
uf = importlib.import_module("gemini_webapi.utils.upload_file")

FILE_ID = "/contrib_service/ttl_1d/fake-id"


class _Recorder(BaseHTTPRequestHandler):
    received: list[tuple[dict, bytes]] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        _Recorder.received.append((dict(self.headers), body))
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(FILE_ID)))
        self.end_headers()
        self.wfile.write(FILE_ID.encode())

    def log_message(self, *args):  # silence test output
        pass


def _parse_part(headers: dict, body: bytes):
    """Return (filename, payload) of the single multipart part the server received."""
    raw = f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw)
    part = next(msg.iter_parts())
    return part.get_filename(), part.get_payload(decode=True)


class UploadFileTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/upload"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        _Recorder.received.clear()
        self._orig_endpoint = uf.Endpoint
        uf.Endpoint = types.SimpleNamespace(UPLOAD=self.url)

    def tearDown(self):
        uf.Endpoint = self._orig_endpoint

    async def test_default_path_still_uploads_the_file(self):
        async with AsyncSession() as s:
            file_id = await uf.upload_file(b"hello bytes", s, push_id="p", filename="note.txt")
        self.assertEqual(file_id, FILE_ID)
        headers, body = _Recorder.received[0]
        filename, payload = _parse_part(headers, body)
        self.assertEqual(filename, "note.txt")
        self.assertEqual(payload, b"hello bytes")

    async def test_progress_path_sends_the_same_bytes_and_reports_progress(self):
        content = os.urandom(3 * 1024 * 1024 + 17)
        events: list[tuple[int, int]] = []
        async with AsyncSession() as s:
            file_id = await uf.upload_file(
                content,
                s,
                push_id="p",
                filename='say "hi".bin',
                on_progress=lambda sent, total: events.append((sent, total)),
            )
        self.assertEqual(file_id, FILE_ID)
        headers, body = _Recorder.received[0]
        filename, payload = _parse_part(headers, body)
        self.assertEqual(filename, 'say "hi".bin')
        self.assertEqual(payload, content)
        self.assertTrue(headers["Content-Type"].startswith("multipart/form-data; boundary="))
        self.assertGreater(len(events), 1, "expected several progress reports for a 3 MB body")
        sent = [e[0] for e in events]
        self.assertEqual(sent, sorted(sent), "progress must not go backwards")
        total = events[-1][1]
        self.assertEqual(total, len(body))
        self.assertEqual(events[-1][0], total, "last report must be the whole body")

    async def test_progress_callback_errors_are_raised_not_swallowed(self):
        def boom(sent, total):
            raise RuntimeError("callback failed")

        async with AsyncSession() as s:
            with self.assertRaises(Exception):
                await uf.upload_file(b"x" * 1000, s, push_id="p", filename="a.txt", on_progress=boom)


if __name__ == "__main__":
    unittest.main()
