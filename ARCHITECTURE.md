# Architecture

## Design Goals

Print Concierge v0.3 is a deterministic, zero-dependency Python 3.11+ local CLI and stdio MCP gateway for Bambuddy.

- **0% AI inside Print Concierge**: All policy evaluation, hardware guardrails, verification, hashing, storage, and Bambuddy calls are deterministic Python code. Chat clients are strictly optional frontends.
- **Zero third-party runtime dependencies**: Built exclusively on the Python 3.11+ standard library (`dependencies = []`) — pooled `http.client` networking, `sqlite3` WAL persistence, `json` stdio JSON-RPC 2.0 MCP server, and `tempfile.SpooledTemporaryFile` streaming downloads.
- **One safety boundary for all clients**: CLI commands and MCP hosts execute the exact same `PrintConciergeRuntime` and `PolicyEngine`.

## System Overview

```mermaid
flowchart TD
    subgraph Surfaces["Client Surfaces"]
        CLI["CLI (0% AI)<br/>print-concierge / python3 -m print_concierge"]
        MCPHosts["Optional MCP Hosts<br/>Claude · Codex · Cursor · Hermes · OpenClaw"]
    end

    MCPHosts -->|"stdio JSON-RPC 2.0"| MCP["Built-in MCP Server (mcp_server.py)<br/>14 tools + MCP Tool Annotations"]
    CLI --> Runtime["PrintConciergeRuntime (runtime.py)"]
    MCP --> Runtime

    Runtime --> Search["Concurrent Search & Inspect (search/)<br/>Bambuddy Archive + PrintablesGraphQLProvider"]
    Runtime --> Imports["Public & URL Imports (public_imports.py)<br/>URL parsing · SpooledTemporaryFile · Bambuddy slice"]
    Runtime --> Planner["Planner (planner.py)<br/>backend-verified metadata + SHA-256 plan_hash"]
    Runtime --> Policy["PolicyEngine (policy.py)<br/>AMS · nozzle · build volume · thermal · approval_mode"]
    Runtime --> State["WAL SQLite State + Redacted JSONL Audit"]
    Runtime --> Client["BambuddyClient / SandboxBambuddyClient<br/>allowlisted endpoints · pooled HTTP · redaction"]

    Client --> Bambuddy["Bambuddy"]
    Bambuddy --> Printer["Bambu Lab Printer (manual_start=true)"]
```

## Components

### 1. Zero-Dependency HTTP Layer (`src/print_concierge/http.py`)

Provides a thread-safe, pooled keep-alive HTTP/HTTPS client on top of Python's `http.client` and `ssl` modules with timeouts, bounded response reading, streaming file downloads (`SpooledTemporaryFile`), and secret-safe error formatting.

### 2. Search & Model Inspection (`src/print_concierge/search/`, `url_imports.py`)

- Runs Bambuddy local archive search and enabled public search providers **concurrently**.
- **Default public provider**: `PrintablesGraphQLProvider` queries Printables' public GraphQL API and normalizes title, author, license, rating, download count, thumbnail, and discovery URL.
- **Explicit error reporting**: Search returns `{"results": [...], "provider_errors": [...]}` so upstream timeouts or outages are surfaced transparently rather than silently dropped.
- **Model inspection (`inspect_model`)**: Parses a pasted Printables, MakerWorld, or Thingiverse URL (or `(provider, model_id)`) and inspects available STL/G-code files, print duration, weight, license, non-Bambu G-code warnings, and MakerWorld download readiness without mutating Bambuddy state.
- Legacy `3dsearch` and `site-search` providers remain available via opt-in configuration, along with custom JSON provider endpoints.

### 3. Public & URL Import Pipeline (`src/print_concierge/public_imports.py`, `url_imports.py`)

- **One-step URL import (`import_model_url`)**: Parses and validates HTTPS URLs from trusted domains, routing MakerWorld page URLs through Bambuddy and Printables/Thingiverse direct file URLs through bounded streaming upload, while returning clear guidance for page-only listings.
- **MakerWorld**: Checks `get_public_import_status` and imports through Bambuddy's MakerWorld integration, verifying the resulting library file metadata and hash.
- **Printables / Thingiverse**: Downloads trusted provider-domain HTTPS file URLs via bounded streaming (`PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES`, default 150 MB), uploads to Bambuddy, and verifies file hash and type.
- **Source files (STL, etc.)**: Requires explicit Bambuddy slicer presets (`list_slicer_presets`), polls Bambuddy slicing (`PRINT_CONCIERGE_PUBLIC_IMPORT_SLICE_WAIT_SECONDS`, default 300s), and verifies sliced output before planning.
- Page-only search results stay discovery-only until a trusted file is imported.

### 4. Planner (`src/print_concierge/planner.py`)

- Builds immutable print plans bound to a deterministic SHA-256 `plan_hash`.
- Prefers backend-verified `archive_id` or `library_file_id` plus `printer_id`, `material`, and `profile`, fetching authoritative file hash, file type, printer model, printer hardware state (AMS trays, external spool, nozzle diameter, build volume), and duration metadata fresh from Bambuddy.
- Rejects untrusted local `file_path` and `file_bytes` inputs.

### 5. Policy Engine & Maker Guardrails (`src/print_concierge/policy.py`, `guardrails.py`)

Evaluates every prepare/queue action against `PolicyConfig`:

