from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from print_concierge import __version__
from print_concierge.bambuddy import SandboxBambuddyClient
from print_concierge.interfaces import cli
from print_concierge.search.base import ModelSearchResult, SearchProvider
from print_concierge.search.composite import CompositeSearchProvider


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


class _SpyNoArchiveClient(SandboxBambuddyClient):
    """Spy client that explodes if list_archives() is touched."""

    def list_archives(self) -> list[dict[str, Any]]:
        raise AssertionError("should not fetch archives")

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        return {"job_id": str(job_id), "status": "pending_manual_start"}


class _BrokenProvider(SearchProvider):
    provider_name = "flaky_remote"

    def search(self, query: str, **kwargs: Any) -> list[ModelSearchResult]:
        raise RuntimeError("connection timed out")


class _StaticArchiveProvider(SearchProvider):
    provider_name = "local_archive"

    def search(self, query: str, **kwargs: Any) -> list[ModelSearchResult]:
        return [
            ModelSearchResult(
                provider="local_archive",
                result_id="archive:101",
                title="Headphone and Cable Holder",
                archive_id="101",
                file_name="headphone-cable-holder-demo.3mf",
                file_hash="sha256:sandbox-headphone-cable-holder",
            )
        ]


class TestCli(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "state.sqlite3"
        self.audit_path = Path(self._tmp.name) / "audit.jsonl"

    def _sandbox_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            "PRINT_CONCIERGE_BAMBUDDY_BACKEND": "sandbox",
            "PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED": "false",
            "PRINT_CONCIERGE_STATE_DB": str(self.db_path),
            "PRINT_CONCIERGE_AUDIT_LOG": str(self.audit_path),
        }
        if extra:
            env.update(extra)
        return env

    def _run_cli(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        clear_bambuddy_env: bool = False,
        client: Any = None,
        search_provider: Any = None,
    ) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        patched_env = os.environ.copy()
        for key in (
            "PRINT_CONCIERGE_MAKERWORLD_SEARCH_URL",
            "PRINT_CONCIERGE_PRINTABLES_SEARCH_URL",
            "PRINT_CONCIERGE_EXTERNAL_SEARCH_PROVIDERS",
        ):
            patched_env.pop(key, None)
        if clear_bambuddy_env:
            for key in (
                "BAMBUDDY_BASE_URL",
                "BAMBUDDY_API_KEY",
                "PRINT_CONCIERGE_BAMBUDDY_BACKEND",
            ):
                patched_env.pop(key, None)
        if env:
            patched_env.update(env)
        with mock.patch.dict(os.environ, patched_env, clear=True):
            rc = cli.main(
                argv,
                client=client,
                search_provider=search_provider,
                output=out,
                err=err,
            )
        return rc, out.getvalue(), err.getvalue()

    def test_version_flag_prints_0_3_0_and_exits_zero(self) -> None:
        rc, stdout, stderr = self._run_cli(["--version"])
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        self.assertIn("0.3.0", stdout)
        self.assertEqual(stdout.strip(), f"print-concierge {__version__}")

    def test_subprocess_module_version_smoke_check(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC_DIR)
        env["PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED"] = "false"
        proc = subprocess.run(
            [sys.executable, "-m", "print_concierge", "--version"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
        self.assertIn("0.3.0", proc.stdout)

    def test_lazy_archive_load_commands_never_fetch_archives(self) -> None:
        spy_client = _SpyNoArchiveClient()
        self.addCleanup(spy_client.close)
        env = self._sandbox_env()

        commands = [
            ["printers"],
            ["status", "1"],
            ["snapshot", "1"],
            ["snapshot", "1", "--include-image"],
            ["slicer-presets"],
            ["import-status"],
            ["inspect-model", "https://makerworld.com/en/models/12345"],
            ["inspect-model", "https://www.thingiverse.com/thing:12345"],
            ["approvals", "list"],
            ["job-status", "sandbox-queue-1234"],
        ]
        for argv in commands:
            with self.subTest(argv=argv):
                rc, stdout, stderr = self._run_cli(argv, env=env, client=spy_client)
                self.assertEqual(rc, 0)
                self.assertEqual(stderr, "")
                json.loads(stdout)

    def test_cli_snapshot_include_image_inspect_model_and_import_url(self) -> None:
        sandbox_client = SandboxBambuddyClient()
        self.addCleanup(sandbox_client.close)

        # snapshot --include-image when disabled vs enabled
        rc, out, err = self._run_cli(
            ["snapshot", "1", "--include-image"],
            env=self._sandbox_env({"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "false"}),
            client=sandbox_client,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        snap_disabled = json.loads(out)
        self.assertNotIn("image_base64", snap_disabled)
        self.assertIn("image_omitted_reason", snap_disabled)

        rc, out, err = self._run_cli(
            ["snapshot", "1", "--include-image"],
            env=self._sandbox_env({"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "true"}),
            client=sandbox_client,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        snap_enabled = json.loads(out)
        self.assertEqual(snap_enabled["content_type"], "image/png")
        raw_png = base64.b64decode(snap_enabled["image_base64"], validate=True)
        self.assertTrue(raw_png.startswith(b"\x89PNG\r\n\x1a\n"))

        # inspect-model for Thingiverse works with zero Bambuddy env (no client needed)
        rc, out, err = self._run_cli(
            ["inspect-model", "https://www.thingiverse.com/thing:2789086"],
            env={"PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED": "false"},
            clear_bambuddy_env=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        tv = json.loads(out)
        self.assertEqual(tv["provider"], "thingiverse")
        self.assertEqual(tv["model_id"], "2789086")
        self.assertIn("page_discovery_only", tv["warnings"])

        # inspect-model by bare ID + --provider printables (mocked GraphQL)
        class _MockPrintablesProvider:
            def fetch_model_files(self, model_id: str) -> dict[str, Any]:
                return {
                    "id": str(model_id),
                    "name": "Mock Holder",
                    "slug": "mock-holder",
                    "license": "CC-BY-4.0",
                    "stls": [{"name": "holder.stl"}],
                    "gcodes": [],
                }

            def close(self) -> None:
                return None

        with mock.patch(
            "print_concierge.url_imports.PrintablesGraphQLProvider",
            return_value=_MockPrintablesProvider(),
        ):
            rc, out, err = self._run_cli(
                ["inspect-model", "55862", "--provider", "printables"],
                env={"PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED": "false"},
                clear_bambuddy_env=True,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        pr = json.loads(out)
        self.assertEqual(pr["provider"], "printables")
        self.assertEqual(pr["name"], "Mock Holder")
        self.assertEqual(pr["stl_count"], 1)

        # import-url for MakerWorld delegates cleanly through Bambuddy client
        class _FakeMakerWorldClient(SandboxBambuddyClient):
            def import_makerworld_model(
                self,
                *,
                model_id: int,
                profile_id: int | None = None,
                folder_id: int | None = None,
            ) -> dict[str, Any]:
                uploaded = self.upload_library_file(
                    filename=f"mw_{model_id}.gcode.3mf",
                    content=b"MW-CLI-IMPORT",
                    folder_id=folder_id,
                )
                return {
                    "library_file_id": uploaded["id"],
                    "profile_id": profile_id or 101,
                    "folder_id": folder_id,
                    "filename": uploaded["filename"],
                }

        mw_client = _FakeMakerWorldClient()
        self.addCleanup(mw_client.close)
        rc, out, err = self._run_cli(
            [
                "import-url",
                "https://makerworld.com/en/models/999888#profileId-77",
                "--folder-id",
                "3",
            ],
            env=self._sandbox_env(),
            client=mw_client,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        imported = json.loads(out)
        self.assertEqual(imported["provider"], "bambuddy_library")
        self.assertEqual(imported["metadata"]["makerworld_profile_id"], "77")
        self.assertTrue(imported["file_hash"].startswith("sha256:"))

    def test_approvals_list_succeeds_with_no_bambuddy_env_and_zero_network(self) -> None:
        env = {
            "PRINT_CONCIERGE_STATE_DB": str(self.db_path),
            "PRINT_CONCIERGE_AUDIT_LOG": str(self.audit_path),
            "PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED": "false",
        }
        rc, stdout, stderr = self._run_cli(
            ["approvals", "list"],
            env=env,
            clear_bambuddy_env=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(json.loads(stdout), [])

    def test_search_with_provider_errors_and_with_errors_flag(self) -> None:
        composite = CompositeSearchProvider(
            [_StaticArchiveProvider(), _BrokenProvider()]
        )
        env = self._sandbox_env()

        # Default search: emits results list on stdout and warning on stderr
        rc, stdout, stderr = self._run_cli(
            ["search", "headphone"], env=env, search_provider=composite
        )
        self.assertEqual(rc, 0)
        results = json.loads(stdout)
        self.assertIsInstance(results, list)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["archive_id"], "101")
        self.assertIn("warning: search provider error(s):", stderr)
        self.assertIn("flaky_remote", stderr)

        # --with-errors: emits structured payload with results + provider_errors, no stderr warning
        rc, stdout, stderr = self._run_cli(
            ["search", "headphone", "--with-errors"],
            env=env,
            search_provider=composite,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        payload = json.loads(stdout)
        self.assertEqual(len(payload["results"]), 1)
        self.assertEqual(len(payload["provider_errors"]), 1)
        self.assertEqual(payload["provider_errors"][0]["provider"], "flaky_remote")

    def test_sandbox_env_default_client_offline(self) -> None:
        env = self._sandbox_env()
        rc, out, err = self._run_cli(["printers"], env=env)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)[0]["id"], "1")

        rc, out, err = self._run_cli(["search", "headphone"], env=env)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)[0]["archive_id"], "101")

    def test_full_sandbox_cli_lifecycle_and_reject(self) -> None:
        env = self._sandbox_env({"PRINT_CONCIERGE_APPROVAL_MODE": "local_cli"})
        sandbox_client = SandboxBambuddyClient()
        self.addCleanup(sandbox_client.close)

        # 1. printers
        rc, out, err = self._run_cli(["printers"], env=env, client=sandbox_client)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        printers = json.loads(out)
        self.assertEqual(printers[0]["id"], "1")

        # 2. archives
        rc, out, _ = self._run_cli(["archives"], env=env, client=sandbox_client)
        self.assertEqual(rc, 0)
        archives = json.loads(out)
        self.assertEqual(archives[0]["archive_id"], "101")

        # 3. search (offline sandbox only)
        rc, out, err = self._run_cli(
            ["search", "headphone"], env=env, client=sandbox_client
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        search_results = json.loads(out)
        self.assertEqual(search_results[0]["archive_id"], "101")

        # 4. snapshot 1
        rc, out, _ = self._run_cli(["snapshot", "1"], env=env, client=sandbox_client)
        self.assertEqual(rc, 0)
        snap = json.loads(out)
        self.assertTrue(snap["sha256"])
        self.assertNotIn("camera_url", snap)

        # 5. prepare --archive-id 101 ...
        rc, plan_json, _ = self._run_cli(
            [
                "prepare",
                "--archive-id",
                "101",
                "--printer-id",
                "1",
                "--material",
                "PLA",
                "--profile",
                "0.20mm Standard",
            ],
            env=env,
            client=sandbox_client,
        )
        self.assertEqual(rc, 0)
        plan = json.loads(plan_json)
        self.assertTrue(plan["plan_hash"])

        # 6. request-print
        rc, req_json, _ = self._run_cli(
            ["request-print", "--plan-json", plan_json],
            env=env,
            client=sandbox_client,
        )
        self.assertEqual(rc, 0)
        req = json.loads(req_json)
        request_id = req["request_id"]
        self.assertEqual(req["status"], "pending_user_approval")

        # 7. approvals list & show
        rc, out, _ = self._run_cli(["approvals", "list"], env=env, client=sandbox_client)
        self.assertEqual(rc, 0)
        listed = json.loads(out)
        self.assertTrue(any(item["request_id"] == request_id for item in listed))

        rc, out, _ = self._run_cli(
            ["approvals", "show", request_id], env=env, client=sandbox_client
        )
        self.assertEqual(rc, 0)
        shown = json.loads(out)
        self.assertEqual(shown["request_id"], request_id)
        self.assertEqual(shown["status"], "pending_user_approval")

        # 8. approvals approve <id>
        rc, out, _ = self._run_cli(
            ["approvals", "approve", request_id], env=env, client=sandbox_client
        )
        self.assertEqual(rc, 0)
        approved = json.loads(out)
        self.assertEqual(approved["status"], "approved")

        # 9. queue-request <id>
        rc, out, _ = self._run_cli(
            ["queue-request", request_id], env=env, client=sandbox_client
        )
        self.assertEqual(rc, 0)
        queued = json.loads(out)
        self.assertEqual(queued["status"], "queued")
        job_id = queued["queue_result"]["job_id"]
        self.assertTrue(job_id)

        # 10. job-status <job_id>
        rc, out, _ = self._run_cli(
            ["job-status", job_id], env=env, client=sandbox_client
        )
        self.assertEqual(rc, 0)
        job_status = json.loads(out)
        self.assertEqual(job_status["job_id"], job_id)
        self.assertEqual(job_status["status"], "pending_manual_start")

        # 11. Second request + approvals reject
        rc, req2_json, _ = self._run_cli(
            ["request-print", "--plan-json", plan_json],
            env=env,
            client=sandbox_client,
        )
        self.assertEqual(rc, 0)
        req2_id = json.loads(req2_json)["request_id"]

        rc, out, _ = self._run_cli(
            ["approvals", "reject", req2_id], env=env, client=sandbox_client
        )
        self.assertEqual(rc, 0)
        rejected = json.loads(out)
        self.assertEqual(rejected["request_id"], req2_id)
        self.assertEqual(rejected["status"], "rejected")

        # Verify audit log recorded lifecycle events
        self.assertTrue(self.audit_path.exists())
        events = [
            json.loads(line)["event_type"]
            for line in self.audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertIn("print_plan.prepared", events)
        self.assertIn("print_request.created", events)
        self.assertIn("print_request.approved", events)
        self.assertIn("print_request.rejected", events)


if __name__ == "__main__":
    unittest.main()
