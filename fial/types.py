"""Shared Python 3.13 type aliases, TypedDicts, and dataclasses for Fial."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

# ---------------------------------------------------------------------------
# PEP 695 recursive JSON & HTTP type aliases
# ---------------------------------------------------------------------------

type JsonPrimitive = str | int | float | bool | None
type JsonValue = JsonPrimitive | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]
type Metadata = dict[str, JsonValue]

type RequestId = int | str | None
type EntryKind = Literal["file", "dir"]
type ContentEncoding = Literal["utf-8", "base64"]
type ProviderName = Literal["local", "memory", "gcs", "s3", "nfs", "smb"]

type HTTPHeaders = dict[str, str]
type QueryParams = dict[str, str]
type HTTPResponse = tuple[int, HTTPHeaders, bytes]
type TransportFn = Callable[
    [str, str, QueryParams, HTTPHeaders, bytes | None],
    HTTPResponse,
]


# ---------------------------------------------------------------------------
# Listen address models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UnixListenAddress:
    """Unix Domain Socket listen target (e.g. `unix://~/.fial/fial.sock`)."""

    path: Path


@dataclass(frozen=True)
class TCPListenAddress:
    """TCP/HTTP listen target (e.g. `http://127.0.0.1:7331`)."""

    host: str
    port: int


type ListenAddress = UnixListenAddress | TCPListenAddress


# ---------------------------------------------------------------------------
# VFS domain models
# ---------------------------------------------------------------------------


class EntryDict(TypedDict):
    name: str
    path: str
    kind: EntryKind
    size: int
    mtime: float
    metadata: Metadata


@dataclass(frozen=True)
class Entry:
    """Metadata for a file or directory in the virtual filesystem."""

    name: str
    path: str
    kind: EntryKind
    size: int = 0
    mtime: float = 0.0
    metadata: Metadata = field(default_factory=dict)

    def to_dict(self) -> EntryDict:
        return {
            "name": self.name,
            "path": self.path,
            "kind": self.kind,
            "size": self.size,
            "mtime": self.mtime,
            "metadata": self.metadata,
        }

    def to_json(self) -> JsonObject:
        return {
            "name": self.name,
            "path": self.path,
            "kind": self.kind,
            "size": self.size,
            "mtime": self.mtime,
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class ReadResult:
    """Raw bytes and opaque metadata returned from a provider read."""

    path: str
    data: bytes
    metadata: Metadata = field(default_factory=dict)


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 wire envelopes
# ---------------------------------------------------------------------------


class RPCRequest(TypedDict):
    jsonrpc: str
    id: RequestId
    method: str
    params: JsonObject


class RPCErrorObject(TypedDict):
    code: int
    message: str
    data: NotRequired[JsonValue]


class RPCSuccessResponse(TypedDict):
    jsonrpc: str
    id: RequestId
    result: JsonValue


class RPCErrorResponse(TypedDict):
    jsonrpc: str
    id: RequestId
    error: RPCErrorObject


type RPCResponse = RPCSuccessResponse | RPCErrorResponse
type RPCBatchResponse = list[RPCResponse]


class PingResult(TypedDict):
    ok: bool
    protocol: str


# ---------------------------------------------------------------------------
# Provider-specific structured models
# ---------------------------------------------------------------------------


class NFSMountInfo(TypedDict):
    source: str
    mountpoint: str
    fstype: str
    options: list[str]


class SMBMountInfo(TypedDict):
    device: str
    mountpoint: str
    fstype: str
    options: list[str]


@dataclass(frozen=True)
class S3ObjectSummary:
    """Parsed `<Contents>` entry from an S3 ListObjectsV2 XML response."""

    key: str
    size: int = 0
    mtime: float = 0.0
