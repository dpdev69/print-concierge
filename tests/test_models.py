from __future__ import annotations

import unicodedata
import unittest

from print_concierge.models import (
    AuditEvent,
    ModelSearchResult,
    PrintPlan,
    PrintPlanStatus,
    PrinterInfo,
    RiskFlag,
    SCHEMA_VERSION,
    VOLATILE_FIELDS,
    to_jsonable,
)


def _make_plan(**overrides: object) -> PrintPlan:
    printer = overrides.pop(
        "printer",
        PrinterInfo(
            printer_id="1",
            display_name="Workshop A1 Mini",
            model="Bambu Lab A1 mini",
            current_status="idle",
            cached_thumbnail_url="https://example.invalid/thumb-a.png",
        ),
    )
    model = overrides.pop(
        "model",
        ModelSearchResult(
            source="bambuddy_archive",
            model_id="benchy-1",
            title="Café Benchy",
            file_hash="sha256:abc123",
            url="bambuddy://archives/101",
            cached_thumbnail_url="https://example.invalid/model-a.png",
            metadata={"archive_id": "101", "file_type": "gcode.3mf"},
        ),
    )
    defaults = {
        "job_id": "plan-001",
        "user_id": "user-1",
        "file_hash": "sha256:abc123",
        "printer": printer,
        "model": model,
        "material_profile": "PLA / 0.20mm Standard",
        "risk_flags": [RiskFlag(label="long_duration", severity="warning", detail="test")],
        "slicer_settings": {
            "session_id": "sess-42",
            "layer_height": 0.2,
            "infill_percent": 15.0,
        },
        "estimated_grams": 20.0,
        "estimated_minutes": 45,
        "created_at": "2026-01-01T00:00:00Z",
        "transient_metadata": {"note": "volatile-1"},
        "status": PrintPlanStatus.CONFIRMATION_REQUIRED,
    }
    defaults.update(overrides)
    return PrintPlan(**defaults)  # type: ignore[arg-type]


