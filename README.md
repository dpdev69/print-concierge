# Print Concierge

[![CI](https://github.com/dpdev69/print-concierge/actions/workflows/ci.yml/badge.svg)](https://github.com/dpdev69/print-concierge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20runtime-brightgreen.svg)](pyproject.toml)

Zero-dependency local CLI and MCP safety gateway for [Bambuddy](https://github.com/maziggy/bambuddy) 3D printing workflows.

Print Concierge runs on Python 3.11+ standard library only (`dependencies = []`) — no `httpx`, `pydantic`, `mcp` SDK, `cryptography`, or `uvicorn`. It lets you search or inspect models by URL, verify and import printable files, run maker hardware guardrails (AMS filament, nozzle diameter, build volume, open-frame thermal checks), optionally inspect a visual bed snapshot, and submit request-bound queue jobs to Bambuddy without exposing raw printer control or credentials.

## Where AI is (and isn't) involved

| Layer | AI involved? | What it actually does |
| --- | --- | --- |
| **Print Concierge** | **0% AI** | Deterministic local Python CLI + stdio MCP gateway. Zero LLM code, zero ML models, zero OpenAI/Anthropic API keys, zero generative 3D or G-code. |
| **Your chat client (optional)** | **Chat UX only** | Claude, Codex, Cursor, Hermes, or OpenClaw translates natural language (*"find a desk headphone hook"*) into tool calls and summarizes results. Never sees Bambuddy API keys, printer serial numbers, access codes, or camera URLs. Optional — the CLI works standalone. |
| **Bambuddy + You** | **0% AI** | Owns real slicing (explicit Bambuddy presets), hardware communication, and starting prints. Print Concierge has no `start_print`, `pause`, or `cancel` endpoints in its HTTP allowlist and queues with `manual_start=true` by default so the printer never heats up or moves until a human starts it. |

## Architecture

```mermaid
flowchart LR
    CLI["Standalone CLI<br/>(0% AI)"] --> Runtime["Print Concierge Runtime<br/>stdlib Python 3.11+ · WAL SQLite · JSONL audit"]
    Host["Optional MCP Host<br/>Claude · Codex · Cursor · Hermes · OpenClaw"] --> MCP["Built-in stdio MCP Server<br/>14 curated tools · MCP Tool Annotations"]
    MCP --> Runtime
    Runtime --> Policy["Policy & Maker Guardrails<br/>AMS · nozzle · build volume · thermal · approval_mode"]
    Policy --> Client["Allowlisted Bambuddy Client<br/>pooled keep-alive HTTP · secret redaction"]
    Client --> Bambuddy["Bambuddy"]
    Bambuddy --> Printer["Bambu Lab Printer<br/>(manual_start=true)"]
```

## 10-Second Sandbox Demo (No Hardware, No Install, No AI)

Requires only Python 3.11+:

```sh
git clone https://github.com/dpdev69/print-concierge.git
cd print-concierge

export PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox
export PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED=false

PYTHONPATH=src python3 -m print_concierge printers
PYTHONPATH=src python3 -m print_concierge search "headphone"
PYTHONPATH=src python3 -m print_concierge prepare \
  --archive-id 101 --printer-id 1 --material PLA --profile "0.20mm Standard"
```

The built-in sandbox backend ships with a fixture A1 Mini (`id=1`, `0.4 mm` nozzle, `180×180×180 mm` build volume, loaded PLA AMS trays) and archive item (`id=101`) and makes zero network or hardware calls. Try `--material ABS` above to see the `filament_not_loaded` and `open_frame_high_temp_warning` guardrails fire immediately.

## Install or Run Directly

Run directly from a clone with zero dependencies installed:

```sh
PYTHONPATH=src python3 -m print_concierge --version
PYTHONPATH=src python3 -m print_concierge.mcp
```

Or install the `print-concierge` and `print-concierge-mcp` commands with `pip` or `uv`:

```sh
pip install .
# or: uvx --from . print-concierge --version
```

## Standalone CLI (Zero AI)

Configure Bambuddy in `.env` (see [`.env.example`](.env.example)):

```sh
cp .env.example .env
set -a && source .env && set +a

print-concierge printers
print-concierge status 1
print-concierge snapshot 1
# Optional visual bed check (requires PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true):
print-concierge snapshot 1 --include-image

print-concierge search "desk headphone hook" --limit 5
print-concierge inspect-model "https://www.printables.com/model/55862-desk-mount-headphone-holder-mount-clamp"
print-concierge import-url "https://makerworld.com/en/models/12345"
print-concierge slicer-presets

# Prepare a verified plan from Bambuddy, create a pending request, and queue it
PLAN_JSON="$(print-concierge prepare --archive-id 8 --printer-id 1 --material PLA --profile 0.2mm)"
REQ_JSON="$(print-concierge request-print --plan-json "$PLAN_JSON")"
REQ_ID="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["request_id"])' <<< "$REQ_JSON")"

print-concierge approvals show "$REQ_ID"
print-concierge queue-request "$REQ_ID"
# Or, when PRINT_CONCIERGE_APPROVAL_MODE=local_cli:
# print-concierge approvals approve "$REQ_ID" --queue
```

CLI subcommands: `search`, `inspect-model`, `import-url`, `printers`, `status`, `snapshot`, `slicer-presets`, `archives`, `prepare`, `prepare-selected`, `import-public`, `import-status`, `request-print`, `queue-request`, `job-status`, `approvals {list,show,approve,reject}`, plus `--version`.

## Universal Agent Skill & MCP Server

Print Concierge ships a built-in stdio JSON-RPC 2.0 MCP server with standard MCP Tool Annotations and a universal Agent Skill (`skills/print-concierge/`) plus shims for Claude, Codex, Hermes, and OpenClaw.

Add to Claude Desktop, Claude Code, Cursor, Codex, Hermes, or OpenClaw:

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

Or zero-install directly from a clone: `"command": "python3"`, `"args": ["-m", "print_concierge.mcp"]`, with `"PYTHONPATH": "/path/to/print-concierge/src"` in `"env"`.

### The 14 Curated MCP Tools

| Tool | Annotations | Purpose |
| --- | --- | --- |
| `list_printers` | `readOnlyHint` | List Bambuddy printers (redacted) |
| `get_printer_status` | `readOnlyHint` | Read printer state, active task, and hardware summary |
| `get_printer_snapshot` | `readOnlyHint` | Fetch snapshot metadata + SHA-256; optional `include_image=True` returns an MCP `image` block when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true` (max 2 MB, never exposes camera RTSP URLs) |
| `list_slicer_presets` | `readOnlyHint` | List Bambuddy printer/process/filament presets |
| `search_archive_or_models` | `readOnlyHint`, `openWorldHint` | Concurrent Bambuddy archive + Printables search with `provider_errors` |
| `inspect_model` | `readOnlyHint`, `openWorldHint` | Inspect a Printables/MakerWorld/Thingiverse URL or `(provider, model_id)` for STL/G-code files, print duration, weight, license, non-Bambu G-code warnings, and MakerWorld download readiness |
| `get_public_import_status` | `readOnlyHint` | Check MakerWorld download readiness |
| `import_public_candidate` | `destructiveHint=false`, `openWorldHint` | Import/verify public models into Bambuddy library |
| `import_model_url` | `destructiveHint=false`, `openWorldHint` | One-step import of a pasted MakerWorld page URL or trusted Printables/Thingiverse direct file URL |
| `prepare_print_plan` | `readOnlyHint` | Build immutable, backend-verified plan from `archive_id` or `library_file_id` with maker guardrails |
| `create_print_request` | `destructiveHint=false` | Store a pending request bound to the plan hash |
| `get_print_request_status` | `readOnlyHint` | Inspect request state and queued job ID |
| `queue_print_request` | **`destructiveHint=true`** | **Only** printer-queueing tool; submits an existing request (`manual_start=true`) |
| `get_job_status` | `readOnlyHint` | Poll queued job status |

See [`docs/installable-skills.md`](docs/installable-skills.md) for host-specific skill packages and [`docs/setup.md`](docs/setup.md) for full setup details.

## Maker Guardrails & Visual Bed Check

Print Concierge evaluates real printer hardware state before a job can be queued:

- **AMS / external spool check (`filament_not_loaded`)**: Compares the requested filament material against loaded AMS trays and external spool metadata from Bambuddy. Warns by default; set `PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT=true` to hard-block.
- **Nozzle diameter check (`nozzle_size_mismatch`)**: Flags explicit nozzle size mismatches (for example, a `0.2mm nozzle` profile on a `0.4mm` installed nozzle) without false-positiving on layer heights like `0.20mm Standard`. Set `PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH=true` to hard-block.
- **Build-volume compatibility (`build_volume_mismatch`)**: Flags models whose dimensions exceed the target printer's build volume or larger-printer plates (e.g., X1C/P1S) targeted at an A1 mini (`180×180×180 mm`). Set `PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH=true` to hard-block.
- **Open-frame thermal warning (`open_frame_high_temp_warning`)**: Flags high-temp materials (`ABS`, `ASA`, `NYLON`, `PA`, `PC`, `POLYCARBONATE`) targeted at open-frame printers (`A1`, `A1 mini`, or `P1P`).
- **Opt-in visual bed check (`PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`)**: Disabled by default (`false`). When enabled, `get_printer_snapshot(include_image=True)` (or `print-concierge snapshot <id> --include-image`) returns an MCP `image` content block (capped at 2 MB) alongside snapshot metadata and SHA-256 while continuing to strip all camera RTSP URLs and credentials.

## Docker Quickstart

The Alpine image copies `src/print_concierge` directly (zero `pip` install) and runs as non-root user `concierge` (UID 1000):

```sh
docker build -t print-concierge .
docker run --rm -e PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox print-concierge printers
```

For Compose with Bambuddy, copy [`docker-compose.example.yml`](docker-compose.example.yml) and set `BAMBUDDY_API_KEY`.

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `BAMBUDDY_BASE_URL` | — | Bambuddy HTTP URL (e.g. `http://127.0.0.1:8000`) |
| `BAMBUDDY_API_KEY` | — | Least-privilege Bambuddy API key |
| `PRINT_CONCIERGE_BAMBUDDY_BACKEND` | `real` | `real` or `sandbox` (offline fixture mode) |
| `PRINT_CONCIERGE_BAMBUDDY_MANUAL_START` | `true` | Queue jobs in manual-start mode |
| `PRINT_CONCIERGE_CAPABILITY_MODE` | `queue_enabled` | `search_only`, `prepare_only`, `queue_enabled`, or `admin` |
| `PRINT_CONCIERGE_APPROVAL_MODE` | `host_confirm` | `host_confirm` (MCP prompt) or `local_cli` (out-of-band CLI approval) |
| `PRINT_CONCIERGE_STATE_DB` | `~/.print-concierge/state.sqlite3` | WAL SQLite state DB (`0700` dir, `0600` file) |
| `PRINT_CONCIERGE_AUDIT_LOG` | `<db_dir>/audit.jsonl` | Redacted append-only JSONL audit log (`off` to disable) |
| `PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_BACKEND` | `printables` | Public search backend (`printables`, `3dsearch`, `site-search`) |
| `PRINT_CONCIERGE_PUBLIC_IMPORT_MAX_BYTES` | `157286400` | Max streaming download size (150 MB) |
| `PRINT_CONCIERGE_MAX_DURATION_MINUTES` | `480` | High-duration risk threshold (8h) |
| `PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT` | `false` | Hard-deny when requested filament is not loaded in AMS / external spool |
| `PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH` | `false` | Hard-deny on explicit nozzle diameter mismatch |
| `PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH` | `false` | Hard-deny when model dimensions or plate target exceed printer build volume |
| `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES` | `false` | Opt-in MCP `image` content block in `get_printer_snapshot(include_image=True)` (max 2 MB) |

Additional policy allowlists (`PRINT_CONCIERGE_ALLOWED_USERS`, `PRINT_CONCIERGE_ALLOWED_CHATS`, `PRINT_CONCIERGE_ALLOWED_PRINTERS`, `PRINT_CONCIERGE_ALLOW_RAW_GCODE`, `PRINT_CONCIERGE_DENY_LONG_DURATION_JOBS`, `PRINT_CONCIERGE_REQUIRE_SNAPSHOT_FOR_REMOTE`) are documented in [`.env.example`](.env.example).

## What's New in v0.3

| Metric | v0.1 | v0.2 | v0.3 |
| --- | ---: | ---: | ---: |
| Runtime dependencies | 29 pkgs (`8.9 MB` wheels) | **0 pkgs** (stdlib) | **0 pkgs** (Python 3.11+ stdlib) |
| Curated MCP tools | 12 | 12 | **14** (still 1 `destructiveHint=true`) |
| CLI / MCP cold start & RSS | ~300–500 ms · ~65–90 MB | ~110 ms · ~27 MB RSS | **~110 ms · ~27 MB RSS** |
| Peak RAM on 150 MB `.3mf` import | ~450 MB | ~4–8 MB | **~4–8 MB** (`SpooledTemporaryFile`) |
| Docker image | ~180 MB (`slim`, root) | 75.8 MB (`alpine`, non-root) | **76.1 MB** (`python:3.12-alpine`, non-root) |
| Offline test suite (0 deps) | pytest only | 86 tests (`unittest`) | **112 tests** (`unittest`) |

- **Model inspection & one-step URL import**: New `inspect_model` / `inspect-model` inspects Printables, MakerWorld, and Thingiverse URLs (or `(provider, model_id)`) for STL/G-code files, print duration, weight, license, non-Bambu G-code warnings, and MakerWorld download readiness; new `import_model_url` / `import-url` imports a pasted MakerWorld page URL or trusted Printables/Thingiverse direct file URL in one step.
- **Hardware-aware maker guardrails**: Policy now checks AMS/external spool loading (`filament_not_loaded`), explicit nozzle diameter (`nozzle_size_mismatch`), build volume (`build_volume_mismatch`), and open-frame thermal warnings (`open_frame_high_temp_warning` covering A1, A1 mini, and P1P), each with optional deny toggles.
- **Opt-in visual bed check**: `get_printer_snapshot(include_image=True)` / `snapshot --include-image` can return an MCP `image` block (capped at 2 MB) when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`, while still blocking all camera RTSP URLs.
- **CI, PyPI OIDC release & MIT License**: Added GitHub Actions CI (Python 3.11–3.13 test matrix + Alpine Docker & 14-tool MCP verification), OIDC trusted-publishing release workflow, complete PyPI packaging metadata, and MIT `LICENSE`.

## Development & Testing

The entire test suite uses Python's stdlib `unittest` (zero external test dependencies; also auto-discovered by `pytest`):

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Documentation & Security

- [`LICENSE`](LICENSE) — MIT License
- [`SECURITY.md`](SECURITY.md) — threat model, approval modes, maker guardrails, and credential redaction
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — zero-dependency components and data flow
- [`docs/setup.md`](docs/setup.md) — CLI, MCP, Docker, and policy setup
- [`docs/installable-skills.md`](docs/installable-skills.md) — universal skill and host shims
- [`docs/security-review.md`](docs/security-review.md) — v0.3 security review and residual risks
- [`ROADMAP.md`](ROADMAP.md) — completed milestones and next steps
