"""Unit tests for the pure-stdlib GCSProvider using a mock HTTPS transport."""

from __future__ import annotations

import json
import unittest
from urllib.parse import unquote

from fial.providers import (
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
)
from fial.providers.gcs import GCSProvider


class FakeGCSTransport:
    """In-memory mock of the GCS JSON API v1 HTTP endpoints."""

    def __init__(self, bucket: str, *, deny: bool = False) -> None:
        self.bucket = bucket
        self.deny = deny
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}

    def __call__(
        self,
        method: str,
        api_path: str,
        query: dict[str, str],
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, dict[str, str], bytes]:
        if self.deny or headers.get("Authorization") != "Bearer test-token":
            return 403, {}, b'{"error":{"message":"forbidden"}}'

        # Multipart upload: POST /upload/storage/v1/b/{bucket}/o
        if method == "POST" and api_path == f"/upload/storage/v1/b/{self.bucket}/o":
            ctype = headers["Content-Type"]
            boundary = ctype.split("boundary=", 1)[1].encode("utf-8")
            assert body is not None
            parts = body.split(b"--" + boundary)
            meta_part = parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
            data_part = parts[2].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
            meta_json = json.loads(meta_part.decode("utf-8"))
            self.objects[meta_json["name"]] = (
                data_part,
                meta_json.get("metadata", {}),
            )
            return 200, {}, json.dumps({"name": meta_json["name"]}).encode("utf-8")

        # List objects: GET /storage/v1/b/{bucket}/o
        if method == "GET" and api_path == f"/storage/v1/b/{self.bucket}/o":
            prefix = query.get("prefix", "")
            delimiter = query.get("delimiter")
            items = []
            prefixes = set()
            for name, (data, meta) in sorted(self.objects.items()):
                if not name.startswith(prefix):
                    continue
                rem = name[len(prefix) :]
                if delimiter and delimiter in rem:
                    prefixes.add(prefix + rem.split(delimiter, 1)[0] + delimiter)
                else:
                    items.append(
                        {
                            "name": name,
                            "size": str(len(data)),
                            "updated": "2026-12-04T23:00:00Z",
                            "metadata": meta,
                        }
                    )
            return (
                200,
                {},
                json.dumps({"items": items, "prefixes": sorted(prefixes)}).encode("utf-8"),
            )

        # Single object: /storage/v1/b/{bucket}/o/{encoded}
        obj_prefix = f"/storage/v1/b/{self.bucket}/o/"
        if api_path.startswith(obj_prefix):
            obj_name = unquote(api_path[len(obj_prefix) :])
            if method == "GET":
                if obj_name not in self.objects:
                    return 404, {}, b'{"error":{"message":"not found"}}'
                data, meta = self.objects[obj_name]
                if query.get("alt") == "media":
                    return 200, {}, data
                payload = {
                    "name": obj_name,
                    "size": str(len(data)),
                    "updated": "2026-12-04T23:00:00Z",
                    "metadata": meta,
                }
                return 200, {}, json.dumps(payload).encode("utf-8")

            if method == "DELETE":
                if obj_name not in self.objects:
                    return 404, {}, b""
                del self.objects[obj_name]
                return 204, {}, b""

        return 404, {}, b""


class TestGCSProvider(unittest.TestCase):
    def setUp(self) -> None:
        self.transport = FakeGCSTransport("mehays-fial")
        self.provider = GCSProvider(
            "mehays-fial",
            token="test-token",
            transport=self.transport,
        )

    def test_write_read_stat_list_delete(self) -> None:
        written = self.provider.write(
            "/alpha/beta/doc.txt",
            b"hello gcs",
            metadata={"tag": "cloud", "n": 42},
        )
        self.assertEqual(written, 9)

        res = self.provider.read("/alpha/beta/doc.txt")
        self.assertEqual(res.data, b"hello gcs")
        self.assertEqual(res.metadata, {"tag": "cloud", "n": 42})

        st = self.provider.stat("/alpha/beta/doc.txt")
        self.assertEqual(st.kind, "file")
        self.assertEqual(st.size, 9)
        self.assertEqual(st.metadata, {"tag": "cloud", "n": 42})

        root = self.provider.list("/")
        self.assertEqual([e.name for e in root], ["alpha"])
        self.assertEqual(root[0].kind, "dir")

        self.assertTrue(self.provider.delete("/alpha/beta/doc.txt"))
        self.assertFalse(self.provider.delete("/alpha/beta/doc.txt"))
        with self.assertRaises(NotFoundError):
            self.provider.read("/alpha/beta/doc.txt")

    def test_directory_semantics_and_recursive_delete(self) -> None:
        self.provider.write("/dir/a.txt", b"a")
        self.provider.write("/dir/sub/b.txt", b"b")

        with self.assertRaises(IsADirectoryError):
            self.provider.read("/dir")
        with self.assertRaises(IsADirectoryError):
            self.provider.delete("/dir", recursive=False)
        with self.assertRaises(NotADirectoryError):
            self.provider.list("/dir/a.txt")

        st = self.provider.stat("/dir")
        self.assertEqual(st.kind, "dir")

        self.assertTrue(self.provider.delete("/dir", recursive=True))
        with self.assertRaises(NotFoundError):
            self.provider.stat("/dir/a.txt")

    def test_prefix_isolation(self) -> None:
        p = GCSProvider(
            "mehays-fial",
            prefix="prod/v1",
            token="test-token",
            transport=self.transport,
        )
        p.write("/note.txt", b"scoped")
        self.assertIn("prod/v1/note.txt", self.transport.objects)
        self.assertEqual(p.read("/note.txt").data, b"scoped")
        self.assertEqual([e.path for e in p.list("/")], ["/note.txt"])

    def test_permission_denied(self) -> None:
        bad = GCSProvider("mehays-fial", token="wrong", transport=self.transport)
        with self.assertRaises(PermissionDeniedError):
            bad.list("/")


if __name__ == "__main__":
    unittest.main()
