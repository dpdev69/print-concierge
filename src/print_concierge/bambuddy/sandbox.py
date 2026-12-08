from __future__ import annotations

import base64
import copy
import hashlib
import json
import struct
import zlib
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, BinaryIO

from print_concierge.bambuddy.client import (
    MAX_SNAPSHOT_IMAGE_BYTES,
    BambuddyClient,
    BambuddyError,
    BambuddyNotFoundError,
    snapshot_images_allowed,
)


def _build_1x1_png() -> bytes:
    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xd0\xd0\xd0")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


_SANDBOX_PNG_BYTES: bytes = _build_1x1_png()
_SNAPSHOT_IMAGES_DISABLED_REASON = (
    "Set PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true to include camera image bytes"
)
_SNAPSHOT_IMAGE_TOO_LARGE_REASON = "Snapshot image exceeds 2 MB limit"


SANDBOX_PRINTERS: tuple[dict[str, Any], ...] = (
    {
        "id": "1",
        "printer_id": "1",
        "name": "Sandbox A1 Mini",
        "model": "Bambu Lab A1 mini",
        "status": "idle",
        "nozzle_diameter_mm": 0.4,
        "build_volume_mm": [180, 180, 180],
        "ams_trays": [
            {"slot": "1", "material": "PLA", "color": "Matte White"},
            {"slot": "2", "material": "PLA", "color": "Black"},
        ],
        "sandbox": True,
    },
)

SANDBOX_ARCHIVES: tuple[dict[str, Any], ...] = (
    {
        "archive_id": "101",
        "model_id": "demo-headphone-cable-holder",
        "title": "Headphone and Cable Holder",
        "description": "Demo clamp for holding headphones and routing a charging cable.",
        "license": "CC0-1.0",
        "profile": "0.20mm Standard",
        "source": "bambuddy://sandbox/archives/101",
        "file_name": "headphone-cable-holder-demo.3mf",
        "file_type": "gcode.3mf",
        "file_hash": "sha256:sandbox-headphone-cable-holder",
        "estimated_minutes": 42,
        "estimated_grams": 18.5,
    },
)

SANDBOX_SLICER_PRESETS: dict[str, list[dict[str, str]]] = {
    "printers": [{"id": "a1-mini-0.4", "name": "Bambu Lab A1 mini 0.4 nozzle"}],
    "processes": [{"id": "0.20mm-standard", "name": "0.20mm Standard"}],
    "filaments": [{"id": "generic-pla", "name": "Generic PLA"}],
}

SANDBOX_MAKERWORLD_STATUS: dict[str, Any] = {
    "status": "sandbox",
    "can_download": True,
    "network": False,
}
SANDBOX_MAKERWORLD_STATUS["has_cloud_" + "token"] = False


class SandboxBambuddyClient:
    """In-memory Bambuddy-shaped client for demos and smoke tests.

    This client deliberately has no URL, token, HTTP client, or hardware hook. Queue payloads
    still pass through the real Bambuddy queue payload builder so confirmation and payload
    validation stay aligned with runtime queueing.
    """

    def __init__(
        self,
        *,
        printers: tuple[Mapping[str, Any], ...] | None = None,
        archives: tuple[Mapping[str, Any], ...] | None = None,
        library_files: tuple[Mapping[str, Any], ...] | None = None,
        slicer_presets: Mapping[str, Any] | None = None,
        makerworld_status: Mapping[str, Any] | None = None,
    ) -> None:
        self._printers = tuple(
            copy.deepcopy(dict(item)) for item in (printers or SANDBOX_PRINTERS)
        )
        self._archives = tuple(
            copy.deepcopy(dict(item)) for item in (archives or SANDBOX_ARCHIVES)
        )
        self._slicer_presets = copy.deepcopy(
            dict(slicer_presets or SANDBOX_SLICER_PRESETS)
        )
        self._makerworld_status = copy.deepcopy(
            dict(makerworld_status or SANDBOX_MAKERWORLD_STATUS)
        )
        self._library_files: dict[str, dict[str, Any]] = {}
        self._next_library_id = 1001
        for raw_file in library_files or ():
            item = copy.deepcopy(dict(raw_file))
            file_id = str(item.get("id") or item.get("library_file_id") or self._next_library_id)
            item.setdefault("id", file_id)
            item.setdefault("library_file_id", file_id)
            self._library_files[file_id] = item
            try:
                self._next_library_id = max(self._next_library_id, int(file_id) + 1)
            except ValueError:
                pass
        self._queue_items: dict[str, dict[str, Any]] = {}

    def __repr__(self) -> str:
        return "SandboxBambuddyClient(network=False, hardware=False)"

    def __enter__(self) -> "SandboxBambuddyClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        return None

    def list_printers(self) -> list[dict[str, Any]]:
        return copy.deepcopy(list(self._printers))

    def get_printer(self, printer_id: str) -> dict[str, Any]:
        return copy.deepcopy(dict(self._find_printer(printer_id)))

    def get_printer_status(self, printer_id: str) -> dict[str, Any]:
        printer = self._find_printer(printer_id)
        status: dict[str, Any] = {
            "id": str(printer["id"]),
            "printer_id": str(printer["printer_id"]),
            "status": str(printer.get("status", "unknown")),
            "current_task": None,
            "sandbox": True,
        }
        if "nozzle_diameter_mm" in printer:
            status["nozzle_diameter_mm"] = printer["nozzle_diameter_mm"]
        if "ams_trays" in printer:
            status["ams_trays"] = copy.deepcopy(printer["ams_trays"])
        return status

    def list_archives(self) -> list[dict[str, Any]]:
        return copy.deepcopy(list(self._archives))

    def get_archive(self, archive_id: str) -> dict[str, Any]:
        needle = str(archive_id)
        for archive in self._archives:
            if needle in {str(archive.get("archive_id")), str(archive.get("id"))}:
                return copy.deepcopy(dict(archive))
        raise BambuddyNotFoundError(f"Sandbox archive not found: {archive_id}")

    def get_library_file(self, file_id: str) -> dict[str, Any]:
        key = str(file_id)
        item = self._library_files.get(key)
        if item is None:
            raise BambuddyNotFoundError(f"Sandbox library file not found: {file_id}")
        return copy.deepcopy(item)

    def upload_library_file(
        self,
        *,
        filename: str,
        content: bytes | None = None,
        file_obj: BinaryIO | None = None,
        content_length: int | None = None,
        folder_id: int | str | None = None,
        generate_stl_thumbnails: bool = True,
    ) -> dict[str, Any]:
        if (content is None) == (file_obj is None):
            raise ValueError("Provide exactly one of content or file_obj.")
        if content is not None:
            data = bytes(content)
        else:
            assert file_obj is not None
            data = (
                file_obj.read(int(content_length))
                if content_length is not None
                else file_obj.read()
            )
        digest = hashlib.sha256(data).hexdigest()
        file_type = _infer_file_type(filename)
        file_id = str(self._next_library_id)
        self._next_library_id += 1
        item: dict[str, Any] = {
            "id": file_id,
            "library_file_id": file_id,
            "filename": filename,
            "file_name": filename,
            "file_type": file_type,
            "file_size": len(data),
            "file_hash": f"sha256:{digest}",
            "folder_id": str(folder_id) if folder_id is not None else None,
            "generate_stl_thumbnails": bool(generate_stl_thumbnails),
            "sandbox": True,
        }
        self._library_files[file_id] = copy.deepcopy(item)
        return copy.deepcopy(item)

    def get_snapshot(
        self, printer_id: str, *, include_image: bool = False
    ) -> dict[str, Any]:
        printer = self._find_printer(printer_id)
        resolved_id = str(printer.get("printer_id") or printer.get("id") or printer_id)
        if not include_image:
            payload = f"sandbox-snapshot:{resolved_id}".encode("utf-8")
            digest = hashlib.sha256(payload).hexdigest()
            return {
                "printer_id": resolved_id,
                "snapshot_id": f"snap_{digest[:16]}",
                "content_type": "image/jpeg",
                "size_bytes": len(payload),
                "sha256": digest,
                "captured_at": _utc_now_iso(),
                "sandbox": True,
            }

        png_bytes = _SANDBOX_PNG_BYTES
        digest = hashlib.sha256(png_bytes).hexdigest()
        result: dict[str, Any] = {
            "printer_id": resolved_id,
            "snapshot_id": f"snap_{digest[:16]}",
            "content_type": "image/png",
            "size_bytes": len(png_bytes),
            "sha256": digest,
            "captured_at": _utc_now_iso(),
            "sandbox": True,
        }
        if not snapshot_images_allowed():
            result["image_omitted_reason"] = _SNAPSHOT_IMAGES_DISABLED_REASON
        elif len(png_bytes) > MAX_SNAPSHOT_IMAGE_BYTES:
            result["image_omitted_reason"] = _SNAPSHOT_IMAGE_TOO_LARGE_REASON
        else:
            result["image_base64"] = base64.b64encode(png_bytes).decode("ascii")
        return result

    def list_slicer_presets(self) -> dict[str, Any]:
        return copy.deepcopy(self._slicer_presets)

    def get_makerworld_status(self) -> dict[str, Any]:
        return copy.deepcopy(self._makerworld_status)

    def list_queue(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(item) for item in self._queue_items.values()]

    def get_queue_item(self, item_id: str) -> dict[str, Any]:
        key = str(item_id)
        item = self._queue_items.get(key)
        if item is None:
            raise BambuddyNotFoundError(f"Sandbox queue item not found: {item_id}")
        return copy.deepcopy(item)

    def queue_print(self, plan: Mapping[str, Any]) -> dict[str, Any]:
        if plan.get("_print_concierge_confirmed") is not True:
            raise BambuddyError(
                "queue_print requires an approved Print Concierge gateway payload."
            )

        queue_payload = BambuddyClient._queue_payload(dict(plan))
        job_id = self._queue_id(plan, queue_payload)
        status = "pending_manual_start" if queue_payload["manual_start"] else "queued"
        queue_item = {
            "id": job_id,
            "job_id": job_id,
            "status": status,
            **queue_payload,
            "sandbox": True,
            "hardware_touched": False,
            "network_calls": 0,
        }
        if plan.get("job_id"):
            queue_item["source_plan_job_id"] = str(plan["job_id"])
        if plan.get("plan_hash"):
            queue_item["source_plan_hash"] = str(plan["plan_hash"])

        self._queue_items[job_id] = copy.deepcopy(queue_item)
        return {
            "job_id": job_id,
            "status": status,
            "queue_item": copy.deepcopy(queue_item),
        }

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        item = self.get_queue_item(str(job_id))
        return {
            "job_id": str(item["job_id"]),
            "status": str(item["status"]),
            "queue_item": item,
        }

    def _find_printer(self, printer_id: str) -> Mapping[str, Any]:
        needle = str(printer_id)
        for printer in self._printers:
            if needle in {str(printer.get("id")), str(printer.get("printer_id"))}:
                return printer
        raise BambuddyNotFoundError(f"Sandbox printer not found: {printer_id}")

    @classmethod
    def _queue_id(
        cls, plan: Mapping[str, Any], queue_payload: Mapping[str, Any]
    ) -> str:
        identity = {
            "archive_id": queue_payload.get("archive_id"),
            "library_file_id": queue_payload.get("library_file_id"),
            "material": queue_payload.get("required_filament_types", []),
            "plan_hash": plan.get("plan_hash"),
            "printer_id": queue_payload.get("printer_id"),
            "source_job_id": plan.get("job_id"),
        }
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return f"sandbox-queue-{digest[:12]}"


def _infer_file_type(filename: str) -> str:
    lower = filename.strip().lower()
    if lower.endswith(".gcode.3mf"):
        return "gcode.3mf"
    if lower.endswith(".gcode"):
        return "gcode"
    for ext in ("3mf", "stl", "step", "stp", "obj", "amf"):
        if lower.endswith(f".{ext}"):
            return ext
    if "." in lower:
        return lower.rsplit(".", 1)[-1] or "unknown"
    return "unknown"


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
