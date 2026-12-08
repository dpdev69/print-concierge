from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from print_concierge.http import PooledHttpClient
from print_concierge.public_imports import (
    UnsupportedPublicImportError,
    import_public_candidate,
)
from print_concierge.search.base import ModelSearchResult
from print_concierge.search.printables import PrintablesGraphQLProvider

__all__ = [
    "parse_model_url",
    "inspect_model",
    "import_model_url",
]

_QUEUEABLE_FILE_SUFFIXES = (".gcode.3mf", ".gcode")
_SLICING_REQUIRED_SUFFIXES = (".3mf", ".stl", ".step", ".stp", ".obj", ".amf")

_MAKERWORLD_MODEL_RE = re.compile(r"/models/(\d+)", flags=re.IGNORECASE)
_MAKERWORLD_FRAGMENT_PROFILE_RE = re.compile(r"profileId-(\d+)", flags=re.IGNORECASE)
_PRINTABLES_MODEL_RE = re.compile(r"/model/(\d+)", flags=re.IGNORECASE)
_THINGIVERSE_THING_RE = re.compile(r"/thing:(\d+)", flags=re.IGNORECASE)


def parse_model_url(url: str) -> dict[str, Any]:
    """Parse and validate a trusted MakerWorld, Printables, or Thingiverse HTTPS URL."""

    cleaned = str(url or "").strip()
    parsed = urlsplit(cleaned)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme != "https" or not host:
        raise UnsupportedPublicImportError(
            "Model URL must use https:// with a valid hostname."
        )

    if _matches_domain(host, "makerworld.com"):
        match = _MAKERWORLD_MODEL_RE.search(parsed.path)
        if not match:
            raise UnsupportedPublicImportError(
                "MakerWorld URL must include a numeric /models/<id> path."
            )
        model_id = match.group(1)
        profile_id = _extract_makerworld_profile_id(parsed.fragment, parsed.query)
        return {
            "provider": "makerworld",
            "url": cleaned,
            "canonical_url": f"https://makerworld.com/en/models/{model_id}",
            "model_id": str(model_id),
            "profile_id": int(profile_id) if profile_id is not None else None,
            "is_direct_file": False,
            "file_name": None,
            "needs_slicing": False,
        }

    if _matches_domain(host, "printables.com"):
        direct = _direct_file_info(parsed.path)
        if direct is not None:
            file_name, needs_slicing = direct
            return {
                "provider": "printables",
                "url": cleaned,
                "canonical_url": cleaned,
                "model_id": None,
                "profile_id": None,
                "is_direct_file": True,
                "file_name": file_name,
                "needs_slicing": needs_slicing,
            }
        match = _PRINTABLES_MODEL_RE.search(parsed.path)
        if not match:
            raise UnsupportedPublicImportError(
                "Printables URL must be a /model/<id> page or a direct model file URL."
            )
        model_id = match.group(1)
        return {
            "provider": "printables",
            "url": cleaned,
            "canonical_url": f"https://www.printables.com/model/{model_id}",
            "model_id": str(model_id),
            "profile_id": None,
            "is_direct_file": False,
            "file_name": None,
            "needs_slicing": False,
        }

    if _matches_domain(host, "thingiverse.com"):
        direct = _direct_file_info(parsed.path)
        if direct is not None:
            file_name, needs_slicing = direct
            return {
                "provider": "thingiverse",
                "url": cleaned,
                "canonical_url": cleaned,
                "model_id": None,
                "profile_id": None,
                "is_direct_file": True,
                "file_name": file_name,
                "needs_slicing": needs_slicing,
            }
        match = _THINGIVERSE_THING_RE.search(parsed.path)
        if not match:
            raise UnsupportedPublicImportError(
                "Thingiverse URL must be a /thing:<id> page or a direct model file URL."
            )
        model_id = match.group(1)
        return {
            "provider": "thingiverse",
            "url": cleaned,
            "canonical_url": f"https://www.thingiverse.com/thing:{model_id}",
            "model_id": str(model_id),
            "profile_id": None,
            "is_direct_file": False,
            "file_name": None,
            "needs_slicing": False,
        }

    raise UnsupportedPublicImportError(
        f"Unsupported model URL domain: {host}. Only MakerWorld, Printables, and Thingiverse URLs are supported."
    )


