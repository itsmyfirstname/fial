"""End-to-end client/server integration tests over Unix sockets and TCP."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

from fial import (
    FialClient,
    FialServer,
    LocalProvider,
    MemoryProvider,
    NotFoundError,
)

_MixinBase = unittest.TestCase if TYPE_CHECKING else object


class ClientServerTestsMixin(_MixinBase):
    client: FialClient

    def test_ping_and_crud(self) -> None:
        pong = self.client.ping()
        self.assertTrue(pong["ok"])

        self.assertFalse(self.client.exists("fial:///anything/hello.txt"))

        written = self.client.write(
            "fial:///anything/hello.txt",
            "hello over json-rpc",
            metadata={"source": "test"},
        )
        self.assertEqual(written, len("hello over json-rpc"))
        self.assertTrue(self.client.exists("/anything/hello.txt"))
        self.assertEqual(self.client.read("fial:///anything/hello.txt"), "hello over json-rpc")

        st = self.client.stat("/anything/hello.txt")
        self.assertEqual(st.kind, "file")
        self.assertEqual(st.metadata, {"source": "test"})

        entries = self.client.list("/anything")
        self.assertEqual([e.name for e in entries], ["hello.txt"])

        self.assertTrue(self.client.delete("/anything/hello.txt"))
        with self.assertRaises(NotFoundError):
            self.client.read("/anything/hello.txt")

    def _post_raw(self, body: bytes) -> tuple[int, str | None, bytes]:
        conn, rpc_path = self.client._open_connection()
        try:
            headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
            conn.request("POST", rpc_path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Length"), resp.read()
        finally:
            conn.close()

    def test_notification_gets_204_no_content(self) -> None:
        status, length, body = self._post_raw(b'{"jsonrpc": "2.0", "method": "rpc.ping"}')
        self.assertEqual(status, 204)
        self.assertEqual(length, "0")
        self.assertEqual(body, b"")

    def test_batch_gets_json_array(self) -> None:
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": "rpc.ping"},
            {"jsonrpc": "2.0", "method": "rpc.ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "vfs.nope"},
        ]
        status, _length, body = self._post_raw(json.dumps(batch).encode("utf-8"))
        self.assertEqual(status, 200)
        decoded = json.loads(body)
        self.assertIsInstance(decoded, list)
        self.assertEqual([r["id"] for r in decoded], [1, 2])

    def test_binary_roundtrip(self) -> None:
        raw = b"\x00\x01\x02\xffbinary-data"
        self.client.write_bytes("/blobs/sample.bin", raw)
        res = self.client.read_bytes("/blobs/sample.bin")
        self.assertEqual(res.data, raw)


class TestUnixSocketTransport(ClientServerTestsMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self._tmp.name)
        sock_path = tmp_path / "fial.sock"
        provider = LocalProvider(tmp_path / "data")
        self.server = FialServer(provider, listen=f"unix://{sock_path}", quiet=True)
        endpoint = self.server.start()
        self.client = FialClient(endpoint)

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()


class TestTCPHTTPTransport(ClientServerTestsMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.server = FialServer(
            MemoryProvider(),
            listen="http://127.0.0.1:0",
            quiet=True,
        )
        endpoint = self.server.start()
        self.client = FialClient(endpoint)

    def tearDown(self) -> None:
        self.server.close()


if __name__ == "__main__":
    unittest.main()
