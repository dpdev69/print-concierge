from __future__ import annotations

import os
import stat
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any

from print_concierge.audit import AuditLogger
from print_concierge.bambuddy import BambuddyError, SandboxBambuddyClient
from print_concierge.models import to_jsonable
from print_concierge.planner import prepare_print_plan_from_bambuddy
from print_concierge.policy import PolicyConfig, PolicyEngine
from print_concierge.runtime import (
    RuntimeApprovalService,
    RuntimeQueueGateway,
    RuntimeState,
)


class _FailingQueueClient:
    def queue_print(self, plan: dict[str, Any]) -> dict[str, Any]:
        raise BambuddyError("Bambuddy queue endpoint returned 503")


class RuntimeGatewayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.db_path = Path(self.tmpdir.name) / "state" / "state.sqlite3"
        self.state = RuntimeState(self.db_path)
        self.addCleanup(self.state.close)
        self.sandbox = SandboxBambuddyClient()
        self.addCleanup(self.sandbox.close)

    def _make_verified_plan(self, *, filename: str = "demo.gcode.3mf") -> dict[str, Any]:
        uploaded = self.sandbox.upload_library_file(
            filename=filename, content=b"sliced-content"
        )
        plan = prepare_print_plan_from_bambuddy(
            client=self.sandbox,
            printer_id="1",
            library_file_id=uploaded["id"],
            material="PLA",
            profile="0.20mm Standard",
            user_id="alice",
            session_id="chat-1",
        )
        return to_jsonable(plan)

    def test_wal_mode_persistent_connection_and_file_permissions(self) -> None:
        self.state.initialize()
        conn1 = self.state._connect()
        conn2 = self.state._connect()
        self.assertIs(conn1, conn2, "RuntimeState should reuse a single persistent SQLite connection")

        journal_mode = conn1.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(str(journal_mode).lower(), "wal")

        file_mode = stat.S_IMODE(os.stat(self.db_path).st_mode)
        self.assertEqual(file_mode, 0o600)

    def test_list_print_requests_batch_expires_overdue_requests(self) -> None:
        plan_active = self._make_verified_plan(filename="active.gcode.3mf")
        plan_overdue_1 = self._make_verified_plan(filename="overdue1.gcode.3mf")
        plan_overdue_2 = self._make_verified_plan(filename="overdue2.gcode.3mf")

        req_active = self.state.create_print_request(plan_active, ttl=timedelta(minutes=30))
        req_exp1 = self.state.create_print_request(plan_overdue_1, ttl=timedelta(seconds=-10))
        req_exp2 = self.state.create_print_request(plan_overdue_2, ttl=timedelta(seconds=-20))

        all_requests = self.state.list_print_requests(limit=20)
        by_id = {r["request_id"]: r["status"] for r in all_requests}
        self.assertEqual(by_id[req_active["request_id"]], "pending_user_approval")
        self.assertEqual(by_id[req_exp1["request_id"]], "expired")
        self.assertEqual(by_id[req_exp2["request_id"]], "expired")

        pending_only = self.state.list_print_requests(status="pending_user_approval")
        self.assertEqual([r["request_id"] for r in pending_only], [req_active["request_id"]])

        expired_only = self.state.list_print_requests(status="expired")
        self.assertEqual(
            {r["request_id"] for r in expired_only},
            {req_exp1["request_id"], req_exp2["request_id"]},
        )

    def test_claim_request_atomic_single_use_and_approval_modes(self) -> None:
        # host_confirm allows claiming pending_user_approval once, then rejects second claim.
        plan_host = self._make_verified_plan(filename="host.gcode.3mf")
        req_host = self.state.create_print_request(plan_host)

        claimed, _ = self.state.claim_request_for_queue(
            req_host["request_id"], approval_mode="host_confirm"
        )
        self.assertEqual(claimed["status"], "queueing")

        with self.assertRaisesRegex(ValueError, "already queueing"):
            self.state.claim_request_for_queue(
                req_host["request_id"], approval_mode="host_confirm"
            )

        self.state.mark_request_queued(
            request_id=req_host["request_id"],
            plan_hash=plan_host["plan_hash"],
            job_id="sandbox-queue-1",
            queue_payload=plan_host,
            queue_result={"job_id": "sandbox-queue-1", "status": "queued"},
        )
        with self.assertRaisesRegex(ValueError, "already used"):
            self.state.claim_request_for_queue(
                req_host["request_id"], approval_mode="host_confirm"
            )

        # local_cli strictly rejects pending_user_approval until approve_print_request() is called.
        plan_cli = self._make_verified_plan(filename="cli.gcode.3mf")
        approvals = RuntimeApprovalService(self.state)
        req_cli = approvals.create_print_request(plan_cli)

        with self.assertRaisesRegex(ValueError, "requires local CLI approval"):
            self.state.claim_request_for_queue(
                req_cli["request_id"], approval_mode="local_cli"
            )

        approved = approvals.approve_print_request(req_cli["request_id"])
        self.assertEqual(approved["status"], "approved")

        claimed_cli, _ = self.state.claim_request_for_queue(
            req_cli["request_id"], approval_mode="local_cli"
        )
        self.assertEqual(claimed_cli["status"], "queueing")

    def test_gateway_enforces_nested_raw_gcode_denial_and_allows_gcode_3mf(self) -> None:
        audit = AuditLogger.memory()
        approvals = RuntimeApprovalService(self.state, audit_logger=audit)
        gateway = RuntimeQueueGateway(
            self.state,
            self.sandbox,
            policy_engine=PolicyEngine(PolicyConfig(allow_raw_gcode=False)),
            audit_logger=audit,
        )

        # Raw nested .gcode is blocked by policy.
        raw_gcode_plan = self._make_verified_plan(filename="unsafe.gcode")
        raw_req = approvals.create_print_request(raw_gcode_plan)
        with self.assertRaisesRegex(ValueError, "Raw G-code is blocked"):
            gateway.queue_print_request(raw_req["request_id"])
        self.assertEqual(audit.events[-1]["event_type"], "print_request.queue.denied")

        # Bambu .gcode.3mf is allowed and queued with full audit trail.
        safe_plan = self._make_verified_plan(filename="safe.gcode.3mf")
        safe_req = approvals.create_print_request(safe_plan)
        queued = gateway.queue_print_request(safe_req["request_id"])
        self.assertTrue(queued["job_id"].startswith("sandbox-queue-"))

        final_req = self.state.get_print_request(safe_req["request_id"])
        self.assertEqual(final_req["status"], "queued")
        self.assertEqual(final_req["queue_job_id"], queued["job_id"])

        event_types = [e["event_type"] for e in audit.events]
        for expected_event in (
            "print_request.created",
            "print_request.queue.policy_allowed",
            "print_request.queue.claimed",
            "print_request.queue.queued",
        ):
            self.assertIn(expected_event, event_types)

    def test_gateway_local_cli_mode_and_marks_failed_on_bambuddy_error(self) -> None:
        audit = AuditLogger.memory()
        approvals = RuntimeApprovalService(self.state, audit_logger=audit)

        # local_cli gateway rejects pending request before CLI approval.
        local_cli_gateway = RuntimeQueueGateway(
            self.state,
            self.sandbox,
            policy_engine=PolicyEngine(PolicyConfig(approval_mode="local_cli")),
            audit_logger=audit,
        )
        plan = self._make_verified_plan(filename="gated.gcode.3mf")
        req = approvals.create_print_request(plan)
        with self.assertRaisesRegex(ValueError, "requires local CLI approval"):
            local_cli_gateway.queue_print_request(req["request_id"])

        # After approval, simulate Bambuddy queue error -> request marked failed + audited.
        approvals.approve_print_request(req["request_id"])
        failing_gateway = RuntimeQueueGateway(
            self.state,
            _FailingQueueClient(),
            policy_engine=PolicyEngine(PolicyConfig(approval_mode="local_cli")),
            audit_logger=audit,
        )
        with self.assertRaises(BambuddyError):
            failing_gateway.queue_print_request(req["request_id"])

        failed_req = self.state.get_print_request(req["request_id"])
        self.assertEqual(failed_req["status"], "failed")
        self.assertIn("503", failed_req["queue_error"])
        self.assertEqual(audit.events[-1]["event_type"], "print_request.queue.failed")


if __name__ == "__main__":
    unittest.main()
