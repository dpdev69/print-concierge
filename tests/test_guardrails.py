from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock

from print_concierge.bambuddy import BambuddyClient, SandboxBambuddyClient
from print_concierge.bambuddy.client import MAX_SNAPSHOT_IMAGE_BYTES
from print_concierge.guardrails import (
    evaluate_hardware_guardrails,
    extract_printer_hardware,
)
from print_concierge.planner import prepare_print_plan_from_bambuddy
from print_concierge.policy import PolicyConfig, PolicyEngine


_SAMPLE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_OVERSIZED_IMAGE = b"\x89PNG\r\n\x1a\n" + (b"0" * (MAX_SNAPSHOT_IMAGE_BYTES + 128))


class _SnapshotHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/api/v1/printers/1/camera/snapshot":
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(_SAMPLE_JPEG)))
            self.end_headers()
            self.wfile.write(_SAMPLE_JPEG)
            return

        if self.path == "/api/v1/printers/2/camera/snapshot":
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(_OVERSIZED_IMAGE)))
            self.end_headers()
            self.wfile.write(_OVERSIZED_IMAGE)
            return

        if self.path == "/api/v1/printers/3/camera/snapshot":
            sample_rtsp = "rtsp://" + "bblp" + ":secret@10.0.0.3:322/live"
            sample_rtsps = "rtsps://" + "bblp" + ":secret@10.0.0.3:322/live"
            body = json.dumps(
                {
                    "snapshot_id": "snap-json-3",
                    "printer_id": "3",
                    "camera_url": sample_rtsp,
                    "rtsp_url": sample_rtsp,
                    "stream_url": sample_rtsps,
                    "note": sample_rtsp,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class ExtractPrinterHardwareTests(unittest.TestCase):
    def test_mqtt_nested_ams_and_external_vt_tray(self) -> None:
        printer = {"id": "1", "model": "Bambu Lab X1C"}
        status = {
            "ams": {
                "ams": [
                    {
                        "id": "0",
                        "tray": [
                            {"id": "0", "tray_type": "PLA", "tray_color": "FFFFFFFF"},
                            {"id": "1", "tray_type": "", "tray_color": ""},
                            {"id": "2", "tray_type": "PETG", "tray_color": "000000FF"},
                        ],
                    }
                ]
            },
            "vt_tray": {"tray_type": "TPU", "tray_color": "FF0000FF"},
            "nozzle_diameter": "0.4",
        }
        hw = extract_printer_hardware(printer, status)
        self.assertEqual(
            hw["ams_trays"],
            [
                {"slot": "ams0:0", "material": "PLA", "color": "FFFFFFFF"},
                {"slot": "ams0:2", "material": "PETG", "color": "000000FF"},
                {"slot": "external", "material": "TPU", "color": "FF0000FF"},
            ],
        )
        self.assertEqual(hw["loaded_materials"], ["PLA", "PETG", "TPU"])
        self.assertEqual(hw["nozzle_diameter_mm"], 0.4)
        self.assertEqual(hw["build_volume_mm"], [256, 256, 256])
        self.assertIs(hw["is_open_frame"], False)

    def test_ams_trays_loaded_filaments_and_explicit_build_volume(self) -> None:
        printer = {
            "id": "2",
            "model": "Custom CoreXY",
            "build_volume_mm": [300, 300, 350],
            "ams_trays": [{"slot": "1", "material": "pla", "color": "White"}],
            "loaded_filaments": ["ASA", {"slot": "2", "material": "PETG", "color": "Blue"}],
            "nozzle_diameter_mm": 0.6,
        }
        hw = extract_printer_hardware(printer)
        self.assertEqual(hw["build_volume_mm"], [300, 300, 350])
        self.assertEqual(hw["nozzle_diameter_mm"], 0.6)
        self.assertEqual(hw["loaded_materials"], ["PLA", "ASA", "PETG"])
        self.assertEqual([t["slot"] for t in hw["ams_trays"]], ["1", "2"])
        self.assertIsNone(hw["is_open_frame"])

    def test_inferred_build_volumes_and_open_frame_models(self) -> None:
        cases = [
            ("Bambu Lab A1 mini", [180, 180, 180], True),
            ("Bambu Lab A1", [256, 256, 256], True),
            ("Bambu Lab P1P", [256, 256, 256], True),
            ("Bambu Lab P1S", [256, 256, 256], False),
            ("Bambu Lab X1C", [256, 256, 256], False),
            ("Bambu Lab H2D", [350, 320, 325], False),
            ("Unknown Printer", None, None),
        ]
        for model, expected_vol, expected_open in cases:
            with self.subTest(model=model):
                hw = extract_printer_hardware({"model": model})
                self.assertEqual(hw["build_volume_mm"], expected_vol)
                self.assertIs(hw["is_open_frame"], expected_open)


class HardwareGuardrailsPolicyTests(unittest.TestCase):
    def test_filament_not_loaded_warning_denial_and_matched_slot(self) -> None:
        base_printer = {
            "id": "1",
            "model": "Bambu Lab A1 mini",
            "capabilities": {
                "ams_trays": [
                    {"slot": "1", "material": "PLA", "color": "White"},
                    {"slot": "2", "material": "PETG", "color": "Black"},
                ],
                "loaded_materials": ["PLA", "PETG"],
                "nozzle_diameter_mm": 0.4,
                "build_volume_mm": [180, 180, 180],
                "is_open_frame": True,
            },
        }

        matched_plan = {
            "printer": base_printer,
            "material_profile": "PETG / 0.20mm Standard",
        }
        reasons, flags, details = evaluate_hardware_guardrails(matched_plan)
        self.assertNotIn("filament_not_loaded", flags)
        self.assertEqual(reasons, [])
        self.assertEqual(details["matched_ams_slots"], ["2"])
        self.assertEqual(details["loaded_materials"], ["PLA", "PETG"])

        unloaded_plan = {
            "printer": base_printer,
            "material_profile": "TPU / 0.20mm Standard",
        }
        warn_decision = PolicyEngine(PolicyConfig(deny_unloaded_filament=False)).evaluate(
            action="queue_print", plan=unloaded_plan, confirmation_id="req_1"
        )
        self.assertTrue(warn_decision.allowed)
        self.assertIn("filament_not_loaded", warn_decision.risk_flags)

        deny_decision = PolicyEngine(PolicyConfig(deny_unloaded_filament=True)).evaluate(
            action="queue_print", plan=unloaded_plan, confirmation_id="req_1"
        )
        self.assertFalse(deny_decision.allowed)
        self.assertIn("filament_not_loaded", deny_decision.risk_flags)

    def test_nozzle_size_mismatch_ignores_layer_height_and_catches_explicit_nozzle(self) -> None:
        printer = {
            "id": "1",
            "model": "Bambu Lab P1S",
            "capabilities": {
                "nozzle_diameter_mm": 0.4,
                "build_volume_mm": [256, 256, 256],
                "is_open_frame": False,
            },
        }

        # Layer height "0.20mm Standard" MUST NOT trigger nozzle mismatch on 0.4mm nozzle.
        layer_height_plan = {
            "printer": printer,
            "material_profile": "PLA / 0.20mm Standard",
            "slicer_settings": {"profile": {"name": "0.20mm Standard @BBL P1S"}},
        }
        _, flags, details = evaluate_hardware_guardrails(layer_height_plan)
        self.assertNotIn("nozzle_size_mismatch", flags)
        self.assertIsNone(details["requested_nozzle_diameter_mm"])

        # Explicit "0.2mm nozzle" text triggers mismatch.
        text_mismatch_plan = {
            "printer": printer,
            "material_profile": "PLA / 0.2mm nozzle fine detail",
        }
        warn_res = PolicyEngine(PolicyConfig(deny_nozzle_mismatch=False)).evaluate(
            action="queue_print", plan=text_mismatch_plan, confirmation_id="req_1"
        )
        self.assertTrue(warn_res.allowed)
        self.assertIn("nozzle_size_mismatch", warn_res.risk_flags)

        deny_res = PolicyEngine(PolicyConfig(deny_nozzle_mismatch=True)).evaluate(
            action="queue_print", plan=text_mismatch_plan, confirmation_id="req_1"
        )
        self.assertFalse(deny_res.allowed)
        self.assertIn("nozzle_size_mismatch", deny_res.risk_flags)

        # Explicit nozzle_diameter_mm=0.2 in model metadata triggers mismatch.
        key_mismatch_plan = {
            "printer": printer,
            "material_profile": "PLA / 0.12mm High Quality",
            "model": {"metadata": {"nozzle_diameter_mm": 0.2}},
        }
        _, key_flags, key_details = evaluate_hardware_guardrails(key_mismatch_plan)
        self.assertIn("nozzle_size_mismatch", key_flags)
        self.assertEqual(key_details["requested_nozzle_diameter_mm"], 0.2)

    def test_build_volume_mismatch_dimensions_and_target_printer(self) -> None:
        a1_mini = {"id": "1", "model": "Bambu Lab A1 mini"}
        p1s = {"id": "2", "model": "Bambu Lab P1S"}

        oversized_plan = {
            "printer": a1_mini,
            "material_profile": "PLA / 0.20mm Standard",
            "model": {"metadata": {"dimensions_mm": [220, 220, 50]}},
        }
        warn = PolicyEngine(PolicyConfig(deny_build_volume_mismatch=False)).evaluate(
            action="queue_print", plan=oversized_plan, confirmation_id="req_1"
        )
        self.assertTrue(warn.allowed)
        self.assertIn("build_volume_mismatch", warn.risk_flags)

        deny = PolicyEngine(PolicyConfig(deny_build_volume_mismatch=True)).evaluate(
            action="queue_print", plan=oversized_plan, confirmation_id="req_1"
        )
        self.assertFalse(deny.allowed)
        self.assertIn("build_volume_mismatch", deny.risk_flags)

        # Fits cleanly on P1S (256x256x256).
        fits_p1s = {
            "printer": p1s,
            "material_profile": "PLA / 0.20mm Standard",
            "model": {"metadata": {"dimensions_mm": [220, 220, 50]}},
        }
        _, p1s_flags, _ = evaluate_hardware_guardrails(fits_p1s)
        self.assertNotIn("build_volume_mismatch", p1s_flags)

        # X1C / P1S target printer metadata on A1 mini triggers warning.
        for target in ("Bambu Lab X1C", "P1S"):
            with self.subTest(target=target):
                larger_target_plan = {
                    "printer": a1_mini,
                    "material_profile": "PLA / 0.20mm Standard",
                    "model": {"metadata": {"target_printer": target}},
                }
                _, target_flags, _ = evaluate_hardware_guardrails(larger_target_plan)
                self.assertIn("build_volume_mismatch", target_flags)

    def test_open_frame_high_temp_warning_models(self) -> None:
        engine = PolicyEngine()
        for open_model in ("Bambu Lab A1", "Bambu Lab A1 mini", "Bambu Lab P1P"):
            with self.subTest(model=open_model):
                decision = engine.evaluate(
                    action="queue_print",
                    plan={
                        "printer": {"model": open_model},
                        "material_profile": "ABS / 0.20mm Standard",
                    },
                    confirmation_id="req_1",
                )
                self.assertTrue(decision.allowed)
                self.assertIn("open_frame_high_temp_warning", decision.risk_flags)
                self.assertEqual(
                    decision.risk_flags.count("open_frame_high_temp_warning"), 1
                )

        for enclosed_model in ("Bambu Lab P1S", "Bambu Lab X1C"):
            with self.subTest(model=enclosed_model):
                decision = engine.evaluate(
                    action="queue_print",
                    plan={
                        "printer": {"model": enclosed_model},
                        "material_profile": "ABS / 0.20mm Standard",
                    },
                    confirmation_id="req_1",
                )
                self.assertTrue(decision.allowed)
                self.assertNotIn("open_frame_high_temp_warning", decision.risk_flags)

    def test_policy_config_from_env_guardrail_denials_and_planner_risk_flags(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT": "true",
                "PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH": "1",
                "PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH": "yes",
            },
            clear=True,
        ):
            cfg = PolicyConfig.from_env()
        self.assertTrue(cfg.deny_unloaded_filament)
        self.assertTrue(cfg.deny_nozzle_mismatch)
        self.assertTrue(cfg.deny_build_volume_mismatch)

        # Planner attaches hardware guardrail warnings onto PrintPlan.risk_flags.
        client = SandboxBambuddyClient()
        self.addCleanup(client.close)
        plan = prepare_print_plan_from_bambuddy(
            client=client,
            printer_id="1",
            material="ABS",
            profile="0.2mm nozzle Fine",
            archive_id="101",
            user_id="maker",
            session_id="sess-1",
        )
        labels = [rf.label for rf in plan.risk_flags]
        self.assertIn("filament_not_loaded", labels)
        self.assertIn("nozzle_size_mismatch", labels)
        self.assertIn("open_frame_high_temp_warning", labels)
        self.assertEqual(plan.printer.capabilities["nozzle_diameter_mm"], 0.4)
        self.assertEqual(list(plan.printer.capabilities["build_volume_mm"]), [180, 180, 180])


class SnapshotImagesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _SnapshotHandler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()
        self.addCleanup(self._stop_server)

        self.client = BambuddyClient(base_url=self.base_url, api_key="test-key")
        self.addCleanup(self.client.close)
        self.sandbox = SandboxBambuddyClient()
        self.addCleanup(self.sandbox.close)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

    def test_snapshot_image_omitted_when_env_disabled(self) -> None:
        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "false"}, clear=False
        ):
            snap = self.client.get_snapshot("1", include_image=True)
            self.assertNotIn("image_base64", snap)
            self.assertIn("PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES", snap["image_omitted_reason"])

            sb_snap = self.sandbox.get_snapshot("1", include_image=True)
            self.assertNotIn("image_base64", sb_snap)
            self.assertIn(
                "PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES", sb_snap["image_omitted_reason"]
            )

    def test_snapshot_image_returns_valid_jpeg_and_png_when_enabled(self) -> None:
        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "true"}, clear=False
        ):
            jpeg_snap = self.client.get_snapshot("1", include_image=True)
            self.assertEqual(jpeg_snap["content_type"], "image/jpeg")
            self.assertNotIn("image_omitted_reason", jpeg_snap)
            decoded_jpeg = base64.b64decode(jpeg_snap["image_base64"], validate=True)
            self.assertEqual(decoded_jpeg, _SAMPLE_JPEG)
            self.assertEqual(
                jpeg_snap["sha256"], hashlib.sha256(_SAMPLE_JPEG).hexdigest()
            )

            png_snap = self.sandbox.get_snapshot("1", include_image=True)
            self.assertEqual(png_snap["content_type"], "image/png")
            self.assertNotIn("image_omitted_reason", png_snap)
            decoded_png = base64.b64decode(png_snap["image_base64"], validate=True)
            self.assertTrue(decoded_png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(png_snap["size_bytes"], len(decoded_png))

    def test_snapshot_image_omits_oversized_and_never_leaks_rtsp_urls(self) -> None:
        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "true"}, clear=False
        ):
            oversized = self.client.get_snapshot("2", include_image=True)
            self.assertNotIn("image_base64", oversized)
            self.assertIn("2 MB", oversized["image_omitted_reason"])
            self.assertEqual(oversized["size_bytes"], len(_OVERSIZED_IMAGE))

            json_snap = self.client.get_snapshot("3", include_image=True)
            serialized = json.dumps(json_snap)
            self.assertNotIn("rtsp://", serialized)
            self.assertNotIn("rtsps://", serialized)
            self.assertEqual(json_snap["camera_url"], "<redacted>")
            self.assertEqual(json_snap["rtsp_url"], "<redacted>")
            self.assertEqual(json_snap["stream_url"], "<redacted>")


if __name__ == "__main__":
    unittest.main()
