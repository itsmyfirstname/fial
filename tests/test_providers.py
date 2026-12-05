"""Contract tests shared across all VFSProvider implementations."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

from fial.providers import (
    InvalidPathError,
    IsADirectoryError,
    LocalProvider,
    MemoryProvider,
    NotADirectoryError,
    NotFoundError,
    VFSProvider,
)

_MixinBase = unittest.TestCase if TYPE_CHECKING else object


class ProviderContractMixin(_MixinBase):
    provider: VFSProvider

    def test_write_read_stat_list_delete(self) -> None:
        written = self.provider.write(
            "/alpha/beta/doc.txt",
            b"hello world",
            metadata={"tag": "demo", "version": 1},
        )
        self.assertEqual(written, 11)

        res = self.provider.read("/alpha/beta/doc.txt")
        self.assertEqual(res.data, b"hello world")
        self.assertEqual(res.metadata, {"tag": "demo", "version": 1})

        st = self.provider.stat("/alpha/beta/doc.txt")
        self.assertEqual(st.kind, "file")
        self.assertEqual(st.size, 11)
        self.assertEqual(st.metadata, {"tag": "demo", "version": 1})

        root_entries = self.provider.list("/")
        self.assertEqual([e.name for e in root_entries], ["alpha"])
        self.assertEqual(root_entries[0].kind, "dir")

        self.assertTrue(self.provider.delete("/alpha/beta/doc.txt"))
        self.assertFalse(self.provider.delete("/alpha/beta/doc.txt"))
        with self.assertRaises(NotFoundError):
            self.provider.read("/alpha/beta/doc.txt")

    def test_directory_errors_and_recursive_delete(self) -> None:
        self.provider.write("/dir/a.txt", b"a")
        self.provider.write("/dir/sub/b.txt", b"b")

        with self.assertRaises(IsADirectoryError):
            self.provider.read("/dir")

        with self.assertRaises(IsADirectoryError):
            self.provider.delete("/dir", recursive=False)

        with self.assertRaises(NotADirectoryError):
            self.provider.list("/dir/a.txt")

        self.assertTrue(self.provider.delete("/dir", recursive=True))
        with self.assertRaises(NotFoundError):
            self.provider.stat("/dir/a.txt")

    def test_binary_payload(self) -> None:
        payload = bytes(range(256))
        self.provider.write("/bin/data.bin", payload)
        self.assertEqual(self.provider.read("/bin/data.bin").data, payload)


class TestMemoryProvider(ProviderContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.provider = MemoryProvider()


class TestLocalProvider(ProviderContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.provider = LocalProvider(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hides_meta_dir_and_rejects_reserved_path(self) -> None:
        self.provider.write("/note.txt", b"hi", metadata={"k": "v"})
        names = [e.name for e in self.provider.list("/")]
        self.assertEqual(names, ["note.txt"])

        with self.assertRaises(InvalidPathError):
            self.provider.read("/.fial_meta/note.txt.json")


if __name__ == "__main__":
    unittest.main()
