from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from print_concierge.audit import AuditLogger, REDACTED, redact_secrets
from print_concierge.models import AuditEvent


class AuditTests(unittest.TestCase):
    def test_redact_secrets_covers_keys_and_inline_patterns(self) -> None:
        raw = {
            "api_key": "raw-api-key",
            "x_api_key": "x-key-value",
            "X-API-Key": "header-key-value",
            "password": "super-password",
            "client_secret": "very-secret",
            "access_code": "12345678",
            "serial_number": "01P00A123456789",
            "camera_url": "rtsp://bblp:12345678@192.168.1.20:322/streaming/live/1",
            "token": "tok_abc",
            "nested": {
                "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
                "note": (
                    "Leak check: Bearer my.jwt.token-123, "
                    "sk-" + "proj_1234567890abcdef, "
                    "pc_live_secret_999, "
                    "rtsp://user:pass@10.0.0.5:554/stream, "
                    "printer access code 87654321"
                ),
            },
            "items": ("safe-value", "pc_tuple_secret_1"),
            "safe_count": 42,
        }

        redacted = redact_secrets(raw)

        for key in (
            "api_key",
            "x_api_key",
            "X-API-Key",
            "password",
            "client_secret",
            "access_code",
            "serial_number",
            "camera_url",
            "token",
        ):
            self.assertEqual(redacted[key], REDACTED)

        self.assertEqual(redacted["nested"]["authorization"], REDACTED)
        note = redacted["nested"]["note"]
        for leaked in (
            "my.jwt.token-123",
            "sk-" + "proj_1234567890abcdef",
            "pc_live_secret_999",
            "rtsp://",
            "87654321",
        ):
            self.assertNotIn(leaked, note)
        self.assertGreaterEqual(note.count(REDACTED), 5)

        self.assertEqual(redacted["items"], ["safe-value", REDACTED])
        self.assertEqual(redacted["safe_count"], 42)

    def test_memory_audit_logger_records_redacted_events(self) -> None:
        logger = AuditLogger.memory()
        recorded = logger.record(
            AuditEvent(
                event_type="bambuddy.call",
                actor_id="u1",
                job_id="plan-1",
                details={
                    "api_key": "secret-1",
                    "message": "Using sk-secret_key_123",
                },
            )
        )
        self.assertEqual(len(logger.events), 1)
        self.assertEqual(recorded["details"]["api_key"], REDACTED)
        self.assertEqual(recorded["details"]["message"], f"Using {REDACTED}")

    def test_jsonl_creation_permissions_and_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir) / "secure_audit_dir"
            log_path = log_dir / "audit.jsonl"
            logger = AuditLogger.jsonl(log_path)

            logger.record(
                AuditEvent(
                    event_type="print_plan.prepared",
                    actor_id="alice",
                    job_id="job-1",
                    details={"x_api_key": "top-secret", "serial": "SN-999"},
                )
            )
            logger.record(
                AuditEvent(
                    event_type="print_request.created",
                    actor_id="alice",
                    job_id="job-1",
                    details={"camera_url": "rtsp://192.168.1.9/live"},
                )
            )

            self.assertTrue(log_dir.exists())
            self.assertTrue(log_path.exists())

            dir_mode = stat.S_IMODE(os.stat(log_dir).st_mode)
            file_mode = stat.S_IMODE(os.stat(log_path).st_mode)
            self.assertEqual(dir_mode, 0o700)
            self.assertEqual(file_mode, 0o600)

            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            first = json.loads(lines[0])
            second = json.loads(lines[1])
            self.assertEqual(first["event_type"], "print_plan.prepared")
            self.assertEqual(first["details"]["x_api_key"], REDACTED)
            self.assertEqual(first["details"]["serial"], REDACTED)
            self.assertEqual(second["details"]["camera_url"], REDACTED)

    def test_from_env_off_default_and_explicit_path(self) -> None:
        for disabled_val in ("off", "OFF", "false", "0", "no"):
            with mock.patch.dict(
                os.environ, {"PRINT_CONCIERGE_AUDIT_LOG": disabled_val}, clear=True
            ):
                self.assertIsNone(AuditLogger.from_env())

        with tempfile.TemporaryDirectory() as tmpdir:
            state_db = Path(tmpdir) / "state" / "state.sqlite3"
            with mock.patch.dict(
                os.environ, {"PRINT_CONCIERGE_STATE_DB": str(state_db)}, clear=True
            ):
                logger = AuditLogger.from_env()
                self.assertIsNotNone(logger)
                assert logger is not None
                self.assertEqual(logger.path, state_db.parent / "audit.jsonl")

            custom_log = Path(tmpdir) / "custom" / "events.jsonl"
            with mock.patch.dict(
                os.environ, {"PRINT_CONCIERGE_AUDIT_LOG": str(custom_log)}, clear=True
            ):
                logger = AuditLogger.from_env()
                self.assertIsNotNone(logger)
                assert logger is not None
                self.assertEqual(logger.path, custom_log)


if __name__ == "__main__":
    unittest.main()
