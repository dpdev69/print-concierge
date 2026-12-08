# Claude Setup

Connect Claude Desktop or Claude Code to Print Concierge's built-in zero-dependency stdio MCP server. Claude only handles natural-language chat; Print Concierge enforces policy, maker hardware guardrails, verification, approval mode, and secret redaction locally.

## MCP Server Configuration

Use [`packages/claude/claude_desktop_config.example.json`](../packages/claude/claude_desktop_config.example.json) as a starting point.

With Print Concierge installed (`pip install .`):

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

Or zero-install directly from a cloned repo (Python 3.11+ stdlib only):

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

To let Claude visually inspect the build plate via `get_printer_snapshot(include_image=True)`, explicitly add `"PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES": "true"` to `"env"` (defaults to `"false"`; images are capped at 2 MB and camera RTSP URLs are never exposed).

## Skill Installation

Copy or symlink [`packages/claude/SKILL.md`](../packages/claude/SKILL.md) (which points to the canonical [`skills/print-concierge/SKILL.md`](../skills/print-concierge/SKILL.md)) into your Claude skills directory.

## Recommended Safety Settings

- Do not load broad `bambuddy-mcp` tools in the same Claude profile.
- Keep `queue_print_request` on per-call confirmation (advertised automatically via `destructiveHint=True`).
- For strict out-of-band approval where Claude cannot submit a job until you approve it in a local terminal, set `PRINT_CONCIERGE_APPROVAL_MODE=local_cli` and approve with `print-concierge approvals approve <request_id>`.
- Print Concierge exposes exactly 14 tools (`list_printers`, `get_printer_status`, `get_printer_snapshot`, `list_slicer_presets`, `search_archive_or_models`, `inspect_model`, `get_public_import_status`, `import_public_candidate`, `import_model_url`, `prepare_print_plan`, `create_print_request`, `get_print_request_status`, `queue_print_request`, `get_job_status`) and no raw `start_print`, `pause`, or `cancel` endpoints.
