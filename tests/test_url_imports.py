from __future__ import annotations

import hashlib
import unittest
from typing import Any, BinaryIO, Mapping

from print_concierge.audit import AuditLogger
from print_concierge.public_imports import (
    DownloadedPublicFile,
    PublicImportNeedsSlicingError,
    UnsupportedPublicImportError,
)
from print_concierge.url_imports import (
    import_model_url,
    inspect_model,
    parse_model_url,
)


class _FakePrintablesProvider:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.requested_ids: list[str] = []
        self.closed = False

    def fetch_model_files(self, model_id: str) -> dict[str, Any]:
        self.requested_ids.append(str(model_id))
        return dict(self.payload)

    def close(self) -> None:
        self.closed = True


class _FakeUrlImportClient:
    def __init__(self, *, can_download: bool = True) -> None:
        self.can_download = can_download
        self.makerworld_calls: list[dict[str, Any]] = []
        self.uploads: list[dict[str, Any]] = []
        self.slice_calls: list[tuple[str, dict[str, Any]]] = []
        self.slice_polls: list[dict[str, Any]] = []
        self.library_files: dict[str, dict[str, Any]] = {}
        self._next_id = 300

    def get_makerworld_status(self) -> dict[str, Any]:
        return {
            "can_download": self.can_download,
            "authenticated": self.can_download,
            "status": "ready" if self.can_download else "not_authenticated",
        }

    def import_makerworld_model(
        self,
        *,
        model_id: int,
        profile_id: int | None = None,
        folder_id: int | None = None,
    ) -> dict[str, Any]:
        self.makerworld_calls.append(
            {"model_id": model_id, "profile_id": profile_id, "folder_id": folder_id}
        )
        file_id = "901"
        if file_id not in self.library_files:
            self.library_files[file_id] = {
                "id": file_id,
                "filename": f"mw_{model_id}.gcode.3mf",
                "file_type": "gcode.3mf",
                "file_size": 2048,
                "file_hash": f"sha256:mw-{model_id}",
                "estimated_minutes": 45,
                "estimated_grams": 22.0,
            }
        return {
            "library_file_id": file_id,
            "profile_id": profile_id or 101,
            "folder_id": folder_id,
            "filename": self.library_files[file_id]["filename"],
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
        if file_obj is not None:
            data = file_obj.read(content_length) if content_length is not None else file_obj.read()
        else:
            data = bytes(content or b"")
        file_id = str(self._next_id)
        self._next_id += 1
        lowered = filename.casefold()
        if lowered.endswith(".gcode.3mf"):
            file_type = "gcode.3mf"
        elif lowered.endswith(".stl"):
            file_type = "stl"
        else:
            file_type = "3mf"
        record = {
            "id": file_id,
            "filename": filename,
            "file_type": file_type,
            "file_size": len(data),
            "file_hash": f"sha256:{hashlib.sha256(data).hexdigest()}",
            "folder_id": folder_id,
            "estimated_minutes": 30,
            "estimated_grams": 12.5,
        }
        self.library_files[file_id] = record
        self.uploads.append({"id": file_id, "filename": filename, "data": data})
        return {"id": file_id, "filename": filename, "folder_id": folder_id}

    def get_library_file(self, file_id: str) -> dict[str, Any]:
        return dict(self.library_files[str(file_id)])

    def slice_library_file(
        self, file_id: str, slice_options: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.slice_calls.append((str(file_id), dict(slice_options)))
        return {"job_id": "slice-url-1", "status": "queued"}

    def get_slice_job(self, job_id: str) -> dict[str, Any]:
        return dict(self.slice_polls.pop(0))


class ParseModelUrlTests(unittest.TestCase):
    def test_makerworld_urls_with_and_without_profile_id(self) -> None:
        bare = parse_model_url("  https://makerworld.com/en/models/123456-desk-hook  ")
        self.assertEqual(bare["provider"], "makerworld")
        self.assertEqual(bare["model_id"], "123456")
        self.assertIsNone(bare["profile_id"])
        self.assertEqual(bare["canonical_url"], "https://makerworld.com/en/models/123456")
        self.assertFalse(bare["is_direct_file"])
        self.assertFalse(bare["needs_slicing"])

        with_fragment = parse_model_url(
            "https://www.makerworld.com/en/models/123456-desk-hook#profileId-789012"
        )
        self.assertEqual(with_fragment["model_id"], "123456")
        self.assertEqual(with_fragment["profile_id"], 789012)

        with_query = parse_model_url(
            "https://makerworld.com/en/models/98765?profileId=54321"
        )
        self.assertEqual(with_query["model_id"], "98765")
        self.assertEqual(with_query["profile_id"], 54321)

        with self.assertRaises(UnsupportedPublicImportError):
            parse_model_url("https://makerworld.com/en/search/models?keyword=hook")

    def test_printables_model_page_and_direct_files(self) -> None:
        page = parse_model_url(
            "https://www.printables.com/model/55862-desk-mount-headphone-holder-mount-clamp"
        )
        self.assertEqual(page["provider"], "printables")
        self.assertEqual(page["model_id"], "55862")
        self.assertEqual(page["canonical_url"], "https://www.printables.com/model/55862")
        self.assertFalse(page["is_direct_file"])
        self.assertIsNone(page["file_name"])

        direct_3mf = parse_model_url(
            "https://files.printables.com/media/prints/55862/holder.gcode.3mf"
        )
        self.assertEqual(direct_3mf["provider"], "printables")
        self.assertTrue(direct_3mf["is_direct_file"])
        self.assertEqual(direct_3mf["file_name"], "holder.gcode.3mf")
        self.assertFalse(direct_3mf["needs_slicing"])

        direct_stl = parse_model_url(
            "https://media.printables.com/media/prints/55862/clamp.STL"
        )
        self.assertEqual(direct_stl["provider"], "printables")
        self.assertTrue(direct_stl["is_direct_file"])
        self.assertEqual(direct_stl["file_name"], "clamp.STL")
        self.assertTrue(direct_stl["needs_slicing"])

    def test_thingiverse_page_and_direct_files(self) -> None:
        page = parse_model_url("https://www.thingiverse.com/thing:2789086")
        self.assertEqual(page["provider"], "thingiverse")
        self.assertEqual(page["model_id"], "2789086")
        self.assertEqual(page["canonical_url"], "https://www.thingiverse.com/thing:2789086")
        self.assertFalse(page["is_direct_file"])

        direct = parse_model_url(
            "https://cdn.thingiverse.com/assets/ab/cd/bracket.stl"
        )
        self.assertEqual(direct["provider"], "thingiverse")
        self.assertTrue(direct["is_direct_file"])
        self.assertEqual(direct["file_name"], "bracket.stl")
        self.assertTrue(direct["needs_slicing"])

    def test_rejects_http_and_untrusted_domains(self) -> None:
        bad_urls = [
            "",
            "http://makerworld.com/en/models/12345",
            "http://www.printables.com/model/55862",
            "https://evil.example.com/model/55862",
            "https://evilmakerworld.com/en/models/12345",
            "https://printables.com.attacker.test/model/55862",
            "ftp://files.printables.com/part.stl",
            "not-a-url",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(UnsupportedPublicImportError):
                    parse_model_url(bad)


class InspectModelTests(unittest.TestCase):
    def test_inspect_printables_mocked_graphql_with_non_bambu_warning(self) -> None:
        provider = _FakePrintablesProvider(
            {
                "id": "55862",
                "name": "Desk Mount Headphone Holder",
                "slug": "desk-mount-headphone-holder",
                "url": "https://www.printables.com/model/55862-desk-mount-headphone-holder",
                "license": {"abbreviation": "CC-BY-SA", "name": "Creative Commons BY-SA"},
                "stls": [
                    {"id": "1", "name": "clamp.stl", "file_size": 102400},
                    {"id": "2", "name": "screw.stl", "file_size": 51200},
                ],
                "gcodes": [
                    {
                        "id": "10",
                        "name": "clamp_0.2mm_PLA_MK3S.gcode",
                        "print_duration": 3600,
                        "weight": 25.4,
                        "printer": {"name": "Original Prusa i3 MK3S & MK3S+"},
                        "warnings": ["non_bambu_gcode_printer"],
                    }
                ],
            }
        )
        result = inspect_model(
            url="https://www.printables.com/model/55862-desk-mount-headphone-holder",
            printables_provider=provider,
        )
        self.assertEqual(provider.requested_ids, ["55862"])
        self.assertFalse(provider.closed)
        self.assertEqual(result["provider"], "printables")
        self.assertEqual(result["model_id"], "55862")
        self.assertEqual(result["name"], "Desk Mount Headphone Holder")
        self.assertEqual(result["license"], "CC-BY-SA")
        self.assertEqual(result["stl_count"], 2)
        self.assertEqual(result["gcode_count"], 1)
        self.assertEqual(result["importable_via"], "direct_file_url")
        self.assertIn("non_bambu_gcode_printer", result["warnings"])
        self.assertNotIn("missing_license", result["warnings"])

        # Also works via (provider, model_id) and flags missing_license when absent.
        unlicensed = _FakePrintablesProvider(
            {
                "id": "999",
                "name": "Mystery Part",
                "slug": "mystery-part",
                "license": None,
                "stls": [],
                "gcodes": [{"name": "part.gcode", "printer": "Prusa MINI"}],
            }
        )
        result_by_id = inspect_model(
            provider="printables",
            model_id="999",
            printables_provider=unlicensed,
        )
        self.assertIn("non_bambu_gcode_printer", result_by_id["warnings"])
        self.assertIn("missing_license", result_by_id["warnings"])

    def test_inspect_makerworld_with_status_warnings(self) -> None:
        ready_client = _FakeUrlImportClient(can_download=True)
        ready = inspect_model(
            url="https://makerworld.com/en/models/424242#profileId-777",
            client=ready_client,
        )
        self.assertEqual(ready["provider"], "makerworld")
        self.assertEqual(ready["model_id"], "424242")
        self.assertEqual(ready["profile_id"], 777)
        self.assertEqual(ready["importable_via"], "bambuddy_makerworld")
        self.assertTrue(ready["makerworld_status"]["can_download"])
        self.assertEqual(ready["warnings"], [])

        blocked_client = _FakeUrlImportClient(can_download=False)
        blocked = inspect_model(
            url="https://makerworld.com/en/models/424242",
            client=blocked_client,
        )
        self.assertFalse(blocked["makerworld_status"]["can_download"])
        self.assertIn("makerworld_download_unavailable", blocked["warnings"])

    def test_inspect_thingiverse_page_direct_files_and_validation(self) -> None:
        tv = inspect_model(url="https://www.thingiverse.com/thing:12345")
        self.assertEqual(tv["provider"], "thingiverse")
        self.assertEqual(tv["model_id"], "12345")
        self.assertEqual(tv["importable_via"], "direct_file_url")
        self.assertIn("page_discovery_only", tv["warnings"])

        direct_sliced = inspect_model(
            url="https://files.printables.com/media/prints/1/part.gcode.3mf"
        )
        self.assertTrue(direct_sliced["is_direct_file"])
        self.assertFalse(direct_sliced["needs_slicing"])
        self.assertEqual(direct_sliced["warnings"], [])

        direct_stl = inspect_model(
            url="https://cdn.thingiverse.com/assets/part.stl"
        )
        self.assertTrue(direct_stl["is_direct_file"])
        self.assertTrue(direct_stl["needs_slicing"])
        self.assertIn("requires_slice_options", direct_stl["warnings"])

        with self.assertRaises(ValueError):
            inspect_model()


class ImportModelUrlTests(unittest.TestCase):
    def test_import_makerworld_url_through_bambuddy_and_verifies_hash(self) -> None:
        client = _FakeUrlImportClient()
        audit = AuditLogger.memory()
        imported = import_model_url(
            "https://makerworld.com/en/models/765432-cable-clip#profileId-888",
            client=client,
            folder_id=7,
            audit_logger=audit,
        )
        self.assertEqual(imported.provider, "bambuddy_library")
        self.assertEqual(imported.file_hash, "sha256:mw-765432")
        self.assertEqual(client.makerworld_calls[0]["model_id"], 765432)
        self.assertEqual(client.makerworld_calls[0]["profile_id"], 888)
        self.assertEqual(client.makerworld_calls[0]["folder_id"], 7)
        self.assertEqual(audit.events[-1]["event_type"], "public_import.completed")

        # Missing file_hash on imported library item must fail verification.
        client.library_files["901"] = {
            "id": "901",
            "filename": "mw_765432.gcode.3mf",
            "file_type": "gcode.3mf",
        }
        with self.assertRaisesRegex(ValueError, "missing a file hash"):
            import_model_url(
                "https://makerworld.com/en/models/765432",
                client=client,
                audit_logger=audit,
            )

    def test_import_printables_direct_gcode_3mf_cleanly(self) -> None:
        client = _FakeUrlImportClient()
        payload = b"SLICED-3MF-PAYLOAD"
        imported = import_model_url(
            "https://files.printables.com/media/prints/55862/holder.gcode.3mf",
            client=client,
            downloader=lambda _url: DownloadedPublicFile(
                content=payload, filename="holder.gcode.3mf"
            ),
        )
        expected_hash = f"sha256:{hashlib.sha256(payload).hexdigest()}"
        self.assertEqual(imported.provider, "bambuddy_library")
        self.assertEqual(imported.file_hash, expected_hash)
        self.assertEqual(imported.metadata["file_type"], "gcode.3mf")
        self.assertEqual(imported.metadata["source_type"], "printables")

    def test_import_printables_direct_stl_requires_slice_options(self) -> None:
        client = _FakeUrlImportClient()
        stl_bytes = b"solid clamp\nendsolid clamp"

        with self.assertRaises(PublicImportNeedsSlicingError):
            import_model_url(
                "https://files.printables.com/media/prints/55862/clamp.stl",
                client=client,
                downloader=lambda _url: DownloadedPublicFile(
                    content=stl_bytes, filename="clamp.stl"
                ),
            )

        client.library_files["777"] = {
            "id": "777",
            "filename": "clamp.gcode.3mf",
            "file_type": "gcode.3mf",
            "file_size": 4096,
            "file_hash": "sha256:sliced-clamp-777",
            "estimated_minutes": 40,
            "estimated_grams": 16.0,
        }
        client.slice_polls = [{"status": "completed", "output_file_id": "777"}]
        imported = import_model_url(
            "https://files.printables.com/media/prints/55862/clamp.stl",
            client=client,
            downloader=lambda _url: DownloadedPublicFile(
                content=stl_bytes, filename="clamp.stl"
            ),
            slice_options={"printer_preset_id": "a1-mini-0.4"},
        )
        self.assertEqual(imported.metadata["library_file_id"], "777")
        self.assertEqual(imported.file_hash, "sha256:sliced-clamp-777")
        self.assertEqual(len(client.slice_calls), 1)

    def test_import_printables_and_thingiverse_page_urls_raise_helpful_error(self) -> None:
        client = _FakeUrlImportClient()
        for url in (
            "https://www.printables.com/model/55862-desk-mount-headphone-holder",
            "https://www.thingiverse.com/thing:2789086",
        ):
            with self.subTest(url=url):
                with self.assertRaisesRegex(
                    UnsupportedPublicImportError,
                    r"inspect_model.*direct file URL",
                ):
                    import_model_url(url, client=client)


if __name__ == "__main__":
    unittest.main()
