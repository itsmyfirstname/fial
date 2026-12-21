"""Unit tests for typed CLI argument dataclasses and validation."""

from __future__ import annotations

import unittest
from unittest import mock

from fial.cli import parse_command
from fial.cli_args import (
    DaemonArgs,
    LsArgs,
    PingArgs,
    ReadArgs,
    RmArgs,
    StatArgs,
    WriteArgs,
)
from fial.errors import CLIValidationError


class TestCLIArgsSerialization(unittest.TestCase):
    def test_daemon_args_defaults_and_gcs(self) -> None:
        cmd = parse_command(["daemon", "--provider", "gcs", "--bucket", "mehays-fial", "-q"])
        self.assertIsInstance(cmd, DaemonArgs)
        assert isinstance(cmd, DaemonArgs)
        self.assertEqual(cmd.provider, "gcs")
        self.assertEqual(cmd.bucket, "mehays-fial")
        self.assertTrue(cmd.quiet)

    def test_daemon_validation_errors(self) -> None:
        with self.assertRaises(CLIValidationError):
            parse_command(["daemon", "--provider", "gcs"])

        with self.assertRaises(CLIValidationError):
            parse_command(["daemon", "--provider", "s3"])

        with self.assertRaises(CLIValidationError):
            parse_command(["daemon", "--listen", "ftp://example.com"])

        with self.assertRaises(CLIValidationError):
            parse_command(["daemon", "--listen", "http://127.0.0.1:7331"])

        with self.assertRaises(CLIValidationError):
            parse_command(["--host", "http://127.0.0.1:7331", "ping"])

        with mock.patch.dict("os.environ", {"FIAL_HOST": "http://127.0.0.1:7331"}):
            with self.assertRaisesRegex(CLIValidationError, "FIAL_HOST"):
                parse_command(["ping"])

        with self.assertRaises(CLIValidationError):
            parse_command(
                ["daemon", "--provider", "s3", "--bucket", "b", "--endpoint", "ftp://bad"]
            )

        with self.assertRaises(CLIValidationError):
            parse_command(["daemon", "--provider", "local", "--root", "   "])

    def test_write_args_parses_and_validates_metadata(self) -> None:
        cmd = parse_command(
            [
                "-H",
                "unix:///tmp/fial.sock",
                "write",
                "fial:///notes/a.txt",
                "hello",
                "--meta",
                '{"tag": "demo", "n": 1}',
            ]
        )
        self.assertIsInstance(cmd, WriteArgs)
        assert isinstance(cmd, WriteArgs)
        self.assertEqual(cmd.path, "/notes/a.txt")
        self.assertEqual(cmd.content, "hello")
        self.assertEqual(cmd.metadata, {"tag": "demo", "n": 1})
        self.assertEqual(cmd.host, "unix:///tmp/fial.sock")

        with self.assertRaises(CLIValidationError):
            parse_command(["write", "/a.txt", "hi", "--meta", "{bad json"])

        with self.assertRaises(CLIValidationError):
            parse_command(["write", "/a.txt", "hi", "--meta", "[1, 2, 3]"])

    def test_path_and_host_validation_across_commands(self) -> None:
        self.assertEqual(parse_command(["ping"]), PingArgs(host=None))
        self.assertEqual(
            parse_command(["ls", "fial:///a/b/", "--json"]),
            LsArgs(path="/a/b", as_json=True, host=None),
        )
        self.assertEqual(parse_command(["read", "fial:///a.txt"]), ReadArgs(path="/a.txt"))
        self.assertEqual(parse_command(["stat", "/a.txt"]), StatArgs(path="/a.txt"))
        self.assertEqual(
            parse_command(["rm", "-r", "fial:///dir"]),
            RmArgs(path="/dir", recursive=True),
        )

        with self.assertRaises(CLIValidationError):
            parse_command(["read", "/../etc/passwd"])

        with self.assertRaises(CLIValidationError):
            parse_command(["-H", "ftp://bad", "ping"])


if __name__ == "__main__":
    unittest.main()
