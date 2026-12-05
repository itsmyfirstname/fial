"""Pluggable storage providers for Fial."""

from .base import (
    Entry,
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    ReadResult,
    VFSError,
    VFSProvider,
)
from .gcs import GCSProvider
from .local import LocalProvider
from .memory import MemoryProvider
from .nfs import NFSProvider
from .s3 import S3Provider, sign_s3_request
from .smb import SMBProvider

__all__ = [
    "Entry",
    "GCSProvider",
    "InvalidPathError",
    "IsADirectoryError",
    "LocalProvider",
    "MemoryProvider",
    "NFSProvider",
    "NotADirectoryError",
    "NotFoundError",
    "PermissionDeniedError",
    "ReadResult",
    "S3Provider",
    "SMBProvider",
    "VFSError",
    "VFSProvider",
    "sign_s3_request",
]