def inspect_model(
    *,
    url: str | None = None,
    provider: str | None = None,
    model_id: str | None = None,
    client: Any = None,
    printables_provider: Any = None,
) -> dict[str, Any]:
    """Inspect a public model page or direct file URL before importing."""

    has_url = url is not None and str(url).strip() != ""
    if has_url:
        parsed = parse_model_url(str(url))
        resolved_provider = str(parsed["provider"])
        resolved_model_id = parsed["model_id"]
        resolved_profile_id = parsed["profile_id"]
        canonical_url = str(parsed["canonical_url"])
        raw_url = str(parsed["url"])
        is_direct_file = bool(parsed["is_direct_file"])
        file_name = parsed["file_name"]
        needs_slicing = bool(parsed["needs_slicing"])
    else:
        resolved_provider = str(provider or "").strip().casefold()
        resolved_model_id = (
            str(model_id).strip()
            if model_id is not None and str(model_id).strip() != ""
            else None
        )
        if not resolved_provider or not resolved_model_id:
            raise ValueError("Either url or (provider and model_id) is required")
        if resolved_provider == "printables":
            canonical_url = f"https://www.printables.com/model/{resolved_model_id}"
        elif resolved_provider == "makerworld":
            canonical_url = f"https://makerworld.com/en/models/{resolved_model_id}"
        elif resolved_provider == "thingiverse":
            canonical_url = f"https://www.thingiverse.com/thing:{resolved_model_id}"
        else:
            raise UnsupportedPublicImportError(
                f"Unsupported model provider: {provider}. Only makerworld, printables, and thingiverse are supported."
            )
        raw_url = canonical_url
        resolved_profile_id = None
        is_direct_file = False
        file_name = None
        needs_slicing = False

    if is_direct_file:
        return {
            "provider": resolved_provider,
            "url": raw_url,
            "is_direct_file": True,
            "file_name": file_name,
            "needs_slicing": needs_slicing,
            "importable_via": "direct_file_url",
            "warnings": ["requires_slice_options"] if needs_slicing else [],
        }

    if resolved_provider == "printables":
        if not resolved_model_id:
            raise ValueError("Printables inspection requires model_id")
        owns_provider = printables_provider is None
        active_provider = (
            printables_provider
            if printables_provider is not None
            else PrintablesGraphQLProvider()
        )
        try:
            details = dict(active_provider.fetch_model_files(resolved_model_id))
        finally:
            if owns_provider and hasattr(active_provider, "close"):
                active_provider.close()

        resolved_id = str(details.get("id") or resolved_model_id).strip()
        slug = str(details.get("slug") or "").strip() or None
        model_url = str(details.get("url") or "").strip() or (
            f"https://www.printables.com/model/{resolved_id}-{slug}"
            if slug
            else f"https://www.printables.com/model/{resolved_id}"
        )
        license_value = _normalize_license(details.get("license"))
        stls = [
            dict(item)
            for item in (details.get("stls") or ())
            if isinstance(item, Mapping)
        ]
        gcodes = [
            dict(item)
            for item in (details.get("gcodes") or ())
            if isinstance(item, Mapping)
        ]

        warnings: list[str] = []
        for gcode in gcodes:
            for item_warning in gcode.get("warnings") or ():
                text = str(item_warning).strip()
                if text and text not in warnings:
                    warnings.append(text)
            printer = gcode.get("printer")
            printer_name = (
                str(printer.get("name") or "").strip()
                if isinstance(printer, Mapping)
                else str(printer or "").strip()
            )
            if (
                printer_name
                and "bambu" not in printer_name.casefold()
                and "non_bambu_gcode_printer" not in warnings
            ):
                warnings.append("non_bambu_gcode_printer")
        if not license_value and "missing_license" not in warnings:
            warnings.append("missing_license")

        return {
            "provider": "printables",
            "model_id": resolved_id,
            "name": details.get("name"),
            "slug": slug,
            "url": model_url,
            "license": license_value,
            "stls": stls,
            "gcodes": gcodes,
            "stl_count": len(stls),
            "gcode_count": len(gcodes),
            "is_direct_file": False,
            "importable_via": "direct_file_url",
            "warnings": warnings,
        }

    if resolved_provider == "makerworld":
        if not resolved_model_id:
            raise ValueError("MakerWorld inspection requires model_id")
        makerworld_status: dict[str, Any] | None = None
        if client is not None and hasattr(client, "get_makerworld_status"):
            raw_status = client.get_makerworld_status()
            if isinstance(raw_status, Mapping):
                makerworld_status = dict(raw_status)
        warnings = []
        if (
            isinstance(makerworld_status, Mapping)
            and makerworld_status.get("can_download") is False
        ):
            warnings.append("makerworld_download_unavailable")
        return {
            "provider": "makerworld",
            "model_id": str(resolved_model_id),
            "profile_id": resolved_profile_id,
            "url": canonical_url,
            "is_direct_file": False,
            "importable_via": "bambuddy_makerworld",
            "makerworld_status": makerworld_status,
            "warnings": warnings,
        }

    if resolved_provider == "thingiverse":
        if not resolved_model_id:
            raise ValueError("Thingiverse inspection requires model_id")
        return {
            "provider": "thingiverse",
            "model_id": str(resolved_model_id),
            "url": canonical_url,
            "is_direct_file": False,
            "importable_via": "direct_file_url",
            "warnings": ["page_discovery_only"],
        }

    raise UnsupportedPublicImportError(
        f"Unsupported model provider: {resolved_provider}"
    )


