"""Stdlib JSON-RPC 2.0 client for Fial over Unix sockets or HTTP(S)."""

from __future__ import annotations

import base64
import http.client
import itertools
import json
import os
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .protocol import make_request, normalize_path
from .providers.base import (
    Entry,
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    ReadResult,
    VFSError,
)
from .server import DEFAULT_ENDPOINT

_ERROR_BY_CODE: dict[int, type[VFSError]] = {
    NotFoundError.code: NotFoundError,
    IsADirectoryError.code: IsADirectoryError,
    InvalidPathError.code: InvalidPathError,
    NotADirectoryError.code: NotADirectoryError,
    PermissionDeniedError.code: PermissionDeniedError,
}


class FialRPCError(VFSError):
    """Raised when the Fial server returns an unmapped JSON-RPC error."""

    def __init__(self, code: int, message: str, *, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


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
        headers: dict[str, str] | None = None,
    ) -> None:
        self.endpoint = endpoint or os.environ.get("FIAL_HOST") or DEFAULT_ENDPOINT
        self.timeout = timeout
        self.extra_headers = dict(headers) if headers else {}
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

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Send a raw JSON-RPC 2.0 request and return the `result` payload."""
        req_id = next(self._ids)
        body = json.dumps(make_request(method, params, request_id=req_id)).encode("utf-8")
        headers = {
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

        decoded = json.loads(raw.decode("utf-8"))
        if "error" in decoded:
            err = decoded["error"]
            code = err.get("code", -32000)
            msg = err.get("message", "Unknown RPC error")
            data = err.get("data")
            exc_cls = _ERROR_BY_CODE.get(code)
            if exc_cls is not None:
                path = data.get("path") if isinstance(data, dict) else None
                raise exc_cls(msg, path=path)
            raise FialRPCError(code, msg, data=data)

        return decoded["result"]

    def ping(self) -> dict[str, Any]:
        return self.call("rpc.ping")

    def read(self, path: str) -> str:
        """Read UTF-8 text from `path` (or `fial://...` URI)."""
        res = self.read_bytes(path)
        return res.data.decode("utf-8")

    def read_bytes(self, path: str) -> ReadResult:
        """Read raw bytes and opaque metadata from `path`."""
        result = self.call("vfs.read", {"path": normalize_path(path), "encoding": "base64"})
        data = base64.b64decode(result["content"])
        return ReadResult(
            path=result["path"],
            data=data,
            metadata=result.get("metadata", {}),
        )

    def write(
        self,
        path: str,
        content: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Write UTF-8 text (and optional opaque metadata) to `path`."""
        params: dict[str, Any] = {
            "path": normalize_path(path),
            "content": content,
            "encoding": "utf-8",
        }
        if metadata is not None:
            params["metadata"] = metadata
        result = self.call("vfs.write", params)
        return int(result["bytes_written"])

    def write_bytes(
        self,
        path: str,
        data: bytes,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Write raw bytes (and optional opaque metadata) to `path`."""
        params: dict[str, Any] = {
            "path": normalize_path(path),
            "content": base64.b64encode(data).decode("ascii"),
            "encoding": "base64",
        }
        if metadata is not None:
            params["metadata"] = metadata
        result = self.call("vfs.write", params)
        return int(result["bytes_written"])

    def list(self, path: str = "/") -> list[Entry]:
        """List directory entries at `path`."""
        result = self.call("vfs.list", {"path": normalize_path(path)})
        return [
            Entry(
                name=e["name"],
                path=e["path"],
                kind=e["kind"],
                size=e.get("size", 0),
                mtime=e.get("mtime", 0.0),
                metadata=e.get("metadata", {}),
            )
            for e in result["entries"]
        ]

    def stat(self, path: str) -> Entry:
        """Return Entry metadata for `path`, or raise NotFoundError."""
        e = self.call("vfs.stat", {"path": normalize_path(path)})
        return Entry(
            name=e["name"],
            path=e["path"],
            kind=e["kind"],
            size=e.get("size", 0),
            mtime=e.get("mtime", 0.0),
            metadata=e.get("metadata", {}),
        )

    def exists(self, path: str) -> bool:
        """Return True if `path` exists, False otherwise."""
        try:
            self.stat(path)
            return True
        except NotFoundError:
            return False

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        """Delete a file or directory at `path`."""
        result = self.call(
            "vfs.delete",
            {"path": normalize_path(path), "recursive": recursive},
        )
        return bool(result["deleted"])
