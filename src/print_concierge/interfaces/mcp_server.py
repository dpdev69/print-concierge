from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TextIO

from print_concierge import __version__
from print_concierge import planner as print_planner
from print_concierge import url_imports
from print_concierge.audit import AuditLogger, redact_secrets
from print_concierge.bambuddy import (
    BambuddyClient,
    BambuddyError,
    SandboxBambuddyClient,
)
from print_concierge.models import PrintPlan, to_jsonable
from print_concierge.policy import PolicyConfig, PolicyEngine
from print_concierge.public_imports import (
    import_public_candidate as import_public_model_candidate,
)
from print_concierge.runtime import (
    RuntimeApprovalService,
    RuntimeQueueGateway,
    RuntimeState,
)
from print_concierge.search.base import ModelSearchResult, SearchProvider
from print_concierge.search.composite import CompositeSearchProvider
from print_concierge.search.external import (
    configured_external_providers,
    default_public_search_provider,
)
from print_concierge.search.local_archive import LocalArchiveSearchProvider

_UNSET = object()
_FORBIDDEN_MCP_PLAN_ARGS = frozenset({"file_path", "file_bytes"})
_FORBIDDEN_MCP_PLAN_ERROR = (
    "file_path and file_bytes are not allowed via MCP; use archive_id or library_file_id"
)
_SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2025-06-18", "2025-03-26", "2024-11-05"})
_DEFAULT_PROTOCOL_VERSION = "2025-03-26"


class _ClientArchiveSearchProvider(SearchProvider):
    """Dynamic archive search adapter backed by a shared Bambuddy client.

    Calls ``client.list_archives()`` on each search so BambuddyClient's TTL cache
    is reused normally while post-upload/import cache invalidations are reflected
    immediately.
    """

    provider_name = "local_archive"

    def __init__(self, client: Any) -> None:
        self._client = client

    def search(self, query: str, **kwargs: Any) -> Sequence[ModelSearchResult]:
        if self._client is None or not hasattr(self._client, "list_archives"):
            return ()
        archives = self._client.list_archives()
        return LocalArchiveSearchProvider(archives).search(query, **kwargs)


class RuntimeContext:
    """Lazily-initialized shared runtime dependencies for the MCP server."""

    def __init__(
        self,
        *,
        client: Any = _UNSET,
        state: RuntimeState | None = None,
        audit_logger: AuditLogger | None | object = _UNSET,
        policy_engine: PolicyEngine | None = None,
        approval_service: Any = None,
        queue_gateway: Any = None,
        search_provider: Any = None,
        cache_ttl_seconds: float = 15.0,
    ) -> None:
        self._lock = threading.RLock()
        self._cache_ttl_seconds = float(cache_ttl_seconds)
        self._client: Any = client
        self._state: RuntimeState | None = state
        self._audit_logger: Any = audit_logger
        self._policy_engine: PolicyEngine | None = policy_engine
        self._approval_service: Any = approval_service
        self._queue_gateway: Any = queue_gateway
        self._search_provider: Any = search_provider
        self._cached_providers: list[Any] = []
        self._closed = False

    def __enter__(self) -> "RuntimeContext":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def client(self) -> Any:
        with self._lock:
            if self._client is _UNSET:
                self._client = _default_bambuddy_client(
                    cache_ttl_seconds=self._cache_ttl_seconds
                )
            return self._client

    @property
    def state(self) -> RuntimeState:
        with self._lock:
            if self._state is None:
                self._state = RuntimeState()
            return self._state

    @property
    def audit_logger(self) -> AuditLogger | None:
        with self._lock:
            if self._audit_logger is _UNSET:
                self._audit_logger = AuditLogger.from_env()
            return self._audit_logger

    @property
    def policy_engine(self) -> PolicyEngine:
        with self._lock:
            if self._policy_engine is None:
                self._policy_engine = PolicyEngine(PolicyConfig.from_env())
            return self._policy_engine

    @property
    def approval_service(self) -> Any:
        with self._lock:
            if self._approval_service is None:
                self._approval_service = RuntimeApprovalService(
                    self.state,
                    audit_logger=self.audit_logger,
                )
            return self._approval_service

    @property
    def queue_gateway(self) -> Any:
        with self._lock:
            if self._queue_gateway is None:
                self._queue_gateway = RuntimeQueueGateway(
                    self.state,
                    self.client,
                    policy_engine=self.policy_engine,
                    audit_logger=self.audit_logger,
                )
            return self._queue_gateway

    @property
    def search_provider(self) -> Any:
        with self._lock:
            if self._search_provider is None:
                providers: list[SearchProvider] = [
                    _ClientArchiveSearchProvider(self.client)
                ]
                external = list(_configured_external_search_providers())
                providers.extend(external)
                public_provider = _default_public_search_provider()
                if public_provider is not None:
                    providers.append(public_provider)
                composite = CompositeSearchProvider(providers)
                self._search_provider = composite
                self._cached_providers.append(composite)
            return self._search_provider

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            providers_to_close = list(self._cached_providers)
            self._cached_providers.clear()
            if (
                self._search_provider is not None
                and self._search_provider not in providers_to_close
            ):
                providers_to_close.append(self._search_provider)
            client = None if self._client is _UNSET else self._client
            state = self._state

        for provider in providers_to_close:
            _close_quietly(provider)
        _close_quietly(client)
        _close_quietly(state)


