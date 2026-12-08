# Print Concierge Roadmap

## North Star

A trustworthy, zero-dependency, human-in-the-loop print workflow gateway for Bambuddy and Bambu Lab printers — usable standalone from the CLI with 0% AI or through any MCP-capable chat client.

## Shipped

### v0.3.0 — URL Import, Model Inspection, Maker Guardrails & CI

- **Model inspection & one-step URL import**: Added `inspect_model` / `inspect-model` (Printables, MakerWorld, Thingiverse URL or `(provider, model_id)` inspection for STL/G-code files, duration, weight, license, non-Bambu G-code warnings, and MakerWorld readiness) and `import_model_url` / `import-url` (one-step MakerWorld page or trusted Printables/Thingiverse direct file import), expanding the curated MCP surface to **14 tools** while keeping `queue_print_request` as the sole `destructiveHint=True` tool.
- **Hardware-aware maker guardrails**: Policy now inspects Bambuddy AMS/external spool state (`filament_not_loaded`), explicit nozzle diameter (`nozzle_size_mismatch`), build volume (`build_volume_mismatch`), and open-frame thermal warnings (`open_frame_high_temp_warning` covering A1, A1 mini, and P1P), each with optional deny toggles (`PRINT_CONCIERGE_DENY_UNLOADED_FILAMENT`, `PRINT_CONCIERGE_DENY_NOZZLE_MISMATCH`, `PRINT_CONCIERGE_DENY_BUILD_VOLUME_MISMATCH`).
- **Opt-in visual bed check**: `get_printer_snapshot(include_image=True)` / `snapshot --include-image` returns an MCP `image` block (capped at 2 MB) when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`, while keeping camera RTSP URLs redacted.
- **CI, PyPI OIDC release & MIT License**: Added GitHub Actions CI (`ci.yml` across Python 3.11–3.13 + Alpine Docker & 14-tool MCP verification), tag-driven PyPI OIDC trusted-publishing & GitHub Release workflow (`release.yml`), complete PyPI metadata, and MIT `LICENSE`.

### v0.2.0 — Zero-Dependency Rebuild

- **Zero-dependency stdlib rebuild**: Python 3.11+ standard library only (`dependencies = []`), pooled keep-alive HTTP client, and built-in stdio JSON-RPC 2.0 MCP server with MCP Tool Annotations.
- **Curated MCP tools + full standalone CLI**: Search, printer status, redacted snapshot metadata (`get_printer_snapshot`), slicer presets, public import, backend-verified planning, pending requests, scoped `queue_print_request`, job status, and local `approvals` management.
- **Native Printables search**: Concurrent `PrintablesGraphQLProvider` + Bambuddy archive search with explicit `provider_errors` reporting.
- **Dual approval modes**: `host_confirm` (default MCP per-call prompt via `destructiveHint=True`) and `local_cli` (strict out-of-band terminal approval).
- **Hardened policy & storage**: Nested bare `.gcode` blocking (allowing `.gcode.3mf`), high-temp material + open-frame warnings, 8h duration risk checks, user/chat/printer allowlists, remote snapshot policy, bounded `SpooledTemporaryFile` downloads, WAL SQLite (`0700`/`0600`), and redacted append-only JSONL audit logging.
- **Universal Agent Skill & Docker**: Zero-pip `python:3.12-alpine` non-root container, canonical `skills/print-concierge/` package, and shims for Claude, Codex, Hermes, and OpenClaw.

## Next Milestones

### v0.4 — Notifications & Build-Plate Verification

- Completion and failure notification hooks for CLI scripts, Hermes, and Home Assistant without widening printer-control authority.
- Optional authenticated read-only HTTP status/webhook bridge for local dashboards.
- Richer printability ranking using historical archive success rates and license preferences.

### v0.5 — Multi-Printer & Makerspace Workflows

- Multi-printer queue selection and per-printer operator quotas.
- Shared/team approval queues backed by an optional multi-writer store for makerspaces.
- Filament cost and runtime summaries prior to request approval.

## Invariants for Every Release

- Print Concierge stays deterministic (0% AI in backend code).
- Physical print start remains separate from chat (`manual_start=true` by default); no raw Bambuddy `start_print`, `pause`, or `cancel` endpoints in the agent surface.
- Every queued job remains bound to an immutable, backend-verified plan hash and passes through the same policy and audit gateway across CLI and MCP.
