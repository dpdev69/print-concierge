from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from print_concierge import __version__
from print_concierge import url_imports
from print_concierge.audit import AuditLogger
from print_concierge.bambuddy import (
    BambuddyClient,
    BambuddyError,
    SandboxBambuddyClient,
)
from print_concierge.models import to_jsonable
from print_concierge.planner import prepare_print_plan, prepare_print_plan_from_bambuddy
from print_concierge.policy import PolicyConfig, PolicyEngine
from print_concierge.public_imports import import_public_candidate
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


class _ClientArchiveSearchProvider(SearchProvider):
    provider_name = "local_archive"

    def __init__(self, client: Any) -> None:
        self._client = client

    def search(self, query: str, **kwargs: Any) -> Sequence[ModelSearchResult]:
        if self._client is None or not hasattr(self._client, "list_archives"):
            return ()
        return LocalArchiveSearchProvider(self._client.list_archives()).search(
            query, **kwargs
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    client: Any = None,
    archive_provider: Any = None,
    search_provider: Any = None,
    approval_service: Any = None,
    output: Any = None,
    err: Any = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    out = output if output is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr

    if getattr(args, "version", False):
        out.write(f"print-concierge {__version__}\n")
        return 0
    if not args.command:
        parser.error("the following arguments are required: command")

    created_client: Any = _UNSET
    created_state: RuntimeState | None = None
    created_search_provider: Any = None
    cached_audit_logger: Any = _UNSET
    resolved_approval_service: Any = approval_service

    def get_client() -> Any:
        nonlocal created_client
        if client is not None:
            return client
        if created_client is _UNSET:
            created_client = _default_client()
        return created_client

    def get_audit_logger() -> AuditLogger | None:
        nonlocal cached_audit_logger
        if cached_audit_logger is _UNSET:
            cached_audit_logger = AuditLogger.from_env()
        return cached_audit_logger

    def get_state() -> RuntimeState:
        nonlocal created_state
        if created_state is None:
            created_state = RuntimeState()
        return created_state

    def get_approval_service() -> Any:
        nonlocal resolved_approval_service
        if resolved_approval_service is None:
            resolved_approval_service = RuntimeApprovalService(
                get_state(),
                audit_logger=get_audit_logger(),
            )
        return resolved_approval_service

    def get_search_provider() -> Any:
        nonlocal created_search_provider
        if search_provider is not None:
            return search_provider
        if created_search_provider is None:
            local_provider: Any = (
                archive_provider
                if archive_provider is not None
                else _ClientArchiveSearchProvider(get_client())
            )
            created_search_provider = _default_search_provider(local_provider)
        return created_search_provider

    try:
        if args.command == "search":
            active_search = get_search_provider()
            results, provider_errors = _run_search(
                active_search, args.query, limit=args.limit
            )
            if args.with_errors:
                _emit(
                    out,
                    {"results": results, "provider_errors": provider_errors},
                )
            else:
                _emit(out, results)
                if provider_errors:
                    summary = "; ".join(
                        f"{item.get('provider', 'unknown')}: {item.get('error', 'error')}"
                        for item in provider_errors
                    )
                    err_stream.write(f"warning: search provider error(s): {summary}\n")
        elif args.command == "printers":
            active_client = get_client()
            _emit(out, active_client.list_printers() if active_client else [])
        elif args.command == "status":
            active_client = get_client()
            _emit(
                out,
                active_client.get_printer_status(args.printer_id)
                if active_client
                else {"id": args.printer_id, "status": "unknown"},
            )
        elif args.command == "snapshot":
            active_client = get_client()
            if active_client and hasattr(active_client, "get_snapshot"):
                snap = dict(
                    _call_get_snapshot(
                        active_client,
                        args.printer_id,
                        include_image=bool(args.include_image),
                    )
                )
                if not args.include_image:
                    snap.pop("image_base64", None)
                _emit(out, _strip_camera_urls(snap))
            else:
                _emit(out, {"printer_id": args.printer_id, "status": "unavailable"})
        elif args.command == "slicer-presets":
            active_client = get_client()
            _emit(
                out,
                active_client.list_slicer_presets()
                if active_client and hasattr(active_client, "list_slicer_presets")
                else {"printers": [], "processes": [], "filaments": []},
            )
        elif args.command == "archives":
            if archive_provider is not None:
                _emit(
                    out,
                    archive_provider.list_archives()
                    if hasattr(archive_provider, "list_archives")
                    else [],
                )
            else:
                active_client = get_client()
                _emit(
                    out,
                    active_client.list_archives()
                    if active_client and hasattr(active_client, "list_archives")
                    else [],
                )
        elif args.command == "prepare":
            if client is not None:
                plan = prepare_print_plan_from_bambuddy(
                    client=client,
                    printer_id=args.printer_id,
                    material=args.material,
                    profile=args.profile,
                    user_id=args.user_id,
                    session_id=args.session_id,
                    archive_id=args.archive_id,
                    library_file_id=args.library_file_id,
                    audit_logger=get_audit_logger(),
                )
            elif archive_provider is not None and args.archive_id is not None:
                selected = archive_provider.select(args.archive_id, args.model_id)
                plan = prepare_print_plan(
                    selected=selected,
                    printer={
                        "id": args.printer_id,
                        "name": args.printer_id,
                        "model": "unknown",
                        "fresh": True,
                        "provenance": "cli-demo",
                    },
                    material={
                        "type": args.material,
                        "fresh": True,
                        "provenance": "cli-demo",
                    },
                    profile={
                        "name": args.profile,
                        "fresh": True,
                        "provenance": "cli-demo",
                    },
                    user_id=args.user_id,
                    session_id=args.session_id,
                )
            else:
                active_client = get_client()
                if active_client is None:
                    raise SystemExit("prepare requires a Bambuddy client")
                plan = prepare_print_plan_from_bambuddy(
                    client=active_client,
                    printer_id=args.printer_id,
                    material=args.material,
                    profile=args.profile,
                    user_id=args.user_id,
                    session_id=args.session_id,
                    archive_id=args.archive_id,
                    library_file_id=args.library_file_id,
                    audit_logger=get_audit_logger(),
                )
            _emit(out, plan)
        elif args.command == "prepare-selected":
            selected = json.loads(args.selected_json)
            plan = prepare_print_plan(
                selected=selected,
                printer={
                    "id": args.printer_id,
                    "name": args.printer_id,
                    "model": "unknown",
                    "fresh": True,
                    "provenance": "cli-demo",
                },
                material={
                    "type": args.material,
                    "fresh": True,
                    "provenance": "cli-demo",
                },
                profile={
                    "name": args.profile,
                    "fresh": True,
                    "provenance": "cli-demo",
                },
                user_id=args.user_id,
                session_id=args.session_id,
            )
            _emit(out, plan)
        elif args.command == "import-public":
            active_client = get_client()
            selected = json.loads(args.candidate_json)
            slice_options = (
                json.loads(args.slice_options_json)
                if args.slice_options_json
                else None
            )
            _emit(
                out,
                import_public_candidate(
                    selected,
                    client=active_client,
                    profile_id=args.profile_id,
                    folder_id=args.folder_id,
                    slice_options=slice_options,
                    slice_wait_seconds=args.slice_wait_seconds,
                    audit_logger=get_audit_logger(),
                ),
            )
        elif args.command == "inspect-model":
            target = str(args.target).strip()
            is_url = target.startswith(("http://", "https://")) or "://" in target
            if is_url:
                active_client = (
                    get_client()
                    if _needs_bambuddy_client_for_inspect(url=target)
                    else None
                )
                _emit(
                    out,
                    url_imports.inspect_model(
                        url=target,
                        client=active_client,
                    ),
                )
            else:
                resolved_provider = args.provider or "printables"
                active_client = (
                    get_client()
                    if _needs_bambuddy_client_for_inspect(provider=resolved_provider)
                    else None
                )
                _emit(
                    out,
                    url_imports.inspect_model(
                        provider=resolved_provider,
                        model_id=target,
                        client=active_client,
                    ),
                )
        elif args.command == "import-url":
            active_client = get_client()
            slice_options = (
                json.loads(args.slice_options_json)
                if args.slice_options_json
                else None
            )
            _emit(
                out,
                url_imports.import_model_url(
                    args.url,
                    client=active_client,
                    profile_id=args.profile_id,
                    folder_id=args.folder_id,
                    slice_options=slice_options,
                    slice_wait_seconds=args.slice_wait_seconds,
                    audit_logger=get_audit_logger(),
                ),
            )
        elif args.command == "import-status":
            active_client = get_client()
            if active_client and hasattr(active_client, "get_makerworld_status"):
                _emit(out, {"makerworld": active_client.get_makerworld_status()})
            else:
                _emit(
                    out,
                    {"makerworld": {"status": "unavailable", "can_download": False}},
                )
        elif args.command == "request-print":
            plan = json.loads(args.plan_json)
            _emit(out, get_approval_service().create_print_request(plan))
        elif args.command == "queue-request":
            _handle_queue_request(
                args.request_id,
                out,
                approval_service=get_approval_service(),
                client=get_client(),
                state_factory=get_state,
                audit_logger=get_audit_logger(),
            )
        elif args.command == "job-status":
            active_client = get_client()
            if active_client and hasattr(active_client, "get_job_status"):
                _emit(out, active_client.get_job_status(args.job_id))
            else:
                _emit(out, {"job_id": args.job_id, "status": "unknown"})
        elif args.command == "approvals":
            _handle_approvals(
                args,
                out,
                approval_service=get_approval_service(),
                get_client=get_client,
                state_factory=get_state,
                audit_logger=get_audit_logger(),
            )
        else:
            parser.error("unknown command")
        return 0
    finally:
        _close_quietly(created_search_provider)
        if created_client is not _UNSET:
            _close_quietly(created_client)
        _close_quietly(created_state)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="print-concierge")
    parser.add_argument(
        "--version",
        action="store_true",
        help="Show print-concierge version and exit.",
    )
    subparsers = parser.add_subparsers(dest="command", required=False)

    search = subparsers.add_parser("search")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("--with-errors", action="store_true")

    subparsers.add_parser("printers")

    status = subparsers.add_parser("status")
    status.add_argument("printer_id")

    snapshot = subparsers.add_parser("snapshot")
    snapshot.add_argument("printer_id")
    snapshot.add_argument("--include-image", action="store_true")

    subparsers.add_parser("slicer-presets")
    subparsers.add_parser("archives")

    prepare = subparsers.add_parser("prepare")
    prepare_source = prepare.add_mutually_exclusive_group(required=True)
    prepare_source.add_argument("--archive-id")
    prepare_source.add_argument("--library-file-id")
    prepare.add_argument("--model-id")
    prepare.add_argument("--printer-id", required=True)
    prepare.add_argument("--material", required=True)
    prepare.add_argument("--profile", required=True)
    prepare.add_argument("--user-id", default="cli-user")
    prepare.add_argument("--session-id", default="cli-session")

    prepare_selected = subparsers.add_parser("prepare-selected")
    prepare_selected.add_argument("--selected-json", required=True)
    prepare_selected.add_argument("--printer-id", required=True)
    prepare_selected.add_argument("--material", required=True)
    prepare_selected.add_argument("--profile", required=True)
    prepare_selected.add_argument("--user-id", default="cli-user")
    prepare_selected.add_argument("--session-id", default="cli-session")

    import_public = subparsers.add_parser("import-public")
    import_public.add_argument("--candidate-json", required=True)
    import_public.add_argument("--profile-id", type=int)
    import_public.add_argument("--folder-id", type=int)
    import_public.add_argument("--slice-options-json")
    import_public.add_argument("--slice-wait-seconds", type=float)

    inspect_model_parser = subparsers.add_parser("inspect-model")
    inspect_model_parser.add_argument("target")
    inspect_model_parser.add_argument(
        "--provider",
        choices=("printables", "makerworld", "thingiverse"),
        default=None,
    )

    import_url = subparsers.add_parser("import-url")
    import_url.add_argument("url")
    import_url.add_argument("--profile-id", type=int)
    import_url.add_argument("--folder-id", type=int)
    import_url.add_argument("--slice-options-json")
    import_url.add_argument("--slice-wait-seconds", type=float)

    subparsers.add_parser("import-status")

    request_print = subparsers.add_parser("request-print")
    request_print.add_argument("--plan-json", required=True)

    queue_request = subparsers.add_parser("queue-request")
    queue_request.add_argument("request_id")

    job_status = subparsers.add_parser("job-status")
    job_status.add_argument("job_id")

    approvals = subparsers.add_parser("approvals")
    approval_subparsers = approvals.add_subparsers(
        dest="approval_command", required=True
    )
    approvals_list = approval_subparsers.add_parser("list")
    approvals_list.add_argument("--status")
    approvals_list.add_argument("--limit", type=int, default=20)
    approvals_show = approval_subparsers.add_parser("show")
    approvals_show.add_argument("request_id")
    approvals_approve = approval_subparsers.add_parser("approve")
    approvals_approve.add_argument("request_id")
    approvals_approve.add_argument("--queue", action="store_true")
    approvals_reject = approval_subparsers.add_parser("reject")
    approvals_reject.add_argument("request_id")

    return parser