- `capability_mode`: `search_only`, `prepare_only`, `queue_enabled`, `admin`.
- `approval_mode`: `host_confirm` (default) or `local_cli` (strict out-of-band approval).
- Nested `raw_gcode` detection: blocks bare `.gcode` while allowing Bambu `.gcode.3mf`.
- **Maker hardware guardrails**:
  - `filament_not_loaded`: Checks loaded AMS trays and external spool against the requested filament; hard-denied when `PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT=true`.
  - `nozzle_size_mismatch`: Checks explicit nozzle size requirements against installed nozzle diameter (ignoring layer-height strings such as `0.20mm Standard`); hard-denied when `PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH=true`.
  - `build_volume_mismatch`: Checks model dimensions and target printer plates against the printer's build volume (e.g., A1 mini 180 mm vs P1S/X1C/A1 256 mm); hard-denied when `PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH=true`.
  - `open_frame_high_temp_warning`: Flags high-temperature materials (`ABS`, `ASA`, `NYLON`, `PA`, `PC`, `POLYCARBONATE`) on open-frame printers (`A1`, `A1 mini`, or `P1P`).
- `max_duration_minutes` (default 480m / 8h) with optional hard denial (`deny_long_duration_jobs`).
- Allowlists for `allowed_users`, `allowed_chats`, and `allowed_printers`.
- Optional `require_snapshot_for_remote` check tied to `get_printer_snapshot`.

### 6. Runtime State & Audit (`runtime.py`, `audit.py`)

- **WAL SQLite** (`PRINT_CONCIERGE_STATE_DB`): Stores print requests, immutable plan snapshots, approval state, and queue receipts. Creates parent directory with `0700` and DB file with `0600` permissions. Atomic transitions (`pending_user_approval` -> `queueing` -> `queued` / `failed`) prevent duplicate queue submissions.
- **Redacted JSONL Audit Log** (`PRINT_CONCIERGE_AUDIT_LOG`): Append-only structured records for searches, inspections, imports, plans, requests, approvals, queue submissions, and errors, with API keys, tokens, serial numbers, access codes, and camera URLs redacted.

### 7. Bambuddy Adapter (`src/print_concierge/bambuddy/`)

- `BambuddyClient`: Uses a strict HTTP endpoint allowlist (read printers/status/snapshot/archives/presets/queue, import/upload/slice, and confirmed queue submission). Exposes **no** `start_print`, `pause`, or `cancel` endpoints. Defaults to `manual_start=true`. Supports opt-in visual bed check snapshots capped at 2 MB when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`, while never exposing camera RTSP URLs.
- `SandboxBambuddyClient`: Offline, zero-network fixture backend (`PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox`) that exercises the exact same planning, hardware guardrail, snapshot, policy, and queue-payload validation paths.

### 8. Interfaces (`src/print_concierge/interfaces/`)

- **CLI (`cli.py` / `python3 -m print_concierge`)**: Full standalone workflow (`search`, `inspect-model`, `import-url`, `printers`, `status`, `snapshot`, `slicer-presets`, `archives`, `prepare`, `prepare-selected`, `import-public`, `import-status`, `request-print`, `queue-request`, `job-status`, `approvals {list,show,approve,reject}`, `--version`).
- **MCP Server (`mcp_server.py` / `python3 -m print_concierge.mcp`)**: Built-in stdio JSON-RPC 2.0 server advertising exactly 14 tools with MCP Tool Annotations (`readOnlyHint`, `destructiveHint`, `openWorldHint`), marking only `queue_print_request` as `destructiveHint=True`, and returning multi-part `text` + `image` content blocks when `get_printer_snapshot(include_image=True)` is explicitly opted in.

## Package Layout

```text
print-concierge/
  LICENSE                        # MIT License
  pyproject.toml                 # dependencies = [], Python >=3.11, PyPI metadata
  Dockerfile                     # python:3.12-alpine, zero-pip, non-root UID 1000
  docker-compose.example.yml
  .env.example
  .github/workflows/
    ci.yml                       # Python 3.11–3.13 matrix + Docker + 14-tool MCP check
    release.yml                  # tag v* -> build + OIDC PyPI publish + GitHub Release
  src/print_concierge/
    __init__.py                  # __version__ = "0.3.0"
    __main__.py                  # python3 -m print_concierge
    mcp.py                       # python3 -m print_concierge.mcp
    http.py                      # stdlib pooled HTTP + streaming downloads
    models.py                    # immutable data models
    planner.py                   # backend-verified print plan builder
    guardrails.py                # AMS filament, nozzle, build-volume & open-frame hardware checks
    policy.py                    # policy & maker hardware guardrails
    audit.py                     # redacted JSONL audit logger
    public_imports.py            # MakerWorld/Printables/Thingiverse import + slice
    url_imports.py               # URL parser, model inspect & one-step URL import
    runtime.py                   # WAL SQLite state & request gateway
    bambuddy/
      client.py                  # allowlisted REST adapter + opt-in snapshot images
      sandbox.py                 # offline fixture client
    search/
      base.py
      composite.py               # concurrent search + provider_errors
      local_archive.py
      printables.py              # Printables GraphQL model search & file inspection
      external.py                # PrintablesGraphQLProvider + opt-in backends
    interfaces/
      cli.py
      mcp_server.py              # built-in stdio JSON-RPC 2.0 MCP server (14 tools)
  skills/print-concierge/        # canonical universal Agent Skill
  packages/                      # Claude, Codex, Hermes, OpenClaw shims
  docs/                          # setup, skills, security review
  tests/                         # stdlib unittest suite (0 external deps)
```
