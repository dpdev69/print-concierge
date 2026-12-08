from __future__ import annotations

import gzip
import http.client
import json
import re
import socket
import ssl
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, BinaryIO
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from print_concierge import __version__


DEFAULT_USER_AGENT = (
    f"print-concierge/{__version__} (+https://github.com/dpdev69/print-concierge)"
)
_CHUNK_SIZE = 65536
_SPOOL_MAX_BYTES = 4 * 1024 * 1024
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD"})


class HttpError(Exception):
    """Base error for stdlib HTTP transport failures."""


class HttpTimeoutError(HttpError):
    """Raised when an HTTP request exceeds its configured timeout."""


class HttpStatusError(HttpError):
    """Raised when a server responds with an unexpected HTTP error status."""

    def __init__(self, message: str, *, status: int, url: str, body: bytes = b"") -> None:
        super().__init__(message)
        self.status = status
        self.url = url
        self.body = body


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def header(self, name: str, default: str | None = None) -> str | None:
        needle = name.lower()
        for key, value in self.headers.items():
            if key.lower() == needle:
                return value
        return default

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


@dataclass
class StreamedDownload:
    file_obj: BinaryIO
    size: int
    filename: str | None
    final_url: str
    content_type: str = "application/octet-stream"
    _closed: bool = False

    def read_bytes(self) -> bytes:
        self.file_obj.seek(0)
        return self.file_obj.read()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.file_obj.close()
            except Exception:
                pass

    def __enter__(self) -> "StreamedDownload":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class PooledHttpClient:
    """Thread-safe keep-alive HTTP/HTTPS client using Python stdlib only."""

    def __init__(
        self,
        *,
        timeout: float = 10.0,
        max_idle_per_host: int = 4,
        default_headers: Mapping[str, str] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._timeout = float(timeout)
        self._max_idle_per_host = max(1, int(max_idle_per_host))
        self._default_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Encoding": "gzip",
            **dict(default_headers or {}),
        }
        self._ssl_context = ssl_context or ssl.create_default_context()
        self._lock = threading.Lock()
        self._pool: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = {}
        self._closed = False

    def __enter__(self) -> "PooledHttpClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pools = list(self._pool.values())
            self._pool.clear()
        for conns in pools:
            for conn in conns:
                _close_quietly(conn)

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        return self.request("GET", url, headers=headers, params=params, timeout=timeout)

    def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        data: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        return self.request(
            "POST",
            url,
            headers=headers,
            params=params,
            json_body=json_body,
            data=data,
            timeout=timeout,
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        data: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        method_upper = method.upper()
        full_url = _append_query_params(url, params) if params else url
        scheme, host, port, target = _parse_url(full_url)
        effective_timeout = self._timeout if timeout is None else float(timeout)

        req_headers = dict(self._default_headers)
        if headers:
            req_headers.update({str(k): str(v) for k, v in headers.items()})

        body: bytes | None = data
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            _set_header_default(req_headers, "Content-Type", "application/json")
        if body is not None:
            _set_header_default(req_headers, "Content-Length", str(len(body)))

        key = (scheme, host, port)
        for attempt in range(2):
            conn, reused = self._acquire(key, effective_timeout)
            try:
                conn.request(method_upper, target, body=body, headers=req_headers)
                raw_resp = conn.getresponse()
                raw_body = raw_resp.read()
                resp_headers = {k.lower(): v for k, v in raw_resp.getheaders()}
                should_close = raw_resp.will_close or (
                    resp_headers.get("connection", "").lower() == "close"
                )
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                _close_quietly(conn)
                if attempt == 0 and reused and method_upper in _IDEMPOTENT_METHODS:
                    continue
                raise HttpError(f"HTTP connection failed: {exc.__class__.__name__}") from exc
            except (TimeoutError, socket.timeout) as exc:
                _close_quietly(conn)
                raise HttpTimeoutError(f"HTTP request timed out: {full_url}") from exc
            except (OSError, http.client.HTTPException) as exc:
                _close_quietly(conn)
                raise HttpError(f"HTTP request failed: {exc.__class__.__name__}") from exc

            if should_close:
                _close_quietly(conn)
            else:
                self._release(key, conn)

            decoded_body = _maybe_gunzip(raw_body, resp_headers.get("content-encoding"))
            return HttpResponse(status=raw_resp.status, headers=resp_headers, body=decoded_body)

        raise HttpError("HTTP request failed after retry")

    def upload_file(
        self,
        method: str,
        url: str,
        *,
        field_name: str = "file",
        filename: str,
        file_obj: BinaryIO,
        content_length: int,
        content_type: str = "application/octet-stream",
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> HttpResponse:
        method_upper = method.upper()
        full_url = _append_query_params(url, params) if params else url
        scheme, host, port, target = _parse_url(full_url)
        key = (scheme, host, port)

        safe_name = _sanitize_multipart_filename(filename)
        boundary = f"----printconcierge{uuid.uuid4().hex}"
        preamble = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        epilogue = f"\r\n--{boundary}--\r\n".encode("utf-8")
        total_length = len(preamble) + int(content_length) + len(epilogue)

        req_headers = dict(self._default_headers)
        if headers:
            req_headers.update({str(k): str(v) for k, v in headers.items()})
        req_headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        req_headers["Content-Length"] = str(total_length)

        conn = self._create_connection(key, float(timeout))
        try:
            conn.putrequest(method_upper, target)
            for h_key, h_val in req_headers.items():
                conn.putheader(h_key, h_val)
            conn.endheaders()

            conn.send(preamble)
            remaining = int(content_length)
            while remaining > 0:
                chunk = file_obj.read(min(_CHUNK_SIZE, remaining))
                if not chunk:
                    raise HttpError("Upload stream ended before content_length bytes were read")
                conn.send(chunk)
                remaining -= len(chunk)
            conn.send(epilogue)

            raw_resp = conn.getresponse()
            raw_body = raw_resp.read()
            resp_headers = {k.lower(): v for k, v in raw_resp.getheaders()}
            should_close = raw_resp.will_close or (
                resp_headers.get("connection", "").lower() == "close"
            )
        except (TimeoutError, socket.timeout) as exc:
            _close_quietly(conn)
            raise HttpTimeoutError(f"HTTP upload timed out: {full_url}") from exc
        except HttpError:
            _close_quietly(conn)
            raise
        except (OSError, http.client.HTTPException) as exc:
            _close_quietly(conn)
            raise HttpError(f"HTTP upload failed: {exc.__class__.__name__}") from exc

        if should_close:
            _close_quietly(conn)
        else:
            self._release(key, conn)

        decoded_body = _maybe_gunzip(raw_body, resp_headers.get("content-encoding"))
        return HttpResponse(status=raw_resp.status, headers=resp_headers, body=decoded_body)

    def stream_download(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int,
        max_redirects: int = 5,
        timeout: float = 30.0,
        url_validator: Callable[[str], bool] | None = None,
    ) -> StreamedDownload:
        current_url = url
        req_headers = dict(self._default_headers)
        req_headers["Accept-Encoding"] = "identity"
        if headers:
            req_headers.update({str(k): str(v) for k, v in headers.items()})
        req_headers["Connection"] = "close"

        for _ in range(max_redirects + 1):
            if url_validator is not None and not url_validator(current_url):
                raise ValueError(f"Download URL rejected by validator: {current_url}")

            scheme, host, port, target = _parse_url(current_url)
            conn = self._create_connection((scheme, host, port), float(timeout))
            try:
                conn.request("GET", target, headers=req_headers)
                raw_resp = conn.getresponse()
                resp_headers = {k.lower(): v for k, v in raw_resp.getheaders()}

                if raw_resp.status in _REDIRECT_STATUSES:
                    location = resp_headers.get("location")
                    _close_quietly(conn)
                    if not location:
                        raise ValueError("public file download redirect was missing Location")
                    current_url = urljoin(current_url, location)
                    continue

                if raw_resp.status >= 400:
                    preview = raw_resp.read(4096)
                    _close_quietly(conn)
                    raise HttpStatusError(
                        f"HTTP {raw_resp.status} downloading {current_url}",
                        status=raw_resp.status,
                        url=current_url,
                        body=preview,
                    )

                content_length_raw = resp_headers.get("content-length")
                if content_length_raw is not None:
                    try:
                        declared_size = int(content_length_raw.strip())
                    except ValueError:
                        declared_size = None
                    if declared_size is not None and declared_size > max_bytes:
                        _close_quietly(conn)
                        raise ValueError(
                            "public file download is larger than the configured limit"
                        )

                spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX_BYTES)
                total = 0
                try:
                    while True:
                        chunk = raw_resp.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(
                                "public file download is larger than the configured limit"
                            )
                        spool.write(chunk)
                except Exception:
                    spool.close()
                    _close_quietly(conn)
                    raise

                _close_quietly(conn)
                spool.seek(0)
                filename = (
                    _filename_from_content_disposition(
                        resp_headers.get("content-disposition", "")
                    )
                    or _filename_from_url(current_url)
                )
                return StreamedDownload(
                    file_obj=spool,
                    size=total,
                    filename=filename,
                    final_url=current_url,
                    content_type=resp_headers.get(
                        "content-type", "application/octet-stream"
                    ),
                )
            except (TimeoutError, socket.timeout) as exc:
                _close_quietly(conn)
                raise HttpTimeoutError(f"HTTP download timed out: {current_url}") from exc
            except (ValueError, HttpError):
                _close_quietly(conn)
                raise
            except (OSError, http.client.HTTPException) as exc:
                _close_quietly(conn)
                raise HttpError(
                    f"HTTP download failed: {exc.__class__.__name__}"
                ) from exc

        raise ValueError("public file download followed too many redirects")

    def _acquire(
        self, key: tuple[str, str, int], timeout: float
    ) -> tuple[http.client.HTTPConnection, bool]:
        with self._lock:
            bucket = self._pool.get(key)
            if bucket:
                conn = bucket.pop()
                conn.timeout = timeout
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(timeout)
                    except OSError:
                        pass
                return conn, True
        return self._create_connection(key, timeout), False

    def _release(
        self, key: tuple[str, str, int], conn: http.client.HTTPConnection
    ) -> None:
        with self._lock:
            if self._closed:
                _close_quietly(conn)
                return
            bucket = self._pool.setdefault(key, [])
            if len(bucket) < self._max_idle_per_host:
                bucket.append(conn)
                return
        _close_quietly(conn)

    def _create_connection(
        self, key: tuple[str, str, int], timeout: float
    ) -> http.client.HTTPConnection:
        scheme, host, port = key
        if scheme == "https":
            return http.client.HTTPSConnection(
                host, port, timeout=timeout, context=self._ssl_context
            )
        if scheme == "http":
            return http.client.HTTPConnection(host, port, timeout=timeout)
        raise HttpError(f"Unsupported URL scheme: {scheme}")


def _parse_url(url: str) -> tuple[str, str, int, str]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise HttpError(f"Unsupported URL scheme: {scheme or '<missing>'}")
    host = parts.hostname
    if not host:
        raise HttpError(f"URL is missing host: {url}")
    port = parts.port or (443 if scheme == "https" else 80)
    target = parts.path or "/"
    if parts.query:
        target = f"{target}?{parts.query}"
    return scheme, host, port, target


def _append_query_params(url: str, params: Mapping[str, Any]) -> str:
    parts = urlsplit(url)
    query_items = parse_qsl(parts.query, keep_blank_values=True)
    for key, value in params.items():
        if value is not None:
            query_items.append((str(key), str(value)))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query_items), parts.fragment)
    )