def _handle_approvals(
    args: argparse.Namespace,
    output: Any,
    *,
    approval_service: Any,
    get_client: Any,
    state_factory: Any,
    audit_logger: AuditLogger | None,
) -> None:
    if args.approval_command == "list":
        _emit(
            output,
            approval_service.list_print_requests(
                status=args.status, limit=args.limit
            ),
        )
    elif args.approval_command == "show":
        _emit(output, approval_service.get_print_request_status(args.request_id))
    elif args.approval_command == "approve":
        if not args.queue:
            approved = approval_service.approve_print_request(args.request_id)
            _emit(output, approved)
            return
        active_client = get_client()
        if active_client is None:
            raise SystemExit("approvals approve --queue requires a Bambuddy client")
        request = approval_service.get_print_request_status(args.request_id)
        if request["status"] == "pending_user_approval":
            approval_service.approve_print_request(args.request_id)
        _handle_queue_request(
            args.request_id,
            output,
            approval_service=approval_service,
            client=active_client,
            state_factory=state_factory,
            audit_logger=audit_logger,
        )
    elif args.approval_command == "reject":
        _emit(output, approval_service.reject_print_request(args.request_id))
    else:
        raise SystemExit("unknown approvals command")


def _handle_queue_request(
    request_id: str,
    output: Any,
    *,
    approval_service: Any,
    client: Any,
    state_factory: Any,
    audit_logger: AuditLogger | None,
) -> None:
    if client is None:
        raise SystemExit("queue-request requires a Bambuddy client")
    state = getattr(approval_service, "state", None)
    if state is None:
        state = state_factory()
    queued = RuntimeQueueGateway(
        state,
        client,
        policy_engine=PolicyEngine(PolicyConfig.from_env()),
        audit_logger=audit_logger,
    ).queue_print_request(request_id)
    _emit(
        output,
        approval_service.get_print_request_status(request_id) | {"queue_result": queued},
    )


