"""Fial VFS Protocol: URI normalization and JSON-RPC 2.0 dispatcher.

This module is completely agnostic to both transport (HTTP over a Unix socket)
and application directory layout (memory, notes, skills, etc.).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Literal

from .errors import InvalidPathError, VFSError
from .providers.base import VFSProvider
from .types import (
    JsonObject,
    JsonValue,
    RequestId,
    RPCBatchResponse,
    RPCErrorObject,
    RPCErrorResponse,
    RPCRequest,
    RPCResponse,
    RPCSuccessResponse,
)

PROTOCOL_VERSION = "fial-jsonrpc/1.0"
JSONRPC_VERSION = "2.0"

# Standard JSON-RPC 2.0 error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

type RPCHandler = Callable[[JsonObject], JsonValue]
type ChangeListener = Callable[[Literal["write", "delete"], str], None]


def normalize_path(raw: str) -> str:
    """Normalize a `fial://` URI or POSIX path into a canonical `/...` path.

    Examples:
        "fial:///memory/agent1/session1.txt" -> "/memory/agent1/session1.txt"
        "fial://memory/agent1/session1.txt"  -> "/memory/agent1/session1.txt"
        "/notes/today.md"                    -> "/notes/today.md"
        "fial:///"                           -> "/"

    Rejects path traversal (`..`), backslashes, and null bytes.
    """
    if not isinstance(raw, str) or not raw:
        raise InvalidPathError("Path must be a non-empty string")
    if "\x00" in raw or "\\" in raw:
        raise InvalidPathError(f"Illegal character in path: {raw!r}", path=raw)

    path = raw
    if "://" in path:
        scheme, rest = path.split("://", 1)
        if scheme != "fial":
            raise InvalidPathError(f"Unsupported URI scheme {scheme!r} (expected 'fial')", path=raw)
        path = rest

    parts: list[str] = []
    for segment in path.split("/"):
        if segment == "" or segment == ".":
            continue
        if segment == "..":
            raise InvalidPathError(f"Path traversal is not allowed: {raw!r}", path=raw)
        parts.append(segment)

    return "/" + "/".join(parts)


def format_uri(path: str) -> str:
    """Format a normalized path as a canonical `fial://` URI."""
    norm = normalize_path(path)
    return f"fial://{norm}"


def make_request(
    method: str,
    params: JsonObject | None = None,
    request_id: int | str = 1,
) -> RPCRequest:
    """Build a JSON-RPC 2.0 request envelope."""
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": request_id,
        "method": method,
        "params": params or {},
    }


def make_result(request_id: RequestId, result: JsonValue) -> RPCSuccessResponse:
    """Build a JSON-RPC 2.0 success response envelope."""
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": request_id,
        "result": result,
    }


def make_error(
    request_id: RequestId,
    code: int,
    message: str,
    data: JsonValue = None,
) -> RPCErrorResponse:
    """Build a JSON-RPC 2.0 error response envelope."""
    err: RPCErrorObject = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": request_id,
        "error": err,
    }


class FialDispatcher:
    """Dispatches JSON-RPC 2.0 method calls against a VFSProvider."""

    def __init__(self, provider: VFSProvider, *, on_change: ChangeListener | None = None) -> None:
        """Dispatch to `provider`.

        `on_change(op, path)` runs after every successful write, and after every
        delete that removed something.
        """
        self.provider = provider
        self.on_change = on_change
        self._methods: dict[str, RPCHandler] = {
            "rpc.ping": self._handle_ping,
            "vfs.read": self._handle_read,
            "vfs.write": self._handle_write,
            "vfs.list": self._handle_list,
            "vfs.stat": self._handle_stat,
            "vfs.delete": self._handle_delete,
        }

    def dispatch_bytes(self, raw_body: bytes) -> bytes:
        """Decode raw JSON bytes, dispatch, and encode JSON response bytes.

        Returns `b""` when there is nothing to send back (a notification, or a
        batch made up only of notifications).
        """
        try:
            payload: JsonValue = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            resp = make_error(None, PARSE_ERROR, f"Parse error: {exc}")
            return json.dumps(resp).encode("utf-8")

        response = self.dispatch_message(payload)
        if response is None:
            return b""
        return json.dumps(response).encode("utf-8")

    def dispatch_message(self, payload: object) -> RPCResponse | RPCBatchResponse | None:
        """Dispatch a decoded JSON-RPC 2.0 message: one request object or a batch array.

        Returns `None` when nothing should be sent back.
        """
        if not isinstance(payload, list):
            return self.dispatch(payload)
        if not payload:
            return make_error(None, INVALID_REQUEST, "Batch must not be empty")

        responses: RPCBatchResponse = []
        for item in payload:
            response = self.dispatch(item)
            if response is not None:
                responses.append(response)
        return responses or None

    def dispatch(self, payload: object) -> RPCResponse | None:
        """Dispatch a single decoded JSON-RPC 2.0 request object.

        Returns `None` for a notification: a valid request object with no `id`
        member. Notifications are executed but never answered, even on failure.
        An invalid request object always gets an error response.
        """
        if not isinstance(payload, dict):
            return make_error(None, INVALID_REQUEST, "Request must be a JSON object")

        raw_id = payload.get("id")
        req_id: RequestId = raw_id if isinstance(raw_id, (int, str)) else None
        if payload.get("jsonrpc") != JSONRPC_VERSION:
            return make_error(req_id, INVALID_REQUEST, "Invalid or missing jsonrpc version")

        method = payload.get("method")
        if not isinstance(method, str):
            return make_error(req_id, INVALID_REQUEST, "Method must be a string")

        response = self._call(req_id, method, payload.get("params", {}))
        if "id" not in payload:
            return None
        return response

    def _call(self, req_id: RequestId, method: str, params: object) -> RPCResponse:
        if not isinstance(params, dict):
            return make_error(req_id, INVALID_PARAMS, "Params must be a JSON object")

        handler = self._methods.get(method)
        if handler is None:
            return make_error(req_id, METHOD_NOT_FOUND, f"Unknown method: {method}")

        try:
            result = handler(params)
            return make_result(req_id, result)
        except VFSError as exc:
            data: JsonValue = {"path": exc.path} if exc.path else None
            return make_error(req_id, exc.code, exc.message, data=data)
        except (KeyError, TypeError, ValueError) as exc:
            return make_error(req_id, INVALID_PARAMS, f"Invalid params: {exc}")
        except Exception as exc:  # pragma: no cover - defensive fallback
            return make_error(req_id, INTERNAL_ERROR, f"Internal error: {exc}")

    def _require_path(self, params: JsonObject, default: str | None = None) -> str:
        raw = params.get("path", default)
        if not isinstance(raw, str):
            raise ValueError("Missing or non-string required parameter 'path'")
        return normalize_path(raw)

    def _handle_ping(self, _params: JsonObject) -> JsonObject:
        return {"ok": True, "protocol": PROTOCOL_VERSION}

    def _handle_read(self, params: JsonObject) -> JsonObject:
        path = self._require_path(params)
        encoding = params.get("encoding", "utf-8")
        if encoding not in ("utf-8", "base64"):
            raise ValueError(f"Unsupported encoding: {encoding!r}")

        res = self.provider.read(path)
        if encoding == "base64":
            content = base64.b64encode(res.data).decode("ascii")
        else:
            try:
                content = res.data.decode("utf-8")
            except UnicodeDecodeError:
                encoding = "base64"
                content = base64.b64encode(res.data).decode("ascii")

        return {
            "path": res.path,
            "content": content,
            "encoding": encoding,
            "metadata": res.metadata,
        }

    def _handle_write(self, params: JsonObject) -> JsonObject:
        path = self._require_path(params)
        raw_content = params.get("content")
        if not isinstance(raw_content, str):
            raise ValueError("Missing or non-string parameter 'content'")

        encoding = params.get("encoding", "utf-8")
        if encoding == "utf-8":
            data = raw_content.encode("utf-8")
        elif encoding == "base64":
            data = base64.b64decode(raw_content)
        else:
            raise ValueError(f"Unsupported encoding: {encoding!r}")

        raw_metadata = params.get("metadata")
        if raw_metadata is not None and not isinstance(raw_metadata, dict):
            raise ValueError("Parameter 'metadata' must be a JSON object")

        written = self.provider.write(path, data, metadata=raw_metadata)
        if self.on_change is not None:
            self.on_change("write", path)
        return {"path": path, "bytes_written": written}

    def _handle_list(self, params: JsonObject) -> JsonObject:
        path = self._require_path(params, default="/")
        entries: list[JsonValue] = [e.to_json() for e in self.provider.list(path)]
        return {"path": path, "entries": entries}

    def _handle_stat(self, params: JsonObject) -> JsonObject:
        path = self._require_path(params)
        entry = self.provider.stat(path)
        return entry.to_json()

    def _handle_delete(self, params: JsonObject) -> JsonObject:
        path = self._require_path(params)
        recursive = bool(params.get("recursive", False))
        deleted = self.provider.delete(path, recursive=recursive)
        if deleted and self.on_change is not None:
            self.on_change("delete", path)
        return {"path": path, "deleted": deleted}
