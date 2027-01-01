"""Stdlib JSON-RPC 2.0 client for Fial over a Unix domain socket."""

from __future__ import annotations

import base64
import http.client
import itertools
import json
import os
import socket
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

from .errors import (
    FialRPCError,
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    VFSError,
)
from .events import ChangeEvent, decode_sse, parse_namespace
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

    def __init__(self, socket_path: str | Path, timeout: float | None = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class FialClient:
    """Client for talking to a `fiald` server over its `unix://` socket."""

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

    def _socket_path(self) -> Path:
        if not self.endpoint.startswith("unix://"):
            raise ValueError(
                f"Unsupported Fial endpoint {self.endpoint!r}: fiald is reached through its "
                "Unix socket only (expected unix:///path/to/fial.sock)"
            )
        return Path(self.endpoint[len("unix://") :]).expanduser()

    def _open_connection(self) -> tuple[http.client.HTTPConnection, str]:
        return _UnixHTTPConnection(self._socket_path(), timeout=self.timeout), "/rpc"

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

    def watch(
        self,
        namespace: str,
        *,
        last_event_id: str | None = None,
        idle_timeout: float | None = None,
    ) -> Iterator[ChangeEvent]:
        """Yield change events for one top-level namespace until the stream ends.

        `namespace` is `fial`, `/fial`, `fial:///fial/`, or `/` for files at the
        root. The first event is always `ready` (or `resync` then `ready` when
        `last_event_id` can no longer be replayed). Pass the id of the last
        event you handled as `last_event_id` to pick up where you left off.

        `idle_timeout` bounds how long to wait for any bytes, keepalives
        included; the daemon sends a keepalive every 15 seconds by default.
        With `None` the stream waits indefinitely.
        """
        ns = parse_namespace(namespace)
        query = urllib.parse.urlencode({"ns": ns})
        headers: HTTPHeaders = {"Accept": "text/event-stream", **self.extra_headers}
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id

        conn = _UnixHTTPConnection(self._socket_path(), timeout=idle_timeout)
        try:
            conn.request("GET", f"/events?{query}", headers=headers)
            resp = conn.getresponse()
            if resp.status >= 400:
                raw = resp.read()
                raise FialRPCError(
                    -32099,
                    f"HTTP {resp.status}: {raw.decode('utf-8', errors='replace')}",
                )
            yield from decode_sse(iter(resp.readline, b""))
        finally:
            conn.close()
