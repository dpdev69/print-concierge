# Setup Guide

This guide covers running Print Concierge v0.3 as a standalone zero-AI CLI, as a built-in stdio MCP server for Claude, Codex, Cursor, Hermes, or OpenClaw, or inside Docker.

## Requirements

- **Python 3.11+** (standard library only — `dependencies = []`, zero third-party runtime packages)
- A running **Bambuddy** instance on localhost, LAN, or private VPN (or use `PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox` for an offline demo)
- A least-privilege **Bambuddy API key** (for `real` backend)

## Installation Options

### Option A: Zero-install directly from a clone

```sh
git clone https://github.com/dpdev69/print-concierge.git
cd print-concierge
cp .env.example .env

PYTHONPATH=src python3 -m print_concierge --version
```

### Option B: Install entrypoints with `pip` or `uv`

```sh
git clone https://github.com/dpdev69/print-concierge.git
cd print-concierge
pip install .
# or: uvx --from . print-concierge --version
cp .env.example .env
```

This installs `print-concierge` (CLI) and `print-concierge-mcp` (stdio MCP server).

### Option C: Docker

```sh
docker build -t print-concierge .
docker run --rm -e PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox print-concierge printers
```

See [`docker-compose.example.yml`](../docker-compose.example.yml) for running alongside a Bambuddy container. The image is `python:3.12-alpine`, runs as non-root user `concierge` (UID 1000), stores state in `/data/state.sqlite3`, and installs zero pip packages.

## Configuration (`.env`)

Edit `.env` (kept out of git by `.gitignore`):

```sh
BAMBUDDY_BASE_URL=http://YOUR-BAMBUDDY-HOST:8000
BAMBUDDY_API_KEY=replace-with-a-least-privilege-token
PRINT_CONCIERGE_STATE_DB=~/.print-concierge/state.sqlite3
PRINT_CONCIERGE_AUDIT_LOG=~/.print-concierge/audit.jsonl
PRINT_CONCIERGE_BAMBUDDY_BACKEND=real
PRINT_CONCIERGE_BAMBUDDY_MANUAL_START=true
PRINT_CONCIERGE_CAPABILITY_MODE=queue_enabled
PRINT_CONCIERGE_APPROVAL_MODE=host_confirm
PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED=true
PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_BACKEND=printables
PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES=157286400
PRINT_CONCIERGE_PUBLIC_IMPORT_SLICE_WAIT_SECONDS=300
```

Key settings:

- **`PRINT_CONCIERGE_STATE_DB`**: Persistent WAL SQLite database storing immutable print plans, pending requests, approvals, and queue receipts. Created with directory mode `0700` and file mode `0600`.
- **`PRINT_CONCIERGE_AUDIT_LOG`**: Redacted append-only JSONL audit log (defaults to `audit.jsonl` next to the DB; set `off` to disable).
- **`PRINT_CONCIERGE_BAMBUDDY_BACKEND`**: `real` (default) or `sandbox` (in-memory fixture A1 Mini + archive item, zero network/hardware calls).
- **`PRINT_CONCIERGE_BAMBUDDY_MANUAL_START`**: `true` by default so Bambuddy queues jobs without heating or starting the printer until a human starts it.
- **`PRINT_CONCIERGE_CAPABILITY_MODE`**: `search_only`, `prepare_only`, `queue_enabled` (default), or `admin`.
- **`PRINT_CONCIERGE_APPROVAL_MODE`**:
  - `host_confirm` *(default)*: MCP hosts prompt per call for `queue_print_request` (signaled via `destructiveHint=True`).
  - `local_cli`: Strict out-of-band mode. `queue_print_request` rejects unapproved requests until a human runs `print-concierge approvals approve <request_id>` locally.
