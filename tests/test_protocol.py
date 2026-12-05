"""Unit tests for URI/path normalization and JSON-RPC 2.0 dispatching."""

from __future__ import annotations

import json
import unittest

from fial.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    FialDispatcher,
    format_uri,
    make_request,
    normalize_path,
)
from fial.providers import InvalidPathError, MemoryProvider, NotFoundError


class TestNormalizePath(unittest.TestCase):
    def test_accepts_fial_uris_and_raw_paths(self) -> None:
        self.assertEqual(normalize_path("fial:///a/b/c.txt"), "/a/b/c.txt")
        self.assertEqual(normalize_path("fial://a/b/c.txt"), "/a/b/c.txt")
        self.assertEqual(normalize_path("/a/b/c.txt"), "/a/b/c.txt")
        self.assertEqual(normalize_path("a/b/c.txt"), "/a/b/c.txt")
        self.assertEqual(normalize_path("fial:///"), "/")
        self.assertEqual(normalize_path("/"), "/")
        self.assertEqual(normalize_path("/a//b/./c/"), "/a/b/c")

    def test_format_uri(self) -> None:
        self.assertEqual(format_uri("/notes/hello.md"), "fial:///notes/hello.md")
        self.assertEqual(format_uri("/"), "fial:///")

    def test_rejects_traversal_and_bad_schemes(self) -> None:
        for bad in [
            "",
            "http://example.com/a",
            "fial:///a/../secret",
            "/../etc/passwd",
            "/a\\b",
            "/a\x00b",
        ]:
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidPathError):
                    normalize_path(bad)


class TestDispatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.dispatcher = FialDispatcher(MemoryProvider())

    def test_parse_error(self) -> None:
        raw = self.dispatcher.dispatch_bytes(b"{not json")
        resp = json.loads(raw)
        self.assertEqual(resp["error"]["code"], PARSE_ERROR)

    def test_invalid_request_and_unknown_method(self) -> None:
        resp = self.dispatcher.dispatch({"method": "rpc.ping"})
        assert "error" in resp
        self.assertEqual(resp["error"]["code"], INVALID_REQUEST)

        resp = self.dispatcher.dispatch(make_request("vfs.nope"))
        assert "error" in resp
        self.assertEqual(resp["error"]["code"], METHOD_NOT_FOUND)

    def test_invalid_params(self) -> None:
        resp = self.dispatcher.dispatch(make_request("vfs.read", {}))
        assert "error" in resp
        self.assertEqual(resp["error"]["code"], INVALID_PARAMS)

    def test_roundtrip_and_not_found(self) -> None:
        resp = self.dispatcher.dispatch(
            make_request("vfs.write", {"path": "fial:///any/layout/note.txt", "content": "hi"})
        )
        assert "result" in resp and isinstance(resp["result"], dict)
        self.assertEqual(resp["result"]["bytes_written"], 2)

        resp = self.dispatcher.dispatch(make_request("vfs.read", {"path": "/any/layout/note.txt"}))
        assert "result" in resp and isinstance(resp["result"], dict)
        self.assertEqual(resp["result"]["content"], "hi")

        resp = self.dispatcher.dispatch(make_request("vfs.read", {"path": "/missing"}))
        assert "error" in resp
        self.assertEqual(resp["error"]["code"], NotFoundError.code)


if __name__ == "__main__":
    unittest.main()
