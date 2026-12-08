from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any, BinaryIO
from urllib.parse import quote

from print_concierge.http import (
    HttpError,
    HttpResponse,
    HttpTimeoutError,
    PooledHttpClient,
)


MAX_SNAPSHOT_IMAGE_BYTES = 2 * 1024 * 1024
_SNAPSHOT_IMAGES_DISABLED_REASON = (
    "Set PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES=true to include camera image bytes"
)
_SNAPSHOT_IMAGE_TOO_LARGE_REASON = "Snapshot image exceeds 2 MB limit"


def snapshot_images_allowed() -> bool:
    value = os.environ.get("PRINT_CONCIERGE_ALLOW_SNAPSHOT_IMAGES", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


class BambuddyError(Exception):
    pass


class BambuddyNotFoundError(BambuddyError):
    pass


class BambuddyConnectionError(BambuddyError):
    pass


class BambuddyAmbiguousActionError(BambuddyError):
    pass


class BambuddyClient:
    _SENSITIVE_RESPONSE_KEYS = {
        "access_code",
        "accesscode",
        "api_key",
        "apikey",
        "camera_url",
        "cameraurl",
        "password",
        "rtsp_url",
        "rtspurl",
        "secret",
        "serial_number",
        "serialnumber",
        "stream_url",
        "streamurl",
        "token",
    }
    _ALLOWED_METHOD_PATHS = {
        ("GET", "/api/v1/printers/"),
        ("GET", "/api/v1/archives/"),
        ("GET", "/api/v1/queue/"),
        ("GET", "/api/v1/makerworld/status"),
        ("GET", "/api/v1/slicer/presets"),
        ("POST", "/api/v1/makerworld/import"),
        ("POST", "/api/v1/library/files/"),
        ("POST", "/api/v1/queue/"),
    }

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        http_client: PooledHttpClient | None = None,
        timeout: float = 10.0,
        upload_timeout: float = 60.0,
        cache_ttl_seconds: float = 0.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("BAMBUDDY_BASE_URL") or "").rstrip(
            "/"
        )
        self._api_key = api_key or os.environ.get("BAMBUDDY_API_KEY") or ""
        if not self.base_url:
            raise BambuddyError("Bambuddy base URL is required.")
        if not self._api_key:
            raise BambuddyError("Bambuddy API key is required.")
        self._timeout = float(timeout)
        self._upload_timeout = float(upload_timeout)
        self._owns_client = http_client is None
        self._client = (
            http_client
            if http_client is not None
            else PooledHttpClient(timeout=self._timeout)
        )
        self._cache_ttl = max(0.0, float(cache_ttl_seconds))
        self._cache_lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}

    def __repr__(self) -> str:
        return f"BambuddyClient(base_url={self.base_url!r}, api_key=<redacted>)"

    def __enter__(self) -> "BambuddyClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        self._invalidate_cache()
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()

    def list_printers(self) -> Any:
        return self._cached(
            "printers", lambda: self._request("GET", "/api/v1/printers/")
        )

    def get_printer(self, printer_id: str) -> Any:
        return self._request("GET", f"/api/v1/printers/{self._path_id(printer_id)}")

    def get_printer_status(self, printer_id: str) -> Any:
        return self._request(
            "GET", f"/api/v1/printers/{self._path_id(printer_id)}/status"
        )

    def list_archives(self) -> Any:
        return self._cached(
            "archives", lambda: self._request("GET", "/api/v1/archives/")
        )

    def get_archive(self, archive_id: str) -> Any:
        return self._request("GET", f"/api/v1/archives/{self._path_id(archive_id)}")

    def get_library_file(self, file_id: str) -> Any:
        return self._request("GET", f"/api/v1/library/files/{self._path_id(file_id)}")

    def get_makerworld_status(self) -> Any:
        return self._request("GET", "/api/v1/makerworld/status")

    def list_slicer_presets(self) -> Any:
        return self._cached(
            "slicer_presets", lambda: self._request("GET", "/api/v1/slicer/presets")
        )

    def import_makerworld_model(
        self,
        *,
        model_id: int,
        profile_id: int | None = None,
        folder_id: int | None = None,
    ) -> Any:
        payload: dict[str, Any] = {"model_id": int(model_id)}
        if profile_id is not None:
            payload["profile_id"] = int(profile_id)
        if folder_id is not None:
            payload["folder_id"] = int(folder_id)
        try:
            return self._request(
                "POST",
                "/api/v1/makerworld/import",
                json=payload,
                timeout=self._upload_timeout,
            )
        finally:
            self._invalidate_cache()

    def upload_library_file(
        self,
        *,
        filename: str,
        content: bytes | None = None,
        file_obj: BinaryIO | None = None,
        content_length: int | None = None,
        folder_id: int | str | None = None,
        generate_stl_thumbnails: bool = True,
    ) -> Any:
        if (content is None) == (file_obj is None):
            raise ValueError("Provide exactly one of content or file_obj.")

        if content is not None:
            stream: BinaryIO = io.BytesIO(content)
            length = len(content)
        else:
            assert file_obj is not None
            stream = file_obj
            if content_length is not None:
                length = int(content_length)
            else:
                length = _infer_stream_length(stream)

        params: dict[str, Any] = {}
        if folder_id is not None:
            params["folder_id"] = int(folder_id)
        params["generate_stl_thumbnails"] = str(generate_stl_thumbnails).lower()

        path = "/api/v1/library/files/"
        self._validate_allowed_path("POST", path)
        url = f"{self.base_url}{path}"
        headers = {"X-API-Key": self._api_key}
        try:
            try:
                response = self._client.upload_file(
                    "POST",
                    url,
                    field_name="file",
                    filename=filename,
                    file_obj=stream,
                    content_length=length,
                    content_type="application/octet-stream",
                    headers=headers,
                    params=params,
                    timeout=self._upload_timeout,
                )
            except (HttpTimeoutError, HttpError) as exc:
                raise BambuddyConnectionError(
                    f"Bambuddy request failed: {exc.__class__.__name__}"
                ) from exc
            return self._parse_json_response(response, path)
        finally:
            self._invalidate_cache()

    def slice_library_file(self, file_id: str, slice_options: Mapping[str, Any]) -> Any:
        try:
            return self._request(
                "POST",
                f"/api/v1/library/files/{self._path_id(file_id)}/slice",
                json=dict(slice_options),
            )
        finally:
            self._invalidate_cache()

    def get_slice_job(self, job_id: str) -> Any:
        return self._request("GET", f"/api/v1/slice-jobs/{self._path_id(job_id)}")

    def get_snapshot(
        self, printer_id: str, *, include_image: bool = False
    ) -> dict[str, Any]:
        path = f"/api/v1/printers/{self._path_id(printer_id)}/camera/snapshot"
        response = self._raw_request("GET", path)
        self._check_response_status(response, path)

        raw_content_type = response.header("content-type") or "application/octet-stream"
        content_type = (
            raw_content_type.split(";", 1)[0].strip().lower()
            or "application/octet-stream"
        )
        body = response.body or b""

        parsed_json: dict[str, Any] | None = None
        if "json" in content_type:
            try:
                candidate = response.json()
            except (UnicodeDecodeError, ValueError):
                candidate = None
            if isinstance(candidate, dict):
                parsed_json = candidate
        elif body.lstrip().startswith(b"{"):
            try:
                candidate = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                candidate = None
            if isinstance(candidate, dict):
                parsed_json = candidate

        if parsed_json is not None:
            redacted = dict(self._redact_response(parsed_json))
            if not include_image:
                redacted.pop("image_base64", None)
                return redacted
            if not snapshot_images_allowed():
                redacted.pop("image_base64", None)
                redacted["image_omitted_reason"] = _SNAPSHOT_IMAGES_DISABLED_REASON
                return redacted
            encoded = redacted.get("image_base64")
            if isinstance(encoded, str):
                try:
                    decoded = base64.b64decode(encoded.encode("ascii"), validate=False)
                except ValueError:
                    decoded = b""
                if len(decoded) > MAX_SNAPSHOT_IMAGE_BYTES:
                    redacted.pop("image_base64", None)
                    redacted["image_omitted_reason"] = _SNAPSHOT_IMAGE_TOO_LARGE_REASON
            return redacted

        digest = hashlib.sha256(body).hexdigest()
        result: dict[str, Any] = {
            "printer_id": str(printer_id),
            "snapshot_id": f"snap_{digest[:16]}",
            "content_type": content_type,
            "size_bytes": len(body),
            "sha256": digest,
            "captured_at": _utc_now_iso(),
        }
        if include_image:
            if not snapshot_images_allowed():
                result["image_omitted_reason"] = _SNAPSHOT_IMAGES_DISABLED_REASON
            elif len(body) > MAX_SNAPSHOT_IMAGE_BYTES:
                result["image_omitted_reason"] = _SNAPSHOT_IMAGE_TOO_LARGE_REASON
            else:
                result["image_base64"] = base64.b64encode(body).decode("ascii")
        return result

    def list_queue(self) -> Any:
        return self._request("GET", "/api/v1/queue/")

    def get_queue_item(self, item_id: str) -> Any:
        return self._request("GET", f"/api/v1/queue/{self._path_id(item_id)}")

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        item_id = str(job_id).removeprefix("queue-")
        item = self.get_queue_item(item_id)
        return {
            "job_id": str(item.get("id", item_id))
            if isinstance(item, dict)
            else item_id,
            "status": str(item.get("status", "unknown"))
            if isinstance(item, dict)
            else "unknown",
            "queue_item": item,
        }

    def queue_print(self, plan: dict[str, Any]) -> Any:
        if plan.get("_print_concierge_confirmed") is not True:
            raise BambuddyError(
                "queue_print requires an approved Print Concierge gateway payload."
            )
        payload = self._queue_payload(plan)
        try:
            result = self._request("POST", "/api/v1/queue/", json=payload)
        finally:
            self._invalidate_cache()
        if not isinstance(result, dict):
            raise BambuddyAmbiguousActionError(
                "Queue response did not include a job id; print state is ambiguous."
            )
        queue_id = result.get("job_id") or result.get("id")
        if not queue_id:
            raise BambuddyAmbiguousActionError(
                "Queue response did not include a job id; print state is ambiguous."
            )
        return {
            "job_id": str(queue_id),
            "status": result.get("status", "queued"),
            "queue_item": result,
        }

    def _cached(self, key: str, loader: Callable[[], Any]) -> Any:
        if self._cache_ttl <= 0.0:
            return loader()
        now = time.monotonic()
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is not None:
                expires_at, cached_value = entry
                if now < expires_at:
                    return copy.deepcopy(cached_value)
                self._cache.pop(key, None)
        value = loader()
        stored_at = time.monotonic()
        with self._cache_lock:
            self._cache[key] = (stored_at + self._cache_ttl, copy.deepcopy(value))
        return copy.deepcopy(value)

    def _invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def _raw_request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        method_upper = method.upper()
        self._validate_allowed_path(method_upper, path)
        url = f"{self.base_url}{path}"
        headers = {"X-API-Key": self._api_key}
        effective_timeout = self._timeout if timeout is None else float(timeout)
        try:
            return self._client.request(
                method_upper,
                url,
                headers=headers,
                json_body=json,
                timeout=effective_timeout,
            )
        except (HttpTimeoutError, HttpError) as exc:
            raise BambuddyConnectionError(
                f"Bambuddy request failed: {exc.__class__.__name__}"
            ) from exc

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        response = self._raw_request(method, path, json=json, timeout=timeout)
        return self._parse_json_response(response, path)

    def _check_response_status(self, response: HttpResponse, path: str) -> None:
        if response.status == 404:
            raise BambuddyNotFoundError(f"Bambuddy resource not found: {path}")
        if response.status >= 400:
            raise BambuddyError(
                f"Bambuddy request failed with status {response.status}: {path}"
            )

    def _parse_json_response(self, response: HttpResponse, path: str) -> Any:
        self._check_response_status(response, path)
        if not response.body:
            return None
        try:
            parsed = response.json()
        except (UnicodeDecodeError, ValueError) as exc:
            raise BambuddyError(
                f"Bambuddy returned invalid JSON for {path}"
            ) from exc
        return self._redact_response(parsed)

    @classmethod
    def _validate_allowed_path(cls, method: str, path: str) -> None:
        if (method, path) in cls._ALLOWED_METHOD_PATHS:
            return
        parts = path.strip("/").split("/")
        if method == "GET" and len(parts) == 4 and parts[:3] == ["api", "v1", "printers"]:
            return
        if (
            method == "GET"
            and len(parts) == 5
            and parts[:3] == ["api", "v1", "printers"]
            and parts[4] == "status"
        ):
            return
        if (
            method == "GET"
            and len(parts) == 6
            and parts[:3] == ["api", "v1", "printers"]
            and parts[4:] == ["camera", "snapshot"]
        ):
            return
        if method == "GET" and len(parts) == 4 and parts[:3] == ["api", "v1", "archives"]:
            return
        if method == "GET" and len(parts) == 4 and parts[:3] == ["api", "v1", "queue"]:
            return
        if (
            method == "GET"
            and len(parts) == 5
            and parts[:4] == ["api", "v1", "library", "files"]
        ):
            return
        if (
            method == "POST"
            and len(parts) == 6
            and parts[:4] == ["api", "v1", "library", "files"]
            and parts[5] == "slice"
        ):
            return
        if method == "GET" and len(parts) == 4 and parts[:3] == ["api", "v1", "slice-jobs"]:
            return
        raise BambuddyError(f"Endpoint is not allowlisted: {method} {path}")

    @staticmethod
    def _path_id(value: str) -> str:
        return quote(str(value), safe="")

    @classmethod
    def _queue_payload(cls, plan: dict[str, Any]) -> dict[str, Any]:
        metadata = plan.get("model", {}).get("metadata", {})
        archive_id = metadata.get("archive_id") or plan.get("archive_id")
        library_file_id = metadata.get("library_file_id") or plan.get("library_file_id")
        if archive_id is None and library_file_id is None:
            raise BambuddyError(
                "approved queue payload requires a Bambuddy archive_id or library_file_id"
            )
        printer_id = plan.get("printer", {}).get("printer_id") or plan.get("printer_id")
        if printer_id is None:
            raise BambuddyError("approved queue payload requires a printer_id")
        material = str(plan.get("material_profile", "")).split("/", 1)[0].strip()
        payload: dict[str, Any] = {
            "bed_levelling": True,
            "flow_cali": False,
            "gcode_injection": False,
            "layer_inspect": False,
            "manual_start": cls._manual_start_enabled(),
            "printer_id": int(printer_id),
            "quantity": 1,
            "timelapse": False,
            "use_ams": True,
            "vibration_cali": True,
        }
        if archive_id is not None:
            payload["archive_id"] = int(archive_id)
        if library_file_id is not None:
            payload["library_file_id"] = int(library_file_id)
        if material:
            payload["required_filament_types"] = [material]
        return payload

    @staticmethod
    def _manual_start_enabled() -> bool:
        value = os.environ.get("PRINT_CONCIERGE_BAMBUDDY_MANUAL_START", "true").lower()
        return value not in {"0", "false", "no", "off"}

    @classmethod
    def _redact_response(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [cls._redact_response(item) for item in value]
        if isinstance(value, dict):
            return {
                key: "<redacted>"
                if str(key).lower().replace("-", "_") in cls._SENSITIVE_RESPONSE_KEYS
                else cls._redact_response(item)
                for key, item in value.items()
            }
        if isinstance(value, str) and value.lstrip().lower().startswith(
            ("rtsp://", "rtsps://")
        ):
            return "<redacted>"
        return value


def _infer_stream_length(file_obj: BinaryIO) -> int:
    try:
        pos = file_obj.tell()
        file_obj.seek(0, io.SEEK_END)
        end = file_obj.tell()
        file_obj.seek(pos)
        return max(0, end - pos)
    except (AttributeError, OSError, io.UnsupportedOperation) as exc:
        raise ValueError(
            "content_length is required when uploading from a non-seekable file_obj."
        ) from exc


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
