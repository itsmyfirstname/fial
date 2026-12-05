"""Local filesystem provider (also works seamlessly over an NFS mount)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from ..types import Metadata
from .base import (
    Entry,
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    ReadResult,
    VFSProvider,
)

_META_DIR_NAME = ".fial_meta"


class LocalProvider(VFSProvider):
    """Stores files on a local directory (or any OS-mounted filesystem like NFS).

    Opaque metadata is stored in a hidden `.fial_meta/` mirror tree inside `root`
    so user files remain untouched plain files on disk.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._meta_root = self.root / _META_DIR_NAME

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

    def _meta_path(self, path: str) -> Path:
        rel = path.lstrip("/")
        return self._meta_root / f"{rel}.json"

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

    def _write_metadata(self, path: str, metadata: Metadata | None) -> None:
        meta_file = self._meta_path(path)
        if not metadata:
            if meta_file.exists():
                meta_file.unlink()
            return
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(json.dumps(metadata), encoding="utf-8")

    def read(self, path: str) -> ReadResult:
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

    def write(
        self,
        path: str,
        data: bytes,
        metadata: Metadata | None = None,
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

        # Atomic write via temp file in the same directory + os.replace
        fd, tmp_name = tempfile.mkstemp(dir=full.parent, prefix=".fial_tmp_")
        try:
            with os.fdopen(fd, "wb") as tmp_file:
                tmp_file.write(data)
            os.replace(tmp_name, full)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        self._write_metadata(path, metadata)
        return len(data)

    def list(self, path: str) -> list[Entry]:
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
            if item.name.startswith(".fial_tmp_"):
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

    def stat(self, path: str) -> Entry:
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

    def delete(self, path: str, *, recursive: bool = False) -> bool:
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
            meta_dir = self._meta_root / path.lstrip("/")
            if meta_dir.exists():
                shutil.rmtree(meta_dir)
            return True

        full.unlink()
        meta_file = self._meta_path(path)
        if meta_file.exists():
            meta_file.unlink()
        return True
