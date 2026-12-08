from __future__ import annotations

import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Tuple

from print_concierge.audit import AuditLogger
from print_concierge.guardrails import (
    evaluate_hardware_guardrails,
    extract_printer_hardware,
)
from print_concierge.models import (
    AuditEvent,
    ModelSearchResult as CanonicalModelSearchResult,
    PrintPlan,
    PrinterInfo,
    PrintPlanStatus,
    RiskFlag,
)
from print_concierge.search.base import ModelSearchResult


_UNSLICED_FILE_TYPES = frozenset({"stl", "step", "stp", "obj", "amf", "3mf"})
_UNSLICED_FILENAME_SUFFIXES = (".stl", ".step", ".stp", ".obj", ".amf")


def prepare_print_plan(
    *,
    selected: ModelSearchResult | Mapping[str, Any],
    printer: Mapping[str, Any],
    material: Mapping[str, Any],
    profile: Mapping[str, Any],
    user_id: str,
    session_id: str,
    file_bytes: bytes | None = None,
    file_path: str | Path | None = None,
    approval_service: Any = None,
    print_client: Any = None,
) -> PrintPlan:
    del approval_service, print_client
    result = _coerce_result(selected)
    _validate_required("printer", printer, ("id", "name", "model"))
    _validate_required("material", material, ("type",))
    _validate_required("profile", profile, ("name",))
    _validate_fresh("printer", printer)
    _validate_fresh("material", material)
    _validate_fresh("profile", profile)

    file_hash = _resolve_file_hash(result, file_bytes=file_bytes, file_path=file_path)
    job_id = _stable_job_id(
        selected=result,
        printer=printer,
        material=material,
        profile=profile,
        user_id=user_id,
        session_id=session_id,
        file_hash=file_hash,
    )

    estimated_minutes = _extract_estimated_minutes(result.metadata)
    estimated_grams = _extract_estimated_grams(result.metadata)
    trusted_meta = _trusted_model_metadata(result.metadata)
    resolved_archive_id = result.archive_id or trusted_meta.get("archive_id")
    resolved_file_name = result.file_name or trusted_meta.get("file_name")

    model_metadata: dict[str, Any] = {
        **trusted_meta,
        "archive_id": resolved_archive_id,
        "description": result.description,
        "file_name": resolved_file_name,
        "profile": result.profile,
        "provider_result_id": result.result_id,
        "source": result.source,
        "warnings": result.warnings,
    }
    if estimated_minutes is not None:
        model_metadata["estimated_minutes"] = estimated_minutes
    if estimated_grams is not None:
        model_metadata["estimated_grams"] = estimated_grams

    canonical_model = CanonicalModelSearchResult(
        source=result.provider,
        model_id=result.model_id or result.result_id,
        title=result.title,
        file_hash=file_hash,
        url=result.source,
        license=result.license,
        metadata=_freeze(model_metadata),
    )
    printer_capabilities = dict(printer.get("capabilities") or {})
    for hw_key in (
        "ams_trays",
        "loaded_materials",
        "loaded_filaments",
        "nozzle_diameter_mm",
        "nozzle_diameter",
        "build_volume_mm",
        "is_open_frame",
    ):
        if hw_key not in printer_capabilities and printer.get(hw_key) is not None:
            printer_capabilities[hw_key] = printer[hw_key]

    printer_info = PrinterInfo(
        printer_id=str(printer["id"]),
        display_name=str(printer["name"]),
        model=str(printer["model"]),
        current_status=str(printer["status"]) if printer.get("status") else None,
        capabilities=_freeze(printer_capabilities),
    )

    material_profile = f"{material['type']} / {profile['name']}"
    slicer_settings_dict = {
        "material": dict(material),
        "profile": dict(profile),
        "session_id": str(session_id),
    }

    guardrail_plan_payload: dict[str, Any] = {
        "printer": printer_info.to_dict(),
        "model": canonical_model.to_dict(),
        "material_profile": material_profile,
        "slicer_settings": slicer_settings_dict,
    }
    hw_reasons, hw_flags, _ = evaluate_hardware_guardrails(guardrail_plan_payload)
    combined_risk_flags = _merge_risk_flags(_risk_flags(result), hw_flags, hw_reasons)

    return PrintPlan(
        job_id=job_id,
        user_id=str(user_id),
        file_hash=file_hash,
        printer=printer_info,
        model=canonical_model,
        material_profile=material_profile,
        risk_flags=combined_risk_flags,
        slicer_settings=_freeze(slicer_settings_dict),
        estimated_grams=estimated_grams,
        estimated_minutes=estimated_minutes,
        transient_metadata=_freeze(
            {
                "queues_disabled": True,
                "confirmation_generated": False,
            }
        ),
        status=PrintPlanStatus.CONFIRMATION_REQUIRED,
    )