def _run_search(
    provider: Any, query: str, *, limit: int | None
) -> tuple[list[Any], list[dict[str, str]]]:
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
        results = list(report.results)
        if limit is not None:
            results = results[:limit]
        provider_errors = [dict(item) for item in report.provider_errors]
        return results, provider_errors

    if limit is None:
        results = list(provider.search(query))
    else:
        try:
            results = list(provider.search(query, limit=limit))
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise
            results = list(provider.search(query))
        results = results[:limit]
    return results, []


def _default_client() -> Any:
    if os.environ.get("PRINT_CONCIERGE_BAMBUDDY_BACKEND", "").strip().lower() == "sandbox":
        return SandboxBambuddyClient()
    try:
        return BambuddyClient()
    except BambuddyError:
        return None


def _default_search_provider(archive_provider: Any) -> CompositeSearchProvider:
    providers: list[Any] = []
    if archive_provider is not None and hasattr(archive_provider, "search"):
        providers.append(archive_provider)
    providers.extend(configured_external_providers())
    public_provider = default_public_search_provider()
    if public_provider is not None:
        providers.append(public_provider)
    return CompositeSearchProvider(providers)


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


def _emit(output: Any, payload: Any) -> None:
    output.write(
        json.dumps(to_jsonable(payload), ensure_ascii=False, sort_keys=True) + "\n"
    )


def _close_quietly(resource: Any) -> None:
    if resource is None:
        return
    closer = getattr(resource, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass
