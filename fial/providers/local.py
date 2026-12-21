"""Local filesystem provider (also the base for the NFS and SMB providers)."""

from __future__ import annotations

import builtins
import errno
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from ..types import Metadata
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

_T = TypeVar("_T")

_META_DIR_NAME = ".fial_meta"
_TMP_PREFIX = ".fial_tmp_"

# Metadata layout v2: inside `.fial_meta/`, every directory of the user's path
# gets a `.d` suffix and every file's metadata gets a `.json` suffix, so the two
# namespaces can never collide (`/a` -> `a.json`, `/a.json/b` -> `a.json.d/b.json`).
# `LAYOUT` has neither suffix, so it can't collide with either.
_META_LAYOUT_FILE = "LAYOUT"
_META_LAYOUT_VERSION = "2"
_META_DIR_SUFFIX = ".d"
_META_FILE_SUFFIX = ".json"

_DEFAULT_NAME_MAX = 255


class LocalProvider(VFSProvider):
    """Stores files on a local directory (or any OS-mounted filesystem).

    Opaque metadata is stored in a hidden `.fial_meta/` tree inside `root` so
    user files remain untouched plain files on disk.

    Every public operation runs through `_run`, which turns `OSError` into the
    matching `VFSError`. Subclasses override `_run` to add mount checks or
    retries around the raw filesystem work.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._meta_root = self.root / _META_DIR_NAME
        self._ensure_meta_layout()

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------

    def _translate_os_error(self, exc: OSError, path: str) -> VFSError:
        """Map an `OSError` from the filesystem to the matching `VFSError`."""
        match exc.errno:
            case errno.ENOENT:
                return NotFoundError(f"Path not found: {path}", path=path)
            case errno.ENOTDIR:
                return NotADirectoryError(f"Not a directory: {path}", path=path)
            case errno.EISDIR:
                return IsADirectoryError(f"Is a directory: {path}", path=path)
            case errno.EACCES | errno.EPERM | errno.EROFS:
                return PermissionDeniedError(f"Permission denied: {path}", path=path)
            case errno.ENAMETOOLONG:
                return InvalidPathError(f"Path component too long: {path}", path=path)
            case errno.ENOTEMPTY:
                return IsADirectoryError(f"Directory is not empty: {path}", path=path)
            case _:
                return VFSError(f"I/O error: {exc}", path=path)

    def _run(self, path: str, op: Callable[[], _T]) -> _T:
        """Run one filesystem operation, translating `OSError` to `VFSError`."""
        try:
            return op()
        except OSError as exc:
            raise self._translate_os_error(exc, path) from exc

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------

    def _resolve(self, path: str) -> Path:
        rel = path.lstrip("/")
        if rel == _META_DIR_NAME or rel.startswith(_META_DIR_NAME + "/"):
            raise InvalidPathError(f"Reserved path: {path}", path=path)
        full = (self.root / rel).resolve()
        try:
            full.relative_to(self.root)
        except ValueError as exc:
            raise InvalidPathError(f"Path escapes storage root: {path}", path=path) from exc
        return full

    @staticmethod
    def _meta_rel_dir(parts: list[str]) -> Path:
        return Path(*(p + _META_DIR_SUFFIX for p in parts)) if parts else Path()

    def _meta_path(self, path: str) -> Path:
        """Metadata file for the user file at `path`."""
        parts = path.strip("/").split("/")
        return self._meta_root / self._meta_rel_dir(parts[:-1]) / (parts[-1] + _META_FILE_SUFFIX)

    def _meta_dir(self, path: str) -> Path:
        """Metadata directory mirroring the user directory at `path`."""
        parts = [p for p in path.strip("/").split("/") if p]
        return self._meta_root / self._meta_rel_dir(parts)

    # ------------------------------------------------------------------
    # Metadata layout
    # ------------------------------------------------------------------

    def _ensure_meta_layout(self) -> None:
        """Create the metadata tree, migrating the v1 layout if one is found.

        v1 stored metadata for `/a/b` at `.fial_meta/a/b.json`, so a file `/a`
        and a directory `/a.json/` both mapped to `.fial_meta/a.json`. A v1 tree
        never contains a regular file without a `.json` suffix, so a `LAYOUT`
        file reliably marks a v2 tree.
        """
        marker = self._meta_root / _META_LAYOUT_FILE
        if marker.is_file():
            return
        if not self._meta_root.exists():
            self._meta_root.mkdir()
            marker.write_text(_META_LAYOUT_VERSION + "\n", encoding="utf-8")
            return

        staging = Path(tempfile.mkdtemp(dir=self.root, prefix=_TMP_PREFIX + "meta_"))
        try:
            for legacy in self._meta_root.rglob("*" + _META_FILE_SUFFIX):
                if not legacy.is_file():
                    continue
                rel = legacy.relative_to(self._meta_root).as_posix()
                user_path = "/" + rel[: -len(_META_FILE_SUFFIX)]
                dest = staging / self._meta_path(user_path).relative_to(self._meta_root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy, dest)
            (staging / _META_LAYOUT_FILE).write_text(_META_LAYOUT_VERSION + "\n", encoding="utf-8")

            retired = staging.with_name(staging.name + "_v1")
            os.rename(self._meta_root, retired)
            os.rename(staging, self._meta_root)
            shutil.rmtree(retired, ignore_errors=True)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def _read_metadata(self, path: str) -> Metadata:
        if path == "/":
            return {}
        meta_file = self._meta_path(path)
        if not meta_file.is_file():
            return {}
        try:
            loaded = json.loads(meta_file.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _write_temp(directory: Path, data: bytes) -> str:
        """Write `data` to a new temp file in `directory` and return its path."""
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=_TMP_PREFIX)
        try:
            with os.fdopen(fd, "wb") as tmp_file:
                tmp_file.write(data)
        except BaseException:
            os.unlink(tmp_name)
            raise
        return tmp_name

    @staticmethod
    def _name_max(directory: Path) -> int:
        try:
            return os.pathconf(directory, "PC_NAME_MAX")
        except (OSError, ValueError, AttributeError):
            return _DEFAULT_NAME_MAX

    # ------------------------------------------------------------------
    # Public VFSProvider API
    # ------------------------------------------------------------------

    def read(self, path: str) -> ReadResult:
        return self._run(path, lambda: self._read(path))

    def write(
        self,
        path: str,
        data: bytes,
        metadata: Metadata | None = None,
    ) -> int:
        return self._run(path, lambda: self._write(path, data, metadata))

    def list(self, path: str) -> list[Entry]:
        return self._run(path, lambda: self._list(path))

    def stat(self, path: str) -> Entry:
        return self._run(path, lambda: self._stat(path))

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        return self._run(path, lambda: self._delete(path, recursive=recursive))

    # ------------------------------------------------------------------
    # Raw filesystem operations (may raise OSError; wrapped by `_run`)
    # ------------------------------------------------------------------

    def _read(self, path: str) -> ReadResult:
        full = self._resolve(path)
        if not full.exists():
            raise NotFoundError(f"Path not found: {path}", path=path)
        if full.is_dir():
            raise IsADirectoryError(f"Path is a directory: {path}", path=path)
        return ReadResult(
            path=path,
            data=full.read_bytes(),
            metadata=self._read_metadata(path),
        )

    def _write(
        self,
        path: str,
        data: bytes,
        metadata: Metadata | None,
    ) -> int:
        if path == "/":
            raise IsADirectoryError("Cannot write to root directory", path="/")
        full = self._resolve(path)
        if full.is_dir():
            raise IsADirectoryError(f"Path is a directory: {path}", path=path)

        # Ensure no ancestor is a regular file
        for parent in full.parents:
            if parent == self.root:
                break
            if parent.exists() and not parent.is_dir():
                raise NotADirectoryError(
                    f"Parent path is not a directory: {parent.relative_to(self.root)}",
                    path=path,
                )

        full.parent.mkdir(parents=True, exist_ok=True)
        meta_file = self._meta_path(path)

        # Stage both the metadata and the data in temp files before replacing
        # anything, so any failure while preparing leaves the old file and its
        # old metadata exactly as they were. Only the two `os.replace` calls
        # remain, which keeps a crash window between them as small as possible.
        meta_name_fits = len(os.fsencode(meta_file.name)) <= self._name_max(self._meta_root)
        meta_tmp: str | None = None
        data_tmp: str | None = None
        try:
            if metadata:
                if not meta_name_fits:
                    raise InvalidPathError(
                        f"File name too long to store metadata: {path}",
                        path=path,
                    )
                meta_file.parent.mkdir(parents=True, exist_ok=True)
                meta_tmp = self._write_temp(
                    meta_file.parent,
                    json.dumps(metadata).encode("utf-8"),
                )
            data_tmp = self._write_temp(full.parent, data)

            os.replace(data_tmp, full)
            data_tmp = None
            if meta_tmp is not None:
                os.replace(meta_tmp, meta_file)
                meta_tmp = None
            elif meta_name_fits:
                # Drop any metadata left from an earlier write of this path.
                try:
                    meta_file.unlink()
                except (FileNotFoundError, builtins.NotADirectoryError):
                    pass
        finally:
            for leftover in (data_tmp, meta_tmp):
                if leftover is not None:
                    try:
                        os.unlink(leftover)
                    except OSError:
                        pass

        return len(data)

    def _list(self, path: str) -> list[Entry]:
        full = self._resolve(path)
        if not full.exists():
            raise NotFoundError(f"Directory not found: {path}", path=path)
        if not full.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {path}", path=path)

        prefix = "/" if path == "/" else path + "/"
        entries: list[Entry] = []
        for item in full.iterdir():
            if path == "/" and item.name == _META_DIR_NAME:
                continue
            if item.name.startswith(_TMP_PREFIX):
                continue
            item_path = prefix + item.name
            st = item.stat()
            is_dir = item.is_dir()
            entries.append(
                Entry(
                    name=item.name,
                    path=item_path,
                    kind="dir" if is_dir else "file",
                    size=0 if is_dir else st.st_size,
                    mtime=st.st_mtime,
                    metadata={} if is_dir else self._read_metadata(item_path),
                )
            )

        return sorted(entries, key=lambda e: (e.kind != "dir", e.name))

    def _stat(self, path: str) -> Entry:
        full = self._resolve(path)
        if not full.exists():
            raise NotFoundError(f"Path not found: {path}", path=path)
        st = full.stat()
        is_dir = full.is_dir()
        name = "/" if path == "/" else full.name
        return Entry(
            name=name,
            path=path,
            kind="dir" if is_dir else "file",
            size=0 if is_dir else st.st_size,
            mtime=st.st_mtime,
            metadata={} if is_dir else self._read_metadata(path),
        )

    def _delete(self, path: str, *, recursive: bool) -> bool:
        if path == "/":
            raise IsADirectoryError("Cannot delete root directory", path="/")
        full = self._resolve(path)
        if not full.exists():
            return False

        if full.is_dir():
            if not recursive:
                if any(full.iterdir()):
                    raise IsADirectoryError(
                        f"Directory is not empty (use recursive=True): {path}",
                        path=path,
                    )
                full.rmdir()
            else:
                shutil.rmtree(full)
            shutil.rmtree(self._meta_dir(path), ignore_errors=True)
            return True

        full.unlink()
        try:
            self._meta_path(path).unlink()
        except FileNotFoundError:
            pass
        return True
