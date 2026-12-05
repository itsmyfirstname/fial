"""Storage provider interface and domain errors for Fial.

Providers know nothing about JSON-RPC, HTTP, sockets, or application-level
directory conventions. They simply store and retrieve bytes at normalized
POSIX paths.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal


class VFSError(Exception):
    """Base error raised by storage providers and mapped to JSON-RPC errors."""

    code: int = -32000

    def __init__(self, message: str, *, path: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.path = path


class NotFoundError(VFSError):
    code = -32001


class IsADirectoryError(VFSError):
    code = -32002


class InvalidPathError(VFSError):
    code = -32003


class NotADirectoryError(VFSError):
    code = -32004


class PermissionDeniedError(VFSError):
    code = -32005


@dataclass(frozen=True)
class Entry:
    """Metadata for a file or directory in the virtual filesystem."""

    name: str
    path: str
    kind: Literal["file", "dir"]
    size: int = 0
    mtime: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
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
    metadata: dict[str, Any] = field(default_factory=dict)


class VFSProvider(ABC):
    """Abstract storage backend for Fial.

    All `path` arguments passed to a provider are already normalized POSIX paths
    starting with `/` (e.g. `/` or `/foo/bar.txt`).
    """

    @abstractmethod
    def read(self, path: str) -> ReadResult:
        """Read raw bytes and metadata at `path`."""

    @abstractmethod
    def write(
        self,
        path: str,
        data: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Write raw bytes (and optional opaque metadata) to `path`.

        Parent directories are created implicitly. Returns bytes written.
        """

    @abstractmethod
    def list(self, path: str) -> list[Entry]:
        """List direct children of directory `path`."""

    @abstractmethod
    def stat(self, path: str) -> Entry:
        """Return Entry metadata for `path`, or raise NotFoundError."""

    @abstractmethod
    def delete(self, path: str, *, recursive: bool = False) -> bool:
        """Delete a file or directory. Returns True if something was deleted."""
