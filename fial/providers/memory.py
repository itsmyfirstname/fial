"""In-memory VFS provider (great for tests and ephemeral workspaces)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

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
    metadata: dict[str, Any] = field(default_factory=dict)


class MemoryProvider(VFSProvider):
    """Stores files in an in-memory dictionary with virtual directories."""

    def __init__(self) -> None:
        self._files: dict[str, _MemFile] = {}

    def _is_dir(self, path: str) -> bool:
        if path == "/":
            return True
        prefix = path + "/"
        return any(p.startswith(prefix) for p in self._files)

    def _check_parent_not_file(self, path: str) -> None:
        parts = path.strip("/").split("/")
        for i in range(1, len(parts)):
            ancestor = "/" + "/".join(parts[:i])
            if ancestor in self._files:
                raise NotADirectoryError(
                    f"Parent path is a file: {ancestor}", path=ancestor
                )

    def read(self, path: str) -> ReadResult:
        if path in self._files:
            entry = self._files[path]
            return ReadResult(
                path=path, data=entry.data, metadata=dict(entry.metadata)
            )
        if self._is_dir(path):
            raise IsADirectoryError(f"Path is a directory: {path}", path=path)
        raise NotFoundError(f"Path not found: {path}", path=path)

    def write(
        self,
        path: str,
        data: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        if path == "/" or self._is_dir(path):
            raise IsADirectoryError(f"Cannot write to directory: {path}", path=path)
        self._check_parent_not_file(path)
        self._files[path] = _MemFile(
            data=data,
            mtime=time.time(),
            metadata=dict(metadata) if metadata else {},
        )
        return len(data)

    def list(self, path: str) -> list[Entry]:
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
            mtimes = [
                f.mtime for p, f in self._files.items() if p.startswith(prefix)
            ]
            return Entry(
                name=name,
                path=path,
                kind="dir",
                size=0,
                mtime=max(mtimes) if mtimes else 0.0,
            )
        raise NotFoundError(f"Path not found: {path}", path=path)

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        if path == "/":
            if not recursive:
                raise IsADirectoryError("Cannot delete root without recursive=True", path="/")
            had_items = bool(self._files)
            self._files.clear()
            return had_items

        if path in self._files:
            del self._files[path]
            return True

        if self._is_dir(path):
            if not recursive:
                raise IsADirectoryError(
                    f"Path is a directory (use recursive=True): {path}", path=path
                )
            prefix = path + "/"
            to_delete = [p for p in self._files if p.startswith(prefix)]
            for p in to_delete:
                del self._files[p]
            return bool(to_delete)

        return False
