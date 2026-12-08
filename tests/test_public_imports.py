from __future__ import annotations

import hashlib
import http.client
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, BinaryIO, Mapping
from unittest import mock

from print_concierge.audit import AuditLogger
from print_concierge.http import PooledHttpClient
from print_concierge.public_imports import (
    DownloadedPublicFile,
    PublicImportNeedsSlicingError,
    UnsupportedPublicImportError,
    import_public_candidate,
)
from print_concierge.search.base import ModelSearchResult


class _LocalRoutingHttpClient(PooledHttpClient):
    """Routes logical HTTPS URLs to a local HTTP server while keeping real URL validation."""

    def __init__(self, target_host: str, target_port: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._target_host = target_host
        self._target_port = target_port

    def _create_connection(
        self, key: tuple[str, str, int], timeout: float
    ) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(
            self._target_host, self._target_port, timeout=timeout
        )


class _PublicDownloadHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/files/part.gcode.3mf":
            body = b"TRUSTED-PRINTABLES-3MF-PAYLOAD"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/files/redirect-evil.gcode.3mf":
            self.send_response(302)
            self.send_header("Location", "https://evil.example.com/malware.gcode.3mf")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if self.path == "/files/oversized.gcode.3mf":
            body = b"X" * 4096
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _FakeImportClient:
    def __init__(self) -> None:
        self.imported_calls: list[dict[str, Any]] = []
        self.uploads: list[dict[str, Any]] = []
        self.slice_calls: list[tuple[str, dict[str, Any]]] = []
        self.slice_polls: list[dict[str, Any]] = []
        self.library_files: dict[str, dict[str, Any]] = {}
        self._next_id = 200

    def import_makerworld_model(
        self,
        *,
        model_id: int,
        profile_id: int | None = None,
        folder_id: int | None = None,
    ) -> dict[str, Any]:
        self.imported_calls.append(
            {"model_id": model_id, "profile_id": profile_id, "folder_id": folder_id}
        )
        file_id = "901"
        return {
            "library_file_id": file_id,
            "profile_id": profile_id or 55,
            "folder_id": folder_id,
            "filename": "mw_holder.gcode.3mf",
            "was_existing": False,
        }

    def upload_library_file(
        self,
        *,
        filename: str,
        content: bytes | None = None,
        file_obj: BinaryIO | None = None,
        content_length: int | None = None,
        folder_id: int | str | None = None,
    ) -> dict[str, Any]:
        used_streaming = file_obj is not None
        data = (
            file_obj.read(content_length)
            if file_obj is not None and content_length is not None
            else (file_obj.read() if file_obj is not None else bytes(content or b""))
        )
        file_id = str(self._next_id)
        self._next_id += 1
        file_type = "stl" if filename.lower().endswith(".stl") else "gcode.3mf"
        digest = f"sha256:{hashlib.sha256(data).hexdigest()}"
        record = {
            "id": file_id,
            "filename": filename,
            "file_type": file_type,
            "file_size": len(data),
            "file_hash": digest,
            "folder_id": folder_id,
            "estimated_minutes": 35,
            "estimated_grams": 15.2,
        }
        self.library_files[file_id] = record
        self.uploads.append(
            {
                "id": file_id,
                "filename": filename,
                "used_streaming": used_streaming,
                "data": data,
            }
        )
        return {"id": file_id, "filename": filename, "folder_id": folder_id}

    def get_library_file(self, file_id: str) -> dict[str, Any]:
        return dict(self.library_files[str(file_id)])

    def slice_library_file(
        self, file_id: str, slice_options: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.slice_calls.append((file_id, dict(slice_options)))
        return {"job_id": "slice-job-77", "status": "queued"}

    def get_slice_job(self, job_id: str) -> dict[str, Any]:
        return dict(self.slice_polls.pop(0))


class _LegacyBytesOnlyUploadClient:
    """Client whose upload_library_file accepts only content=bytes (no file_obj)."""

    def __init__(self) -> None:
        self.received_bytes: bytes | None = None
        self.library_files: dict[str, dict[str, Any]] = {}

    def upload_library_file(
        self,
        *,
        filename: str,
        content: bytes,
        folder_id: int | str | None = None,
    ) -> dict[str, Any]:
        self.received_bytes = content
        file_id = "301"
        self.library_files[file_id] = {
            "id": file_id,
            "filename": filename,
            "file_type": "gcode.3mf",
            "file_size": len(content),
            "file_hash": f"sha256:{hashlib.sha256(content).hexdigest()}",
        }
        return {"id": file_id, "filename": filename}

    def get_library_file(self, file_id: str) -> dict[str, Any]:
        return dict(self.library_files[str(file_id)])


class PublicImportsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _PublicDownloadHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()
        self.addCleanup(
            lambda: (
                self.server.shutdown(),
                self.server.server_close(),
                self.thread.join(timeout=2.0),
            )
        )

    def test_makerworld_import_verifies_hash_file_type_estimates_and_audits(self) -> None:
        client = _FakeImportClient()
        client.library_files["901"] = {
            "id": "901",
            "filename": "mw_holder.gcode.3mf",
            "file_type": "gcode.3mf",
            "file_size": 2048,
            "file_hash": "sha256:mw901",
            "estimated_minutes": 65,
            "estimated_grams": 31.4,
            "metadata": {"license": "CC-BY-4.0"},
        }
        audit = AuditLogger.memory()
        candidate = ModelSearchResult(
            provider="makerworld",
            result_id="mw123456",
            model_id="123456",
            title="Desk Hook",
            source="https://makerworld.com/en/models/123456#profileId-777",
        )

        imported = import_public_candidate(
            candidate, client=client, folder_id=4, audit_logger=audit
        )
        self.assertEqual(imported.provider, "bambuddy_library")
        self.assertEqual(imported.file_hash, "sha256:mw901")
        self.assertEqual(imported.metadata["file_type"], "gcode.3mf")
        self.assertEqual(imported.metadata["estimated_minutes"], 65)
        self.assertEqual(imported.metadata["estimated_grams"], 31.4)
        self.assertEqual(imported.metadata["makerworld_profile_id"], "777")
        self.assertEqual(imported.license, "CC-BY-4.0")
        self.assertEqual(audit.events[-1]["event_type"], "public_import.completed")

        # Reject missing hash or unsliced file_type and record failure event.
        client.library_files["901"] = {
            "id": "901",
            "filename": "mw_holder.stl",
            "file_type": "stl",
            "file_hash": "sha256:mw901",
        }
        with self.assertRaisesRegex(ValueError, "sliced gcode/gcode.3mf"):
            import_public_candidate(candidate, client=client, audit_logger=audit)
        self.assertEqual(audit.events[-1]["event_type"], "public_import.failed")

        client.library_files["901"] = {
            "id": "901",
            "filename": "mw_holder.gcode.3mf",
            "file_type": "gcode.3mf",
        }
        with self.assertRaisesRegex(ValueError, "missing a file hash"):
            import_public_candidate(candidate, client=client, audit_logger=audit)

    def test_printables_streaming_upload_and_legacy_bytes_fallback(self) -> None:
        candidate = ModelSearchResult(
            provider="printables",
            result_id="printables:42",
            title="Wall Clip",
            source="https://www.printables.com/model/42-wall-clip",
            metadata={"download_url": "https://files.printables.com/files/part.gcode.3mf"},
        )

        # Streaming upload path via file_obj + content_length.
        streaming_client = _FakeImportClient()
        with _LocalRoutingHttpClient("127.0.0.1", self.port) as http_client:
            imported = import_public_candidate(
                candidate, client=streaming_client, http_client=http_client
            )
        self.assertTrue(streaming_client.uploads[0]["used_streaming"])
        self.assertEqual(
            streaming_client.uploads[0]["data"], b"TRUSTED-PRINTABLES-3MF-PAYLOAD"
        )
        self.assertEqual(imported.metadata["source_type"], "printables")
        self.assertEqual(imported.metadata["file_type"], "gcode.3mf")

        # Legacy content=bytes fallback path when client lacks file_obj/content_length.
        legacy_client = _LegacyBytesOnlyUploadClient()
        with _LocalRoutingHttpClient("127.0.0.1", self.port) as http_client:
            legacy_imported = import_public_candidate(
                candidate, client=legacy_client, http_client=http_client
            )
        self.assertEqual(legacy_client.received_bytes, b"TRUSTED-PRINTABLES-3MF-PAYLOAD")
        self.assertEqual(legacy_imported.metadata["library_file_id"], "301")

    def test_redirect_outside_trusted_domain_and_oversized_download_rejected(self) -> None:
        client = _FakeImportClient()

        redirect_candidate = ModelSearchResult(
            provider="printables",
            result_id="printables:99",
            title="Sneaky Redirect",
            source="https://www.printables.com/model/99",
            metadata={
                "download_url": "https://files.printables.com/files/redirect-evil.gcode.3mf"
            },
        )
        with _LocalRoutingHttpClient("127.0.0.1", self.port) as http_client:
            with self.assertRaisesRegex(
                UnsupportedPublicImportError, "redirected outside its trusted provider domain"
            ):
                import_public_candidate(
                    redirect_candidate, client=client, http_client=http_client
                )

        oversized_candidate = ModelSearchResult(
            provider="thingiverse",
            result_id="thingiverse:77",
            title="Huge Part",
            source="https://www.thingiverse.com/thing:77",
            metadata={
                "download_url": "https://cdn.thingiverse.com/files/oversized.gcode.3mf"
            },
        )
        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES": "1024"}
        ):
            with _LocalRoutingHttpClient("127.0.0.1", self.port) as http_client:
                with self.assertRaisesRegex(ValueError, "larger than the configured limit"):
                    import_public_candidate(
                        oversized_candidate, client=client, http_client=http_client
                    )

    def test_stl_requires_slice_options_and_polls_with_progressive_backoff(self) -> None:
        client = _FakeImportClient()
        client.library_files["555"] = {
            "id": "555",
            "filename": "bracket.gcode.3mf",
            "file_type": "gcode.3mf",
            "file_size": 4096,
            "file_hash": "sha256:sliced555",
            "estimated_minutes": 48,
            "estimated_grams": 19.0,
        }
        client.slice_polls = [
            {"status": "queued"},
            {"status": "running"},
            {"status": "running"},
            {"status": "completed", "output_file_id": "555"},
        ]

        candidate = ModelSearchResult(
            provider="thingiverse",
            result_id="thingiverse:100",
            title="Raw Bracket",
            source="https://www.thingiverse.com/thing:100",
            metadata={
                "download_url": "https://cdn.thingiverse.com/assets/bracket.stl",
            },
        )

        # Without slice_options -> PublicImportNeedsSlicingError immediately.
        with self.assertRaises(PublicImportNeedsSlicingError):
            import_public_candidate(
                candidate,
                client=client,
                downloader=lambda _url: DownloadedPublicFile(
                    content=b"solid bracket\nendsolid", filename="bracket.stl"
                ),
            )

        sleep_calls: list[float] = []
        with mock.patch("print_concierge.public_imports.time.sleep", side_effect=sleep_calls.append):
            imported = import_public_candidate(
                candidate,
                client=client,
                downloader=lambda _url: DownloadedPublicFile(
                    content=b"solid bracket\nendsolid", filename="bracket.stl"
                ),
                slice_options={"printer_preset_id": "a1-mini-0.4"},
                slice_wait_seconds=60.0,
            )

        self.assertEqual(sleep_calls, [0.3, 0.5, 1.0])
        self.assertEqual(imported.metadata["library_file_id"], "555")
        self.assertEqual(imported.metadata["slice_job_id"], "slice-job-77")
        self.assertEqual(imported.metadata["file_type"], "gcode.3mf")
        self.assertEqual(imported.file_hash, "sha256:sliced555")
        self.assertTrue(client.slice_calls[0][1]["export_3mf"])


if __name__ == "__main__":
    unittest.main()