- **Public search & model inspection**: Defaults to `printables` (`PrintablesGraphQLProvider` against Printables' public GraphQL API) searched concurrently with Bambuddy's local archive. Responses include `{"results": [...], "provider_errors": [...]}` so failures are never silent. Set `PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED=false` for local archive only, or opt into `3dsearch` / `site-search` / custom JSON providers.
- **Maker hardware guardrails & visual bed check**:
  - `PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT=false`: Set `true` to hard-deny when the requested material is not loaded in AMS / external spool (`filament_not_loaded`).
  - `PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH=false`: Set `true` to hard-deny on explicit nozzle diameter mismatch (`nozzle_size_mismatch`).
  - `PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH=false`: Set `true` to hard-deny when model dimensions or a larger-printer plate exceed the printer's build volume (`build_volume_mismatch`).
  - High-temp materials on open-frame printers (`A1`, `A1 mini`, or `P1P`) automatically emit `open_frame_high_temp_warning`.
  - `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=false`: Opt-in visual bed check in `get_printer_snapshot(include_image=True)` / `snapshot --include-image` (max 2 MB, never exposes camera RTSP URLs).
- **Additional policy guards**: Optionally set `PRINT_CONCIERGE_ALLOWED_USERS`, `PRINT_CONCIERGE_ALLOWED_CHATS`, `PRINT_CONCIERGE_ALLOWED_PRINTERS`, `PRINT_CONCIERGE_ALLOW_RAW_GCODE=false`, `PRINT_CONCIERGE_MAX_DURATION_MINUTES=480`, `PRINT_CONCIERGE_DENY_LONG_DURATION_JOBS=false`, and `PRINT_CONCIERGE_REQUIRE_SNAPSHOT_FOR_REMOTE=false`.

## CLI Walkthrough (0% AI)

```sh
set -a && source .env && set +a

print-concierge printers
print-concierge archives
print-concierge status 1
print-concierge snapshot 1
# With PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true:
print-concierge snapshot 1 --include-image

print-concierge search "gridfinity bin" --limit 5
print-concierge inspect-model "https://www.printables.com/model/55862-desk-mount-headphone-holder-mount-clamp"
print-concierge import-url "https://makerworld.com/en/models/12345"
print-concierge import-status
print-concierge slicer-presets
```

Prepare a backend-verified plan (`--archive-id` or `--library-file-id`), create a pending request, inspect it, and queue it:

```sh
PLAN_JSON="$(print-concierge prepare --archive-id 8 --printer-id 1 --material PLA --profile 0.2mm)"
REQ_JSON="$(print-concierge request-print --plan-json "$PLAN_JSON")"
REQ_ID="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["request_id"])' <<< "$REQ_JSON")"

print-concierge approvals list
print-concierge approvals show "$REQ_ID"

# In host_confirm mode:
print-concierge queue-request "$REQ_ID"

# In local_cli mode (strict out-of-band approval):
print-concierge approvals approve "$REQ_ID" --queue

print-concierge job-status "<job_id>"
```

All CLI subcommands: `search`, `inspect-model`, `import-url`, `printers`, `status`, `snapshot`, `slicer-presets`, `archives`, `prepare`, `prepare-selected`, `import-public`, `import-status`, `request-print`, `queue-request`, `job-status`, `approvals {list,show,approve,reject}`, and `--version`.

## Built-in stdio MCP Server

Start with an installed entrypoint or directly from a clone:

```sh
set -a && source .env && set +a
print-concierge-mcp
# or zero-install:
PYTHONPATH=src python3 -m print_concierge.mcp
```

The built-in JSON-RPC 2.0 stdio server exposes exactly 14 tools with MCP Tool Annotations:

1. `list_printers` (`readOnlyHint=True`)
2. `get_printer_status` (`readOnlyHint=True`)
3. `get_printer_snapshot` (`readOnlyHint=True`; optional `include_image=True` returns an MCP `image` content block when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`, max 2 MB, never exposes camera RTSP URLs)
4. `list_slicer_presets` (`readOnlyHint=True`)
5. `search_archive_or_models` (`readOnlyHint=True, openWorldHint=True`)
6. `inspect_model` (`readOnlyHint=True, openWorldHint=True`)
7. `get_public_import_status` (`readOnlyHint=True`)
8. `import_public_candidate` (`readOnlyHint=False, destructiveHint=False, openWorldHint=True`)
9. `import_model_url` (`readOnlyHint=False, destructiveHint=False, openWorldHint=True`)
10. `prepare_print_plan` (`readOnlyHint=True`)
11. `create_print_request` (`readOnlyHint=False, destructiveHint=False`)
12. `get_print_request_status` (`readOnlyHint=True`)
13. `queue_print_request` (`readOnlyHint=False, destructiveHint=True`) — **only** printer-queueing tool
14. `get_job_status` (`readOnlyHint=True`)

Do not load raw `bambuddy-mcp` tools in the same agent profile as Print Concierge.

## Public Model Inspection & Imports

- **Inspect first**: Call `inspect_model` / `print-concierge inspect-model <target> [--provider ...]` on a Printables, MakerWorld, or Thingiverse URL (or `(provider, model_id)`) to see STL/G-code files, print duration, weight, license, non-Bambu G-code warnings, and MakerWorld download readiness.
- **One-step URL import**: Call `import_model_url` / `print-concierge import-url <url>` to import a pasted MakerWorld page URL (via Bambuddy) or a trusted Printables/Thingiverse direct HTTPS file URL in one step.
- **MakerWorld**: Check `get_public_import_status` / `print-concierge import-status`, then call `import_public_candidate` / `import_model_url` to import via Bambuddy.
- **Printables / Thingiverse**: Candidates or URLs with a trusted provider-domain HTTPS file URL are streamed with a `SpooledTemporaryFile` size cap (`PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES`), uploaded to Bambuddy, and verified.
- **Source files (STL, etc.)**: Require explicit preset refs from `list_slicer_presets` in `slice_options`; Bambuddy slices the upload and Print Concierge verifies the sliced output before planning.
- Page-only public search hits stay discovery-only until a trusted file is imported.

## Sandbox Demo Mode

For offline demos without Bambuddy or a printer:

```sh
export PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox
export PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED=false
PYTHONPATH=src python3 -m print_concierge printers
PYTHONPATH=src python3 -m print_concierge prepare --archive-id 101 --printer-id 1 --material PLA --profile "0.20mm Standard"
```

## Development & Verification

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

Rotate any Bambuddy API key that was ever pasted into chat or logs before publishing or sharing diagnostics.
