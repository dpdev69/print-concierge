# Bambuddy Setup

Print Concierge connects to a local or private-network [Bambuddy](https://github.com/maziggy/bambuddy) instance over HTTP/HTTPS using a strict endpoint allowlist.

## Required Configuration

1. Set `BAMBUDDY_BASE_URL` to your Bambuddy URL (for example `http://127.0.0.1:8000` or `http://bambuddy:8000` on a private Docker network).
2. Set `BAMBUDDY_API_KEY` to a least-privilege Bambuddy API key scoped to archive/library reads, printer status/snapshots, public imports, source-file slicing (optional), and print queueing.
3. Keep `PRINT_CONCIERGE_BAMBUDDY_MANUAL_START=true` (the default) so queued jobs wait for a human to start the print physically or in Bambuddy.
4. Do not load raw `bambuddy-mcp` tools in the same agent profile as Print Concierge. Keep full Bambuddy admin access in a separate administrative profile.

## What Print Concierge Calls in Bambuddy

- **Read**: List printers, printer status & hardware telemetry (AMS trays, external spool, nozzle diameter, printer model), redacted camera snapshot bytes (returned as metadata + SHA-256 by default, or with an opt-in MCP `image` block capped at 2 MB when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`, never exposing camera RTSP URLs), archives, library file metadata, slicer presets, MakerWorld import status, and queue/job status.
- **Import / Slice**: MakerWorld import through Bambuddy (via `import_public_candidate` or one-step `import_model_url`, requiring Bambuddy's MakerWorld integration and download credentials), plus uploading and slicing verified public files with explicit presets from `list_slicer_presets`.
- **Scoped Queue**: Submits only an approved, policy-checked Print Concierge request bound to a verified `archive_id` or `library_file_id` with `manual_start=true` by default.

Print Concierge's HTTP allowlist intentionally omits `start_print`, `pause`, and `cancel` endpoints. Physical start and emergency pause/cancel stay in Bambuddy and on the printer.

## Verifying Connectivity

```sh
set -a && source .env && set +a
print-concierge printers
print-concierge archives
print-concierge import-status
print-concierge slicer-presets
```

For offline testing without Bambuddy, set `PRINT_CONCIERGE_BAMBUDDY_BACKEND=sandbox`.
