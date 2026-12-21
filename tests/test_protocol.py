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
        assert resp is not None and "error" in resp
        self.assertEqual(resp["error"]["code"], INVALID_REQUEST)

        resp = self.dispatcher.dispatch(make_request("vfs.nope"))
        assert resp is not None and "error" in resp
        self.assertEqual(resp["error"]["code"], METHOD_NOT_FOUND)

    def test_invalid_params(self) -> None:
        resp = self.dispatcher.dispatch(make_request("vfs.read", {}))
        assert resp is not None and "error" in resp
        self.assertEqual(resp["error"]["code"], INVALID_PARAMS)

    def test_roundtrip_and_not_found(self) -> None:
        resp = self.dispatcher.dispatch(
            make_request("vfs.write", {"path": "fial:///any/layout/note.txt", "content": "hi"})
        )
        assert resp is not None and "result" in resp and isinstance(resp["result"], dict)
        self.assertEqual(resp["result"]["bytes_written"], 2)

        resp = self.dispatcher.dispatch(make_request("vfs.read", {"path": "/any/layout/note.txt"}))
        assert resp is not None and "result" in resp and isinstance(resp["result"], dict)
        self.assertEqual(resp["result"]["content"], "hi")

        resp = self.dispatcher.dispatch(make_request("vfs.read", {"path": "/missing"}))
        assert resp is not None and "error" in resp
        self.assertEqual(resp["error"]["code"], NotFoundError.code)


class TestNotificationsAndBatches(unittest.TestCase):
    def setUp(self) -> None:
        self.dispatcher = FialDispatcher(MemoryProvider())

    def test_notification_gets_no_response(self) -> None:
        self.assertIsNone(self.dispatcher.dispatch({"jsonrpc": "2.0", "method": "rpc.ping"}))
        self.assertEqual(
            self.dispatcher.dispatch_bytes(b'{"jsonrpc": "2.0", "method": "rpc.ping"}'), b""
        )

    def test_notification_is_executed(self) -> None:
        note = {
            "jsonrpc": "2.0",
            "method": "vfs.write",
            "params": {"path": "/n.txt", "content": "hi"},
        }
        self.assertIsNone(self.dispatcher.dispatch(note))
        resp = self.dispatcher.dispatch(make_request("vfs.read", {"path": "/n.txt"}))
        assert resp is not None and "result" in resp and isinstance(resp["result"], dict)
        self.assertEqual(resp["result"]["content"], "hi")

    def test_failing_notifications_get_no_response(self) -> None:
        for note in [
            {"jsonrpc": "2.0", "method": "vfs.nope"},
            {"jsonrpc": "2.0", "method": "vfs.read", "params": {}},
            {"jsonrpc": "2.0", "method": "vfs.read", "params": []},
            {"jsonrpc": "2.0", "method": "vfs.read", "params": {"path": "/missing"}},
        ]:
            with self.subTest(note=note):
                self.assertIsNone(self.dispatcher.dispatch(note))

    def test_null_id_is_a_request(self) -> None:
        resp = self.dispatcher.dispatch({"jsonrpc": "2.0", "id": None, "method": "rpc.ping"})
        assert resp is not None and "result" in resp
        self.assertIsNone(resp["id"])

    def test_invalid_request_without_id_still_gets_error(self) -> None:
        resp = self.dispatcher.dispatch({"method": "rpc.ping"})
        assert resp is not None and "error" in resp
        self.assertEqual(resp["error"]["code"], INVALID_REQUEST)
        self.assertIsNone(resp["id"])

    def test_batch_returns_array_of_responses(self) -> None:
        body = json.dumps(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "rpc.ping"},
                {"jsonrpc": "2.0", "method": "rpc.ping"},
                {"jsonrpc": "2.0", "id": "b", "method": "vfs.nope"},
            ]
        ).encode("utf-8")
        resp = json.loads(self.dispatcher.dispatch_bytes(body))
        self.assertIsInstance(resp, list)
        self.assertEqual([r["id"] for r in resp], [1, "b"])
        self.assertTrue(resp[0]["result"]["ok"])
        self.assertEqual(resp[1]["error"]["code"], METHOD_NOT_FOUND)

    def test_batch_reproduction_from_issue(self) -> None:
        resp = self.dispatcher.dispatch_message([{"jsonrpc": "2.0", "id": 1, "method": "rpc.ping"}])
        assert isinstance(resp, list)
        self.assertEqual(len(resp), 1)
        self.assertIn("result", resp[0])

    def test_empty_batch_is_single_invalid_request(self) -> None:
        resp = json.loads(self.dispatcher.dispatch_bytes(b"[]"))
        self.assertIsInstance(resp, dict)
        self.assertEqual(resp["error"]["code"], INVALID_REQUEST)
        self.assertIsNone(resp["id"])

    def test_invalid_batch_elements_get_own_errors(self) -> None:
        resp = json.loads(self.dispatcher.dispatch_bytes(b"[1, {}, 2]"))
        self.assertIsInstance(resp, list)
        self.assertEqual(len(resp), 3)
        for item in resp:
            self.assertEqual(item["error"]["code"], INVALID_REQUEST)
            self.assertIsNone(item["id"])

    def test_all_notification_batch_returns_nothing(self) -> None:
        body = json.dumps(
            [
                {"jsonrpc": "2.0", "method": "rpc.ping"},
                {"jsonrpc": "2.0", "method": "vfs.nope"},
            ]
        ).encode("utf-8")
        self.assertEqual(self.dispatcher.dispatch_bytes(body), b"")

    def test_parse_error_in_batch_is_single_error(self) -> None:
        raw = self.dispatcher.dispatch_bytes(b'[{"jsonrpc": "2.0", "method": "rpc.ping"},')
        resp = json.loads(raw)
        self.assertIsInstance(resp, dict)
        self.assertEqual(resp["error"]["code"], PARSE_ERROR)
        self.assertIsNone(resp["id"])


if __name__ == "__main__":
    unittest.main()
