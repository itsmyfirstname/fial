"""Typed, validated dataclasses for Fial CLI subcommands.

Serializes raw `argparse.Namespace` objects into frozen dataclasses with
field-level and cross-field validation in `__post_init__`, eliminating untyped
`Namespace` attribute access across the CLI.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass

from .errors import CLIValidationError, InvalidPathError
from .events import parse_namespace
from .protocol import normalize_path
from .server import DEFAULT_ENDPOINT, parse_listen_address
from .types import Metadata, ProviderName

_VALID_PROVIDERS: frozenset[str] = frozenset({"local", "memory", "gcs", "s3", "nfs", "smb"})
_VALID_HOST_SCHEMES: tuple[str, ...] = ("unix://",)


def _validate_host(host: str | None) -> None:
    # With no --host, the client falls back to $FIAL_HOST, so check that too.
    source, value = (
        ("--host", host) if host is not None else ("FIAL_HOST", os.environ.get("FIAL_HOST"))
    )
    if value and not value.startswith(_VALID_HOST_SCHEMES):
        raise CLIValidationError(
            f"Invalid {source} {value!r}: fiald is reached through its Unix socket only "
            "(expected unix:///path/to/fial.sock)"
        )


def _validate_path(path: str) -> str:
    try:
        return normalize_path(path)
    except InvalidPathError as exc:
        raise CLIValidationError(f"Invalid path {path!r}: {exc.message}") from exc


def _parse_metadata_json(raw: str | None) -> Metadata | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CLIValidationError(f"Invalid --meta JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CLIValidationError('--meta must be a JSON object (e.g. \'{"tag": "demo"}\')')
    return parsed


@dataclass(frozen=True)
class DaemonArgs:
    listen: str = DEFAULT_ENDPOINT
    provider: ProviderName = "local"
    root: str = "./fial_storage"
    subdir: str = ""
    no_require_mount: bool = False
    bucket: str | None = None
    prefix: str = ""
    endpoint: str | None = None
    region: str = "us-east-1"
    quiet: bool = False

    def __post_init__(self) -> None:
        if self.provider not in _VALID_PROVIDERS:
            raise CLIValidationError(f"Unknown provider: {self.provider!r}")

        try:
            parse_listen_address(self.listen)
        except ValueError as exc:
            raise CLIValidationError(str(exc)) from exc

        if self.provider in ("gcs", "s3") and not self.bucket:
            raise CLIValidationError(f"--bucket is required when --provider={self.provider}")

        if self.provider in ("local", "nfs", "smb") and not self.root.strip():
            raise CLIValidationError(f"--root cannot be empty when --provider={self.provider}")

        if self.endpoint is not None and not self.endpoint.startswith(("http://", "https://")):
            raise CLIValidationError(
                f"Invalid --endpoint {self.endpoint!r}: expected http://... or https://..."
            )

        if self.provider == "s3" and not self.region.strip():
            raise CLIValidationError("--region cannot be empty when --provider=s3")


@dataclass(frozen=True)
class PingArgs:
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)


@dataclass(frozen=True)
class LsArgs:
    path: str = "/"
    as_json: bool = False
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)
        object.__setattr__(self, "path", _validate_path(self.path))


@dataclass(frozen=True)
class ReadArgs:
    path: str
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)
        object.__setattr__(self, "path", _validate_path(self.path))


@dataclass(frozen=True)
class WriteArgs:
    path: str
    content: str | None = None
    metadata: Metadata | None = None
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)
        object.__setattr__(self, "path", _validate_path(self.path))


@dataclass(frozen=True)
class StatArgs:
    path: str
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)
        object.__setattr__(self, "path", _validate_path(self.path))


@dataclass(frozen=True)
class RmArgs:
    path: str
    recursive: bool = False
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)
        object.__setattr__(self, "path", _validate_path(self.path))


@dataclass(frozen=True)
class WatchArgs:
    namespace: str
    last_event_id: str | None = None
    host: str | None = None

    def __post_init__(self) -> None:
        _validate_host(self.host)
        try:
            object.__setattr__(self, "namespace", parse_namespace(self.namespace))
        except InvalidPathError as exc:
            raise CLIValidationError(exc.message) from exc


type CLICommand = (
    DaemonArgs | PingArgs | LsArgs | ReadArgs | WriteArgs | StatArgs | RmArgs | WatchArgs
)


def _str(ns: argparse.Namespace, name: str, default: str = "") -> str:
    val = getattr(ns, name, default)
    return val if isinstance(val, str) else default


def _opt_str(ns: argparse.Namespace, name: str) -> str | None:
    val = getattr(ns, name, None)
    return val if isinstance(val, str) else None


def _bool(ns: argparse.Namespace, name: str) -> bool:
    return bool(getattr(ns, name, False))


def _provider(ns: argparse.Namespace) -> ProviderName:
    raw = _str(ns, "provider", "local")
    if raw == "local":
        return "local"
    if raw == "memory":
        return "memory"
    if raw == "gcs":
        return "gcs"
    if raw == "s3":
        return "s3"
    if raw == "nfs":
        return "nfs"
    if raw == "smb":
        return "smb"
    raise CLIValidationError(f"Unknown provider: {raw!r}")


def from_namespace(ns: argparse.Namespace) -> CLICommand:
    """Convert a parsed `argparse.Namespace` into a validated `CLICommand` dataclass."""
    command = _str(ns, "command")
    host = _opt_str(ns, "host")

    match command:
        case "daemon":
            return DaemonArgs(
                listen=_str(ns, "listen", DEFAULT_ENDPOINT),
                provider=_provider(ns),
                root=_str(ns, "root", "./fial_storage"),
                subdir=_str(ns, "subdir", ""),
                no_require_mount=_bool(ns, "no_require_mount"),
                bucket=_opt_str(ns, "bucket"),
                prefix=_str(ns, "prefix", ""),
                endpoint=_opt_str(ns, "endpoint"),
                region=_str(ns, "region", "us-east-1"),
                quiet=_bool(ns, "quiet"),
            )
        case "ping":
            return PingArgs(host=host)
        case "ls":
            return LsArgs(
                path=_str(ns, "path", "/"),
                as_json=_bool(ns, "json"),
                host=host,
            )
        case "read":
            return ReadArgs(path=_str(ns, "path"), host=host)
        case "write":
            return WriteArgs(
                path=_str(ns, "path"),
                content=_opt_str(ns, "content"),
                metadata=_parse_metadata_json(_opt_str(ns, "meta")),
                host=host,
            )
        case "stat":
            return StatArgs(path=_str(ns, "path"), host=host)
        case "rm":
            return RmArgs(
                path=_str(ns, "path"),
                recursive=_bool(ns, "recursive"),
                host=host,
            )
        case "watch":
            return WatchArgs(
                namespace=_str(ns, "namespace"),
                last_event_id=_opt_str(ns, "last_event_id"),
                host=host,
            )
        case _:
            raise CLIValidationError(f"Unknown command: {command!r}")
