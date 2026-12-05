"""Stdlib JSON-RPC 2.0 client for Fial over Unix sockets or HTTP(S)."""

from __future__ import annotations

import base64
import http.client
import itertools
import json
import os
import socket
from pathlib import Path
from urllib.parse import urlparse

from .errors import (
    FialRPCError,
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    VFSError,
)
from .protocol import make_request, normalize_path
from .server import DEFAULT_ENDPOINT
from .types import (
    Entry,
    EntryKind,
    HTTPHeaders,
    JsonObject,
    JsonValue,
    Metadata,
    PingResult,
    ReadResult,
)

_ERROR_BY_CODE: dict[int, type[VFSError]] = {
    NotFoundError.code: NotFoundError,
    IsADirectoryError.code: IsADirectoryError,
    InvalidPathError.code: InvalidPathError,
    NotADirectoryError.code: NotADirectoryError,
    PermissionDeniedError.code: PermissionDeniedError,
}


def _expect_object(value: JsonValue, context: str) -> JsonObject:
    if not isinstance(value, dict):
        raise FialRPCError(-32603, f"Expected JSON object in {context}")
    return value


def _parse_entry(raw: JsonObject) -> Entry:
    kind_val = raw.get("kind")
    kind: EntryKind = "dir" if kind_val == "dir" else "file"
    raw_size = raw.get("size", 0)
    raw_mtime = raw.get("mtime", 0.0)
    raw_meta = raw.get("metadata")
    return Entry(
        name=str(raw.get("name", "")),
        path=str(raw.get("path", "")),
        kind=kind,
        size=int(raw_size) if isinstance(raw_size, (int, float)) else 0,
        mtime=float(raw_mtime) if isinstance(raw_mtime, (int, float)) else 0.0,
        metadata=raw_meta if isinstance(raw_meta, dict) else {},
    )


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that dials a local Unix Domain Socket instead of TCP."""

    def __init__(self, socket_path: str | Path, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class FialClient:
    """Client for talking to a `fiald` server over `unix://` or `http(s)://`."""

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        timeout: float = 10.0,
        headers: HTTPHeaders | None = None,
    ) -> None:
        self.endpoint = endpoint or os.environ.get("FIAL_HOST") or DEFAULT_ENDPOINT
        self.timeout = timeout
        self.extra_headers: HTTPHeaders = dict(headers) if headers else {}
        self._ids = itertools.count(1)

    def _open_connection(self) -> tuple[http.client.HTTPConnection, str]:
        if self.endpoint.startswith("unix://"):
            sock_path = Path(self.endpoint[len("unix://") :]).expanduser()
            return _UnixHTTPConnection(sock_path, timeout=self.timeout), "/rpc"

        parsed = urlparse(self.endpoint)
        rpc_path = parsed.path if parsed.path and parsed.path != "/" else "/rpc"
        if parsed.scheme == "http":
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 80
            return http.client.HTTPConnection(host, port, timeout=self.timeout), rpc_path
        if parsed.scheme == "https":
            host = parsed.hostname or "localhost"
            port = parsed.port or 443
            return http.client.HTTPSConnection(host, port, timeout=self.timeout), rpc_path

        raise ValueError(f"Unsupported Fial endpoint: {self.endpoint!r}")

    def call(self, method: str, params: JsonObject | None = None) -> JsonValue:
        """Send a raw JSON-RPC 2.0 request and return the `result` payload."""
        req_id = next(self._ids)
        body = json.dumps(make_request(method, params, request_id=req_id)).encode("utf-8")
        headers: HTTPHeaders = {
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
            **self.extra_headers,
        }

        conn, rpc_path = self._open_connection()
        try:
            conn.request("POST", rpc_path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()

        if resp.status >= 400:
            raise FialRPCError(
                -32099,
                f"HTTP {resp.status}: {raw.decode('utf-8', errors='replace')}",
            )

        decoded: JsonValue = json.loads(raw.decode("utf-8"))
        envelope = _expect_object(decoded, "RPC response")
        if "error" in envelope:
            err = _expect_object(envelope["error"], "RPC error")
            raw_code = err.get("code", -32000)
            code = raw_code if isinstance(raw_code, int) else -32000
            msg = str(err.get("message", "Unknown RPC error"))
            data = err.get("data")
            exc_cls = _ERROR_BY_CODE.get(code)
            if exc_cls is not None:
                err_path = data.get("path") if isinstance(data, dict) else None
                raise exc_cls(msg, path=err_path if isinstance(err_path, str) else None)
            raise FialRPCError(code, msg, data=data)

        return envelope.get("result")

    def ping(self) -> PingResult:
        result = _expect_object(self.call("rpc.ping"), "rpc.ping")
        return {
            "ok": bool(result.get("ok", False)),
            "protocol": str(result.get("protocol", "")),
        }

    def read(self, path: str) -> str:
        """Read UTF-8 text from `path` (or `fial://...` URI)."""
        res = self.read_bytes(path)
        return res.data.decode("utf-8")

    def read_bytes(self, path: str) -> ReadResult:
        """Read raw bytes and opaque metadata from `path`."""
        result = _expect_object(
            self.call("vfs.read", {"path": normalize_path(path), "encoding": "base64"}),
            "vfs.read",
        )
        raw_content = result.get("content")
        if not isinstance(raw_content, str):
            raise FialRPCError(-32603, "Invalid content in vfs.read response")
        data = base64.b64decode(raw_content)
        raw_meta = result.get("metadata")
        return ReadResult(
            path=str(result.get("path", "")),
            data=data,
            metadata=raw_meta if isinstance(raw_meta, dict) else {},
        )

    def write(
        self,
        path: str,
        content: str,
        *,
        metadata: Metadata | None = None,
    ) -> int:
        """Write UTF-8 text (and optional opaque metadata) to `path`."""
        params: JsonObject = {
            "path": normalize_path(path),
            "content": content,
            "encoding": "utf-8",
        }
        if metadata is not None:
            params["metadata"] = metadata
        result = _expect_object(self.call("vfs.write", params), "vfs.write")
        written = result.get("bytes_written", 0)
        return int(written) if isinstance(written, (int, float)) else 0

    def write_bytes(
        self,
        path: str,
        data: bytes,
        *,
        metadata: Metadata | None = None,
    ) -> int:
        """Write raw bytes (and optional opaque metadata) to `path`."""
        params: JsonObject = {
            "path": normalize_path(path),
            "content": base64.b64encode(data).decode("ascii"),
            "encoding": "base64",
        }
        if metadata is not None:
            params["metadata"] = metadata
        result = _expect_object(self.call("vfs.write", params), "vfs.write")
        written = result.get("bytes_written", 0)
        return int(written) if isinstance(written, (int, float)) else 0

    def list(self, path: str = "/") -> list[Entry]:
        """List directory entries at `path`."""
        result = _expect_object(
            self.call("vfs.list", {"path": normalize_path(path)}),
            "vfs.list",
        )
        raw_entries = result.get("entries")
        if not isinstance(raw_entries, list):
            return []
        return [_parse_entry(e) for e in raw_entries if isinstance(e, dict)]

    def stat(self, path: str) -> Entry:
        """Return Entry metadata for `path`, or raise NotFoundError."""
        result = _expect_object(
            self.call("vfs.stat", {"path": normalize_path(path)}),
            "vfs.stat",
        )
        return _parse_entry(result)

    def exists(self, path: str) -> bool:
        """Return True if `path` exists, False otherwise."""
        try:
            self.stat(path)
            return True
        except NotFoundError:
            return False

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        """Delete a file or directory at `path`."""
        result = _expect_object(
            self.call("vfs.delete", {"path": normalize_path(path), "recursive": recursive}),
            "vfs.delete",
        )
        return bool(result.get("deleted", False))
