"""Storage provider interface for Fial.

Providers know nothing about JSON-RPC, HTTP, sockets, or application-level
directory conventions. They simply store and retrieve bytes at normalized
POSIX paths.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..errors import (
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    VFSError,
)
from ..types import Entry, Metadata, ReadResult

__all__ = [
    "Entry",
    "InvalidPathError",
    "IsADirectoryError",
    "NotADirectoryError",
    "NotFoundError",
    "PermissionDeniedError",
    "ReadResult",
    "VFSError",
    "VFSProvider",
]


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
        metadata: Metadata | None = None,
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
