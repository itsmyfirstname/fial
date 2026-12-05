"""Custom exception hierarchy for Fial VFS and JSON-RPC 2.0."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .types import JsonValue


class FialError(Exception):
    """Base exception for all Fial errors."""


class CLIValidationError(FialError):
    """Raised when parsed CLI arguments fail field or cross-field validation."""


class VFSError(FialError):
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


class FialRPCError(VFSError):
    """Raised when the Fial server returns an unmapped JSON-RPC error."""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        data: JsonValue = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data
