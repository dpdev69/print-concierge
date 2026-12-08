# Security Review (v0.3.0)

## Summary

Print Concierge v0.3.0 runs on Python 3.11+ standard library only (`dependencies = []`, MIT License) and enforces a strict, deterministic safety boundary between optional chat clients and Bambuddy. The built-in stdio MCP server exposes exactly 14 tools with MCP Tool Annotations; `queue_print_request(request_id)` remains the **only** tool that submits work to a printer (`destructiveHint=True`), and the Bambuddy client has no `start_print`, `pause`, or `cancel` endpoints in its HTTP allowlist.

## Threat Model

- **Assets**: Bambuddy API key, printer identity/access codes/serial numbers/camera RTSP URLs, immutable print plans and pending requests, physical printer hardware and surroundings.
- **Adversaries**: Prompt-injection text in public model listings or pasted URLs, over-privileged or misconfigured agent profiles, oversized/malicious downloaded files, incompatible filament/nozzle/build-volume print parameters, accidental credential leakage, and ambiguous network failures during queueing.
- **Trust boundary**: Optional chat clients are untrusted planners. Print Concierge's deterministic Python backend is the policy, hardware guardrail, and approval gate. Bambuddy owns slicing and device communication; a human owns physical print start (`manual_start=true`).

## Controls Verified in v0.3.0

### 1. Zero Third-Party Runtime Supply Chain & Automated CI

- `pyproject.toml` declares `dependencies = []` (Python 3.11+ stdlib only) and MIT license metadata.
- Networking uses a stdlib pooled keep-alive `http.client` wrapper; the MCP server is a built-in stdio JSON-RPC 2.0 implementation; state persistence uses stdlib `sqlite3` in WAL mode.
- `Dockerfile` uses `python:3.12-alpine`, copies `src/print_concierge` directly with zero `pip` install, and runs as non-root UID 1000 (`concierge`).
- `.github/workflows/ci.yml` verifies tests across Python 3.11, 3.12, and 3.13, runs bytecode compilation and static secret-pattern scanning, and tests the non-root Alpine container and 14-tool MCP stdio handshake.
- `.github/workflows/release.yml` publishes to PyPI using OIDC trusted publishing (`pypa/gh-action-pypi-publish@release/v1`, no stored PyPI API tokens).

### 2. Secret & Camera Protection

- `.env` is gitignored; tests and docs contain placeholder credentials only.
- Bambuddy API keys, bearer tokens, printer access codes, serial numbers, and camera RTSP URLs are redacted in `repr`, errors, tool responses, and the append-only JSONL audit log (`PRINT_CONCIERGE_AUDIT_LOG`).
- `get_printer_snapshot` returns snapshot metadata and a SHA-256 digest without returning camera RTSP URLs or credentials. Binary images are off by default (`PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=false`); when explicitly enabled, `include_image=True` returns an MCP `image` content block capped at 2 MB (never duplicating base64 into the text payload) while continuing to strip all camera URLs.
- Runtime state enforces directory permissions `0700` and SQLite file permissions `0600`.

### 3. Prompt-Injection, URL Validation & Plan Integrity

- Public search results (`search_archive_or_models`) and model inspection output (`inspect_model`) are normalized into inert read-only discovery records and cannot directly invoke tools or bypass verification.
- `import_model_url` strictly enforces HTTPS and trusted provider domains (MakerWorld page URLs via Bambuddy, or trusted Printables/Thingiverse direct file URLs); `http://` and untrusted domains are rejected, and Printables page-only URLs return a clear non-mutating error.
- `prepare_print_plan` prefers backend-verified `archive_id` or `library_file_id` and fetches authoritative file hash, file type, printer model, hardware state, and duration metadata directly from Bambuddy. Local `file_path` and `file_bytes` inputs are rejected.
- Every pending request binds to an immutable SHA-256 `plan_hash`, printer, material, profile, and user/session context.

