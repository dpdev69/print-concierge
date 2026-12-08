from __future__ import annotations

import os
import unittest
from unittest import mock

from print_concierge.policy import PolicyConfig, PolicyEngine


class PolicyTests(unittest.TestCase):
    def test_capability_modes_control_queueing(self) -> None:
        for mode in ("search_only", "prepare_only"):
            engine = PolicyEngine(PolicyConfig(capability_mode=mode))
            decision = engine.evaluate(action="queue_print", confirmation_id="req_1")
            self.assertFalse(decision.allowed)
            self.assertIn("queue_disabled_by_capability_mode", decision.risk_flags)

        for mode in ("queue_enabled", "admin"):
            engine = PolicyEngine(PolicyConfig(capability_mode=mode))
            decision = engine.evaluate(action="queue_print", confirmation_id="req_1")
            self.assertTrue(decision.allowed)
            self.assertNotIn("queue_disabled_by_capability_mode", decision.risk_flags)

        with self.assertRaises(ValueError):
            PolicyConfig(capability_mode="invalid_mode")

    def test_approval_mode_validation_and_from_env(self) -> None:
        self.assertEqual(PolicyConfig(approval_mode="host_confirm").approval_mode, "host_confirm")
        self.assertEqual(PolicyConfig(approval_mode="local_cli").approval_mode, "local_cli")
        with self.assertRaises(ValueError):
            PolicyConfig(approval_mode="auto_approve")

        env = {
            "PRINT_CONCIERGE_CAPABILITY_MODE": "prepare_only",
            "PRINT_CONCIERGE_APPROVAL_MODE": "local_cli",
            "PRINT_CONCIERGE_ALLOWED_USERS": "alice, bob",
            "PRINT_CONCIERGE_ALLOWED_CHATS": "chat-1",
            "PRINT_CONCIERGE_ALLOWED_PRINTERS": "1,2",
            "PRINT_CONCIERGE_DENY_LONG_DURATION_JOBS": "true",
            "PRINT_CONCIERGE_ALLOW_RAW_GCODE": "yes",
            "PRINT_CONCIERGE_REQUIRE_SNAPSHOT_FOR_REMOTE": "1",
            "PRINT_CONCIERGE_MAX_DURATION_MINUTES": "240",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = PolicyConfig.from_env()

        self.assertEqual(cfg.capability_mode, "prepare_only")
        self.assertEqual(cfg.approval_mode, "local_cli")
        self.assertEqual(cfg.allowed_users, frozenset({"alice", "bob"}))
        self.assertEqual(cfg.allowed_chats, frozenset({"chat-1"}))
        self.assertEqual(cfg.allowed_printers, frozenset({"1", "2"}))
        self.assertTrue(cfg.deny_long_duration_jobs)
        self.assertTrue(cfg.allow_raw_gcode)
        self.assertTrue(cfg.require_snapshot_for_remote)
        self.assertEqual(cfg.max_duration_minutes, 240)

        with mock.patch.dict(
            os.environ, {"PRINT_CONCIERGE_MAX_DURATION_MINUTES": "off"}, clear=True
        ):
            self.assertIsNone(PolicyConfig.from_env().max_duration_minutes)

    def test_confirmation_required_actions(self) -> None:
        engine = PolicyEngine()
        denied = engine.evaluate(action="queue_print", confirmation_id=None)
        self.assertFalse(denied.allowed)
        self.assertIn("missing_confirmation", denied.risk_flags)

        allowed = engine.evaluate(action="queue_print", confirmation_id="req_123")
        self.assertTrue(allowed.allowed)

    def test_nested_raw_gcode_blocked_while_bambu_gcode_3mf_allowed(self) -> None:
        engine = PolicyEngine(PolicyConfig(allow_raw_gcode=False))

        blocked_plans = [
            {"model": {"metadata": {"file_type": "gcode"}}},
            {"model": {"metadata": {"source_type": "raw_gcode"}}},
            {"model": {"metadata": {"file_name": "benchy.gcode"}}},
            {"model": {"file_name": "benchy.GCODE"}},
            {"source_type": "raw_gcode"},
            {"raw_gcode": "G28\nG1 X10"},
        ]
        for plan in blocked_plans:
            decision = engine.evaluate(
                action="queue_print", plan=plan, confirmation_id="req_1"
            )
            self.assertFalse(decision.allowed, f"Expected denial for {plan}")
            self.assertIn("raw_gcode", decision.risk_flags)

        allowed_bambu_plan = {
            "model": {
                "file_name": "benchy.gcode.3mf",
                "metadata": {
                    "file_type": "gcode.3mf",
                    "file_name": "benchy.gcode.3mf",
                    "source_type": "archive",
                },
            }
        }
        decision = engine.evaluate(
            action="queue_print", plan=allowed_bambu_plan, confirmation_id="req_1"
        )
        self.assertTrue(decision.allowed)
        self.assertNotIn("raw_gcode", decision.risk_flags)

        permissive_engine = PolicyEngine(PolicyConfig(allow_raw_gcode=True))
        permissive_decision = permissive_engine.evaluate(
            action="queue_print",
            plan={"model": {"metadata": {"file_type": "gcode", "file_name": "part.gcode"}}},
            confirmation_id="req_1",
        )
        self.assertTrue(permissive_decision.allowed)
        self.assertNotIn("raw_gcode", permissive_decision.risk_flags)

    def test_high_temp_material_and_open_frame_warning(self) -> None:
        engine = PolicyEngine()

        for mat in ("ABS", "ASA", "PA"):
            a1_plan = {
                "material_profile": f"{mat} / 0.20mm Standard",
                "printer": {"model": "Bambu Lab A1 mini"},
            }
            decision = engine.evaluate(
                action="queue_print", plan=a1_plan, confirmation_id="req_1"
            )
            self.assertTrue(decision.allowed)
            self.assertIn("high_temp_material", decision.risk_flags)
            self.assertIn("open_frame_high_temp_warning", decision.risk_flags)

            p1s_plan = {
                "material_profile": f"{mat} / 0.20mm Standard",
                "printer": {"model": "Bambu Lab P1S"},
            }
            p1s_decision = engine.evaluate(
                action="queue_print", plan=p1s_plan, confirmation_id="req_1"
            )
            self.assertTrue(p1s_decision.allowed)
            self.assertIn("high_temp_material", p1s_decision.risk_flags)
            self.assertNotIn("open_frame_high_temp_warning", p1s_decision.risk_flags)

    def test_duration_warning_vs_denial(self) -> None:
        warn_engine = PolicyEngine(
            PolicyConfig(max_duration_minutes=120, deny_long_duration_jobs=False)
        )
        warn_decision = warn_engine.evaluate(
            action="queue_print",
            plan={"estimated_minutes": 180},
            confirmation_id="req_1",
        )
        self.assertTrue(warn_decision.allowed)
        self.assertIn("long_duration", warn_decision.risk_flags)

        deny_engine = PolicyEngine(
            PolicyConfig(max_duration_minutes=120, deny_long_duration_jobs=True)
        )
        deny_decision = deny_engine.evaluate(
            action="queue_print",
            plan={"estimated_minutes": 180},
            confirmation_id="req_1",
        )
        self.assertFalse(deny_decision.allowed)
        self.assertIn("long_duration", deny_decision.risk_flags)

    def test_allowlists_and_remote_snapshot_requirement(self) -> None:
        engine = PolicyEngine(
            PolicyConfig(
                allowed_users=frozenset({"alice"}),
                allowed_chats=frozenset({"chat-1"}),
                allowed_printers=frozenset({"1"}),
                require_snapshot_for_remote=True,
            )
        )

        denied = engine.evaluate(
            action="queue_print",
            user_id="mallory",
            chat_id="chat-9",
            printer_id="99",
            confirmation_id="req_1",
            remote=True,
            snapshot_id=None,
        )
        self.assertFalse(denied.allowed)
        self.assertIn("user_not_allowed", denied.risk_flags)
        self.assertIn("chat_not_allowed", denied.risk_flags)
        self.assertIn("printer_not_allowed", denied.risk_flags)
        self.assertIn("snapshot_required", denied.risk_flags)

        allowed = engine.evaluate(
            action="queue_print",
            user_id="alice",
            chat_id="chat-1",
            printer_id="1",
            confirmation_id="req_1",
            remote=True,
            snapshot_id="snap_1234",
        )
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.risk_flags, [])


if __name__ == "__main__":
    unittest.main()