def list_printers(*, client: Any = None) -> list[dict[str, Any]]:
    if client is None:
        return []
    return list(to_jsonable(list(client.list_printers())))


def get_printer_status(printer_id: str, *, client: Any = None) -> dict[str, Any]:
    if client is not None:
        return dict(to_jsonable(dict(client.get_printer_status(printer_id))))
    return {"id": str(printer_id), "status": "unknown"}


def get_printer_snapshot(
    printer_id: str, include_image: bool = False, *, client: Any = None
) -> dict[str, Any]:
    if client is not None and hasattr(client, "get_snapshot"):
        raw = _call_get_snapshot(
            client, printer_id, include_image=bool(include_image)
        )
        cleaned = dict(_strip_camera_urls(to_jsonable(dict(raw))))
        if not include_image:
            cleaned.pop("image_base64", None)
        return cleaned
    return {"printer_id": str(printer_id), "status": "unavailable"}


def list_slicer_presets(*, client: Any = None) -> dict[str, Any]:
    if client is not None and hasattr(client, "list_slicer_presets"):
        return dict(to_jsonable(dict(client.list_slicer_presets())))
    return {"printers": [], "processes": [], "filaments": []}


def search_archive_or_models(
    query: str,
    limit: int | None = 5,
    *,
    archive_provider: Any = None,
    search_provider: Any = None,
) -> dict[str, Any]:
    provider = archive_provider or search_provider
    owned_provider: Any = None
    owned_client: Any = None
    try:
        if provider is None:
            owned_client = _default_bambuddy_client()
            owned_provider = _build_default_search_provider(owned_client)
            provider = owned_provider
        return _execute_search_report(provider, query, limit=limit)
    finally:
        _close_quietly(owned_provider)
        _close_quietly(owned_client)


def inspect_model(
    url: str | None = None,
    provider: str | None = None,
    model_id: str | None = None,
    *,
    client: Any = None,
    printables_provider: Any = None,
) -> dict[str, Any]:
    owned_client: Any = None
    try:
        runtime_client = client
        if runtime_client is None and _needs_bambuddy_client_for_inspect(
            url=url, provider=provider
        ):
            owned_client = _default_bambuddy_client()
            runtime_client = owned_client
        details = url_imports.inspect_model(
            url=url,
            provider=provider,
            model_id=model_id,
            client=runtime_client,
            printables_provider=printables_provider,
        )
        return dict(to_jsonable(details))
    finally:
        _close_quietly(owned_client)


def get_public_import_status(*, client: Any = None) -> dict[str, Any]:
    owned_client: Any = None
    try:
        runtime_client = client
        if runtime_client is None:
            owned_client = _default_bambuddy_client()
            runtime_client = owned_client
        if runtime_client is not None and hasattr(
            runtime_client, "get_makerworld_status"
        ):
            return {
                "makerworld": dict(
                    to_jsonable(dict(runtime_client.get_makerworld_status()))
                )
            }
        return {"makerworld": {"status": "unavailable", "can_download": False}}
    finally:
        _close_quietly(owned_client)


def import_public_candidate(
    selected: ModelSearchResult | Mapping[str, Any],
    *,
    profile_id: int | str | None = None,
    folder_id: int | str | None = None,
    slice_options: Mapping[str, Any] | None = None,
    slice_wait_seconds: float | None = None,
    client: Any = None,
    audit_logger: AuditLogger | None | object = _UNSET,
) -> dict[str, Any]:
    owned_client: Any = None
    try:
        runtime_client = client
        if runtime_client is None:
            owned_client = _default_bambuddy_client()
            runtime_client = owned_client
        effective_audit_logger = (
            AuditLogger.from_env() if audit_logger is _UNSET else audit_logger
        )
        imported = import_public_model_candidate(
            selected,
            client=runtime_client,
            profile_id=profile_id,
            folder_id=folder_id,
            slice_options=slice_options,
            slice_wait_seconds=slice_wait_seconds,
            audit_logger=effective_audit_logger,
        )
        return dict(to_jsonable(imported))
    finally:
        _close_quietly(owned_client)


