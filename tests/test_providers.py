"""Contract tests shared across all VFSProvider implementations."""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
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

    def test_concurrent_operations_do_not_raise(self) -> None:
        # Force frequent thread switches so iteration/mutation races surface reliably.
        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.addCleanup(sys.setswitchinterval, old_interval)

        errors: list[BaseException] = []
        n_files = 2000

        def guarded(fn: Callable[[], None]) -> Callable[[], None]:
            def run() -> None:
                try:
                    fn()
                except BaseException as exc:  # collect every failure for the assertion
                    errors.append(exc)

            return run

        def writer(tag: str) -> Callable[[], None]:
            def run() -> None:
                for i in range(n_files):
                    self.provider.write(f"/d/{tag}/f{i}", b"x", metadata={"i": i})

            return run

        def reader() -> None:
            for _ in range(200):
                try:
                    self.provider.list("/d")
                    self.provider.stat("/d")
                except NotFoundError:
                    pass

        def deleter() -> None:
            for i in range(n_files):
                self.provider.delete(f"/d/w0/f{i}")

        threads = [
            threading.Thread(target=guarded(writer("w0"))),
            threading.Thread(target=guarded(writer("w1"))),
            threading.Thread(target=guarded(reader)),
            threading.Thread(target=guarded(deleter)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(self.provider.list("/d/w1")), n_files)

    def test_directories_disappear_with_their_last_file(self) -> None:
        self.provider.write("/a/b/c.txt", b"1")
        self.provider.write("/a/b/c.txt", b"2")  # overwrite must not double-count
        self.provider.write("/a/x.txt", b"3")

        self.assertTrue(self.provider.delete("/a/b/c.txt"))
        with self.assertRaises(NotFoundError):
            self.provider.stat("/a/b")
        self.assertEqual([e.name for e in self.provider.list("/a")], ["x.txt"])

        # A former directory path can now be written as a file.
        self.provider.write("/a/b", b"now a file")
        self.assertEqual(self.provider.stat("/a/b").kind, "file")

        self.assertTrue(self.provider.delete("/a", recursive=True))
        with self.assertRaises(NotFoundError):
            self.provider.stat("/a")
        self.assertEqual(self.provider.list("/"), [])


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
