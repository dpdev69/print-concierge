# Print Concierge Roadmap

## North Star

A trustworthy, zero-dependency, human-in-the-loop print workflow gateway for Bambuddy and Bambu Lab printers — usable standalone from the CLI with 0% AI or through any MCP-capable chat client.

## Shipped (v0.2.0)

- **Zero-dependency stdlib rebuild**: Python 3.11+ standard library only (`dependencies = []`), pooled keep-alive HTTP client, and built-in stdio JSON-RPC 2.0 MCP server with MCP Tool Annotations.
- **12 curated MCP tools + full standalone CLI**: Search, printer status, redacted snapshot metadata (`get_printer_snapshot`), slicer presets, public import, backend-verified planning, pending requests, scoped `queue_print_request`, job status, and local `approvals` management.
- **Native Printables search**: Concurrent `PrintablesGraphQLProvider` + Bambuddy archive search with explicit `provider_errors` reporting.
- **Dual approval modes**: `host_confirm` (default MCP per-call prompt via `destructiveHint=True`) and `local_cli` (strict out-of-band terminal approval).
- **Hardened policy & storage**: Nested bare `.gcode` blocking (allowing `.gcode.3mf`), high-temp material + open-frame printer warnings (A1 / A1 mini), 8h duration risk checks, user/chat/printer allowlists, remote snapshot policy, bounded `SpooledTemporaryFile` downloads, WAL SQLite (`0700`/`0600`), and redacted append-only JSONL audit logging.
- **Universal Agent Skill & Docker**: Zero-pip `python:3.12-alpine` non-root container, canonical `skills/print-concierge/` package, and shims for Claude, Codex, Hermes, and OpenClaw.

## Next Milestones

### v0.3 — Richer Discovery & Printability Signals

- Additional native public model providers where stable public APIs exist (while keeping discovery strictly separated from trusted imports).
- Improved printability ranking (build-volume compatibility against target printer, filament/AMS slot matching, license clarity).
- Richer Bambuddy filament/AMS inventory inspection tools (read-only).

### v0.4 — Notifications & Build-Plate Verification

- Optional build-plate readiness checks when exposed by Bambuddy.
- Completion and failure notification hooks for CLI scripts, Hermes, and Home Assistant without widening printer-control authority.
- Optional authenticated read-only HTTP status/webhook bridge for local dashboards.

### v0.5 — Multi-Printer & Makerspace Workflows

- Multi-printer queue selection and per-printer operator quotas.
- Shared/team approval queues backed by an optional multi-writer store for makerspaces.
- Filament cost and runtime summaries prior to request approval.

## Invariants for Every Release

- Print Concierge stays deterministic (0% AI in backend code).
- Physical print start remains separate from chat (`manual_start=true` by default); no raw Bambuddy `start_print`, `pause`, or `cancel` endpoints in the agent surface.
- Every queued job remains bound to an immutable, backend-verified plan hash and passes through the same policy and audit gateway across CLI and MCP.