def prepare_print_plan_from_bambuddy(
    *,
    client: Any,
    printer_id: str,
    material: str,
    profile: str,
    user_id: str,
    session_id: str,
    archive_id: str | None = None,
    library_file_id: str | None = None,
    audit_logger: AuditLogger | None = None,
) -> PrintPlan:
    if client is None:
        raise TypeError("Bambuddy client is required to prepare a verified print plan.")

    has_archive = archive_id is not None and str(archive_id).strip() != ""
    has_library = library_file_id is not None and str(library_file_id).strip() != ""
    if has_archive == has_library:
        raise ValueError("Specify strictly one of archive_id or library_file_id.")

    printer_raw = _fetch_printer(client, str(printer_id))
    status_raw = (
        dict(client.get_printer_status(str(printer_id)))
        if hasattr(client, "get_printer_status")
        else {}
    )
    resolved_printer_id = str(
        printer_raw.get("printer_id") or printer_raw.get("id") or printer_id
    )
    extracted_hw = extract_printer_hardware(printer_raw, status_raw)
    capabilities = dict(printer_raw.get("capabilities") or {})
    for hw_key, hw_val in extracted_hw.items():
        if hw_val is not None and hw_val != []:
            capabilities[hw_key] = hw_val
        elif hw_key not in capabilities:
            capabilities[hw_key] = hw_val

    printer_dict: dict[str, Any] = {
        "id": resolved_printer_id,
        "name": str(
            printer_raw.get("name")
            or printer_raw.get("display_name")
            or resolved_printer_id
        ),
        "model": str(printer_raw.get("model") or "unknown"),
        "status": str(
            status_raw.get("status") or printer_raw.get("status") or "unknown"
        ),
        "capabilities": capabilities,
        "fresh": True,
        "provenance": "bambuddy",
    }

    if has_archive:
        resolved_archive_id = str(archive_id)
        item = _fetch_archive(client, resolved_archive_id)
        selected = _bambuddy_item_to_result(
            item,
            archive_id=resolved_archive_id,
            library_file_id=None,
        )
    else:
        resolved_library_id = str(library_file_id)
        if not hasattr(client, "get_library_file"):
            raise TypeError("Bambuddy client must expose get_library_file.")
        item = dict(client.get_library_file(resolved_library_id))
        selected = _bambuddy_item_to_result(
            item,
            archive_id=None,
            library_file_id=resolved_library_id,
        )

    plan = prepare_print_plan(
        selected=selected,
        printer=printer_dict,
        material={"type": str(material), "fresh": True, "provenance": "bambuddy"},
        profile={"name": str(profile), "fresh": True, "provenance": "bambuddy"},
        user_id=user_id,
        session_id=session_id,
    )

    if audit_logger is not None:
        audit_logger.record(
            AuditEvent(
                event_type="print_plan.prepared",
                actor_id=str(user_id),
                job_id=plan.job_id,
                details={
                    "plan_hash": plan.plan_hash,
                    "printer_id": plan.printer.printer_id,
                    "file_hash": plan.file_hash,
                    "material_profile": plan.material_profile,
                    "archive_id": str(archive_id) if has_archive else None,
                    "library_file_id": str(library_file_id) if has_library else None,
                    "estimated_minutes": plan.estimated_minutes,
                    "estimated_grams": plan.estimated_grams,
                },
            )
        )
    return plan


def _fetch_printer(client: Any, printer_id: str) -> dict[str, Any]:
    last_exc: Exception | None = None
    if hasattr(client, "get_printer"):
        try:
            printer = client.get_printer(printer_id)
            if isinstance(printer, Mapping):
                return dict(printer)
        except Exception as exc:
            last_exc = exc
            if not hasattr(client, "list_printers"):
                raise

    if hasattr(client, "list_printers"):
        for candidate in client.list_printers() or ():
            if not isinstance(candidate, Mapping):
                continue
            if printer_id in {
                str(candidate.get("id")),
                str(candidate.get("printer_id")),
            }:
                return dict(candidate)

    if last_exc is not None:
        raise last_exc
    raise LookupError(f"Bambuddy printer not found: {printer_id}")


def _fetch_archive(client: Any, archive_id: str) -> dict[str, Any]:
    last_exc: Exception | None = None
    if hasattr(client, "get_archive"):
        try:
            archive = client.get_archive(archive_id)
            if isinstance(archive, Mapping):
                return dict(archive)
        except Exception as exc:
            last_exc = exc
            if not hasattr(client, "list_archives"):
                raise

    if hasattr(client, "list_archives"):
        for candidate in client.list_archives() or ():
            if not isinstance(candidate, Mapping):
                continue
            if archive_id in {
                str(candidate.get("archive_id")),
                str(candidate.get("archiveId")),
                str(candidate.get("id")),
            }:
                return dict(candidate)

    if last_exc is not None:
        raise last_exc
    raise LookupError(f"Bambuddy archive not found: {archive_id}")