def _set_header_default(headers: dict[str, str], name: str, value: str) -> None:
    needle = name.lower()
    if not any(k.lower() == needle for k in headers):
        headers[name] = value


def _maybe_gunzip(body: bytes, encoding: str | None) -> bytes:
    if not body or not encoding:
        return body
    if "gzip" in encoding.lower():
        try:
            return gzip.decompress(body)
        except OSError:
            return body
    return body


def _sanitize_multipart_filename(filename: str) -> str:
    cleaned = filename.replace("\x00", "").replace("\r", "").replace("\n", "").replace('"', "_")
    return PurePosixPath(cleaned).name or "upload.bin"


def _filename_from_content_disposition(header: str) -> str | None:
    if not header:
        return None
    match = re.search(r"filename\*=UTF-8''([^;]+)", header, flags=re.IGNORECASE)
    if match:
        name = PurePosixPath(unquote(match.group(1).strip().strip('"'))).name
        return name or None
    match = re.search(r'filename="?([^";]+)"?', header, flags=re.IGNORECASE)
    if match:
        name = PurePosixPath(unquote(match.group(1).strip())).name
        return name or None
    return None


def _filename_from_url(url: str) -> str | None:
    path = urlsplit(str(url)).path
    name = PurePosixPath(unquote(path)).name
    return name or None


def _close_quietly(conn: http.client.HTTPConnection) -> None:
    try:
        conn.close()
    except Exception:
        pass
