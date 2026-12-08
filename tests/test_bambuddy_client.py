from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from print_concierge.bambuddy import (
    BambuddyAmbiguousActionError,
    BambuddyClient,
    BambuddyError,
    BambuddyNotFoundError,
)


_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class _FakeBambuddyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "_FakeBambuddyServer"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        self.server.calls.append(
            {
                "method": "GET",
                "path": parsed.path,
                "query": parse_qs(parsed.query),
                "api_key": self.headers.get("X-API-Key"),
            }
        )

        if parsed.path == "/api/v1/printers/":
            self.server.printers_hits += 1
            self._send_json(
                200,
                [
                    {
                        "id": 1,
                        "name": "Workshop A1",
                        "model": "Bambu Lab A1 mini",
                        "access_code": "12345678",
                        "serial_number": "01P00A000001",
                        "api_key": "leaked-key",
                        "camera_url": "rtsp://bblp:12345678@10.0.0.5:322/live",
                        "token": "tok-secret",
                        "fetch_seq": self.server.printers_hits,
                    }
                ],
            )
            return

        if parsed.path == "/api/v1/printers/1":
            self._send_json(
                200,
                {
                    "id": 1,
                    "name": "Workshop A1",
                    "serial_number": "SN-SECRET",
                    "access_code": "87654321",
                },
            )
            return

        if parsed.path == "/api/v1/printers/999":
            self._send_json(404, {"detail": "Not found"})
            return

        if parsed.path == "/api/v1/printers/1/camera/snapshot":
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(_JPEG_BYTES)))
            self.end_headers()
            self.wfile.write(_JPEG_BYTES)
            return

        if parsed.path == "/api/v1/printers/2/camera/snapshot":
            self._send_json(
                200,
                {
                    "snapshot_id": "snap-json-1",
                    "printer_id": "2",
                    "camera_url": "rtsp://user:pass@10.0.0.9/live",
                    "access_code": "55555555",
                },
            )
            return

        if parsed.path == "/api/v1/archives/":
            self.server.archives_hits += 1
            self._send_json(
                200,
                [{"id": 101, "print_name": "Benchy", "fetch_seq": self.server.archives_hits}],
            )
            return

        if parsed.path == "/api/v1/queue/42":
            self._send_json(200, {"id": 42, "status": "pending_manual_start"})
            return

        self._send_json(404, {"detail": "Not found"})

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length) if content_length > 0 else b""
        self.server.calls.append(
            {
                "method": "POST",
                "path": parsed.path,
                "query": parse_qs(parsed.query),
                "api_key": self.headers.get("X-API-Key"),
                "content_type": self.headers.get("Content-Type", ""),
                "body": body,
            }
        )

        if parsed.path == "/api/v1/library/files/":
            self._send_json(
                200,
                {
                    "id": 501,
                    "filename": "streamed.gcode.3mf",
                    "file_type": "gcode.3mf",
                    "file_hash": "sha256:uploaded",
                },
            )
            return

        if parsed.path == "/api/v1/queue/":
            payload = json.loads(body.decode("utf-8"))
            if self.server.return_ambiguous_queue_response:
                self._send_json(200, {"status": "queued"})
                return
            self._send_json(
                200,
                {
                    "id": 42,
                    "status": "pending_manual_start" if payload.get("manual_start") else "queued",
                    "manual_start": payload.get("manual_start"),
                    "printer_id": payload.get("printer_id"),
                },
            )
            return

        self._send_json(404, {"detail": "Not found"})


class _FakeBambuddyServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.printers_hits = 0
        self.archives_hits = 0
        self.return_ambiguous_queue_response = False
        super().__init__(server_address, _FakeBambuddyHandler)


class BambuddyClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _FakeBambuddyServer(("127.0.0.1", 0))
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()
        self.addCleanup(self._stop_server)

        self.client = BambuddyClient(
            base_url=self.base_url,
            api_key="bb_super_secret_key",
            cache_ttl_seconds=30.0,
        )
        self.addCleanup(self.client.close)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

    def test_requires_base_url_and_api_key_and_redacts_repr(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(BambuddyError):
                BambuddyClient(base_url="", api_key="k")
            with self.assertRaises(BambuddyError):
                BambuddyClient(base_url="http://127.0.0.1:8000", api_key="")

        rendered = repr(self.client)
        self.assertIn("api_key=<redacted>", rendered)
        self.assertNotIn("bb_super_secret_key", rendered)

    def test_strict_endpoint_allowlist(self) -> None:
        allowed_cases = [
            ("GET", "/api/v1/printers/"),
            ("GET", "/api/v1/printers/1"),
            ("GET", "/api/v1/printers/1/status"),
            ("GET", "/api/v1/printers/1/camera/snapshot"),
            ("GET", "/api/v1/archives/"),
            ("GET", "/api/v1/archives/101"),
            ("GET", "/api/v1/queue/"),
            ("GET", "/api/v1/queue/42"),
            ("GET", "/api/v1/library/files/501"),
            ("GET", "/api/v1/makerworld/status"),
            ("GET", "/api/v1/slicer/presets"),
            ("GET", "/api/v1/slice-jobs/job-1"),
            ("POST", "/api/v1/makerworld/import"),
            ("POST", "/api/v1/library/files/"),
            ("POST", "/api/v1/library/files/501/slice"),
            ("POST", "/api/v1/queue/"),
        ]
        for method, path in allowed_cases:
            BambuddyClient._validate_allowed_path(method, path)

        blocked_cases = [
            ("POST", "/api/v1/printers/1/start"),
            ("POST", "/api/v1/printers/1/pause"),
            ("POST", "/api/v1/printers/1/cancel"),
            ("DELETE", "/api/v1/queue/42"),
            ("DELETE", "/api/v1/archives/101"),
            ("PUT", "/api/v1/printers/1"),
            ("POST", "/api/v1/printers/1/gcode"),
            ("GET", "/api/v1/admin/secrets"),
        ]
        for method, path in blocked_cases:
            with self.assertRaises(BambuddyError, msg=f"Should block {method} {path}"):
                BambuddyClient._validate_allowed_path(method, path)

    def test_redacts_sensitive_fields_in_json_responses(self) -> None:
        printers = self.client.list_printers()
        self.assertEqual(len(printers), 1)
        printer = printers[0]
        for sensitive_key in (
            "access_code",
            "serial_number",
            "api_key",
            "camera_url",
            "token",
        ):
            self.assertEqual(printer[sensitive_key], "<redacted>")
        self.assertEqual(printer["name"], "Workshop A1")

    def test_ttl_cache_hit_and_automatic_invalidation_on_mutations(self) -> None:
        first = self.client.list_printers()
        second = self.client.list_printers()
        self.assertEqual(first[0]["fetch_seq"], 1)
        self.assertEqual(second[0]["fetch_seq"], 1)
        self.assertEqual(self.server.printers_hits, 1)

        # Mutating caller's returned copy must not pollute cached value.
        second[0]["name"] = "MUTATED"
        third = self.client.list_printers()
        self.assertEqual(third[0]["name"], "Workshop A1")
        self.assertEqual(self.server.printers_hits, 1)

        # upload_library_file invalidates the cache.
        self.client.upload_library_file(
            filename="streamed.gcode.3mf",
            file_obj=io.BytesIO(b"3MF-BYTES"),
            content_length=9,
            folder_id=3,
        )
        after_upload = self.client.list_printers()
        self.assertEqual(after_upload[0]["fetch_seq"], 2)
        self.assertEqual(self.server.printers_hits, 2)

        # queue_print also invalidates the cache.
        self.client.queue_print(
            {
                "_print_concierge_confirmed": True,
                "printer": {"printer_id": "1"},
                "model": {"metadata": {"archive_id": "101"}},
                "material_profile": "PLA / 0.20mm",
            }
        )
        after_queue = self.client.list_printers()
        self.assertEqual(after_queue[0]["fetch_seq"], 3)
        self.assertEqual(self.server.printers_hits, 3)

    def test_streaming_upload_library_file(self) -> None:
        payload = b"STREAMED-BINARY-CONTENT-XYZ"
        res = self.client.upload_library_file(
            filename="widget.gcode.3mf",
            file_obj=io.BytesIO(payload),
            content_length=len(payload),
            folder_id=12,
            generate_stl_thumbnails=False,
        )
        self.assertEqual(res["id"], 501)

        upload_call = self.server.calls[-1]
        self.assertEqual(upload_call["method"], "POST")
        self.assertEqual(upload_call["path"], "/api/v1/library/files/")
        self.assertEqual(upload_call["api_key"], "bb_super_secret_key")
        self.assertEqual(upload_call["query"]["folder_id"], ["12"])
        self.assertEqual(upload_call["query"]["generate_stl_thumbnails"], ["false"])
        self.assertIn(payload, upload_call["body"])
        self.assertIn(b'filename="widget.gcode.3mf"', upload_call["body"])

        with self.assertRaises(ValueError):
            self.client.upload_library_file(filename="bad.3mf")
        with self.assertRaises(ValueError):
            self.client.upload_library_file(
                filename="bad.3mf", content=b"1", file_obj=io.BytesIO(b"1")
            )

    def test_get_snapshot_binary_jpeg_and_redacted_json(self) -> None:
        jpeg_snap = self.client.get_snapshot("1")
        expected_sha = hashlib.sha256(_JPEG_BYTES).hexdigest()
        self.assertEqual(jpeg_snap["printer_id"], "1")
        self.assertEqual(jpeg_snap["content_type"], "image/jpeg")
        self.assertEqual(jpeg_snap["size_bytes"], len(_JPEG_BYTES))
        self.assertEqual(jpeg_snap["sha256"], expected_sha)
        self.assertEqual(jpeg_snap["snapshot_id"], f"snap_{expected_sha[:16]}")
        self.assertTrue(jpeg_snap["captured_at"].endswith("Z"))

        json_snap = self.client.get_snapshot("2")
        self.assertEqual(json_snap["snapshot_id"], "snap-json-1")
        self.assertEqual(json_snap["camera_url"], "<redacted>")
        self.assertEqual(json_snap["access_code"], "<redacted>")

    def test_queue_print_confirmation_gate_manual_start_and_ambiguous_response(self) -> None:
        plan = {
            "printer": {"printer_id": "1"},
            "model": {"metadata": {"library_file_id": "501"}},
            "material_profile": "PLA / 0.20mm Standard",
        }
        with self.assertRaisesRegex(BambuddyError, "approved Print Concierge gateway"):
            self.client.queue_print(plan)

        confirmed = {**plan, "_print_concierge_confirmed": True}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PRINT_CONCIERGE_BAMBUDDY_MANUAL_START", None)
            queued = self.client.queue_print(confirmed)
        self.assertEqual(queued["job_id"], "42")
        self.assertEqual(queued["status"], "pending_manual_start")
        sent_payload = json.loads(self.server.calls[-1]["body"].decode("utf-8"))
        self.assertTrue(sent_payload["manual_start"])
        self.assertEqual(sent_payload["library_file_id"], 501)
        self.assertEqual(sent_payload["required_filament_types"], ["PLA"])

        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_BAMBUDDY_MANUAL_START": "false"}
        ):
            queued_auto = self.client.queue_print(confirmed)
        self.assertEqual(queued_auto["status"], "queued")

        self.server.return_ambiguous_queue_response = True
        with self.assertRaises(BambuddyAmbiguousActionError):
            self.client.queue_print(confirmed)

    def test_404_raises_bambuddy_not_found_and_get_job_status(self) -> None:
        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_printer("999")

        job_status = self.client.get_job_status("queue-42")
        self.assertEqual(job_status["job_id"], "42")
        self.assertEqual(job_status["status"], "pending_manual_start")


if __name__ == "__main__":
    unittest.main()
