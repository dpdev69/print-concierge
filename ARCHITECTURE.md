# Architecture

## Design Goals

Print Concierge v0.2 is a deterministic, zero-dependency Python 3.11+ local CLI and stdio MCP gateway for Bambuddy.

- **0% AI inside Print Concierge**: All policy evaluation, verification, hashing, storage, and Bambuddy calls are deterministic Python code. Chat clients are strictly optional frontends.
- **Zero third-party runtime dependencies**: Built exclusively on the Python 3.11+ standard library (`dependencies = []`) — pooled `http.client` networking, `sqlite3` WAL persistence, `json` stdio JSON-RPC 2.0 MCP server, and `tempfile.SpooledTemporaryFile` streaming downloads.
- **One safety boundary for all clients**: CLI commands and MCP hosts execute the exact same `PrintConciergeRuntime` and `PolicyEngine`.

## System Overview

```mermaid
flowchart TD
    subgraph Surfaces["Client Surfaces"]
        CLI["CLI (0% AI)<br/>print-concierge / python3 -m print_concierge"]
        MCPHosts["Optional MCP Hosts<br/>Claude · Codex · Cursor · Hermes · OpenClaw"]
    end

    MCPHosts -->|"stdio JSON-RPC 2.0"| MCP["Built-in MCP Server (mcp_server.py)<br/>12 tools + MCP Tool Annotations"]
    CLI --> Runtime["PrintConciergeRuntime (runtime.py)"]
    MCP --> Runtime

    Runtime --> Search["Concurrent Search (search/)<br/>Bambuddy Archive + PrintablesGraphQLProvider"]
    Runtime --> Imports["Public Imports (public_imports.py)<br/>SpooledTemporaryFile streaming + Bambuddy slice"]
    Runtime --> Planner["Planner (planner.py)<br/>backend-verified metadata + SHA-256 plan_hash"]
    Runtime --> Policy["PolicyEngine (policy.py)<br/>capability_mode · approval_mode · risk flags"]
    Runtime --> State["WAL SQLite State + Redacted JSONL Audit"]
    Runtime --> Client["BambuddyClient / SandboxBambuddyClient<br/>allowlisted endpoints · pooled HTTP · redaction"]

    Client --> Bambuddy["Bambuddy"]
    Bambuddy --> Printer["Bambu Lab Printer (manual_start=true)"]
```

## Components

### 1. Zero-Dependency HTTP Layer (`src/print_concierge/http.py`)

Provides a thread-safe, pooled keep-alive HTTP/HTTPS client on top of Python's `http.client` and `ssl` modules with timeouts, bounded response reading, streaming file downloads (`SpooledTemporaryFile`), and secret-safe error formatting.

### 2. Search Layer (`src/print_concierge/search/`)

- Runs Bambuddy local archive search and enabled public search providers **concurrently**.
- **Default public provider**: `PrintablesGraphQLProvider` queries Printables' public GraphQL API and normalizes title, author, license, rating, download count, thumbnail, and discovery URL.
- **Explicit error reporting**: Search returns `{"results": [...], "provider_errors": [...]}` so upstream timeouts or outages are surfaced transparently rather than silently dropped.
- Legacy `3dsearch` and `site-search` providers remain available via opt-in configuration, along with custom JSON provider endpoints.

### 3. Public Import Pipeline (`src/print_concierge/public_imports.py`)

- **MakerWorld**: Checks `get_public_import_status` and imports through Bambuddy's MakerWorld integration, verifying the resulting library file metadata and hash.
- **Printables / Thingiverse**: Downloads trusted provider-domain HTTPS file URLs via bounded streaming (`PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES`, default 150 MB), uploads to Bambuddy, and verifies file hash and type.
- **Source files (STL, etc.)**: Requires explicit Bambuddy slicer presets (`list_slicer_presets`), polls Bambuddy slicing (`PRINT_CONCIERGE_PUBLIC_IMPORT_SLICE_WAIT_SECONDS`, default 300s), and verifies sliced output before planning.
- Page-only search results stay discovery-only until a trusted file is imported.

### 4. Planner (`src/print_concierge/planner.py`)

- Builds immutable print plans bound to a deterministic SHA-256 `plan_hash`.
- Prefers backend-verified `archive_id` or `library_file_id` plus `printer_id`, `material`, and `profile`, fetching authoritative file hash, file type, printer model, and duration metadata fresh from Bambuddy.
- Rejects untrusted local `file_path` and `file_bytes` inputs.