class ModelsTests(unittest.TestCase):
    def test_plan_hash_is_deterministic_and_ignores_volatile_fields(self) -> None:
        plan_a = _make_plan()
        plan_b = _make_plan(
            printer=PrinterInfo(
                printer_id="1",
                display_name="Workshop A1 Mini",
                model="Bambu Lab A1 mini",
                current_status="printing",
                cached_thumbnail_url="https://example.invalid/thumb-b.png",
            ),
            model=ModelSearchResult(
                source="bambuddy_archive",
                model_id="benchy-1",
                title="Café Benchy",
                file_hash="sha256:abc123",
                url="bambuddy://archives/101",
                cached_thumbnail_url="https://example.invalid/model-b.png",
                metadata={"archive_id": "101", "file_type": "gcode.3mf"},
            ),
            created_at="2026-12-31T23:59:59Z",
            transient_metadata={"note": "completely-different", "request_id": "req_1"},
            status=PrintPlanStatus.QUEUED,
        )

        self.assertTrue(plan_a.plan_hash.startswith("sha256:"))
        self.assertEqual(plan_a.plan_hash, plan_b.plan_hash)
        self.assertEqual(plan_a.canonical_json(), plan_b.canonical_json())

        canonical = plan_a.canonical_payload()
        for volatile_key in (
            "created_at",
            "current_status",
            "status",
            "transient_metadata",
            "cached_thumbnail_url",
        ):
            self.assertIn(volatile_key, VOLATILE_FIELDS)
            self.assertNotIn(volatile_key, canonical)
        self.assertNotIn("current_status", canonical["printer"])
        self.assertNotIn("cached_thumbnail_url", canonical["printer"])
        self.assertNotIn("cached_thumbnail_url", canonical["model"])

    def test_plan_hash_changes_when_immutable_field_changes(self) -> None:
        plan_a = _make_plan()
        plan_b = _make_plan(material_profile="PETG / 0.20mm Standard")
        self.assertNotEqual(plan_a.plan_hash, plan_b.plan_hash)

    def test_nfc_unicode_and_float_integer_normalization(self) -> None:
        nfc_title = unicodedata.normalize("NFC", "Café Benchy")
        nfd_title = unicodedata.normalize("NFD", "Café Benchy")
        self.assertNotEqual(nfc_title, nfd_title)

        plan_nfc = _make_plan(
            model=ModelSearchResult(
                source="bambuddy_archive",
                model_id="benchy-1",
                title=nfc_title,
                file_hash="sha256:abc123",
            ),
            slicer_settings={"session_id": "sess-1", "count": 2},
            estimated_grams=20,
        )
        plan_nfd = _make_plan(
            model=ModelSearchResult(
                source="bambuddy_archive",
                model_id="benchy-1",
                title=nfd_title,
                file_hash="sha256:abc123",
            ),
            slicer_settings={"session_id": "sess-1", "count": 2.0},
            estimated_grams=20.0,
        )

        self.assertEqual(plan_nfc.plan_hash, plan_nfd.plan_hash)
        payload = plan_nfd.canonical_payload()
        self.assertEqual(payload["model"]["title"], nfc_title)
        self.assertIs(type(payload["estimated_grams"]), int)
        self.assertEqual(payload["estimated_grams"], 20)
        self.assertIs(type(payload["slicer_settings"]["count"]), int)

    def test_validation_errors_on_missing_fields_and_invalid_types(self) -> None:
        with self.assertRaises(ValueError):
            ModelSearchResult(source="", model_id="m1", title="T", file_hash="h1")
        with self.assertRaises(ValueError):
            ModelSearchResult(source="s", model_id="  ", title="T", file_hash="h1")
        with self.assertRaises(ValueError):
            PrinterInfo(printer_id="1", display_name="", model="A1 mini")
        with self.assertRaises(ValueError):
            RiskFlag(label="warn", severity="")
        with self.assertRaises(ValueError):
            AuditEvent(event_type="   ")
        with self.assertRaises(ValueError):
            PrintPlan(
                job_id="j1",
                user_id="u1",
                file_hash="h1",
                printer="not-a-printer",  # type: ignore[arg-type]
                model=ModelSearchResult(
                    source="s", model_id="m1", title="T", file_hash="h1"
                ),
                material_profile="PLA",
            )
        with self.assertRaises(ValueError):
            PrintPlan(
                job_id="j1",
                user_id="u1",
                file_hash="h1",
                printer=PrinterInfo(printer_id="1", display_name="P1", model="A1 mini"),
                model="not-a-model",  # type: ignore[arg-type]
                material_profile="PLA",
            )

    def test_to_jsonable_hoists_plan_hash_and_session_id(self) -> None:
        plan = _make_plan()
        converted = to_jsonable(plan)

        self.assertEqual(converted["schema_version"], SCHEMA_VERSION)
        self.assertEqual(converted["plan_hash"], plan.plan_hash)
        self.assertEqual(converted["session_id"], "sess-42")
        self.assertEqual(converted["status"], "confirmation_required")
        self.assertEqual(converted["estimated_grams"], 20)

        plan_no_session = _make_plan(slicer_settings={"layer_height": 0.2})
        converted_no_session = to_jsonable(plan_no_session)
        self.assertEqual(converted_no_session["plan_hash"], plan_no_session.plan_hash)
        self.assertNotIn("session_id", converted_no_session)

        # Verify to_jsonable also handles enums, nested mappings, and AuditEvent.
        event = AuditEvent(event_type="test.event", actor_id="u1", details={"k": PrintPlanStatus.DRAFT})
        event_json = to_jsonable(event)
        self.assertEqual(event_json["event_type"], "test.event")
        self.assertEqual(event_json["details"]["k"], "draft")


if __name__ == "__main__":
    unittest.main()