def _bambuddy_item_to_result(
    item: Mapping[str, Any],
    *,
    archive_id: str | None,
    library_file_id: str | None,
) -> ModelSearchResult:
    file_hash = _first_text(item, "file_hash", "content_hash", "sha256", "hash")
    if not file_hash:
        raise ValueError("Bambuddy item is missing a verified file_hash.")

    file_name = _first_text(item, "file_name", "filename", "name")
    file_type = _first_text(item, "file_type")
    _reject_unsliced_geometry(file_name=file_name, file_type=file_type)

    nested_meta = (
        dict(item.get("metadata"))
        if isinstance(item.get("metadata"), Mapping)
        else {}
    )
    title = (
        _first_text(item, "title", "print_name", "name", "file_name", "filename")
        or (f"Archive {archive_id}" if archive_id else f"Library file {library_file_id}")
    )
    description = _first_text(item, "description", "summary", "notes") or ""
    license_name = _first_text(item, "license", "license_name") or _first_text(
        nested_meta, "license", "license_name"
    )
    profile_text = _first_text(item, "profile", "print_profile", "profile_name")
    source_url = (
        _first_text(item, "source", "source_url", "url", "origin")
        or _first_text(nested_meta, "source_url", "makerworld_url", "url")
        or (
            f"bambuddy://archives/{archive_id}"
            if archive_id is not None
            else f"bambuddy://library/files/{library_file_id}"
        )
    )
    model_id = _first_text(item, "model_id", "modelId")

    metadata: dict[str, Any] = {
        "verified": True,
        "raw": dict(item),
    }
    if archive_id is not None:
        metadata["archive_id"] = archive_id
        metadata["source_type"] = _first_text(item, "source_type") or "archive"
    if library_file_id is not None:
        metadata["library_file_id"] = library_file_id
        metadata["source_type"] = _first_text(item, "source_type") or "library"
    if file_type:
        metadata["file_type"] = file_type
    if file_name:
        metadata["file_name"] = file_name
    if item.get("file_size") is not None:
        metadata["file_size"] = item["file_size"]
    if item.get("folder_id") is not None:
        metadata["folder_id"] = str(item["folder_id"])

    estimated_minutes = _extract_estimated_minutes({"raw": item, **nested_meta})
    estimated_grams = _extract_estimated_grams({"raw": item, **nested_meta})
    if estimated_minutes is not None:
        metadata["estimated_minutes"] = estimated_minutes
    if estimated_grams is not None:
        metadata["estimated_grams"] = estimated_grams

    provider = "bambuddy_archive" if archive_id is not None else "bambuddy_library"
    result_id = (
        f"archive:{archive_id}"
        if archive_id is not None
        else f"library:{library_file_id}"
    )

    return ModelSearchResult(
        provider=provider,
        result_id=result_id,
        title=title,
        description=description,
        license=license_name,
        profile=profile_text,
        source=source_url,
        archive_id=archive_id,
        model_id=model_id,
        file_name=file_name,
        file_hash=file_hash,
        warnings=(),
        metadata=metadata,
    )


def _reject_unsliced_geometry(
    *, file_name: str | None, file_type: str | None
) -> None:
    normalized_type = (file_type or "").strip().lower()
    normalized_name = (file_name or "").strip().lower()

    if normalized_type in _UNSLICED_FILE_TYPES:
        raise ValueError(
            f"Unsliced geometry file (file_type={normalized_type!r}) must be sliced "
            "before preparing a print plan."
        )
    if normalized_name.endswith(_UNSLICED_FILENAME_SUFFIXES):
        raise ValueError(
            f"Unsliced geometry file ({file_name!r}) must be sliced before preparing "
            "a print plan."
        )
    if (
        normalized_name.endswith(".3mf")
        and not normalized_name.endswith(".gcode.3mf")
        and normalized_type == "3mf"
    ):
        raise ValueError(
            f"Unsliced 3MF file ({file_name!r}) must be sliced before preparing "
            "a print plan."
        )


def _coerce_result(selected: ModelSearchResult | Mapping[str, Any]) -> ModelSearchResult:
    if isinstance(selected, ModelSearchResult):
        return selected
    return ModelSearchResult(**dict(selected))


def _validate_required(name: str, data: Mapping[str, Any], keys: tuple[str, ...]) -> None:
    for key in keys:
        if not data.get(key):
            raise ValueError(f"{name}.{key} is required")


def _validate_fresh(name: str, data: Mapping[str, Any]) -> None:
    if data.get("stale") is True:
        raise ValueError(f"{name} data is stale")
    if data.get("fresh") is not True:
        raise ValueError(f"{name}.fresh must be true for preparation")
    if not data.get("provenance"):
        raise ValueError(f"{name}.provenance is required")


