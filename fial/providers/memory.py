"""In-memory VFS provider (great for tests and ephemeral workspaces)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

from ..types import Metadata
from .base import (
    Entry,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    ReadResult,
    VFSProvider,
)


@dataclass
class _MemFile:
    data: bytes
    mtime: float
    metadata: Metadata = field(default_factory=dict)


def _ancestors(path: str) -> Iterator[str]:
    """Yield the proper ancestor directories of `path`, excluding `/`.

    `/a/b/c.txt` -> `/a`, `/a/b`
    """
    parts = path.strip("/").split("/")
    for i in range(1, len(parts)):
        yield "/" + "/".join(parts[:i])


class MemoryProvider(VFSProvider):
    """Stores files in an in-memory dictionary with virtual directories.

    Thread-safe: every public operation holds a single re-entrant lock, so the
    provider can back a multi-threaded `fiald`. Directories are tracked as a
    count of files beneath each prefix, so directory checks are O(depth)
    instead of a scan over every stored file.
    """

    def __init__(self) -> None:
        self._files: dict[str, _MemFile] = {}
        self._dir_counts: dict[str, int] = {}
        self._lock = threading.RLock()

    def _is_dir(self, path: str) -> bool:
        return path == "/" or path in self._dir_counts

    def _add_file(self, path: str, mem_file: _MemFile) -> None:
        if path not in self._files:
            for ancestor in _ancestors(path):
                self._dir_counts[ancestor] = self._dir_counts.get(ancestor, 0) + 1
        self._files[path] = mem_file

    def _remove_file(self, path: str) -> None:
        del self._files[path]
        for ancestor in _ancestors(path):
            remaining = self._dir_counts[ancestor] - 1
            if remaining:
                self._dir_counts[ancestor] = remaining
            else:
                del self._dir_counts[ancestor]

    def _check_parent_not_file(self, path: str) -> None:
        for ancestor in _ancestors(path):
            if ancestor in self._files:
                raise NotADirectoryError(f"Parent path is a file: {ancestor}", path=ancestor)

    def read(self, path: str) -> ReadResult:
        with self._lock:
            if path in self._files:
                entry = self._files[path]
                return ReadResult(path=path, data=entry.data, metadata=dict(entry.metadata))
            if self._is_dir(path):
                raise IsADirectoryError(f"Path is a directory: {path}", path=path)
            raise NotFoundError(f"Path not found: {path}", path=path)

    def write(
        self,
        path: str,
        data: bytes,
        metadata: Metadata | None = None,
    ) -> int:
        with self._lock:
            if self._is_dir(path):
                raise IsADirectoryError(f"Cannot write to directory: {path}", path=path)
            self._check_parent_not_file(path)
            self._add_file(
                path,
                _MemFile(
                    data=data,
                    mtime=time.time(),
                    metadata=dict(metadata) if metadata else {},
                ),
            )
            return len(data)

    def list(self, path: str) -> list[Entry]:
        with self._lock:
            if path in self._files:
                raise NotADirectoryError(f"Path is a file: {path}", path=path)
            if not self._is_dir(path):
                raise NotFoundError(f"Directory not found: {path}", path=path)

            prefix = "/" if path == "/" else path + "/"
            children: dict[str, Entry] = {}

            for file_path, mem_file in self._files.items():
                if not file_path.startswith(prefix):
                    continue
                remainder = file_path[len(prefix) :]
                if "/" not in remainder:
                    children[remainder] = Entry(
                        name=remainder,
                        path=file_path,
                        kind="file",
                        size=len(mem_file.data),
                        mtime=mem_file.mtime,
                        metadata=dict(mem_file.metadata),
                    )
                else:
                    dir_name = remainder.split("/", 1)[0]
                    dir_path = prefix + dir_name
                    existing = children.get(dir_name)
                    if existing is None or mem_file.mtime > existing.mtime:
                        children[dir_name] = Entry(
                            name=dir_name,
                            path=dir_path,
                            kind="dir",
                            size=0,
                            mtime=mem_file.mtime,
                        )

            return sorted(children.values(), key=lambda e: (e.kind != "dir", e.name))

    def stat(self, path: str) -> Entry:
        with self._lock:
            if path in self._files:
                mem_file = self._files[path]
                return Entry(
                    name=path.rsplit("/", 1)[-1],
                    path=path,
                    kind="file",
                    size=len(mem_file.data),
                    mtime=mem_file.mtime,
                    metadata=dict(mem_file.metadata),
                )
            if self._is_dir(path):
                name = "/" if path == "/" else path.rsplit("/", 1)[-1]
                prefix = "/" if path == "/" else path + "/"
                mtimes = [f.mtime for p, f in self._files.items() if p.startswith(prefix)]
                return Entry(
                    name=name,
                    path=path,
                    kind="dir",
                    size=0,
                    mtime=max(mtimes) if mtimes else 0.0,
                )
            raise NotFoundError(f"Path not found: {path}", path=path)

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        with self._lock:
            if path == "/":
                if not recursive:
                    raise IsADirectoryError("Cannot delete root without recursive=True", path="/")
                had_items = bool(self._files)
                self._files.clear()
                self._dir_counts.clear()
                return had_items

            if path in self._files:
                self._remove_file(path)
                return True

            if self._is_dir(path):
                if not recursive:
                    raise IsADirectoryError(
                        f"Path is a directory (use recursive=True): {path}", path=path
                    )
                prefix = path + "/"
                to_delete = [p for p in self._files if p.startswith(prefix)]
                for p in to_delete:
                    self._remove_file(p)
                return bool(to_delete)

            return False
