# Hermes Setup

Hermes can act as the chat-facing orchestrator while Print Concierge owns deterministic policy enforcement, maker hardware guardrails, Bambuddy verification, approval gating, and secret redaction.

## Configuration

1. Load the Hermes shim at [`packages/hermes/skill.yaml`](../packages/hermes/skill.yaml) (`handler.js` exports the MCP server command, the exact 14 tool names, and safety rules).
2. Add the built-in stdio MCP server to Hermes:

```yaml
mcp_servers:
  print_concierge:
    command: "print-concierge-mcp"
    env:
      BAMBUDDY_BASE_URL: "http://127.0.0.1:8000"
      BAMBUDDY_API_KEY: "${BAMBUDDY_API_KEY}"
      PRINT_CONCIERGE_APPROVAL_MODE: "host_confirm"
```

   For zero-install directly from a clone, set `command: "python3"`, `args: ["-m", "print_concierge.mcp"]`, and `PYTHONPATH: "/path/to/print-concierge/src"` in `env`.
3. Keep `BAMBUDDY_API_KEY` least-privilege in the runtime environment only.
4. Do not load raw `bambuddy-mcp` tools in the same Hermes profile.
5. Keep per-call confirmation enabled for `queue_print_request` (`destructiveHint=True`). For unattended or remote chat channels (such as Telegram), prefer `PRINT_CONCIERGE_APPROVAL_MODE=local_cli` so queueing requires local terminal approval (`print-concierge approvals approve <request_id>`), or `PRINT_CONCIERGE_CAPABILITY_MODE=prepare_only` for browse/plan-only bots.

## Expected Workflow

1. `search_archive_or_models` (concurrent Bambuddy archive + Printables search with `provider_errors`), or `inspect_model` when the user pastes a Printables/MakerWorld/Thingiverse URL or `(provider, model_id)`.
2. User picks a candidate or pastes a URL to import.
3. For public candidates or pasted URLs, check `get_public_import_status` (for MakerWorld) and call `import_public_candidate` or `import_model_url`; pass explicit preset refs from `list_slicer_presets` when importing STL/source files.
4. Inspect printers with `list_printers`, `get_printer_status`, and optionally `get_printer_snapshot` (pass `include_image=True` only when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`).
5. Call `prepare_print_plan` using the backend-verified `archive_id` or `library_file_id`, surfacing any maker guardrail `risk_flags` (`filament_not_loaded`, `nozzle_size_mismatch`, `build_volume_mismatch`, `open_frame_high_temp_warning`, `high_temp_material`, `long_duration`, `raw_gcode`), then call `create_print_request`.
6. Review the plan/request; after explicit confirmation (and local CLI approval if `local_cli` mode is enabled), call `queue_print_request(request_id)`.
7. Poll `get_print_request_status` and `get_job_status`. Physical print start remains manual (`manual_start=true`).