### 5. Policy Engine (`src/print_concierge/policy.py`)

Evaluates every prepare/queue action against `PolicyConfig`:

- `capability_mode`: `search_only`, `prepare_only`, `queue_enabled`, `admin`.
- `approval_mode`: `host_confirm` (default) or `local_cli` (strict out-of-band approval).
- Nested `raw_gcode` detection: blocks bare `.gcode` while allowing Bambu `.gcode.3mf`.
- High-temperature materials (`ABS`, `ASA`, `NYLON`, `PA`, `PC`, `POLYCARBONATE`) and `open_frame_high_temp_warning` when paired with open-frame printers (e.g., A1 / A1 mini).
- `max_duration_minutes` (default 480m / 8h) with optional hard denial (`deny_long_duration_jobs`).
- Allowlists for `allowed_users`, `allowed_chats`, and `allowed_printers`.
- Optional `require_snapshot_for_remote` check tied to `get_printer_snapshot`.

### 6. Runtime State & Audit (`runtime.py`, `audit.py`)

- **WAL SQLite** (`PRINT_CONCIERGE_STATE_DB`): Stores print requests, immutable plan snapshots, approval state, and queue receipts. Creates parent directory with `0700` and DB file with `0600` permissions. Atomic transitions (`pending_user_approval` -> `queueing` -> `queued` / `failed`) prevent duplicate queue submissions.
- **Redacted JSONL Audit Log** (`PRINT_CONCIERGE_AUDIT_LOG`): Append-only structured records for searches, imports, plans, requests, approvals, queue submissions, and errors, with API keys, tokens, serial numbers, access codes, and camera URLs redacted.

### 7. Bambuddy Adapter (`src/print_concierge/bambuddy/`)

- `BambuddyClient`: Uses a strict HTTP endpoint allowlist (read printers/status/snapshot/archives/presets/queue, import/upload/slice, and confirmed queue submission). Exposes **no** `start_print`, `pause`, or `cancel` endpoints. Defaults to `manual_start=true`.
- `SandboxBambuddyClient`: Offline, zero-network fixture backend (`PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox`) that exercises the exact same planning, policy, and queue-payload validation paths.

### 8. Interfaces (`src/print_concierge/interfaces/`)

- **CLI (`cli.py` / `python3 -m print_concierge`)**: Full standalone workflow (`search`, `printers`, `status`, `snapshot`, `slicer-presets`, `archives`, `prepare`, `prepare-selected`, `import-public`, `import-status`, `request-print`, `queue-request`, `job-status`, `approvals {list,show,approve,reject}`, `--version`).
- **MCP Server (`mcp_server.py` / `python3 -m print_concierge.mcp`)**: Built-in stdio JSON-RPC 2.0 server advertising exactly 12 tools with MCP Tool Annotations (`readOnlyHint`, `destructiveHint`, `openWorldHint`), marking only `queue_print_request` as `destructiveHint=True`.

## Package Layout

```text
print-concierge/
  pyproject.toml                 # dependencies = [], Python >=3.11
  Dockerfile                     # python:3.12-alpine, zero-pip, non-root UID 1000
  docker-compose.example.yml
  .env.example
  src/print_concierge/
    __init__.py
    __main__.py                  # python3 -m print_concierge
    mcp.py                       # python3 -m print_concierge.mcp
    http.py                      # stdlib pooled HTTP + streaming downloads
    models.py                    # immutable data models
    planner.py                   # backend-verified print plan builder
    policy.py                    # policy & approval engine
    audit.py                     # redacted JSONL audit logger
    public_imports.py            # MakerWorld / Printables / Thingiverse import + slice
    runtime.py                   # WAL SQLite state & request gateway
    bambuddy/
      client.py                  # allowlisted REST adapter
      sandbox.py                 # offline fixture client
    search/
      base.py
      composite.py               # concurrent search + provider_errors
      local_archive.py
      external.py                # PrintablesGraphQLProvider + opt-in backends
    interfaces/
      cli.py
      mcp_server.py              # built-in stdio JSON-RPC 2.0 MCP server
  skills/print-concierge/        # canonical universal Agent Skill
  packages/                      # Claude, Codex, Hermes, OpenClaw shims
  docs/                          # setup, skills, security review
  tests/                         # pytest suite
```
