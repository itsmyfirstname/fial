"""Unit tests for the pure-stdlib NFSProvider."""

from __future__ import annotations

import errno
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fial.providers.base import (
    InvalidPathError,
    PermissionDeniedError,
    VFSError,
)
from fial.providers.local import LocalProvider
from fial.providers.nfs import NFSProvider
from tests.test_providers import ProviderContractMixin


def _write_mounts(mounts_file: Path, entries: list[tuple[str, Path | str, str, str]]) -> None:
    lines: list[str] = []
    for source, mountpoint, fstype, options in entries:
        mp_str = str(mountpoint).replace(" ", r"\040")
        lines.append(f"{source} {mp_str} {fstype} {options} 0 0")
    mounts_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestNFSProviderContract(ProviderContractMixin, unittest.TestCase):
    """Runs the full VFSProvider CRUD contract against NFSProvider."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.mount_dir = self.base / "nas_share"
        self.mount_dir.mkdir()
        self.mounts_file = self.base / "proc_mounts"
        _write_mounts(
            self.mounts_file,
            [
                ("/dev/sda1", "/", "ext4", "rw,relatime"),
                ("192.168.1.50:/export/fial", self.mount_dir, "nfs4", "rw,vers=4.2"),
            ],
        )
        self.provider = NFSProvider(
            self.mount_dir,
            subdir="workspace",
            require_mount=True,
            retries=2,
            retry_delay=0.0,
            mounts_file=self.mounts_file,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hides_meta_dir_and_rejects_reserved_path(self) -> None:
        self.provider.write("/note.txt", b"hi", metadata={"k": "v"})
        names = [e.name for e in self.provider.list("/")]
        self.assertEqual(names, ["note.txt"])

        with self.assertRaises(InvalidPathError):
            self.provider.read("/.fial_meta/note.txt.json")

        # Verify files live inside mount_dir / subdir
        self.assertTrue((self.mount_dir / "workspace" / "note.txt").is_file())


class TestNFSProviderMountVerification(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.mount_dir = self.base / "mnt_nas"
        self.mount_dir.mkdir()
        self.mounts_file = self.base / "proc_mounts"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detects_nfs_and_nfs4_mounts(self) -> None:
        for fstype in ("nfs", "nfs4"):
            with self.subTest(fstype=fstype):
                _write_mounts(
                    self.mounts_file,
                    [
                        ("/dev/nvme0n1p1", "/", "ext4", "rw,relatime"),
                        ("nas.lan:/volume1/data", self.mount_dir, fstype, "rw,hard,intr"),
                    ],
                )
                provider = NFSProvider(
                    self.mount_dir,
                    require_mount=True,
                    retry_delay=0.0,
                    mounts_file=self.mounts_file,
                )
                self.assertTrue(provider.is_mounted())
                info = provider.mount_info()
                self.assertIsNotNone(info)
                assert info is not None
                self.assertEqual(info["source"], "nas.lan:/volume1/data")
                self.assertEqual(info["mountpoint"], str(self.mount_dir))
                self.assertEqual(info["fstype"], fstype)
                self.assertEqual(info["options"], ["rw", "hard", "intr"])

    def test_nested_mount_path_and_escaped_spaces(self) -> None:
        spaced_mount = self.base / "my nas share"
        nested_path = spaced_mount / "team" / "fial"
        nested_path.mkdir(parents=True)
        _write_mounts(
            self.mounts_file,
            [
                ("/dev/sda1", "/", "ext4", "rw"),
                ("nas.lan:/export/share", spaced_mount, "nfs4", "rw,vers=4.1"),
            ],
        )
        provider = NFSProvider(
            nested_path,
            require_mount=True,
            retry_delay=0.0,
            mounts_file=self.mounts_file,
        )
        self.assertTrue(provider.is_mounted())
        info = provider.mount_info()
        assert info is not None
        self.assertEqual(info["mountpoint"], str(spaced_mount))

    def test_rejects_unmounted_share_when_require_mount_true(self) -> None:
        _write_mounts(
            self.mounts_file,
            [("/dev/sda1", "/", "ext4", "rw,relatime")],
        )
        uncreated_sub = self.mount_dir / "should_not_be_created"
        with self.assertRaises(PermissionDeniedError):
            NFSProvider(
                self.mount_dir,
                subdir="should_not_be_created",
                require_mount=True,
                mounts_file=self.mounts_file,
            )
        # Must not have created directories on the unmounted local disk
        self.assertFalse(uncreated_sub.exists())

    def test_rejects_when_mounts_file_missing(self) -> None:
        missing_mounts = self.base / "nonexistent_mounts"
        with self.assertRaises(PermissionDeniedError):
            NFSProvider(
                self.mount_dir,
                require_mount=True,
                mounts_file=missing_mounts,
            )

    def test_deepest_non_nfs_overmount_is_rejected(self) -> None:
        inner = self.mount_dir / "local_override"
        inner.mkdir()
        _write_mounts(
            self.mounts_file,
            [
                ("nas.lan:/export", self.mount_dir, "nfs4", "rw"),
                ("tmpfs", inner, "tmpfs", "rw,nosuid"),
            ],
        )
        with self.assertRaises(PermissionDeniedError):
            NFSProvider(
                inner,
                require_mount=True,
                mounts_file=self.mounts_file,
            )

    def test_detects_mount_drop_after_initialization(self) -> None:
        _write_mounts(
            self.mounts_file,
            [
                ("/dev/sda1", "/", "ext4", "rw"),
                ("nas.lan:/export", self.mount_dir, "nfs4", "rw"),
            ],
        )
        provider = NFSProvider(
            self.mount_dir,
            require_mount=True,
            retry_delay=0.0,
            mounts_file=self.mounts_file,
        )
        provider.write("/before_drop.txt", b"ok")

        # Simulate the NFS mount dropping at runtime
        _write_mounts(self.mounts_file, [("/dev/sda1", "/", "ext4", "rw")])
        self.assertFalse(provider.is_mounted())
        self.assertIsNone(provider.mount_info())

        with self.assertRaises(PermissionDeniedError):
            provider.write("/after_drop.txt", b"nope")
        with self.assertRaises(PermissionDeniedError):
            provider.read("/before_drop.txt")
        with self.assertRaises(PermissionDeniedError):
            provider.list("/")
        with self.assertRaises(PermissionDeniedError):
            provider.stat("/before_drop.txt")
        with self.assertRaises(PermissionDeniedError):
            provider.delete("/before_drop.txt")

    def test_require_mount_false_fallback(self) -> None:
        _write_mounts(self.mounts_file, [("/dev/sda1", "/", "ext4", "rw")])
        provider = NFSProvider(
            self.mount_dir,
            require_mount=False,
            retry_delay=0.0,
            mounts_file=self.mounts_file,
        )
        self.assertFalse(provider.is_mounted())
        self.assertIsNone(provider.mount_info())

        self.assertEqual(provider.write("/fallback.txt", b"works"), 5)
        self.assertEqual(provider.read("/fallback.txt").data, b"works")
        self.assertTrue(provider.delete("/fallback.txt"))

    def test_subdir_escape_rejected(self) -> None:
        _write_mounts(
            self.mounts_file,
            [("nas.lan:/export", self.mount_dir, "nfs4", "rw")],
        )
        with self.assertRaises(InvalidPathError):
            NFSProvider(
                self.mount_dir,
                subdir="../outside",
                require_mount=True,
                mounts_file=self.mounts_file,
            )

    def test_invalid_retry_arguments(self) -> None:
        with self.assertRaises(ValueError):
            NFSProvider(self.mount_dir, require_mount=False, retries=-1)
        with self.assertRaises(ValueError):
            NFSProvider(self.mount_dir, require_mount=False, retry_delay=-0.1)


class TestNFSProviderRetryBehavior(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.mount_dir = self.base / "mnt_nas"
        self.mount_dir.mkdir()
        self.mounts_file = self.base / "proc_mounts"
        _write_mounts(
            self.mounts_file,
            [("nas.lan:/export", self.mount_dir, "nfs4", "rw")],
        )
        self.provider = NFSProvider(
            self.mount_dir,
            require_mount=True,
            retries=2,
            retry_delay=0.0,
            mounts_file=self.mounts_file,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_retries_transient_estale_across_operations(self) -> None:
        self.provider.write("/file.txt", b"payload")

        # read: fail twice with ESTALE, succeed on 3rd attempt
        real_read = LocalProvider._read
        read_calls = 0

        def flaky_read(inst: LocalProvider, path: str):
            nonlocal read_calls
            read_calls += 1
            if read_calls <= 2:
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_read(inst, path)

        with mock.patch.object(LocalProvider, "_read", flaky_read):
            res = self.provider.read("/file.txt")
        self.assertEqual(res.data, b"payload")
        self.assertEqual(read_calls, 3)

        # write: fail once with EAGAIN, succeed on 2nd attempt
        real_write = LocalProvider._write
        write_calls = 0

        def flaky_write(inst: LocalProvider, path: str, data: bytes, metadata=None):
            nonlocal write_calls
            write_calls += 1
            if write_calls == 1:
                raise OSError(errno.EAGAIN, "Resource temporarily unavailable")
            return real_write(inst, path, data, metadata=metadata)

        with mock.patch.object(LocalProvider, "_write", flaky_write):
            written = self.provider.write("/file.txt", b"updated")
        self.assertEqual(written, 7)
        self.assertEqual(write_calls, 2)

        # list: fail once with ESTALE, succeed on 2nd attempt
        real_list = LocalProvider._list
        list_calls = 0

        def flaky_list(inst: LocalProvider, path: str):
            nonlocal list_calls
            list_calls += 1
            if list_calls == 1:
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_list(inst, path)

        with mock.patch.object(LocalProvider, "_list", flaky_list):
            entries = self.provider.list("/")
        self.assertEqual([e.name for e in entries], ["file.txt"])
        self.assertEqual(list_calls, 2)

        # stat: fail once with ESTALE, succeed on 2nd attempt
        real_stat = LocalProvider._stat
        stat_calls = 0

        def flaky_stat(inst: LocalProvider, path: str):
            nonlocal stat_calls
            stat_calls += 1
            if stat_calls == 1:
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_stat(inst, path)

        with mock.patch.object(LocalProvider, "_stat", flaky_stat):
            entry = self.provider.stat("/file.txt")
        self.assertEqual(entry.size, 7)
        self.assertEqual(stat_calls, 2)

        # delete: fail once with ESTALE, succeed on 2nd attempt
        real_delete = LocalProvider._delete
        delete_calls = 0

        def flaky_delete(inst: LocalProvider, path: str, *, recursive: bool = False):
            nonlocal delete_calls
            delete_calls += 1
            if delete_calls == 1:
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_delete(inst, path, recursive=recursive)

        with mock.patch.object(LocalProvider, "_delete", flaky_delete):
            deleted = self.provider.delete("/file.txt")
        self.assertTrue(deleted)
        self.assertEqual(delete_calls, 2)

    def test_persistent_estale_exhausts_retries_and_raises_vfs_error(self) -> None:
        calls = 0

        def always_stale(inst: LocalProvider, path: str):
            nonlocal calls
            calls += 1
            raise OSError(errno.ESTALE, "Stale file handle")

        with mock.patch.object(LocalProvider, "_read", always_stale):
            with self.assertRaises(VFSError) as ctx:
                self.provider.read("/missing.txt")

        self.assertEqual(calls, 3)  # 1 initial + 2 retries
        self.assertEqual(ctx.exception.path, "/missing.txt")
        self.assertIsInstance(ctx.exception.__cause__, OSError)

    def test_non_transient_permission_error_does_not_retry(self) -> None:
        calls = 0

        def denied(inst: LocalProvider, path: str):
            nonlocal calls
            calls += 1
            raise OSError(errno.EACCES, "Permission denied")

        with mock.patch.object(LocalProvider, "_read", denied):
            with self.assertRaises(PermissionDeniedError):
                self.provider.read("/secret.txt")

        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
