from __future__ import annotations

import json
import re
import tomllib
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_MCP_TOOLS = (
    "list_printers",
    "get_printer_status",
    "get_printer_snapshot",
    "list_slicer_presets",
    "search_archive_or_models",
    "inspect_model",
    "get_public_import_status",
    "import_public_candidate",
    "import_model_url",
    "prepare_print_plan",
    "create_print_request",
    "get_print_request_status",
    "queue_print_request",
    "get_job_status",
)

UNIMPLEMENTED_TOOL_NAMES = (
    "show_print_plan",
    "pause_print",
    "cancel_print",
    "queue_confirmed_print",
    "request_confirmation",
    "start_confirmed_print",
)

REQUIRED_SKILL_AND_PACKAGE_FILES = (
    "skills/print-concierge/SKILL.md",
    "skills/print-concierge/references/workflow.md",
    "skills/print-concierge/references/safety.md",
    "skills/print-concierge/agents/openai.yaml",
    "packages/claude/SKILL.md",
    "packages/claude/claude_desktop_config.example.json",
    "packages/codex/print-concierge/SKILL.md",
    "packages/hermes/skill.yaml",
    "packages/hermes/handler.js",
    "packages/openclaw/print-concierge/SKILL.md",
    "docs/installable-skills.md",
)

REMOVED_LEGACY_FILES = (
    "uv.lock",
    "MARKETING.md",
    "IMPLEMENTATION_PLAN.md",
    "docs/github-launch.md",
    "src/print_concierge/confirmations.py",
    "src/print_concierge/storage.py",
)