### 4. Queueing, Approval Modes & Maker Hardware Guardrails

- **Approval modes** (`PRINT_CONCIERGE_APPROVAL_MODE`):
  - `host_confirm` *(default)*: `queue_print_request` advertises `destructiveHint=True` so MCP hosts prompt per call.
  - `local_cli`: `queue_print_request` rejects unapproved requests until a human runs `print-concierge approvals approve <request_id>` out of band.
- **Capability modes**: `search_only` and `prepare_only` hard-deny queueing in `PolicyEngine`.
- **Nested raw G-code blocking**: Bare `.gcode` files are blocked across top-level and nested model metadata (`PRINT_CONCIERGE_ALLOW_RAW_GCODE=false`), while Bambu sliced `.gcode.3mf` files are allowed. `inspect_model` also warns on non-Bambu G-code files.
- **Maker hardware guardrails**:
  - `filament_not_loaded`: Checks requested material against loaded AMS trays and external spool; optionally hard-denied via `PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT=true`.
  - `nozzle_size_mismatch`: Flags explicit nozzle diameter mismatches without confusing layer heights (e.g., `0.20mm Standard`) with nozzle size; optionally hard-denied via `PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH=true`.
  - `build_volume_mismatch`: Flags models exceeding the printer's build volume or larger-printer plates targeted at an A1 mini; optionally hard-denied via `PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH=true`.
  - `open_frame_high_temp_warning`: Flags high-temperature materials (`ABS`, `ASA`, `NYLON`, `PA`, `PC`, `POLYCARBONATE`) on open-frame printers (`A1`, `A1 mini`, and `P1P`).
- **Duration, allowlists & remote snapshots**: Jobs exceeding `PRINT_CONCIERGE_MAX_DURATION_MINUTES` (default 480m) raise `long_duration` (optionally hard-denied). Enforces optional `allowed_users`, `allowed_chats`, `allowed_printers`, and `require_snapshot_for_remote`.
- **Atomic queue claims**: WAL SQLite atomically transitions requests to `queueing` before calling Bambuddy, then to `queued` only on an unambiguous queue/job ID, or `failed` with no automatic retry.
- **Allowlisted Bambuddy HTTP routes**: `BambuddyClient` has no `start_print`, `pause`, or `cancel` endpoints and sends `manual_start=true` by default.

### 5. Bounded Public Imports

- Direct-file imports (Printables/Thingiverse) require trusted provider-domain HTTPS URLs and stream into `SpooledTemporaryFile` bounded by `PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES` (default 150 MB).
- Source geometry (STL, etc.) must be sliced by Bambuddy using explicit presets from `list_slicer_presets` and verified before planning.

## Residual Risks & Operational Guidance

- **Host auto-approval**: In `host_confirm` mode, an MCP host configured to auto-approve `destructiveHint=True` tools can submit queued jobs without prompting. Use `PRINT_CONCIERGE_APPROVAL_MODE=local_cli` for unattended or untrusted chat channels, or `capability_mode=prepare_only` for read/plan profiles.
- **Opt-in snapshot images**: Enabling `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true` sends camera frames (up to 2 MB) to your configured MCP host; keep it disabled (`false`) if you do not want camera frames leaving the local host.
- **Shell-capable local agents**: If an agent already has arbitrary shell access on the same machine, it can run the CLI directly; isolate Print Concierge credentials or use a separate operator account when strict host sandboxing is required.
- **Broad Bambuddy MCP**: Do not load raw `bambuddy-mcp` in the same agent profile as Print Concierge.
- **Emergency hardware controls**: Pause and cancel remain in Bambuddy and on the printer touchscreen.
- **Multi-user hosting**: Default WAL SQLite is designed for single-host/local deployments; multi-node hosted deployments should use a centralized transactional datastore.

## Verification Commands

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
python3 -m json.tool packages/claude/claude_desktop_config.example.json > /dev/null
git diff --check
```
