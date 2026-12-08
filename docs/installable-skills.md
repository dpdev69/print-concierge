# Installable Agent Skills

Print Concierge ships a universal Agent Skill (`skills/print-concierge/`) plus lightweight host shims for Claude, Codex, Hermes, and OpenClaw. All packages route optional chat clients through the exact 14-tool zero-dependency MCP server (or standalone CLI fallback) and never expose raw Bambuddy controls.

## Canonical Skill Package

- Skill root: `skills/print-concierge/`
- Main skill: [`skills/print-concierge/SKILL.md`](../skills/print-concierge/SKILL.md)
- References:
  - [`skills/print-concierge/references/workflow.md`](../skills/print-concierge/references/workflow.md)
  - [`skills/print-concierge/references/safety.md`](../skills/print-concierge/references/safety.md)
- Registry metadata: [`skills/print-concierge/agents/openai.yaml`](../skills/print-concierge/agents/openai.yaml)

## Host Shims

| Host | Path | Setup |
| --- | --- | --- |
| **Claude Desktop / Claude Code** | `packages/claude/` | Copy or symlink `packages/claude/SKILL.md`; merge `packages/claude/claude_desktop_config.example.json`. |
| **Codex** | `packages/codex/print-concierge/` | Copy or symlink into your Codex skills directory. |
| **Hermes** | `packages/hermes/` | Load `packages/hermes/skill.yaml`; `handler.js` exports the MCP command, 14 tool names, and safety contract. |
| **OpenClaw** | `packages/openclaw/print-concierge/` | Copy or symlink into your OpenClaw skills directory. |

## MCP Server Configuration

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

Or zero-install directly from a cloned repository (Python 3.11+ stdlib only):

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

## Exact 14-Tool Contract

Every host package aligns with the built-in MCP server's 14 tools:

1. `list_printers` (`readOnlyHint=True`)
2. `get_printer_status` (`readOnlyHint=True`)
3. `get_printer_snapshot` (`readOnlyHint=True`; optional `include_image=True` returns an MCP `image` block when `PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true`, max 2 MB, never exposes camera RTSP URLs)
4. `list_slicer_presets` (`readOnlyHint=True`)
5. `search_archive_or_models` (`readOnlyHint=True, openWorldHint=True`)
6. `inspect_model` (`readOnlyHint=True, openWorldHint=True`)
7. `get_public_import_status` (`readOnlyHint=True`)
8. `import_public_candidate` (`readOnlyHint=False, destructiveHint=False, openWorldHint=True`)
9. `import_model_url` (`readOnlyHint=False, destructiveHint=False, openWorldHint=True`)
10. `prepare_print_plan` (`readOnlyHint=True`)
11. `create_print_request` (`readOnlyHint=False, destructiveHint=False`)
12. `get_print_request_status` (`readOnlyHint=True`)
13. `queue_print_request` (`readOnlyHint=False, destructiveHint=True`)
14. `get_job_status` (`readOnlyHint=True`)

## Safety Guarantees Across Every Package

- **0% AI in Print Concierge**: The skill instructs an optional chat client; the local Python backend owns policy, hardware guardrails (`filament_not_loaded`, `nozzle_size_mismatch`, `build_volume_mismatch`, `open_frame_high_temp_warning`), verification, hashing, and redaction.
- **Explicit confirmation**: `queue_print_request(request_id)` is the sole printer-queueing tool and advertises `destructiveHint=True` for MCP per-call prompts (`PRINT_CONCIERGE_APPROVAL_MODE=host_confirm`). For hosts that cannot enforce per-call confirmation, set `PRINT_CONCIERGE_APPROVAL_MODE=local_cli` (strict out-of-band CLI approval) or `PRINT_CONCIERGE_CAPABILITY_MODE=prepare_only`.
- **No raw printer control**: No `start_print`, `pause`, or `cancel` routes exist in the gateway; keep broad `bambuddy-mcp` tools out of the same agent profile.
- **Public search & URL import separation**: Default Printables GraphQL search returns discovery candidates plus explicit `provider_errors`, and `inspect_model` inspects URLs read-only. Public models must be imported and verified into Bambuddy (via `import_public_candidate` or `import_model_url`) before `prepare_print_plan` accepts their `archive_id` or `library_file_id`.
- **No secrets in skill files**: Keep `BAMBUDDY_API_KEY` in the runtime environment only.