def import_model_url(
    url: str,
    *,
    client: Any,
    profile_id: int | str | None = None,
    folder_id: int | str | None = None,
    slice_options: Mapping[str, Any] | None = None,
    slice_wait_seconds: float | None = None,
    downloader: Any = None,
    audit_logger: Any = None,
    http_client: PooledHttpClient | None = None,
) -> ModelSearchResult:
    """Import a trusted MakerWorld URL or Printables/Thingiverse direct file URL into Bambuddy."""

    parsed = parse_model_url(url)
    resolved_url = str(parsed["url"])
    provider = str(parsed["provider"])
    model_id = parsed["model_id"]
    parsed_profile_id = parsed["profile_id"]
    is_direct_file = bool(parsed["is_direct_file"])
    file_name = parsed["file_name"]

    if provider == "makerworld":
        candidate = ModelSearchResult(
            provider="makerworld",
            result_id=f"makerworld:{model_id}",
            title=f"MakerWorld model {model_id}",
            source=resolved_url,
            model_id=str(model_id),
            metadata={
                "makerworld_model_id": str(model_id),
                "makerworld_profile_id": parsed_profile_id,
            },
        )
        return import_public_candidate(
            candidate,
            client=client,
            profile_id=profile_id if profile_id is not None else parsed_profile_id,
            folder_id=folder_id,
            audit_logger=audit_logger,
        )

    if provider in {"printables", "thingiverse"}:
        if not is_direct_file:
            raise UnsupportedPublicImportError(
                f"{provider.title()} model page URLs cannot be downloaded directly; "
                "run inspect_model to view files and pass a trusted direct file URL."
            )
        safe_name = str(file_name)
        candidate = ModelSearchResult(
            provider=provider,
            result_id=f"{provider}:{safe_name}",
            title=safe_name,
            source=resolved_url,
            file_name=safe_name,
            metadata={
                "download_url": resolved_url,
                "origin_site": provider,
            },
        )
        return import_public_candidate(
            candidate,
            client=client,
            folder_id=folder_id,
            downloader=downloader,
            slice_options=slice_options,
            slice_wait_seconds=slice_wait_seconds,
            http_client=http_client,
            audit_logger=audit_logger,
        )

    raise UnsupportedPublicImportError(
        f"Unsupported model URL provider: {provider}"
    )


def _matches_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _extract_makerworld_profile_id(fragment: str, query: str) -> int | None:
    if fragment:
        match = _MAKERWORLD_FRAGMENT_PROFILE_RE.search(fragment)
        if match:
            return int(match.group(1))
    if query:
        for key, values in parse_qs(query, keep_blank_values=False).items():
            if key.casefold() == "profileid":
                for value in values:
                    cleaned = value.strip()
                    if cleaned.isdigit():
                        return int(cleaned)
    return None


def _direct_file_info(path: str) -> tuple[str, bool] | None:
    unquoted = unquote(str(path or "")).replace("\x00", "")
    if not unquoted or unquoted.endswith("/"):
        return None
    raw_name = PurePosixPath(unquoted).name
    if not raw_name:
        return None
    safe_name = _safe_filename(raw_name)
    lowered = safe_name.casefold()
    if lowered.endswith(_QUEUEABLE_FILE_SUFFIXES):
        return safe_name, False
    if lowered.endswith(_SLICING_REQUIRED_SUFFIXES):
        return safe_name, True
    return None


def _safe_filename(filename: str) -> str:
    cleaned = PurePosixPath(str(filename).replace("\x00", "")).name
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned or "public-model.gcode.3mf"


def _normalize_license(raw_license: Any) -> str | None:
    if isinstance(raw_license, Mapping):
        value = raw_license.get("abbreviation") or raw_license.get("name")
        return str(value).strip() or None if value else None
    if raw_license:
        return str(raw_license).strip() or None
    return None
