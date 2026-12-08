from __future__ import annotations

import base64
import hashlib
import io
import os
import unittest
from unittest import mock

from print_concierge.bambuddy import (
    BambuddyError,
    BambuddyNotFoundError,
    SandboxBambuddyClient,
)


class SandboxBambuddyClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = SandboxBambuddyClient()
        self.addCleanup(self.client.close)

    def test_repr_confirms_no_network_or_hardware(self) -> None:
        self.assertEqual(
            repr(self.client),
            "SandboxBambuddyClient(network=False, hardware=False)",
        )

    def test_printers_and_status(self) -> None:
        printers = self.client.list_printers()
        self.assertEqual(len(printers), 1)
        self.assertEqual(printers[0]["printer_id"], "1")
        self.assertTrue(printers[0]["sandbox"])

        printer = self.client.get_printer("1")
        self.assertEqual(printer["model"], "Bambu Lab A1 mini")
        self.assertEqual(printer["nozzle_diameter_mm"], 0.4)
        self.assertEqual(printer["build_volume_mm"], [180, 180, 180])
        self.assertEqual(len(printer["ams_trays"]), 2)

        status = self.client.get_printer_status("1")
        self.assertEqual(status["printer_id"], "1")
        self.assertEqual(status["status"], "idle")
        self.assertEqual(status["nozzle_diameter_mm"], 0.4)
        self.assertEqual(len(status["ams_trays"]), 2)
        self.assertTrue(status["sandbox"])

        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_printer("999")
        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_printer_status("999")

    def test_archives_and_presets_and_makerworld_status(self) -> None:
        archives = self.client.list_archives()
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0]["archive_id"], "101")

        archive = self.client.get_archive("101")
        self.assertEqual(archive["file_type"], "gcode.3mf")
        self.assertEqual(archive["estimated_minutes"], 42)
        self.assertEqual(archive["estimated_grams"], 18.5)

        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_archive("404")

        presets = self.client.list_slicer_presets()
        self.assertIn("printers", presets)
        self.assertIn("filaments", presets)

        mw_status = self.client.get_makerworld_status()
        self.assertEqual(mw_status["status"], "sandbox")
        self.assertFalse(mw_status["network"])

    def test_upload_and_get_library_file_bytes_and_stream(self) -> None:
        raw_bytes = b"sandbox-3mf-data"
        uploaded = self.client.upload_library_file(
            filename="holder.gcode.3mf",
            content=raw_bytes,
            folder_id=5,
        )
        expected_hash = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        self.assertEqual(uploaded["file_type"], "gcode.3mf")
        self.assertEqual(uploaded["file_hash"], expected_hash)
        self.assertEqual(uploaded["file_size"], len(raw_bytes))
        self.assertEqual(uploaded["folder_id"], "5")

        fetched = self.client.get_library_file(uploaded["id"])
        self.assertEqual(fetched, uploaded)

        stream_data = b"stream-stl-content"
        uploaded_stream = self.client.upload_library_file(
            filename="bracket.stl",
            file_obj=io.BytesIO(stream_data),
            content_length=len(stream_data),
        )
        self.assertEqual(uploaded_stream["file_type"], "stl")
        self.assertEqual(uploaded_stream["file_size"], len(stream_data))
        self.assertNotEqual(uploaded_stream["id"], uploaded["id"])

        with self.assertRaises(ValueError):
            self.client.upload_library_file(filename="missing.3mf")
        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_library_file("does-not-exist")

    def test_get_snapshot(self) -> None:
        snap = self.client.get_snapshot("1")
        self.assertEqual(snap["printer_id"], "1")
        self.assertTrue(snap["snapshot_id"].startswith("snap_"))
        self.assertEqual(snap["content_type"], "image/jpeg")
        self.assertGreater(snap["size_bytes"], 0)
        self.assertTrue(snap["sandbox"])
        self.assertNotIn("image_base64", snap)

        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "false"}, clear=False
        ):
            disabled = self.client.get_snapshot("1", include_image=True)
            self.assertNotIn("image_base64", disabled)
            self.assertIn("image_omitted_reason", disabled)

        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "true"}, clear=False
        ):
            enabled = self.client.get_snapshot("1", include_image=True)
            self.assertEqual(enabled["content_type"], "image/png")
            raw_png = base64.b64decode(enabled["image_base64"], validate=True)
            self.assertTrue(raw_png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(enabled["size_bytes"], len(raw_png))

        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_snapshot("999")

    def test_queue_print_confirmation_gate_and_job_status(self) -> None:
        base_plan = {
            "job_id": "plan-abc",
            "plan_hash": "sha256:planhash",
            "printer": {"printer_id": "1"},
            "model": {"metadata": {"archive_id": "101"}},
            "material_profile": "PLA / 0.20mm Standard",
        }
        with self.assertRaisesRegex(BambuddyError, "approved Print Concierge gateway"):
            self.client.queue_print(base_plan)

        confirmed_plan = {**base_plan, "_print_concierge_confirmed": True}
        queued = self.client.queue_print(confirmed_plan)
        job_id = queued["job_id"]
        self.assertTrue(job_id.startswith("sandbox-queue-"))
        self.assertEqual(queued["status"], "pending_manual_start")
        self.assertFalse(queued["queue_item"]["hardware_touched"])
        self.assertEqual(queued["queue_item"]["network_calls"], 0)
        self.assertTrue(queued["queue_item"]["sandbox"])

        status = self.client.get_job_status(job_id)
        self.assertEqual(status["job_id"], job_id)
        self.assertEqual(status["status"], "pending_manual_start")
        self.assertEqual(len(self.client.list_queue()), 1)

        with self.assertRaises(BambuddyNotFoundError):
            self.client.get_job_status("sandbox-queue-missing")


if __name__ == "__main__":
    unittest.main()