def import_model_url(
    url: str,
    profile_id: int | str | None = None,
    folder_id: int | str | None = None,
    slice_options: Mapping[str, Any] | None = None,
    slice_wait_seconds: float | None = None,
    *,
    client: Any = None,
    downloader: Any = None,
    audit_logger: AuditLogger | None | object = _UNSET,
) -> dict[str, Any]:
    owned_client: Any = None
    try:
        runtime_client = client
        if runtime_client is None:
            owned_client = _default_bambuddy_client()
            runtime_client = owned_client
        effective_audit_logger = (
            AuditLogger.from_env() if audit_logger is _UNSET else audit_logger
        )
        imported = url_imports.import_model_url(
            url,
            client=runtime_client,
            profile_id=profile_id,
            folder_id=folder_id,
            slice_options=slice_options,
            slice_wait_seconds=slice_wait_seconds,
            downloader=downloader,
            audit_logger=effective_audit_logger,
        )
        return dict(to_jsonable(imported))
    finally:
        _close_quietly(owned_client)


def prepare_print_plan(
    *,
    printer_id: str | None = None,
    material: str | Mapping[str, Any] | None = None,
    profile: str | Mapping[str, Any] | None = None,
    archive_id: str | None = None,
    library_file_id: str | None = None,
    user_id: str = "mcp-user",
    session_id: str = "mcp-session",
    selected: ModelSearchResult | Mapping[str, Any] | None = None,
    printer: Mapping[str, Any] | None = None,
    client: Any = None,
    audit_logger: AuditLogger | None | object = _UNSET,
    approval_service: Any = None,
    print_client: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    if _FORBIDDEN_MCP_PLAN_ARGS.intersection(kwargs):
        raise ValueError(_FORBIDDEN_MCP_PLAN_ERROR)
    if kwargs:
        unexpected = ", ".join(sorted(kwargs))
        raise TypeError(
            f"prepare_print_plan() got unexpected keyword argument(s): {unexpected}"
        )

    if selected is not None or printer is not None:
        if archive_id is not None or library_file_id is not None:
            raise ValueError(
                "Cannot combine selected/printer with archive_id or library_file_id."
            )
        if selected is None or printer is None:
            raise ValueError("Both selected and printer are required for direct planning.")
        if not isinstance(material, Mapping) or not isinstance(profile, Mapping):
            raise ValueError(
                "material and profile must be mappings when using selected/printer directly."
            )
        plan = print_planner.prepare_print_plan(
            selected=selected,
            printer=printer,
            material=material,
            profile=profile,
            user_id=user_id,
            session_id=session_id,
            approval_service=approval_service,
            print_client=print_client,
        )
        return dict(to_jsonable(plan))

    if not printer_id or not str(printer_id).strip():
        raise ValueError("printer_id is required")
    if not material or not str(material).strip():
        raise ValueError("material is required")
    if not profile or not str(profile).strip():
        raise ValueError("profile is required")

    owned_client: Any = None
    try:
        runtime_client = client
        if runtime_client is None:
            owned_client = _default_bambuddy_client()
            runtime_client = owned_client
        effective_audit_logger = (
            AuditLogger.from_env() if audit_logger is _UNSET else audit_logger
        )
        plan = print_planner.prepare_print_plan_from_bambuddy(
            client=runtime_client,
            printer_id=str(printer_id),
            material=str(material),
            profile=str(profile),
            user_id=str(user_id),
            session_id=str(session_id),
            archive_id=archive_id,
            library_file_id=library_file_id,
            audit_logger=effective_audit_logger,
        )
        return dict(to_jsonable(plan))
    finally:
        _close_quietly(owned_client)


def create_print_request(
    plan: PrintPlan | Mapping[str, Any], *, approval_service: Any = None
) -> dict[str, Any]:
    payload = to_jsonable(plan)
    if not isinstance(payload, Mapping):
        raise ValueError("plan must be a mapping or PrintPlan")
    if not payload.get("plan_hash"):
        raise ValueError("plan_hash is required to create a print request")
    if not payload.get("session_id") and not (
        isinstance(payload.get("slicer_settings"), Mapping)
        and payload["slicer_settings"].get("session_id")
    ):
        raise ValueError("session_id is required to create a print request")

    owned_state: RuntimeState | None = None
    try:
        service = approval_service
        if service is None:
            owned_state = RuntimeState()
            service = RuntimeApprovalService(
                owned_state, audit_logger=AuditLogger.from_env()
            )
        if not hasattr(service, "create_print_request"):
            raise TypeError("approval_service must expose create_print_request")
        result = service.create_print_request(payload)
        return dict(to_jsonable(result))
    finally:
        _close_quietly(owned_state)


def get_print_request_status(
    request_id: str, *, approval_service: Any = None
) -> dict[str, Any]:
    owned_state: RuntimeState | None = None
    try:
        service = approval_service
        if service is None:
            owned_state = RuntimeState()
            service = RuntimeApprovalService(
                owned_state, audit_logger=AuditLogger.from_env()
            )
        if not hasattr(service, "get_print_request_status"):
            raise TypeError("approval_service must expose get_print_request_status")
        return dict(to_jsonable(service.get_print_request_status(request_id)))
    finally:
        _close_quietly(owned_state)


def queue_print_request(
    request_id: str, *, queue_gateway: Any = None
) -> dict[str, Any]:
    owned_state: RuntimeState | None = None
    owned_client: Any = None
    try:
        gateway = queue_gateway
        if gateway is None:
            owned_state = RuntimeState()
            owned_client = _default_bambuddy_client()
            gateway = RuntimeQueueGateway(
                owned_state,
                owned_client,
                policy_engine=PolicyEngine(PolicyConfig.from_env()),
                audit_logger=AuditLogger.from_env(),
            )
        if not hasattr(gateway, "queue_print_request"):
            raise TypeError("queue_gateway must expose queue_print_request")
        result = to_jsonable(gateway.queue_print_request(request_id))
        if not isinstance(result, Mapping) or not result.get("job_id"):
            raise ValueError("queue_print_request response must include job_id")
        return dict(result)
    finally:
        _close_quietly(owned_client)
        _close_quietly(owned_state)


def get_job_status(job_id: str, *, client: Any = None) -> dict[str, Any]:
    if client is not None and hasattr(client, "get_job_status"):
        return dict(to_jsonable(dict(client.get_job_status(job_id))))
    return {"job_id": str(job_id), "status": "unknown"}


@dataclass(frozen=True)
class _ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]

    def to_mcp_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": self.annotations,
        }


