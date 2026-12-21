"""Unit tests for SMBProvider (OS-mounted SMB/CIFS share backend)."""

from __future__ import annotations

import errno
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fial.providers.base import InvalidPathError, PermissionDeniedError, VFSError
from fial.providers.local import LocalProvider
from fial.providers.smb import SMBProvider
from tests.test_providers import ProviderContractMixin


def _write_mounts_file(path: Path, entries: list[tuple[str, str, str, str]]) -> Path:
    """Write a /proc/mounts-formatted file."""
    lines = [
        f"{device} {mountpoint} {fstype} {options} 0 0"
        for device, mountpoint, fstype, options in entries
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TestSMBProviderContract(ProviderContractMixin, unittest.TestCase):
    """Runs the shared VFSProvider contract suite against SMBProvider."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.mount_path = base / "smb_share"
        self.mount_path.mkdir()
        self.mounts_file = _write_mounts_file(
            base / "mounts",
            [
                ("/dev/sda1", "/", "ext4", "rw,relatime"),
                ("//nas.local/fial", str(self.mount_path), "cifs", "rw,vers=3.0,uid=1000"),
            ],
        )
        self.provider = SMBProvider(
            self.mount_path,
            subdir="workspace",
            mounts_file=self.mounts_file,
            retry_delay=0.0,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hides_meta_dir_and_rejects_reserved_path(self) -> None:
        self.provider.write("/note.txt", b"hi", metadata={"k": "v"})
        names = [e.name for e in self.provider.list("/")]
        self.assertEqual(names, ["note.txt"])

        # Stored inside mount_path / subdir
        self.assertTrue((self.mount_path / "workspace" / "note.txt").is_file())
        self.assertTrue((self.mount_path / "workspace" / ".fial_meta" / "note.txt.json").is_file())

        with self.assertRaises(InvalidPathError):
            self.provider.read("/.fial_meta/note.txt.json")


class TestSMBProviderMountDetection(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.mount_path = self.base / "nas_share"
        self.mount_path.mkdir()
        self.mounts_file = self.base / "mounts"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detects_cifs_smb3_and_smbfs(self) -> None:
        for fstype in ("cifs", "smb3", "smbfs"):
            with self.subTest(fstype=fstype):
                _write_mounts_file(
                    self.mounts_file,
                    [
                        ("/dev/sda1", "/", "ext4", "rw"),
                        ("//nas/share", str(self.mount_path), fstype, "rw,vers=3.1.1"),
                    ],
                )
                provider = SMBProvider(
                    self.mount_path,
                    mounts_file=self.mounts_file,
                    retry_delay=0.0,
                )
                self.assertTrue(provider.is_mounted())
                info = provider.mount_info()
                self.assertIsNotNone(info)
                assert info is not None
                self.assertEqual(info["device"], "//nas/share")
                self.assertEqual(info["mountpoint"], str(self.mount_path))
                self.assertEqual(info["fstype"], fstype)
                self.assertEqual(info["options"], ["rw", "vers=3.1.1"])

    def test_mount_path_inside_parent_smb_mount(self) -> None:
        nested = self.mount_path / "deep" / "fial"
        _write_mounts_file(
            self.mounts_file,
            [
                ("/dev/sda1", "/", "ext4", "rw"),
                ("//nas/share", str(self.mount_path), "smb3", "rw"),
            ],
        )
        provider = SMBProvider(nested, mounts_file=self.mounts_file, retry_delay=0.0)
        self.assertTrue(provider.is_mounted())
        self.assertEqual(provider.mount_info()["mountpoint"], str(self.mount_path))  # type: ignore[index]
        self.assertTrue(nested.is_dir())

    def test_mountpoint_with_octal_escaped_spaces(self) -> None:
        spaced = self.base / "my smb share"
        spaced.mkdir()
        escaped = str(spaced).replace(" ", r"\040")
        _write_mounts_file(
            self.mounts_file,
            [
                ("//nas/my\\040share", escaped, "cifs", "rw"),
            ],
        )
        provider = SMBProvider(spaced, mounts_file=self.mounts_file, retry_delay=0.0)
        self.assertTrue(provider.is_mounted())
        info = provider.mount_info()
        assert info is not None
        self.assertEqual(info["device"], "//nas/my share")
        self.assertEqual(info["mountpoint"], str(spaced))

    def test_rejects_unmounted_share_and_does_not_create_subdir(self) -> None:
        _write_mounts_file(
            self.mounts_file,
            [("/dev/sda1", "/", "ext4", "rw")],
        )
        with self.assertRaises(VFSError):
            SMBProvider(
                self.mount_path,
                subdir="should_not_exist",
                require_mount=True,
                mounts_file=self.mounts_file,
            )
        self.assertFalse((self.mount_path / "should_not_exist").exists())

    def test_nested_non_smb_mount_overrides_parent_cifs(self) -> None:
        override = self.mount_path / "local_tmpfs"
        override.mkdir()
        _write_mounts_file(
            self.mounts_file,
            [
                ("/dev/sda1", "/", "ext4", "rw"),
                ("//nas/share", str(self.mount_path), "cifs", "rw"),
                ("tmpfs", str(override), "tmpfs", "rw"),
            ],
        )
        with self.assertRaises(VFSError):
            SMBProvider(override, require_mount=True, mounts_file=self.mounts_file)

    def test_missing_mounts_file_treated_as_unmounted(self) -> None:
        missing = self.base / "does_not_exist"
        with self.assertRaises(VFSError):
            SMBProvider(self.mount_path, require_mount=True, mounts_file=missing)

    def test_require_mount_false_allows_unmounted_operations(self) -> None:
        _write_mounts_file(
            self.mounts_file,
            [("/dev/sda1", "/", "ext4", "rw")],
        )
        provider = SMBProvider(
            self.mount_path,
            require_mount=False,
            mounts_file=self.mounts_file,
            retry_delay=0.0,
        )
        self.assertFalse(provider.is_mounted())
        self.assertIsNone(provider.mount_info())
        provider.write("/ok.txt", b"local-fallback")
        self.assertEqual(provider.read("/ok.txt").data, b"local-fallback")

    def test_detects_share_drop_after_initialization(self) -> None:
        _write_mounts_file(
            self.mounts_file,
            [
                ("/dev/sda1", "/", "ext4", "rw"),
                ("//nas/share", str(self.mount_path), "cifs", "rw"),
            ],
        )
        provider = SMBProvider(
            self.mount_path,
            require_mount=True,
            mounts_file=self.mounts_file,
            retry_delay=0.0,
        )
        provider.write("/file.txt", b"before drop")

        # Simulate share unmounting
        _write_mounts_file(
            self.mounts_file,
            [("/dev/sda1", "/", "ext4", "rw")],
        )
        self.assertFalse(provider.is_mounted())

        with self.assertRaises(VFSError):
            provider.read("/file.txt")
        with self.assertRaises(VFSError):
            provider.write("/file2.txt", b"nope")
        with self.assertRaises(VFSError):
            provider.list("/")
        with self.assertRaises(VFSError):
            provider.stat("/file.txt")
        with self.assertRaises(VFSError):
            provider.delete("/file.txt")

    def test_subdir_validation(self) -> None:
        _write_mounts_file(
            self.mounts_file,
            [("//nas/share", str(self.mount_path), "cifs", "rw")],
        )
        with self.assertRaises(InvalidPathError):
            SMBProvider(
                self.mount_path,
                subdir="../escape",
                mounts_file=self.mounts_file,
            )
        with self.assertRaises(InvalidPathError):
            SMBProvider(
                self.mount_path,
                subdir="bad:dir",
                mounts_file=self.mounts_file,
            )

    def test_invalid_retry_arguments(self) -> None:
        with self.assertRaises(ValueError):
            SMBProvider(self.mount_path, require_mount=False, retries=-1)
        with self.assertRaises(ValueError):
            SMBProvider(self.mount_path, require_mount=False, retry_delay=-0.1)


class TestSMBProviderIllegalFilenames(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.mount_path = Path(self._tmp.name).resolve()
        self.provider = SMBProvider(
            self.mount_path,
            require_mount=False,
            retry_delay=0.0,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rejects_smb_illegal_characters_before_touching_mount(self) -> None:
        illegal_paths = [
            "/a<b.txt",
            "/a>b.txt",
            "/a:b.txt",
            '/a"b.txt',
            "/a|b.txt",
            "/a?b.txt",
            "/a*b.txt",
            "/dir:bad/file.txt",
            "/bad\x00name.txt",
        ]
        for bad_path in illegal_paths:
            with self.subTest(path=bad_path):
                with mock.patch.object(
                    LocalProvider, "_write", side_effect=AssertionError("should not touch mount")
                ):
                    with self.assertRaises(InvalidPathError):
                        self.provider.write(bad_path, b"data")

                with mock.patch.object(
                    LocalProvider, "_read", side_effect=AssertionError("should not touch mount")
                ):
                    with self.assertRaises(InvalidPathError):
                        self.provider.read(bad_path)

                with mock.patch.object(
                    LocalProvider, "_stat", side_effect=AssertionError("should not touch mount")
                ):
                    with self.assertRaises(InvalidPathError):
                        self.provider.stat(bad_path)

                with mock.patch.object(
                    LocalProvider, "_list", side_effect=AssertionError("should not touch mount")
                ):
                    with self.assertRaises(InvalidPathError):
                        self.provider.list(bad_path)

                with mock.patch.object(
                    LocalProvider, "_delete", side_effect=AssertionError("should not touch mount")
                ):
                    with self.assertRaises(InvalidPathError):
                        self.provider.delete(bad_path)


class TestSMBProviderRetries(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.mount_path = Path(self._tmp.name).resolve()
        self.provider = SMBProvider(
            self.mount_path,
            require_mount=False,
            retries=2,
            retry_delay=0.01,
        )
        self.provider.write("/hello.txt", b"world")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_retries_transient_smb_errors_and_succeeds(self) -> None:
        transient_codes = [
            code
            for name in ("EHOSTDOWN", "EAGAIN", "ESTALE", "EIO")
            if (code := getattr(errno, name, None)) is not None
        ]
        original_read = LocalProvider._read

        for code in transient_codes:
            with self.subTest(errno=code):
                calls = 0

                def flaky_read(self_obj: LocalProvider, path: str, err_code: int = code):
                    nonlocal calls
                    calls += 1
                    if calls <= 2:
                        raise OSError(err_code, f"transient error {err_code}")
                    return original_read(self_obj, path)

                with (
                    mock.patch.object(LocalProvider, "_read", flaky_read),
                    mock.patch("fial.providers.smb.time.sleep") as mock_sleep,
                ):
                    result = self.provider.read("/hello.txt")

                self.assertEqual(result.data, b"world")
                self.assertEqual(calls, 3)
                self.assertEqual(mock_sleep.call_count, 2)
                mock_sleep.assert_any_call(0.01)
                mock_sleep.assert_any_call(0.02)

    def test_raises_vfs_error_when_retries_exhausted(self) -> None:
        calls = 0

        def always_fail(self_obj: LocalProvider, path: str):
            nonlocal calls
            calls += 1
            raise OSError(errno.ESTALE, "Stale file handle")

        with (
            mock.patch.object(LocalProvider, "_read", always_fail),
            mock.patch("fial.providers.smb.time.sleep") as mock_sleep,
        ):
            with self.assertRaises(VFSError) as ctx:
                self.provider.read("/hello.txt")

        self.assertEqual(calls, 3)  # 1 initial + 2 retries
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertEqual(ctx.exception.path, "/hello.txt")
        self.assertIsInstance(ctx.exception.__cause__, OSError)

    def test_does_not_retry_non_transient_os_error(self) -> None:
        calls = 0

        def perm_fail(self_obj: LocalProvider, path: str):
            nonlocal calls
            calls += 1
            raise PermissionError(errno.EACCES, "Permission denied")

        with (
            mock.patch.object(LocalProvider, "_read", perm_fail),
            mock.patch("fial.providers.smb.time.sleep") as mock_sleep,
        ):
            with self.assertRaises(PermissionDeniedError) as ctx:
                self.provider.read("/hello.txt")

        self.assertIsInstance(ctx.exception.__cause__, PermissionError)

        self.assertEqual(calls, 1)
        mock_sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