REAL_SECRET_PATTERNS = (
    ("openai_or_anthropic_key", re.compile(r"\b" + "sk-" + r"(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "private_key_block",
        re.compile("-----BEGIN " + r"(?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    ),
    ("rtsp_credentials", re.compile(r"rtsp://[^\s\"']+:[^\s\"']+@")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b")),
)


def _iter_repo_text_files(paths: tuple[str, ...]) -> list[Path]:
    collected: list[Path] = []
    for rel in paths:
        target = REPO_ROOT / rel
        if target.is_file():
            collected.append(target)
        elif target.is_dir():
            for child in sorted(target.rglob("*")):
                if child.is_file() and "__pycache__" not in child.parts:
                    collected.append(child)
    return collected


class TestDocsAndSkills(unittest.TestCase):
    def test_pyproject_version_license_and_zero_runtime_dependencies(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["version"], "0.3.0")
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["license"], {"text": "MIT"})

        license_path = REPO_ROOT / "LICENSE"
        self.assertTrue(license_path.is_file(), "Missing LICENSE file")
        license_text = license_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("Daghan Percinel", license_text)

    def test_github_ci_and_release_workflows_exist_with_expected_jobs(self) -> None:
        ci_path = REPO_ROOT / ".github/workflows/ci.yml"
        release_path = REPO_ROOT / ".github/workflows/release.yml"
        self.assertTrue(ci_path.is_file(), "Missing .github/workflows/ci.yml")
        self.assertTrue(release_path.is_file(), "Missing .github/workflows/release.yml")

        ci_text = ci_path.read_text(encoding="utf-8")
        self.assertRegex(ci_text, r"(?m)^\s{2}test:\s*$")
        self.assertRegex(ci_text, r"(?m)^\s{2}docker:\s*$")
        self.assertIn("unittest discover -s tests", ci_text)
        self.assertIn("compileall", ci_text)
        self.assertIn("0.3.0", ci_text)
        self.assertIn("14", ci_text)

        release_text = release_path.read_text(encoding="utf-8")
        self.assertRegex(release_text, r"(?m)^\s{2}build-and-test:\s*$")
        self.assertRegex(release_text, r"(?m)^\s{2}pypi-publish:\s*$")
        self.assertRegex(release_text, r"(?m)^\s{2}github-release:\s*$")
        self.assertIn("pypa/gh-action-pypi-publish@release/v1", release_text)
        self.assertIn("softprops/action-gh-release@v2", release_text)

    def test_removed_legacy_files_do_not_exist(self) -> None:
        for rel in REMOVED_LEGACY_FILES:
            with self.subTest(path=rel):
                self.assertFalse(
                    (REPO_ROOT / rel).exists(),
                    f"Legacy file should not exist in v0.2: {rel}",
                )

    def test_readme_ai_boundary_and_manual_start_default(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Where AI is (and isn't) involved", readme)
        self.assertIn("0% AI", readme)
        self.assertRegex(readme, r"manual_start\s*=\s*true|PRINT_CONCIERGE_BAMBUDDY_MANUAL_START.*true")

    def test_docker_compose_and_dockerfile_hardening(self) -> None:
        compose = (REPO_ROOT / "docker-compose.example.yml").read_text(encoding="utf-8")
        self.assertIn("PRINT_CONCIERGE_STATE_DB", compose)
        self.assertNotRegex(compose, r"\bPRINT_CONCIERGE_DB\b")
        self.assertNotRegex(compose, r"\bPRINT_CONCIERGE_OWNER_ID\b")

        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"(?m)^FROM\s+python:3\.12-alpine\s*$")
        self.assertRegex(dockerfile, r"(?m)^USER\s+concierge\s*$")

    def test_required_skill_and_package_files_exist_and_claude_config_valid_json(self) -> None:
        for rel in REQUIRED_SKILL_AND_PACKAGE_FILES:
            with self.subTest(path=rel):
                path = REPO_ROOT / rel
                self.assertTrue(path.is_file(), f"Missing required file: {rel}")

        claude_cfg_path = (
            REPO_ROOT / "packages/claude/claude_desktop_config.example.json"
        )
        cfg = json.loads(claude_cfg_path.read_text(encoding="utf-8"))
        self.assertIn("mcpServers", cfg)
        self.assertIn("print-concierge", cfg["mcpServers"])
        self.assertEqual(
            cfg["mcpServers"]["print-concierge"]["command"], "print-concierge-mcp"
        )

    def test_skills_and_packages_advertise_only_real_fourteen_tools(self) -> None:
        self.assertEqual(len(EXPECTED_MCP_TOOLS), 14)
        skill_and_pkg_files = _iter_repo_text_files(("skills", "packages"))
        self.assertTrue(skill_and_pkg_files)

        for path in skill_and_pkg_files:
            text = path.read_text(encoding="utf-8")
            for forbidden in UNIMPLEMENTED_TOOL_NAMES:
                self.assertNotIn(
                    forbidden,
                    text,
                    f"Unimplemented tool {forbidden!r} found in {path.relative_to(REPO_ROOT)}",
                )

        contract_files = (
            "README.md",
            "skills/print-concierge/SKILL.md",
            "skills/print-concierge/references/workflow.md",
            "packages/claude/SKILL.md",
            "packages/codex/print-concierge/SKILL.md",
            "packages/hermes/skill.yaml",
            "packages/hermes/handler.js",
            "packages/openclaw/print-concierge/SKILL.md",
            "docs/installable-skills.md",
        )
        for rel in contract_files:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for tool in EXPECTED_MCP_TOOLS:
                with self.subTest(file=rel, tool=tool):
                    self.assertIn(
                        tool,
                        text,
                        f"Expected MCP tool {tool!r} missing from {rel}",
                    )

    def test_no_stale_boilerplate_in_docs(self) -> None:
        doc_files = _iter_repo_text_files(
            ("README.md", "SECURITY.md", "ARCHITECTURE.md", "ROADMAP.md", "docs")
        )
        banned_phrases = (
            re.compile(r"v1\.3\s+hardening", re.IGNORECASE),
            re.compile(r"skeptic\s+feedback", re.IGNORECASE),
        )
        for path in doc_files:
            text = path.read_text(encoding="utf-8")
            for pattern in banned_phrases:
                self.assertIsNone(
                    pattern.search(text),
                    f"Stale boilerplate matched {pattern.pattern!r} in {path.relative_to(REPO_ROOT)}",
                )

    def test_zero_real_secret_patterns_across_repo(self) -> None:
        scan_targets = _iter_repo_text_files(
            (
                "src",
                "docs",
                "skills",
                "packages",
                ".github",
                ".env.example",
                "README.md",
                "SECURITY.md",
            )
        )
        self.assertTrue(scan_targets)
        for path in scan_targets:
            text = path.read_text(encoding="utf-8")
            for label, pattern in REAL_SECRET_PATTERNS:
                match = pattern.search(text)
                self.assertIsNone(
                    match,
                    f"Potential secret ({label}) found in {path.relative_to(REPO_ROOT)}",
                )


if __name__ == "__main__":
    unittest.main()
