# Print Concierge Workflow Reference

Print Concierge v0.2 is a zero-dependency Python 3.11+ local CLI and built-in stdio JSON-RPC 2.0 MCP server for Bambuddy. Always use its curated tools or CLI rather than raw Bambuddy endpoints.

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

## Exact 12 MCP Tools & Annotations

| # | Tool | Annotations | Notes |
| --- | --- | --- | --- |
| 1 | `list_printers` | `readOnlyHint=True` | Lists configured Bambuddy printers (redacted) |
| 2 | `get_printer_status` | `readOnlyHint=True` | Active state and current task |
| 3 | `get_printer_snapshot` | `readOnlyHint=True` | Snapshot metadata + SHA-256 (no camera URLs) |
| 4 | `list_slicer_presets` | `readOnlyHint=True` | Bambuddy printer/process/filament presets |
| 5 | `search_archive_or_models` | `readOnlyHint=True, openWorldHint=True` | Concurrent Bambuddy archive + Printables search; returns `results` and `provider_errors` |
| 6 | `get_public_import_status` | `readOnlyHint=True` | Checks MakerWorld download availability |
| 7 | `import_public_candidate` | `readOnlyHint=False, destructiveHint=False, openWorldHint=True` | Imports/verifies supported public candidates into Bambuddy library |
| 8 | `prepare_print_plan` | `readOnlyHint=True` | Fetches fresh metadata from Bambuddy using `archive_id` or `library_file_id`; rejects local `file_path`/`file_bytes` |
| 9 | `create_print_request` | `readOnlyHint=False, destructiveHint=False` | Persists pending request bound to SHA-256 `plan_hash` |
| 10 | `get_print_request_status` | `readOnlyHint=True` | Reads request approval/queue state |
| 11 | `queue_print_request` | `readOnlyHint=False, destructiveHint=True` | **Only** printer-queueing tool; submits stored request with `manual_start=true` |
| 12 | `get_job_status` | `readOnlyHint=True` | Checks queued Bambuddy job status |

## Step-by-Step Execution Order

1. `search_archive_or_models(query, limit)` — inspect both `results` and `provider_errors`.
2. Let the user pick a candidate. If it is a public listing:
   - MakerWorld: call `get_public_import_status()` first, then `import_public_candidate(...)`.
   - Printables / Thingiverse: only call `import_public_candidate(...)` when a trusted provider-domain direct file URL is available. For STL/source files, call `list_slicer_presets()` first and pass explicit preset refs in `slice_options`.
   - Use the verified `library_file_id` returned by `import_public_candidate`.
3. `list_printers()`, `get_printer_status(printer_id)`, and `get_printer_snapshot(printer_id)` as needed.
4. `prepare_print_plan` with backend-verified `archive_id` or `library_file_id`, `printer_id`, `material`, and `profile`.
5. `create_print_request(plan)` to generate a `request_id`.
6. Present the exact plan summary and `risk_flags` to the user.
7. After explicit user confirmation:
   - In `host_confirm` mode (default): call `queue_print_request(request_id)` (the host prompts per call via `destructiveHint=True`).
   - In `local_cli` mode: have the user approve locally via `print-concierge approvals approve <request_id>` (or `--queue`), then call `queue_print_request(request_id)` if not already queued.
8. Poll `get_print_request_status(request_id)` and `get_job_status(job_id)`.

## CLI Equivalents

Every MCP action has a matching CLI subcommand (`print-concierge` or `PYTHONPATH=src python3 -m print_concierge`):
`search`, `printers`, `status`, `snapshot`, `slicer-presets`, `archives`, `prepare`, `prepare-selected`, `import-public`, `import-status`, `request-print`, `queue-request`, `job-status`, `approvals {list,show,approve,reject}`, and `--version`.