class McpStdioServer:
    """Zero-dependency JSON-RPC 2.0 MCP server over stdio."""

    def __init__(
        self,
        context: RuntimeContext | None = None,
        *,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        self.context = context if context is not None else RuntimeContext()
        self._stdin = stdin if stdin is not None else sys.stdin
        self._stdout = stdout if stdout is not None else sys.stdout
        self._tools: dict[str, _ToolSpec] = self._build_tools()

    def list_tools(self) -> list[dict[str, Any]]:
        return [spec.to_mcp_dict() for spec in self._tools.values()]

    def handle_message(self, raw_line: str) -> dict[str, Any] | None:
        if not raw_line or not raw_line.strip():
            return None

        try:
            message = json.loads(raw_line)
        except json.JSONDecodeError:
            return _jsonrpc_error(None, -32700, "Parse error: malformed JSON")

        if not isinstance(message, dict):
            return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")

        method = message.get("method")
        has_id = "id" in message
        msg_id = message.get("id")

        if not has_id or method in {
            "notifications/initialized",
            "notifications/cancelled",
        }:
            return None

        if not isinstance(method, str) or not method:
            return _jsonrpc_error(
                msg_id, -32600, "Invalid Request: method must be a non-empty string"
            )

        params = message.get("params")
        if params is not None and not isinstance(params, dict):
            return _jsonrpc_error(
                msg_id, -32602, "Invalid params: params must be a JSON object"
            )
        params_dict: dict[str, Any] = params or {}

        if method == "initialize":
            return _jsonrpc_result(msg_id, self._handle_initialize(params_dict))
        if method == "ping":
            return _jsonrpc_result(msg_id, {})
        if method == "tools/list":
            return _jsonrpc_result(msg_id, {"tools": self.list_tools()})
        if method == "tools/call":
            return self._handle_tools_call(msg_id, params_dict)

        return _jsonrpc_error(msg_id, -32601, f"Method not found: {method}")

    def run(self) -> None:
        try:
            for raw_line in self._stdin:
                if not raw_line.strip():
                    continue
                response = self.handle_message(raw_line)
                if response is not None:
                    self._stdout.write(
                        json.dumps(response, ensure_ascii=False) + "\n"
                    )
                    self._stdout.flush()
        finally:
            self.context.close()

    def _handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        protocol_version = (
            requested
            if isinstance(requested, str) and requested in _SUPPORTED_PROTOCOL_VERSIONS
            else _DEFAULT_PROTOCOL_VERSION
        )
        return {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}},
            "serverInfo": {
                "name": "print-concierge",
                "version": __version__,
            },
        }

    def _handle_tools_call(
        self, msg_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _jsonrpc_error(
                msg_id, -32602, "Invalid params: 'name' must be a non-empty string"
            )

        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        elif not isinstance(arguments, dict):
            return _jsonrpc_error(
                msg_id, -32602, "Invalid params: 'arguments' must be a JSON object"
            )

        spec = self._tools.get(tool_name)
        if spec is None:
            return _jsonrpc_error(msg_id, -32602, f"Unknown tool: {tool_name}")

        try:
            result = spec.handler(arguments)
        except Exception as exc:
            raw_message = str(exc) or exc.__class__.__name__
            redacted_msg = str(redact_secrets(raw_message))
            return _jsonrpc_result(
                msg_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {"error": redacted_msg}, ensure_ascii=False
                            ),
                        }
                    ],
                    "isError": True,
                },
            )

        jsonable_result = to_jsonable(result)
        if (
            isinstance(jsonable_result, dict)
            and isinstance(jsonable_result.get("image_base64"), str)
            and jsonable_result["image_base64"] != ""
        ):
            image_base64 = jsonable_result["image_base64"]
            metadata_without_base64 = {
                key: value
                for key, value in jsonable_result.items()
                if key != "image_base64"
            }
            content_type = (
                str(metadata_without_base64.get("content_type") or "").strip()
                or "image/jpeg"
            )
            content: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": json.dumps(
                        metadata_without_base64, ensure_ascii=False, sort_keys=True
                    ),
                },
                {
                    "type": "image",
                    "data": image_base64,
                    "mimeType": content_type,
                },
            ]
        else:
            serialized = json.dumps(
                jsonable_result, ensure_ascii=False, sort_keys=True
            )
            content = [{"type": "text", "text": serialized}]
        return _jsonrpc_result(
            msg_id,
            {
                "content": content,
                "isError": False,
            },
        )

    def _build_tools(self) -> dict[str, _ToolSpec]:
        specs = (
            _ToolSpec(
                name="list_printers",
                description="List configured Bambuddy printers.",
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                annotations={
                    "title": "List Printers",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_list_printers,
            ),
            _ToolSpec(
                name="get_printer_status",
                description="Get current status for a Bambuddy printer.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "printer_id": {
                            "type": "string",
                            "description": "Bambuddy printer ID.",
                        },
                    },
                    "required": ["printer_id"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Get Printer Status",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_get_printer_status,
            ),
            _ToolSpec(
                name="get_printer_snapshot",
                description=(
                    "Capture printer camera snapshot metadata and SHA-256 digest "
                    "without exposing camera URLs. Optionally include an MCP image "
                    "block when PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "printer_id": {
                            "type": "string",
                            "description": "Bambuddy printer ID.",
                        },
                        "include_image": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "If true and PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true, "
                                "include the camera snapshot image block (max 2 MB)."
                            ),
                        },
                    },
                    "required": ["printer_id"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Get Printer Snapshot",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_get_printer_snapshot,
            ),
            _ToolSpec(
                name="list_slicer_presets",
                description="List available Bambuddy slicer presets.",
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                annotations={
                    "title": "List Slicer Presets",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_list_slicer_presets,
            ),
            _ToolSpec(
                name="search_archive_or_models",
                description=(
                    "Search Bambuddy local archives and configured public/external "
                    "3D model providers."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search query string.",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "default": 5,
                            "description": "Maximum number of search results.",
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Search Archive or Models",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": True,
                },
                handler=self._tool_search_archive_or_models,
            ),
            _ToolSpec(
                name="inspect_model",
                description=(
                    "Inspect a Printables, MakerWorld, or Thingiverse model URL or "
                    "(provider, model_id) to view files, license, warnings, and "
                    "import readiness."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": ["string", "null"],
                            "description": (
                                "Trusted HTTPS Printables, MakerWorld, or Thingiverse URL."
                            ),
                        },
                        "provider": {
                            "type": ["string", "null"],
                            "description": (
                                "Model provider when inspecting by model_id "
                                "(printables, makerworld, or thingiverse)."
                            ),
                        },
                        "model_id": {
                            "type": ["string", "null"],
                            "description": (
                                "Numeric model ID when inspecting without a full URL."
                            ),
                        },
                    },
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Inspect Model",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": True,
                },
                handler=self._tool_inspect_model,
            ),
            _ToolSpec(
                name="get_public_import_status",
                description="Check Bambuddy public import capability status (e.g. MakerWorld).",
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Get Public Import Status",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_get_public_import_status,
            ),
            _ToolSpec(
                name="import_public_candidate",
                description=(
                    "Import a selected MakerWorld, Printables, or Thingiverse model "
                    "candidate into the Bambuddy library with verification."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "selected": {
                            "type": "object",
                            "description": "Selected public model search result object.",
                        },
                        "profile_id": {
                            "type": ["integer", "string", "null"],
                            "description": "Optional MakerWorld print profile ID.",
                        },
                        "folder_id": {
                            "type": ["integer", "string", "null"],
                            "description": "Optional Bambuddy library folder ID.",
                        },
                        "slice_options": {
                            "type": ["object", "null"],
                            "description": "Optional Bambuddy slicer options for source files.",
                        },
                        "slice_wait_seconds": {
                            "type": ["number", "null"],
                            "description": "Optional max seconds to wait for slicing.",
                        },
                    },
                    "required": ["selected"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Import Public Candidate",
                    "readOnlyHint": False,
                    "destructiveHint": False,
                    "idempotentHint": False,
                    "openWorldHint": True,
                },
                handler=self._tool_import_public_candidate,
            ),
            _ToolSpec(
                name="import_model_url",
                description=(
                    "Import a trusted MakerWorld model URL or Printables/Thingiverse "
                    "direct file URL into the Bambuddy library with verification."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": (
                                "Trusted HTTPS MakerWorld model URL or "
                                "Printables/Thingiverse direct file URL."
                            ),
                        },
                        "profile_id": {
                            "type": ["integer", "string", "null"],
                            "description": "Optional MakerWorld print profile ID.",
                        },
                        "folder_id": {
                            "type": ["integer", "string", "null"],
                            "description": "Optional Bambuddy library folder ID.",
                        },
                        "slice_options": {
                            "type": ["object", "null"],
                            "description": (
                                "Optional Bambuddy slicer options for source files."
                            ),
                        },
                        "slice_wait_seconds": {
                            "type": ["number", "null"],
                            "description": "Optional max seconds to wait for slicing.",
                        },
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Import Model URL",
                    "readOnlyHint": False,
                    "destructiveHint": False,
                    "idempotentHint": False,
                    "openWorldHint": True,
                },
                handler=self._tool_import_model_url,
            ),
            _ToolSpec(
                name="prepare_print_plan",
                description=(
                    "Prepare a backend-verified PrintPlan from a Bambuddy archive_id "
                    "or library_file_id without queueing or starting a print."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "printer_id": {
                            "type": "string",
                            "description": "Bambuddy printer ID.",
                        },
                        "material": {
                            "type": "string",
                            "description": "Filament material type (e.g. PLA, PETG, ABS).",
                        },
                        "profile": {
                            "type": "string",
                            "description": "Print profile name (e.g. 0.20mm Standard).",
                        },
                        "archive_id": {
                            "type": ["string", "null"],
                            "description": (
                                "Bambuddy archive ID (mutually exclusive with library_file_id)."
                            ),
                        },
                        "library_file_id": {
                            "type": ["string", "null"],
                            "description": (
                                "Bambuddy library file ID (mutually exclusive with archive_id)."
                            ),
                        },
                        "user_id": {
                            "type": "string",
                            "default": "mcp-user",
                            "description": "User identifier for plan binding.",
                        },
                        "session_id": {
                            "type": "string",
                            "default": "mcp-session",
                            "description": "Session identifier for plan binding.",
                        },
                    },
                    "required": ["printer_id", "material", "profile"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Prepare Print Plan",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_prepare_print_plan,
            ),
            _ToolSpec(
                name="create_print_request",
                description=(
                    "Persist a pending user-approval print request bound to an immutable "
                    "PrintPlan hash."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "plan": {
                            "type": "object",
                            "description": "Prepared print plan object.",
                        },
                    },
                    "required": ["plan"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Create Print Request",
                    "readOnlyHint": False,
                    "destructiveHint": False,
                    "idempotentHint": False,
                    "openWorldHint": False,
                },
                handler=self._tool_create_print_request,
            ),
            _ToolSpec(
                name="get_print_request_status",
                description="Fetch the current status of a persisted print request.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "request_id": {
                            "type": "string",
                            "description": "Print request ID.",
                        },
                    },
                    "required": ["request_id"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Get Print Request Status",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_get_print_request_status,
            ),
            _ToolSpec(
                name="queue_print_request",
                description=(
                    "Evaluate policy, claim single-use approval, and queue an approved "
                    "print request in Bambuddy."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "request_id": {
                            "type": "string",
                            "description": "Print request ID to queue.",
                        },
                    },
                    "required": ["request_id"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Queue Print Request",
                    "readOnlyHint": False,
                    "destructiveHint": True,
                    "idempotentHint": False,
                    "openWorldHint": False,
                },
                handler=self._tool_queue_print_request,
            ),
            _ToolSpec(
                name="get_job_status",
                description="Fetch status for a queued Bambuddy print job.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "job_id": {
                            "type": "string",
                            "description": "Queued Bambuddy job ID.",
                        },
                    },
                    "required": ["job_id"],
                    "additionalProperties": False,
                },
                annotations={
                    "title": "Get Job Status",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                handler=self._tool_get_job_status,
            ),
        )
        return {spec.name: spec for spec in specs}

    def _tool_list_printers(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("list_printers", arguments, ())
        return list_printers(client=self.context.client)

    def _tool_get_printer_status(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("get_printer_status", arguments, ("printer_id",))
        printer_id = _require_str(arguments, "printer_id")
        return get_printer_status(printer_id, client=self.context.client)

    def _tool_get_printer_snapshot(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args(
            "get_printer_snapshot", arguments, ("printer_id", "include_image")
        )
        printer_id = _require_str(arguments, "printer_id")
        include_image_raw = arguments.get("include_image", False)
        if not isinstance(include_image_raw, bool):
            raise ValueError("include_image must be a boolean")
        return get_printer_snapshot(
            printer_id,
            include_image=include_image_raw,
            client=self.context.client,
        )

    def _tool_list_slicer_presets(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("list_slicer_presets", arguments, ())
        return list_slicer_presets(client=self.context.client)

    def _tool_search_archive_or_models(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args(
            "search_archive_or_models", arguments, ("query", "limit")
        )
        query = arguments.get("query")
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        limit_raw = arguments.get("limit", 5)
        if limit_raw is None:
            limit = 5
        elif isinstance(limit_raw, bool) or not isinstance(limit_raw, int):
            raise ValueError("limit must be an integer")
        else:
            limit = limit_raw
        return search_archive_or_models(
            query,
            limit=limit,
            search_provider=self.context.search_provider,
        )

    def _tool_inspect_model(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args(
            "inspect_model", arguments, ("url", "provider", "model_id")
        )
        url = arguments.get("url")
        if url is not None and not isinstance(url, str):
            raise ValueError("url must be a string")
        provider = arguments.get("provider")
        if provider is not None and not isinstance(provider, str):
            raise ValueError("provider must be a string")
        model_id_raw = arguments.get("model_id")
        if model_id_raw is None:
            model_id = None
        elif isinstance(model_id_raw, bool) or not isinstance(
            model_id_raw, (str, int)
        ):
            raise ValueError("model_id must be a string")
        else:
            model_id = str(model_id_raw)
        active_client = (
            self.context.client
            if _needs_bambuddy_client_for_inspect(url=url, provider=provider)
            else None
        )
        return inspect_model(
            url=url,
            provider=provider,
            model_id=model_id,
            client=active_client,
        )

    def _tool_get_public_import_status(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("get_public_import_status", arguments, ())
        return get_public_import_status(client=self.context.client)

    def _tool_import_public_candidate(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args(
            "import_public_candidate",
            arguments,
            (
                "selected",
                "profile_id",
                "folder_id",
                "slice_options",
                "slice_wait_seconds",
            ),
        )
        selected = arguments.get("selected")
        if not isinstance(selected, Mapping):
            raise ValueError("selected must be an object")
        return import_public_candidate(
            selected,
            profile_id=arguments.get("profile_id"),
            folder_id=arguments.get("folder_id"),
            slice_options=arguments.get("slice_options"),
            slice_wait_seconds=arguments.get("slice_wait_seconds"),
            client=self.context.client,
            audit_logger=self.context.audit_logger,
        )

    def _tool_import_model_url(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args(
            "import_model_url",
            arguments,
            (
                "url",
                "profile_id",
                "folder_id",
                "slice_options",
                "slice_wait_seconds",
            ),
        )
        url = _require_str(arguments, "url")
        slice_options = arguments.get("slice_options")
        if slice_options is not None and not isinstance(slice_options, Mapping):
            raise ValueError("slice_options must be an object")
        return import_model_url(
            url,
            profile_id=arguments.get("profile_id"),
            folder_id=arguments.get("folder_id"),
            slice_options=slice_options,
            slice_wait_seconds=arguments.get("slice_wait_seconds"),
            client=self.context.client,
            audit_logger=self.context.audit_logger,
        )

    def _tool_prepare_print_plan(self, arguments: dict[str, Any]) -> Any:
        if _FORBIDDEN_MCP_PLAN_ARGS.intersection(arguments):
            raise ValueError(_FORBIDDEN_MCP_PLAN_ERROR)
        _reject_unknown_args(
            "prepare_print_plan",
            arguments,
            (
                "printer_id",
                "material",
                "profile",
                "archive_id",
                "library_file_id",
                "user_id",
                "session_id",
            ),
        )
        printer_id = _require_str(arguments, "printer_id")
        material = _require_str(arguments, "material")
        profile = _require_str(arguments, "profile")
        archive_id = arguments.get("archive_id")
        library_file_id = arguments.get("library_file_id")
        user_id = str(arguments.get("user_id") or "mcp-user")
        session_id = str(arguments.get("session_id") or "mcp-session")
        return prepare_print_plan(
            printer_id=printer_id,
            material=material,
            profile=profile,
            archive_id=str(archive_id) if archive_id is not None else None,
            library_file_id=(
                str(library_file_id) if library_file_id is not None else None
            ),
            user_id=user_id,
            session_id=session_id,
            client=self.context.client,
            audit_logger=self.context.audit_logger,
        )

    def _tool_create_print_request(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("create_print_request", arguments, ("plan",))
        plan = arguments.get("plan")
        if not isinstance(plan, Mapping):
            raise ValueError("plan must be an object")
        return create_print_request(
            plan,
            approval_service=self.context.approval_service,
        )

    def _tool_get_print_request_status(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("get_print_request_status", arguments, ("request_id",))
        request_id = _require_str(arguments, "request_id")
        return get_print_request_status(
            request_id,
            approval_service=self.context.approval_service,
        )

    def _tool_queue_print_request(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("queue_print_request", arguments, ("request_id",))
        request_id = _require_str(arguments, "request_id")
        return queue_print_request(
            request_id,
            queue_gateway=self.context.queue_gateway,
        )

    def _tool_get_job_status(self, arguments: dict[str, Any]) -> Any:
        _reject_unknown_args("get_job_status", arguments, ("job_id",))
        job_id = _require_str(arguments, "job_id")
        return get_job_status(job_id, client=self.context.client)


def main() -> int:
    context = RuntimeContext()
    McpStdioServer(context).run()
    return 0


def _default_bambuddy_client(*, cache_ttl_seconds: float = 15.0) -> Any:
    if os.environ.get("PRINT_CONCIERGE_BAMBUDDY_BACKEND", "").strip().lower() == "sandbox":
        return SandboxBambuddyClient()
    try:
        return BambuddyClient(cache_ttl_seconds=cache_ttl_seconds)
    except BambuddyError:
        return None


def _configured_external_search_providers() -> list[SearchProvider]:
    return list(configured_external_providers())


def _default_public_search_provider() -> SearchProvider | None:
    return default_public_search_provider()


def _build_default_search_provider(client: Any) -> CompositeSearchProvider:
    providers: list[SearchProvider] = [_ClientArchiveSearchProvider(client)]
    providers.extend(_configured_external_search_providers())
    public_provider = _default_public_search_provider()
    if public_provider is not None:
        providers.append(public_provider)
    return CompositeSearchProvider(providers)


def _execute_search_report(
    provider: Any, query: str, *, limit: int | None
) -> dict[str, Any]:
    if hasattr(provider, "search_with_report"):
        if limit is None:
            report = provider.search_with_report(query)
        else:
            try:
                report = provider.search_with_report(query, limit=limit)
            except TypeError as exc:
                if "unexpected keyword argument" not in str(exc):
                    raise
                report = provider.search_with_report(query)
        payload = to_jsonable(report)
        if isinstance(payload, Mapping):
            results = list(payload.get("results") or [])
            if limit is not None:
                results = results[:limit]
            return {
                "results": results,
                "provider_errors": list(payload.get("provider_errors") or []),
            }

    results = _search_provider(provider, query, limit=limit)
    return {
        "results": [to_jsonable(item) for item in results],
        "provider_errors": [],
    }


def _search_provider(provider: Any, query: str, *, limit: int | None) -> list[Any]:
    if limit is None:
        return list(provider.search(query))
    try:
        results = provider.search(query, limit=limit)
    except TypeError as exc:
        if "unexpected keyword argument" not in str(exc):
            raise
        results = provider.search(query)
    return list(results)[:limit]


_CAMERA_URL_KEYS = frozenset(
    {
        "camera_url",
        "cameraurl",
        "rtsp_url",
        "rtspurl",
        "stream_url",
        "streamurl",
    }
)


def _call_get_snapshot(
    client: Any, printer_id: str, *, include_image: bool
) -> Any:
    try:
        return client.get_snapshot(printer_id, include_image=bool(include_image))
    except TypeError as exc:
        message = str(exc)
        if "include_image" not in message and "unexpected keyword argument" not in message:
            raise
        return client.get_snapshot(printer_id)


def _needs_bambuddy_client_for_inspect(
    *, url: str | None = None, provider: str | None = None
) -> bool:
    if url is not None and str(url).strip():
        try:
            parsed = url_imports.parse_model_url(str(url))
        except Exception:
            return False
        return parsed.get("provider") == "makerworld" and not parsed.get(
            "is_direct_file"
        )
    return str(provider or "").strip().casefold() == "makerworld"


def _strip_camera_urls(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            if "camera_url" in normalized or normalized in _CAMERA_URL_KEYS:
                continue
            cleaned[str(key)] = _strip_camera_urls(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_strip_camera_urls(item) for item in value]
    if isinstance(value, str) and value.lstrip().lower().startswith(
        ("rtsp://", "rtsps://")
    ):
        return "<redacted>"
    return value


def _reject_unknown_args(
    tool_name: str, arguments: Mapping[str, Any], allowed: Sequence[str]
) -> None:
    allowed_set = set(allowed)
    extra = sorted(str(key) for key in arguments if key not in allowed_set)
    if extra:
        raise ValueError(
            f"Unsupported argument(s) for {tool_name}: {', '.join(extra)}"
        )


def _require_str(arguments: Mapping[str, Any], name: str) -> str:
    value = arguments.get(name)
    if value is None or not str(value).strip():
        raise ValueError(f"{name} is required")
    return str(value)


def _jsonrpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": int(code), "message": str(message)},
    }


def _close_quietly(resource: Any) -> None:
    if resource is None:
        return
    closer = getattr(resource, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass
