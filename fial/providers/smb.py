"""SMB/CIFS storage provider for OS-mounted network shares."""

from __future__ import annotations

import errno
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from ..types import Metadata, SMBMountInfo
from .base import Entry, InvalidPathError, ReadResult, VFSError
from .local import LocalProvider

_T = TypeVar("_T")

_SMB_FSTYPES: frozenset[str] = frozenset({"cifs", "smb3", "smbfs"})
_SMB_ILLEGAL_CHARS: frozenset[str] = frozenset('<>:"|?*\\')
_TRANSIENT_ERRNOS: frozenset[int] = frozenset(
    code
    for name in ("EHOSTDOWN", "EAGAIN", "ESTALE", "EIO")
    if (code := getattr(errno, name, None)) is not None
)
_OCTAL_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


def _unescape_mount_field(value: str) -> str:
    """Decode octal escape sequences used in /proc/mounts (e.g. \\040 -> space)."""
    return _OCTAL_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), value)


class SMBProvider(LocalProvider):
    """Stores files on an OS-mounted SMB/CIFS share (e.g. `/mnt/nas/smb_fial`).

    Builds on :class:`LocalProvider` for atomic writes, path-escape protection,
    and `.fial_meta/` metadata storage, while adding:

    - Active SMB/CIFS mount verification against `mounts_file` (`/proc/mounts`)
      to prevent silently writing to local disk if the share is unmounted.
    - SMB-illegal filename character validation before touching the mount.
    - Short-backoff retries on transient SMB/CIFS I/O errors.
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
            raise ValueError(f"retries must be >= 0, got {retries}")
        if retry_delay < 0:
            raise ValueError(f"retry_delay must be >= 0, got {retry_delay}")

        self.mount_path = Path(mount_path).expanduser().resolve()
        self.subdir = subdir.strip("/")
        self.require_mount = require_mount
        self.retries = retries
        self.retry_delay = retry_delay
        self.mounts_file = Path(mounts_file)

        if self.subdir:
            self._validate_smb_path("/" + self.subdir)
            root = (self.mount_path / self.subdir).resolve()
            try:
                root.relative_to(self.mount_path)
            except ValueError as exc:
                raise InvalidPathError(
                    f"subdir escapes mount_path: {subdir}",
                    path=subdir,
                ) from exc
        else:
            root = self.mount_path

        if self.require_mount:
            self._ensure_mounted()

        self._with_retry(lambda: super(SMBProvider, self).__init__(root))

    def mount_info(self) -> SMBMountInfo | None:
        """Return mount metadata if `mount_path` is backed by an active SMB/CIFS mount."""
        try:
            content = self.mounts_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

        best_match: SMBMountInfo | None = None
        best_depth = -1

        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 4:
                continue

            device = _unescape_mount_field(parts[0])
            mountpoint_str = _unescape_mount_field(parts[1])
            fstype = parts[2]
            options = parts[3]

            mp_path = Path(mountpoint_str).resolve()
            if self.mount_path == mp_path or mp_path in self.mount_path.parents:
                depth = len(mp_path.parts)
                if depth >= best_depth:
                    best_depth = depth
                    best_match = {
                        "device": device,
                        "mountpoint": mountpoint_str,
                        "fstype": fstype,
                        "options": options.split(",") if options else [],
                    }

        if best_match is None:
            return None
        if best_match["fstype"].lower() not in _SMB_FSTYPES:
            return None
        return best_match

    def is_mounted(self) -> bool:
        """Return True if `mount_path` is currently backed by an SMB/CIFS mount."""
        return self.mount_info() is not None

    def _ensure_mounted(self, *, path: str | None = None) -> None:
        if not self.is_mounted():
            raise VFSError(
                f"SMB/CIFS share is not mounted at {self.mount_path} (checked {self.mounts_file})",
                path=path,
            )

    def _validate_smb_path(self, path: str) -> None:
        for segment in path.strip("/").split("/"):
            if not segment:
                continue
            for ch in segment:
                if ch in _SMB_ILLEGAL_CHARS or ord(ch) < 32:
                    raise InvalidPathError(
                        f"Path contains SMB-illegal character {ch!r}: {path}",
                        path=path,
                    )

    def _with_retry(self, op: Callable[[], _T], *, path: str | None = None) -> _T:
        last_exc: OSError | None = None
        for attempt in range(self.retries + 1):
            try:
                return op()
            except OSError as exc:
                if exc.errno not in _TRANSIENT_ERRNOS:
                    raise
                last_exc = exc
                if attempt < self.retries and self.retry_delay > 0:
                    time.sleep(self.retry_delay * (2**attempt))
        assert last_exc is not None
        raise VFSError(
            f"SMB operation failed after {self.retries + 1} attempts: {last_exc}",
            path=path,
        ) from last_exc

    def read(self, path: str) -> ReadResult:
        self._validate_smb_path(path)
        if self.require_mount:
            self._ensure_mounted(path=path)
        return self._with_retry(
            lambda: super(SMBProvider, self).read(path),
            path=path,
        )

    def write(
        self,
        path: str,
        data: bytes,
        metadata: Metadata | None = None,
    ) -> int:
        self._validate_smb_path(path)
        if self.require_mount:
            self._ensure_mounted(path=path)
        return self._with_retry(
            lambda: super(SMBProvider, self).write(path, data, metadata),
            path=path,
        )

    def list(self, path: str) -> list[Entry]:
        self._validate_smb_path(path)
        if self.require_mount:
            self._ensure_mounted(path=path)
        return self._with_retry(
            lambda: super(SMBProvider, self).list(path),
            path=path,
        )

    def stat(self, path: str) -> Entry:
        self._validate_smb_path(path)
        if self.require_mount:
            self._ensure_mounted(path=path)
        return self._with_retry(
            lambda: super(SMBProvider, self).stat(path),
            path=path,
        )

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        self._validate_smb_path(path)
        if self.require_mount:
            self._ensure_mounted(path=path)
        return self._with_retry(
            lambda: super(SMBProvider, self).delete(path, recursive=recursive),
            path=path,
        )
