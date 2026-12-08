from __future__ import annotations

import gzip
import io
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from print_concierge.http import (
    HttpError,
    HttpStatusError,
    HttpTimeoutError,
    PooledHttpClient,
    StreamedDownload,
)


class _KeepAliveHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "_TestHttpServer"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        self.server.recorded_requests.append(
            {
                "method": "GET",
                "path": parsed.path,
                "query": parse_qs(parsed.query, keep_blank_values=True),
                "client_port": self.client_address[1],
                "headers": {k.lower(): v for k, v in self.headers.items()},
            }
        )

        if parsed.path == "/echo":
            payload = json.dumps(
                {
                    "path": parsed.path,
                    "query": parse_qs(parsed.query, keep_blank_values=True),
                    "client_port": self.client_address[1],
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/gzip":
            raw = json.dumps({"compressed": True, "message": "hello gzip"}).encode("utf-8")
            body = gzip.compress(raw)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/download/declared-large":
            # Advertises a Content-Length much larger than max_bytes.
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", "1048576")
            self.end_headers()
            return

        if parsed.path == "/download/chunked-large":
            # Chunked transfer without Content-Length that exceeds max_bytes on the wire.
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunk = b"A" * 512
            try:
                for _ in range(10):
                    self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                    self.wfile.write(chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass
            return

        if parsed.path == "/download/redirect-ok":
            self.send_response(302)
            self.send_header("Location", "/download/final/model.gcode.3mf")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if parsed.path == "/download/redirect-blocked":
            self.send_response(302)
            self.send_header("Location", "http://blocked.invalid/file.3mf")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if parsed.path == "/download/redirect-loop":
            self.send_response(302)
            self.send_header("Location", "/download/redirect-loop")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if parsed.path == "/download/redirect-no-location":
            self.send_response(302)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if parsed.path == "/download/final/model.gcode.3mf":
            body = b"3MF-BINARY-PAYLOAD-12345"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/download/with-disposition":
            body = b"DISPOSITION-DATA"
            self.send_response(200)
            self.send_header("Content-Type", "model/3mf")
            self.send_header(
                "Content-Disposition",
                'attachment; filename="../dir/custom_name.gcode.3mf"',
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/download/utf8-disposition":
            body = b"UTF8-DISPOSITION"
            self.send_response(200)
            self.send_header("Content-Type", "model/3mf")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''cafe%20holder.gcode.3mf",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/download/not-found":
            body = b"missing file"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length) if content_length > 0 else b""
        self.server.recorded_requests.append(
            {
                "method": "POST",
                "path": parsed.path,
                "query": parse_qs(parsed.query, keep_blank_values=True),
                "client_port": self.client_address[1],
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )
        resp_body = json.dumps(
            {
                "received_bytes": len(body),
                "content_type": self.headers.get("Content-Type", ""),
            }
        ).encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)
        except OSError:
            pass


class _TestHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int]) -> None:
        self.recorded_requests: list[dict[str, Any]] = []
        super().__init__(server_address, _KeepAliveHandler)


class _StaleKeepAliveServer:
    """Raw TCP server that drops the 2nd request on connection #1 to simulate a stale socket."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.connections_accepted = 0
        self.requests_seen: list[str] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections_accepted += 1
            conn_index = self.connections_accepted
            self._handle_connection(conn, conn_index)

    def _handle_connection(self, conn: socket.socket, conn_index: int) -> None:
        conn.settimeout(2.0)
        try:
            first_req = self._read_request(conn)
            if not first_req:
                return
            self.requests_seen.append(first_req.splitlines()[0])
            body = f"conn-{conn_index}".encode("utf-8")
            response = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/plain\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: keep-alive\r\n\r\n"
                + body
            )
            conn.sendall(response)

            if conn_index == 1:
                # Wait for the client to reuse this socket, then immediately drop it.
                second_data = conn.recv(4096)
                if second_data:
                    first_line = second_data.decode("latin1").splitlines()[0]
                    self.requests_seen.append(f"DROPPED:{first_line}")
                # Closing without sending a response triggers RemoteDisconnected.
                return
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _read_request(conn: socket.socket) -> str:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buf += chunk
        return buf.decode("latin1")

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


class PooledHttpClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _TestHttpServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self._stop_server)

        self.client = PooledHttpClient(timeout=5.0)
        self.addCleanup(self.client.close)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2.0)

    def test_keep_alive_connection_reuse_and_query_merging(self) -> None:
        r1 = self.client.get(
            f"{self.base_url}/echo?existing=1",
            params={"added": "two", "skip": None},
        )
        r2 = self.client.get(f"{self.base_url}/echo", params={"seq": 2})
        r3 = self.client.get(f"{self.base_url}/echo", params={"seq": 3})

        self.assertEqual(r1.status, 200)
        self.assertEqual(r2.status, 200)
        self.assertEqual(r3.status, 200)

        data1 = r1.json()
        self.assertEqual(data1["query"], {"existing": ["1"], "added": ["two"]})

        ports = {req["client_port"] for req in self.server.recorded_requests}
        self.assertEqual(len(ports), 1, "Sequential GET requests should reuse the keep-alive socket")

    def test_gzip_response_decoding(self) -> None:
        resp = self.client.get(f"{self.base_url}/gzip")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.header("Content-Encoding"), "gzip")
        self.assertEqual(resp.json(), {"compressed": True, "message": "hello gzip"})

    def test_stale_keep_alive_retries_once_on_get(self) -> None:
        stale_server = _StaleKeepAliveServer()
        self.addCleanup(stale_server.close)

        with PooledHttpClient(timeout=5.0) as client:
            url = f"http://127.0.0.1:{stale_server.port}/ping"
            first = client.get(url)
            self.assertEqual(first.text, "conn-1")

            second = client.get(url)
            self.assertEqual(second.text, "conn-2")

        self.assertEqual(stale_server.connections_accepted, 2)
        self.assertTrue(
            any(item.startswith("DROPPED:GET") for item in stale_server.requests_seen)
        )

    def test_stale_keep_alive_never_retries_on_post(self) -> None:
        stale_server = _StaleKeepAliveServer()
        self.addCleanup(stale_server.close)

        with PooledHttpClient(timeout=5.0) as client:
            url = f"http://127.0.0.1:{stale_server.port}/submit"
            first = client.get(url)
            self.assertEqual(first.text, "conn-1")

            with self.assertRaises(HttpError):
                client.post(url, json_body={"action": "queue"})

        self.assertEqual(
            stale_server.connections_accepted,
            1,
            "POST must never retry automatically on a stale keep-alive socket",
        )

    def test_upload_file_streaming_multipart_and_filename_sanitization(self) -> None:
        raw_bytes = b"\x00\x01\x02BINARY-3MF-DATA" * 100
        stream = io.BytesIO(raw_bytes)

        resp = self.client.upload_file(
            "POST",
            f"{self.base_url}/upload",
            field_name="file",
            filename='../../evil\r\n"quoted"\x00model.gcode.3mf',
            file_obj=stream,
            content_length=len(raw_bytes),
            content_type="application/octet-stream",
            headers={"X-API-Key": "test-key"},
            params={"folder_id": 7},
        )
        self.assertEqual(resp.status, 200)

        recorded = self.server.recorded_requests[-1]
        self.assertEqual(recorded["method"], "POST")
        self.assertEqual(recorded["query"], {"folder_id": ["7"]})
        self.assertEqual(recorded["headers"]["x-api-key"], "test-key")

        content_type = recorded["headers"]["content-type"]
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        boundary = content_type.split("boundary=", 1)[1].encode("ascii")

        body: bytes = recorded["body"]
        self.assertTrue(body.startswith(b"--" + boundary + b"\r\n"))
        self.assertTrue(body.endswith(b"\r\n--" + boundary + b"--\r\n"))

        header_block, remainder = body.split(b"\r\n\r\n", 1)
        header_text = header_block.decode("utf-8")
        self.assertIn('name="file"', header_text)
        self.assertIn('filename="evil_quoted_model.gcode.3mf"', header_text)
        self.assertNotIn("..", header_text)

        uploaded_payload = remainder[: -len(b"\r\n--" + boundary + b"--\r\n")]
        self.assertEqual(uploaded_payload, raw_bytes)

    def test_upload_file_raises_when_stream_shorter_than_content_length(self) -> None:
        with self.assertRaises(HttpError):
            self.client.upload_file(
                "POST",
                f"{self.base_url}/upload",
                filename="short.3mf",
                file_obj=io.BytesIO(b"abc"),
                content_length=10,
            )

    def test_stream_download_rejects_declared_content_length_exceeding_max(self) -> None:
        with self.assertRaisesRegex(ValueError, "larger than the configured limit"):
            self.client.stream_download(
                f"{self.base_url}/download/declared-large",
                max_bytes=1024,
            )

    def test_stream_download_rejects_chunked_stream_exceeding_max_on_wire(self) -> None:
        with self.assertRaisesRegex(ValueError, "larger than the configured limit"):
            self.client.stream_download(
                f"{self.base_url}/download/chunked-large",
                max_bytes=1024,
            )

    def test_stream_download_follows_redirects_and_validates_every_hop(self) -> None:
        seen_urls: list[str] = []

        def allow_localhost(url: str) -> bool:
            seen_urls.append(url)
            return urlsplit(url).hostname == "127.0.0.1"

        streamed = self.client.stream_download(
            f"{self.base_url}/download/redirect-ok",
            max_bytes=4096,
            url_validator=allow_localhost,
        )
        self.assertIsInstance(streamed, StreamedDownload)
        try:
            self.assertEqual(len(seen_urls), 2)
            self.assertEqual(streamed.filename, "model.gcode.3mf")
            self.assertEqual(
                streamed.final_url, f"{self.base_url}/download/final/model.gcode.3mf"
            )
            self.assertEqual(streamed.size, len(b"3MF-BINARY-PAYLOAD-12345"))
            self.assertEqual(streamed.read_bytes(), b"3MF-BINARY-PAYLOAD-12345")
        finally:
            streamed.close()
        self.assertTrue(streamed.file_obj.closed)

        with self.assertRaisesRegex(ValueError, "rejected by validator"):
            self.client.stream_download(
                f"{self.base_url}/download/redirect-blocked",
                max_bytes=4096,
                url_validator=allow_localhost,
            )

    def test_stream_download_extracts_content_disposition_and_handles_errors(self) -> None:
        with self.client.stream_download(
            f"{self.base_url}/download/with-disposition", max_bytes=1024
        ) as dl1:
            self.assertEqual(dl1.filename, "custom_name.gcode.3mf")
            self.assertEqual(dl1.content_type, "model/3mf")
            self.assertEqual(dl1.read_bytes(), b"DISPOSITION-DATA")
        self.assertTrue(dl1.file_obj.closed)

        with self.client.stream_download(
            f"{self.base_url}/download/utf8-disposition", max_bytes=1024
        ) as dl2:
            self.assertEqual(dl2.filename, "cafe holder.gcode.3mf")
            self.assertEqual(dl2.read_bytes(), b"UTF8-DISPOSITION")
        self.assertTrue(dl2.file_obj.closed)

        with self.assertRaises(HttpStatusError) as status_ctx:
            self.client.stream_download(
                f"{self.base_url}/download/not-found", max_bytes=1024
            )
        self.assertEqual(status_ctx.exception.status, 404)

        with self.assertRaisesRegex(ValueError, "too many redirects"):
            self.client.stream_download(
                f"{self.base_url}/download/redirect-loop",
                max_bytes=1024,
                max_redirects=2,
            )

        with self.assertRaisesRegex(ValueError, "missing Location"):
            self.client.stream_download(
                f"{self.base_url}/download/redirect-no-location",
                max_bytes=1024,
            )

    def test_invalid_scheme_and_timeout_errors(self) -> None:
        with self.assertRaises(HttpError):
            self.client.get("ftp://127.0.0.1/file")

        # Bind a socket that accepts but never replies to trigger HttpTimeoutError.
        silent_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        silent_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        silent_sock.bind(("127.0.0.1", 0))
        silent_sock.listen(1)
        silent_port = silent_sock.getsockname()[1]
        accepted: list[socket.socket] = []

        def accept_one() -> None:
            try:
                conn, _ = silent_sock.accept()
                accepted.append(conn)
            except OSError:
                pass

        t = threading.Thread(target=accept_one, daemon=True)
        t.start()
        try:
            with self.assertRaises(HttpTimeoutError):
                self.client.get(f"http://127.0.0.1:{silent_port}/slow", timeout=0.1)
        finally:
            for conn in accepted:
                conn.close()
            silent_sock.close()
            t.join(timeout=1.0)


if __name__ == "__main__":
    unittest.main()
