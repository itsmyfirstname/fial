"""Pure-stdlib Google Cloud Storage (GCS) VFS provider over HTTPS JSON API v1."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import time
import uuid
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlparse

from .base import (
    Entry,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    ReadResult,
    VFSError,
    VFSProvider,
)

TransportFn = Callable[
    [str, str, dict[str, str], dict[str, str], bytes | None],
    tuple[int, dict[str, str], bytes],
]

_DEFAULT_ENDPOINT = "https://storage.googleapis.com"
_META_KEY = "fial_metadata"
_TOKEN_TTL_SECONDS = 45 * 60


def _parse_rfc3339(ts: str | None) -> float:
    if not ts:
        return 0.0
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _encode_metadata(metadata: dict[str, Any] | None) -> dict[str, str]:
    if not metadata:
        return {}
    return {_META_KEY: json.dumps(metadata)}


def _decode_metadata(raw_meta: dict[str, Any] | None) -> dict[str, Any]:
    if not raw_meta or _META_KEY not in raw_meta:
        return {}
    try:
        parsed = json.loads(raw_meta[_META_KEY])
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


class _GCloudTokenProvider:
    """Fetches and caches an OAuth2 bearer token via env var or `gcloud`."""

    def __init__(self, static_token: str | None = None) -> None:
        self._static_token = static_token
        self._cached_token: str | None = None
        self._expires_at: float = 0.0

    def __call__(self) -> str:
        if self._static_token:
            return self._static_token
        env_token = os.environ.get("FIAL_GCS_TOKEN")
        if env_token:
            return env_token
        now = time.monotonic()
        if self._cached_token and now < self._expires_at:
            return self._cached_token

        for cmd in (
            ["gcloud", "auth", "application-default", "print-access-token"],
            ["gcloud", "auth", "print-access-token"],
        ):
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=10, check=False
                )
            except FileNotFoundError:
                break
            if proc.returncode == 0 and proc.stdout.strip():
                self._cached_token = proc.stdout.strip()
                self._expires_at = now + _TOKEN_TTL_SECONDS
                return self._cached_token

        raise PermissionDeniedError(
            "Unable to obtain GCS access token. Set FIAL_GCS_TOKEN or run "
            "'gcloud auth application-default login'."
        )


class GCSProvider(VFSProvider):
    """Stores VFS objects in a Google Cloud Storage bucket over HTTPS JSON API v1."""

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        endpoint: str = _DEFAULT_ENDPOINT,
        token: str | None = None,
        token_provider: Callable[[], str] | None = None,
        timeout: float = 15.0,
        transport: TransportFn | None = None,
    ) -> None:
        if not bucket:
            raise ValueError("GCS bucket name is required")
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self._token_provider = token_provider or _GCloudTokenProvider(token)
        self._transport = transport or self._http_transport

    def _object_name(self, path: str) -> str:
        rel = path.lstrip("/")
        if self.prefix and rel:
            return f"{self.prefix}/{rel}"
        if self.prefix:
            return self.prefix
        return rel

    def _vfs_path(self, object_name: str) -> str:
        if self.prefix and object_name.startswith(self.prefix + "/"):
            rel = object_name[len(self.prefix) + 1 :]
        else:
            rel = object_name
        return "/" + rel.strip("/")

    def _http_transport(
        self,
        method: str,
        api_path: str,
        query: dict[str, str],
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, dict[str, str], bytes]:
        parsed = urlparse(self.endpoint)
        target = api_path
        if query:
            target = f"{api_path}?{urlencode(query)}"

        if parsed.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                parsed.hostname or "storage.googleapis.com",
                parsed.port or 443,
                timeout=self.timeout,
            )
        elif parsed.scheme == "http":
            conn = http.client.HTTPConnection(
                parsed.hostname or "127.0.0.1",
                parsed.port or 80,
                timeout=self.timeout,
            )
        else:
            raise ValueError(f"Unsupported GCS endpoint scheme: {self.endpoint!r}")

        try:
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, resp.read()
        finally:
            conn.close()

    def _request(
        self,
        method: str,
        api_path: str,
        *,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        req_headers = {
            "Authorization": f"Bearer {self._token_provider()}",
            **(headers or {}),
        }
        status, resp_headers, resp_body = self._transport(
            method, api_path, query or {}, req_headers, body
        )
        if status in (401, 403):
            raise PermissionDeniedError(
                f"GCS permission denied (HTTP {status}): "
                f"{resp_body.decode('utf-8', errors='replace')}"
            )
        if status >= 500:
            raise VFSError(
                f"GCS server error (HTTP {status}): "
                f"{resp_body.decode('utf-8', errors='replace')}"
            )
        return status, resp_headers, resp_body

    def _get_object_meta(self, obj_name: str) -> dict[str, Any] | None:
        encoded = quote(obj_name, safe="")
        status, _, body = self._request(
            "GET", f"/storage/v1/b/{self.bucket}/o/{encoded}"
        )
        if status == 404:
            return None
        if status != 200:
            raise VFSError(f"GCS stat failed (HTTP {status})")
        return json.loads(body.decode("utf-8"))

    def _has_prefix(self, dir_prefix: str) -> bool:
        query = {"delimiter": "/", "maxResults": "1"}
        if dir_prefix:
            query["prefix"] = dir_prefix
        status, _, body = self._request(
            "GET", f"/storage/v1/b/{self.bucket}/o", query=query
        )
        if status != 200:
            return False
        data = json.loads(body.decode("utf-8"))
        return bool(data.get("items") or data.get("prefixes"))

    def _dir_prefix(self, path: str) -> str:
        obj = self._object_name(path)
        return f"{obj}/" if obj else ""

    def read(self, path: str) -> ReadResult:
        if path == "/":
            raise IsADirectoryError("Path is a directory: /", path="/")
        obj_name = self._object_name(path)
        meta = self._get_object_meta(obj_name)
        if meta is None:
            if self._has_prefix(obj_name + "/"):
                raise IsADirectoryError(f"Path is a directory: {path}", path=path)
            raise NotFoundError(f"Path not found: {path}", path=path)

        encoded = quote(obj_name, safe="")
        status, _, data = self._request(
            "GET",
            f"/storage/v1/b/{self.bucket}/o/{encoded}",
            query={"alt": "media"},
        )
        if status == 404:
            raise NotFoundError(f"Path not found: {path}", path=path)
        if status != 200:
            raise VFSError(f"GCS read failed (HTTP {status})", path=path)

        return ReadResult(
            path=path,
            data=data,
            metadata=_decode_metadata(meta.get("metadata")),
        )

    def write(
        self,
        path: str,
        data: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        if path == "/":
            raise IsADirectoryError("Cannot write to root directory", path="/")
        obj_name = self._object_name(path)

        # Single-request multipart/related upload so bytes + metadata stay atomic
        boundary = f"fial_{uuid.uuid4().hex}"
        obj_meta: dict[str, Any] = {"name": obj_name}
        encoded_meta = _encode_metadata(metadata)
        if encoded_meta:
            obj_meta["metadata"] = encoded_meta

        meta_json = json.dumps(obj_meta).encode("utf-8")
        body = (
            f"--{boundary}\r\n"
            f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        ).encode("utf-8") + meta_json + (
            f"\r\n--{boundary}\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")

        status, _, resp_body = self._request(
            "POST",
            f"/upload/storage/v1/b/{self.bucket}/o",
            query={"uploadType": "multipart"},
            headers={
                "Content-Type": f"multipart/related; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
            body=body,
        )
        if status not in (200, 201):
            raise VFSError(
                f"GCS write failed (HTTP {status}): "
                f"{resp_body.decode('utf-8', errors='replace')}",
                path=path,
            )
        return len(data)

    def list(self, path: str) -> list[Entry]:
        if path != "/":
            obj_name = self._object_name(path)
            if self._get_object_meta(obj_name) is not None:
                raise NotADirectoryError(f"Path is a file: {path}", path=path)

        dir_prefix = self._dir_prefix(path)
        entries: dict[str, Entry] = {}
        page_token: str | None = None

        while True:
            query: dict[str, str] = {"delimiter": "/"}
            if dir_prefix:
                query["prefix"] = dir_prefix
            if page_token:
                query["pageToken"] = page_token

            status, _, body = self._request(
                "GET", f"/storage/v1/b/{self.bucket}/o", query=query
            )
            if status != 200:
                raise VFSError(f"GCS list failed (HTTP {status})", path=path)

            payload = json.loads(body.decode("utf-8"))
            for pfx in payload.get("prefixes", []):
                rel = pfx[len(dir_prefix) :].rstrip("/")
                if not rel:
                    continue
                entries[rel] = Entry(
                    name=rel,
                    path=self._vfs_path(pfx),
                    kind="dir",
                    size=0,
                    mtime=0.0,
                )

            for item in payload.get("items", []):
                name_full = item.get("name", "")
                if name_full == dir_prefix:
                    continue
                rel = name_full[len(dir_prefix) :]
                if not rel or "/" in rel:
                    continue
                entries[rel] = Entry(
                    name=rel,
                    path=self._vfs_path(name_full),
                    kind="file",
                    size=int(item.get("size", 0)),
                    mtime=_parse_rfc3339(item.get("updated")),
                    metadata=_decode_metadata(item.get("metadata")),
                )

            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        if path != "/" and not entries:
            raise NotFoundError(f"Directory not found: {path}", path=path)

        return sorted(entries.values(), key=lambda e: (e.kind != "dir", e.name))

    def stat(self, path: str) -> Entry:
        if path == "/":
            return Entry(name="/", path="/", kind="dir", size=0, mtime=0.0)

        obj_name = self._object_name(path)
        meta = self._get_object_meta(obj_name)
        if meta is not None:
            return Entry(
                name=path.rsplit("/", 1)[-1],
                path=path,
                kind="file",
                size=int(meta.get("size", 0)),
                mtime=_parse_rfc3339(meta.get("updated")),
                metadata=_decode_metadata(meta.get("metadata")),
            )

        if self._has_prefix(obj_name + "/"):
            return Entry(
                name=path.rsplit("/", 1)[-1],
                path=path,
                kind="dir",
                size=0,
                mtime=0.0,
            )

        raise NotFoundError(f"Path not found: {path}", path=path)

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        if path == "/":
            if not recursive:
                raise IsADirectoryError(
                    "Cannot delete root without recursive=True", path="/"
                )
            return self._delete_prefix(self._dir_prefix("/"))

        obj_name = self._object_name(path)
        encoded = quote(obj_name, safe="")
        status, _, _ = self._request(
            "DELETE", f"/storage/v1/b/{self.bucket}/o/{encoded}"
        )
        if status in (200, 204):
            return True
        if status != 404:
            raise VFSError(f"GCS delete failed (HTTP {status})", path=path)

        # Not a single object — check if it's a virtual directory
        dir_prefix = obj_name + "/"
        if self._has_prefix(dir_prefix):
            if not recursive:
                raise IsADirectoryError(
                    f"Path is a directory (use recursive=True): {path}", path=path
                )
            return self._delete_prefix(dir_prefix)

        return False

    def _delete_prefix(self, dir_prefix: str) -> bool:
        deleted_any = False
        page_token: str | None = None
        while True:
            query: dict[str, str] = {}
            if dir_prefix:
                query["prefix"] = dir_prefix
            if page_token:
                query["pageToken"] = page_token
            status, _, body = self._request(
                "GET", f"/storage/v1/b/{self.bucket}/o", query=query
            )
            if status != 200:
                raise VFSError(f"GCS list for delete failed (HTTP {status})")
            payload = json.loads(body.decode("utf-8"))
            for item in payload.get("items", []):
                encoded = quote(item["name"], safe="")
                d_status, _, _ = self._request(
                    "DELETE", f"/storage/v1/b/{self.bucket}/o/{encoded}"
                )
                if d_status in (200, 204):
                    deleted_any = True
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return deleted_any
