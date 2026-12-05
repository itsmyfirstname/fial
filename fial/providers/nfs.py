"""NFS storage provider for OS-mounted NFSv3/NFSv4 shares.

Builds on `LocalProvider` (atomic temp-file writes, path-escape protection,
and `.fial_meta/` metadata storage) while adding:
  1. Active NFS mount verification against `/proc/mounts` (or a custom
     `mounts_file`) so operations fail fast instead of silently writing to the
     local root filesystem if the NAS share drops.
  2. Automatic retry logic for transient NFS `ESTALE` / `EAGAIN` errors.
"""

from __future__ import annotations

import errno
import re
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from .base import (
    Entry,
    InvalidPathError,
    PermissionDeniedError,
    ReadResult,
    VFSError,
)
from .local import LocalProvider

_T = TypeVar("_T")

_NFS_FSTYPES: frozenset[str] = frozenset({"nfs", "nfs4"})

_TRANSIENT_ERRNOS: frozenset[int] = frozenset(
    code
    for name in ("ESTALE", "EAGAIN", "EWOULDBLOCK")
    if (code := getattr(errno, name, None)) is not None
)

_OCTAL_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


def _unescape_mount_field(value: str) -> str:
    """Decode octal escape sequences used in `/proc/mounts` (e.g. `\\040`)."""
    return _OCTAL_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 8)), value)


class NFSProvider(LocalProvider):
    """Stores files on an OS-mounted NFS share (e.g. `/mnt/nas/fial`).

    When `require_mount=True` (the default), verifies that `mount_path` is
    backed by an active `nfs` or `nfs4` mount in `mounts_file` both at
    initialization and before each storage operation.
    """

    def __init__(
        self,
        mount_path: str | Path,
        *,
        subdir: str = "",
        require_mount: bool = True,
        retries: int = 2,
        retry_delay: float = 0.05,
        mounts_file: str | Path = "/proc/mounts",
    ) -> None:
        if retries < 0:
            raise ValueError("retries must be >= 0")
        if retry_delay < 0:
            raise ValueError("retry_delay must be >= 0")

        self.mount_path = Path(mount_path).expanduser().resolve()
        self.subdir = subdir.strip("/")
        self.require_mount = require_mount
        self.retries = retries
        self.retry_delay = retry_delay
        self._mounts_file = Path(mounts_file)

        storage_root = (
            (self.mount_path / self.subdir).resolve()
            if self.subdir
            else self.mount_path
        )
        try:
            storage_root.relative_to(self.mount_path)
        except ValueError as exc:
            raise InvalidPathError(
                f"Subdir escapes mount_path: {subdir}",
                path=subdir,
            ) from exc

        if self.require_mount:
            self._ensure_mounted(path="/")

        parent = super()
        self._run_with_retry("/", lambda: parent.__init__(storage_root))

    def mount_info(self) -> dict[str, Any] | None:
        """Return active NFS mount details backing `mount_path`, or `None`.

        Inspects `mounts_file` and selects the most specific (deepest) mount
        covering `mount_path`. Returns `None` if `mounts_file` cannot be read,
        no mount matches, or the backing mount's fstype is not `nfs`/`nfs4`.
        """
        try:
            lines = self._mounts_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None

        best_match: dict[str, Any] | None = None
        best_depth = -1

        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 4:
                continue

            source = _unescape_mount_field(parts[0])
            mountpoint_raw = _unescape_mount_field(parts[1])
            fstype = parts[2]
            options_raw = parts[3]

            try:
                mountpoint = Path(mountpoint_raw).resolve()
            except OSError:
                continue

            try:
                self.mount_path.relative_to(mountpoint)
            except ValueError:
                continue

            depth = len(mountpoint.parts)
            if depth >= best_depth:
                best_depth = depth
                best_match = {
                    "source": source,
                    "mountpoint": str(mountpoint),
                    "fstype": fstype,
                    "options": options_raw.split(",") if options_raw else [],
                }

        if best_match is None or best_match["fstype"] not in _NFS_FSTYPES:
            return None
        return best_match

    def is_mounted(self) -> bool:
        """Return `True` if `mount_path` is backed by an active NFS mount."""
        return self.mount_info() is not None

    def _ensure_mounted(self, *, path: str | None = None) -> None:
        if not self.is_mounted():
            raise PermissionDeniedError(
                f"NFS share is not mounted at {self.mount_path} "
                f"(checked {self._mounts_file})",
                path=path,
            )

    def _run_with_retry(self, path: str, operation: Callable[[], _T]) -> _T:
        if self.require_mount:
            self._ensure_mounted(path=path)

        attempts = self.retries + 1
        for attempt in range(attempts):
            try:
                return operation()
            except OSError as exc:
                if exc.errno in _TRANSIENT_ERRNOS:
                    if attempt < self.retries:
                        if self.retry_delay > 0:
                            time.sleep(self.retry_delay)
                        continue
                    raise VFSError(
                        f"NFS operation failed after {attempts} attempts: {exc}",
                        path=path,
                    ) from exc
                if exc.errno in (errno.EACCES, errno.EPERM):
                    raise PermissionDeniedError(str(exc), path=path) from exc
                raise VFSError(f"NFS I/O error: {exc}", path=path) from exc

        raise AssertionError("unreachable")  # pragma: no cover

    def read(self, path: str) -> ReadResult:
        parent = super()
        return self._run_with_retry(path, lambda: parent.read(path))

    def write(
        self,
        path: str,
        data: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        parent = super()
        return self._run_with_retry(
            path, lambda: parent.write(path, data, metadata=metadata)
        )

    def list(self, path: str) -> list[Entry]:
        parent = super()
        return self._run_with_retry(path, lambda: parent.list(path))

    def stat(self, path: str) -> Entry:
        parent = super()
        return self._run_with_retry(path, lambda: parent.stat(path))

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        parent = super()
        return self._run_with_retry(
            path, lambda: parent.delete(path, recursive=recursive)
        )