def _trusted_model_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    allowed_keys = (
        "archive_id",
        "bounding_box_mm",
        "dimensions_mm",
        "estimated_grams",
        "estimated_minutes",
        "file_name",
        "file_size",
        "file_type",
        "folder_id",
        "library_file_id",
        "makerworld_model_id",
        "makerworld_profile_id",
        "nozzle_diameter",
        "nozzle_diameter_mm",
        "printer_model",
        "source_type",
        "target_printer",
        "verified",
        "was_existing",
    )
    raw = metadata.get("raw") if isinstance(metadata.get("raw"), Mapping) else {}
    raw_meta = raw.get("metadata") if isinstance(raw.get("metadata"), Mapping) else {}
    extracted: dict[str, Any] = {}
    for key in allowed_keys:
        if key in metadata and metadata[key] is not None:
            extracted[key] = metadata[key]
        elif key in raw and raw[key] is not None:
            extracted[key] = raw[key]
        elif key in raw_meta and raw_meta[key] is not None:
            extracted[key] = raw_meta[key]
    if "file_name" not in extracted and raw.get("filename"):
        extracted["file_name"] = raw["filename"]
    return extracted


def _extract_estimated_minutes(metadata: Mapping[str, Any]) -> int | None:
    sources: list[Mapping[str, Any]] = [metadata]
    raw = metadata.get("raw")
    if isinstance(raw, Mapping):
        sources.append(raw)
        nested = raw.get("metadata")
        if isinstance(nested, Mapping):
            sources.append(nested)

    for source in sources:
        for key in ("estimated_minutes", "duration_minutes", "print_time_minutes"):
            num = _as_float(source.get(key))
            if num is not None and num >= 0:
                return int(round(num))
        seconds = _as_float(source.get("print_time_seconds"))
        if seconds is not None and seconds >= 0:
            return int(round(seconds / 60.0))
    return None


def _extract_estimated_grams(metadata: Mapping[str, Any]) -> float | None:
    sources: list[Mapping[str, Any]] = [metadata]
    raw = metadata.get("raw")
    if isinstance(raw, Mapping):
        sources.append(raw)
        nested = raw.get("metadata")
        if isinstance(nested, Mapping):
            sources.append(nested)

    for source in sources:
        for key in ("estimated_grams", "filament_used_grams", "filament_grams"):
            num = _as_float(source.get(key))
            if num is not None and num >= 0:
                return float(num)
    return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _first_text(mapping: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if value is not None and str(value).strip() != "":
            return str(value)
    return None


def _resolve_file_hash(
    selected: ModelSearchResult,
    *,
    file_bytes: bytes | None,
    file_path: str | Path | None,
) -> str:
    if file_bytes is not None:
        return hashlib.sha256(file_bytes).hexdigest()
    if file_path is not None:
        return hashlib.sha256(Path(file_path).read_bytes()).hexdigest()
    if selected.file_hash:
        return str(selected.file_hash)
    raise ValueError(
        "file hash is required from file bytes, file path, source, or archive data"
    )


def _risk_flags(selected: ModelSearchResult) -> Tuple[RiskFlag, ...]:
    labels = list(selected.warnings)
    if selected.provider == "local_archive" and not selected.model_id:
        labels.append("manual_archive_selection")
    if not selected.license:
        labels.append("license_unverified")
    return tuple(
        RiskFlag(
            label=label,
            severity="warning",
            detail="Generated during print plan preparation.",
        )
        for label in dict.fromkeys(labels)
    )


def _merge_risk_flags(
    existing: Tuple[RiskFlag, ...],
    hw_flags: list[str],
    hw_reasons: list[str],
) -> Tuple[RiskFlag, ...]:
    merged: list[RiskFlag] = list(existing)
    seen = {flag.label for flag in existing}
    for idx, label in enumerate(hw_flags):
        if label in seen:
            continue
        seen.add(label)
        detail = (
            hw_reasons[idx]
            if idx < len(hw_reasons)
            else "Generated by hardware guardrail check."
        )
        merged.append(RiskFlag(label=label, severity="warning", detail=detail))
    return tuple(merged)


def _stable_job_id(
    *,
    selected: ModelSearchResult,
    printer: Mapping[str, Any],
    material: Mapping[str, Any],
    profile: Mapping[str, Any],
    user_id: str,
    session_id: str,
    file_hash: str,
) -> str:
    digest = hashlib.sha256(
        "|".join(
            [
                selected.provider,
                selected.result_id,
                str(printer["id"]),
                str(material["type"]),
                str(profile["name"]),
                file_hash,
                str(user_id),
                str(session_id),
            ]
        ).encode("utf-8")
    ).hexdigest()[:16]
    return f"plan-{digest}"


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze(item) for item in value)
    return value
