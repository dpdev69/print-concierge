# Print Concierge Workflow Reference

Print Concierge v0.3 is a zero-dependency Python 3.11+ local CLI and built-in stdio JSON-RPC 2.0 MCP server for Bambuddy. Always use its curated tools or CLI rather than raw Bambuddy endpoints.

## Running the MCP Server

Installed (`pip install .`):

```json
{
  "mcpServers": {
    "print-concierge": {
      "command": "print-concierge-mcp",
      "env": {
        "BAMBUDDY_BASE_URL": "http://127.0.0.1:8000",
        "BAMBUDDY_API_KEY": "${BAMBUDDY_API_KEY}",
        "PRINT_CONCIERGE_APPROVAL_MODE": "host_confirm"
      }
    }
  }
}
```

Zero-install directly from a cloned repository:

```json
{
  "mcpServers": {
    "print-concierge": {
      "command": "python3",
      "args": ["-m", "print_concierge.mcp"],
      "env": {
        "PYTHONPATH": "/path/to/print-concierge/src",
        "BAMBUDDY_BASE_URL": "http://127.0.0.1:8000",
        "BAMBUDDY_API_KEY": "${BAMBUDDY_API_KEY}",
        "PRINT_CONCIERGE_APPROVAL_MODE": "host_confirm"
      }
    }
  }
}
```

## Exact 14 MCP Tools & Annotations

| # | Tool | Annotations | Notes |
| --- | --- | --- | --- |
| 1 | `list_printers` | `readOnlyHint=True` | Lists configured Bambuddy printers (redacted) |
| 2 | `get_printer_status` | `readOnlyHint=True` | Active state, current task, and hardware telemetry |
| 3 | `get_printer_snapshot` | `readOnlyHint=True` | Snapshot metadata + SHA-256; optional `include_image=True` returns an MCP `image` block when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true` (max 2 MB, never exposes camera RTSP URLs) |
| 4 | `list_slicer_presets` | `readOnlyHint=True` | Bambuddy printer/process/filament presets |
| 5 | `search_archive_or_models` | `readOnlyHint=True, openWorldHint=True` | Concurrent Bambuddy archive + Printables search; returns `results` and `provider_errors` |
| 6 | `inspect_model` | `readOnlyHint=True, openWorldHint=True` | Inspects a Printables/MakerWorld/Thingiverse URL or `(provider, model_id)` for STL/G-code files, print duration, weight, license, non-Bambu G-code warnings, and MakerWorld download readiness |
| 7 | `get_public_import_status` | `readOnlyHint=True` | Checks MakerWorld download availability |
| 8 | `import_public_candidate` | `readOnlyHint=False, destructiveHint=False, openWorldHint=True` | Imports/verifies supported public candidates into Bambuddy library |
| 9 | `import_model_url` | `readOnlyHint=False, destructiveHint=False, openWorldHint=True` | One-step import of a pasted MakerWorld page URL or trusted Printables/Thingiverse direct file URL |
| 10 | `prepare_print_plan` | `readOnlyHint=True` | Fetches fresh metadata & hardware state from Bambuddy using `archive_id` or `library_file_id`; rejects local `file_path`/`file_bytes` |
| 11 | `create_print_request` | `readOnlyHint=False, destructiveHint=False` | Persists pending request bound to SHA-256 `plan_hash` |
| 12 | `get_print_request_status` | `readOnlyHint=True` | Reads request approval/queue state |
| 13 | `queue_print_request` | `readOnlyHint=False, destructiveHint=True` | **Only** printer-queueing tool; submits stored request with `manual_start=true` |
| 14 | `get_job_status` | `readOnlyHint=True` | Checks queued Bambuddy job status |

## Step-by-Step Execution Order

1. `search_archive_or_models(query, limit)` — inspect both `results` and `provider_errors`, or call `inspect_model(...)` if the user pastes a Printables/MakerWorld/Thingiverse URL or `(provider, model_id)`.
2. Let the user pick a candidate or confirm a pasted URL to import:
   - One-step URL import: call `import_model_url(url, ...)` for MakerWorld page URLs or trusted Printables/Thingiverse direct HTTPS file URLs.
   - MakerWorld search candidate: call `get_public_import_status()` first, then `import_public_candidate(...)`.
   - Printables / Thingiverse search candidate: call `import_public_candidate(...)` when a trusted provider-domain direct file URL is available. For STL/source files, call `list_slicer_presets()` first and pass explicit preset refs in `slice_options`.
   - Use the verified `library_file_id` returned by `import_public_candidate` or `import_model_url`.
3. `list_printers()`, `get_printer_status(printer_id)`, and `get_printer_snapshot(printer_id)` (with optional `include_image=True` when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`).
4. `prepare_print_plan` with backend-verified `archive_id` or `library_file_id`, `printer_id`, `material`, and `profile`.
5. `create_print_request(plan)` to generate a `request_id`.
6. Present the exact plan summary and `risk_flags` (`filament_not_loaded`, `nozzle_size_mismatch`, `build_volume_mismatch`, `open_frame_high_temp_warning`, `high_temp_material`, `long_duration`, `raw_gcode`) to the user.
7. After explicit user confirmation:
   - In `host_confirm` mode (default): call `queue_print_request(request_id)` (the host prompts per call via `destructiveHint=True`).
   - In `local_cli` mode: have the user approve locally via `print-concierge approvals approve <request_id>` (or `--queue`), then call `queue_print_request(request_id)` if not already queued.
8. Poll `get_print_request_status(request_id)` and `get_job_status(job_id)`.

## CLI Equivalents

Every MCP action has a matching CLI subcommand (`print-concierge` or `PYTHONPATH=src python3 -m print_concierge`):
`search`, `inspect-model`, `import-url`, `printers`, `status`, `snapshot`, `slicer-presets`, `archives`, `prepare`, `prepare-selected`, `import-public`, `import-status`, `request-print`, `queue-request`, `job-status`, `approvals {list,show,approve,reject}`, and `--version`.
