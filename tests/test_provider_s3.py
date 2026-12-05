"""Unit tests for the pure-stdlib S3 storage provider."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import email.utils
import os
import unittest
from unittest import mock
from urllib.parse import unquote
import xml.etree.ElementTree as ET

from fial.providers.base import (
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    VFSError,
)
from fial.providers.s3 import S3Provider, sign_s3_request
from tests.test_providers import ProviderContractMixin

_S3_NS = "http://s3.amazonaws.com/doc/2006-03-01/"


@dataclass
class _FakeObject:
    data: bytes
    mtime: datetime
    meta_headers: dict[str, str] = field(default_factory=dict)


class FakeS3Server:
    """In-memory path-style S3 server callable compatible with `S3Provider(transport=...)`."""

    def __init__(self, bucket: str, *, page_size: int = 1000) -> None:
        self.bucket = bucket
        self.page_size = page_size
        self.objects: dict[str, _FakeObject] = {}
        self.requests: list[tuple[str, str, dict[str, str], dict[str, str], bytes]] = []

    def __call__(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, str], bytes]:
        self.requests.append((method, path, dict(query), dict(headers), body))
        decoded = unquote(path)
        bucket_prefix = f"/{self.bucket}"

        if decoded == bucket_prefix and method == "GET" and query.get("list-type") == "2":
            return self._handle_list_v2(query)

        if not decoded.startswith(bucket_prefix + "/"):
            return self._xml_error(404, "NoSuchBucket", "Bucket not found")

        key = decoded[len(bucket_prefix) + 1 :]

        if method == "PUT":
            meta = {
                k.lower(): v
                for k, v in headers.items()
                if k.lower().startswith("x-amz-meta-")
            }
            self.objects[key] = _FakeObject(
                data=body,
                mtime=datetime(2026, 6, 15, 12, 30, 0, tzinfo=timezone.utc),
                meta_headers=meta,
            )
            return 200, {"ETag": '"fake-etag"'}, b""

        if method == "GET":
            obj = self.objects.get(key)
            if obj is None:
                return self._xml_error(404, "NoSuchKey", "Key not found")
            resp_headers = {
                "Content-Length": str(len(obj.data)),
                "Last-Modified": email.utils.format_datetime(obj.mtime, usegmt=True),
                **obj.meta_headers,
            }
            return 200, resp_headers, obj.data

        if method == "HEAD":
            obj = self.objects.get(key)
            if obj is None:
                return 404, {}, b""
            resp_headers = {
                "Content-Length": str(len(obj.data)),
                "Last-Modified": email.utils.format_datetime(obj.mtime, usegmt=True),
                **obj.meta_headers,
            }
            return 200, resp_headers, b""

        if method == "DELETE":
            self.objects.pop(key, None)
            return 204, {}, b""

        return self._xml_error(405, "MethodNotAllowed", f"Unsupported method {method}")

    def _handle_list_v2(
        self, query: dict[str, str]
    ) -> tuple[int, dict[str, str], bytes]:
        prefix = query.get("prefix", "")
        delimiter = query.get("delimiter")
        max_keys = min(int(query.get("max-keys", self.page_size)), self.page_size)
        start_idx = int(query.get("continuation-token", "0"))

        matching_keys = sorted(k for k in self.objects if k.startswith(prefix))

        items: list[tuple[str, str | _FakeObject]] = []
        seen_prefixes: set[str] = set()
        for key in matching_keys:
            remainder = key[len(prefix) :]
            if delimiter and delimiter in remainder:
                cp = prefix + remainder.split(delimiter, 1)[0] + delimiter
                if cp not in seen_prefixes:
                    seen_prefixes.add(cp)
                    items.append(("prefix", cp))
            else:
                items.append(("object", key))

        page = items[start_idx : start_idx + max_keys]
        next_idx = start_idx + len(page)
        truncated = next_idx < len(items)

        root = ET.Element("ListBucketResult", xmlns=_S3_NS)
        ET.SubElement(root, "Name").text = self.bucket
        ET.SubElement(root, "Prefix").text = prefix
        ET.SubElement(root, "IsTruncated").text = "true" if truncated else "false"
        if truncated:
            ET.SubElement(root, "NextContinuationToken").text = str(next_idx)

        for kind, val in page:
            if kind == "prefix":
                cp_el = ET.SubElement(root, "CommonPrefixes")
                ET.SubElement(cp_el, "Prefix").text = str(val)
            else:
                key_str = str(val)
                obj = self.objects[key_str]
                c_el = ET.SubElement(root, "Contents")
                ET.SubElement(c_el, "Key").text = key_str
                ET.SubElement(c_el, "Size").text = str(len(obj.data))
                ET.SubElement(c_el, "LastModified").text = obj.mtime.strftime(
                    "%Y-%m-%dT%H:%M:%S.000Z"
                )

        return 200, {"Content-Type": "application/xml"}, ET.tostring(root, encoding="utf-8")

    @staticmethod
    def _xml_error(status: int, code: str, message: str) -> tuple[int, dict[str, str], bytes]:
        root = ET.Element("Error")
        ET.SubElement(root, "Code").text = code
        ET.SubElement(root, "Message").text = message
        return status, {"Content-Type": "application/xml"}, ET.tostring(root, encoding="utf-8")


class TestSigV4Signing(unittest.TestCase):
    def test_aws_official_get_object_vector(self) -> None:
        """Matches the official AWS S3 SigV4 GET Object test vector."""
        headers = sign_s3_request(
            method="GET",
            path="/test.txt",
            headers={
                "Host": "examplebucket.s3.amazonaws.com",
                "Range": "bytes=0-9",
            },
            payload=b"",
            access_key="AKIAIOSFODNN7EXAMPLE",
            secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            region="us-east-1",
            now=datetime(2013, 5, 24, 0, 0, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(headers["x-amz-date"], "20130524T000000Z")
        self.assertEqual(
            headers["x-amz-content-sha256"],
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        )
        self.assertEqual(
            headers["Authorization"],
            "AWS4-HMAC-SHA256 "
            "Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
            "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
            "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41",
        )

    def test_aws_official_list_bucket_vector(self) -> None:
        """Matches the official AWS S3 SigV4 GET Bucket (List Objects) test vector."""
        headers = sign_s3_request(
            method="GET",
            path="/",
            query={"max-keys": "2", "prefix": "J"},
            headers={"Host": "examplebucket.s3.amazonaws.com"},
            payload=b"",
            access_key="AKIAIOSFODNN7EXAMPLE",
            secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            region="us-east-1",
            now=datetime(2013, 5, 24, 0, 0, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(
            headers["Authorization"],
            "AWS4-HMAC-SHA256 "
            "Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
            "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
            "Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7",
        )

    def test_session_token_and_payload_hash_included(self) -> None:
        headers = sign_s3_request(
            method="PUT",
            path="/my-bucket/dir/hello world.txt",
            headers={"Host": "minio.local:9000"},
            payload=b"payload-bytes",
            access_key="AKID",
            secret_key="SECRET",
            region="eu-west-1",
            session_token="SESSION-TOKEN-123",
            now=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        )
        self.assertEqual(headers["x-amz-security-token"], "SESSION-TOKEN-123")
        self.assertIn("x-amz-security-token", headers["Authorization"])
        self.assertIn(
            "Credential=AKID/20260102/eu-west-1/s3/aws4_request",
            headers["Authorization"],
        )


class TestS3ProviderContract(ProviderContractMixin, unittest.TestCase):
    """Runs the shared VFSProvider contract suite against S3Provider."""

    def setUp(self) -> None:
        self.server = FakeS3Server("test-bucket")
        self.provider = S3Provider(
            "test-bucket",
            region="us-east-1",
            endpoint="http://minio.local:9000",
            access_key="test-key",
            secret_key="test-secret",
            transport=self.server,
        )


class TestS3ProviderFeatures(unittest.TestCase):
    def test_env_var_fallback(self) -> None:
        env = {
            "AWS_ACCESS_KEY_ID": "env-ak",
            "AWS_SECRET_ACCESS_KEY": "env-sk",
            "AWS_SESSION_TOKEN": "env-tok",
            "AWS_REGION": "ap-northeast-1",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            provider = S3Provider("my-bucket")
        self.assertEqual(provider.access_key, "env-ak")
        self.assertEqual(provider.secret_key, "env-sk")
        self.assertEqual(provider.session_token, "env-tok")
        self.assertEqual(provider.region, "ap-northeast-1")
        self.assertEqual(
            provider.endpoint, "https://s3.ap-northeast-1.amazonaws.com"
        )

    def test_custom_endpoint_path_style_and_prefix(self) -> None:
        server = FakeS3Server("fial-bucket")
        provider = S3Provider(
            "fial-bucket",
            prefix="workspaces/demo",
            region="us-west-2",
            endpoint="http://minio.local:9000",
            access_key="minio",
            secret_key="minio123",
            transport=server,
        )

        provider.write("/notes/todo.txt", b"buy milk", metadata={"done": False, "count": 3})
        self.assertIn("workspaces/demo/notes/todo.txt", server.objects)

        # Verify request used path-style addressing, custom Host, and SigV4 Authorization
        method, req_path, _, req_headers, _ = server.requests[0]
        self.assertEqual(method, "PUT")
        self.assertEqual(req_path, "/fial-bucket/workspaces/demo/notes/todo.txt")
        self.assertEqual(req_headers["Host"], "minio.local:9000")
        self.assertTrue(req_headers["Authorization"].startswith("AWS4-HMAC-SHA256 "))

        # Read and stat round-trip metadata types accurately
        res = provider.read("/notes/todo.txt")
        self.assertEqual(res.data, b"buy milk")
        self.assertEqual(res.metadata, {"done": False, "count": 3})

        st = provider.stat("/notes/todo.txt")
        self.assertEqual(st.name, "todo.txt")
        self.assertEqual(st.path, "/notes/todo.txt")
        self.assertEqual(st.kind, "file")
        self.assertEqual(st.size, 8)
        self.assertGreater(st.mtime, 0.0)
        self.assertEqual(st.metadata, {"done": False, "count": 3})

        # Virtual directory stat and list
        dir_st = provider.stat("/notes")
        self.assertEqual(dir_st.kind, "dir")
        self.assertEqual(dir_st.name, "notes")
        self.assertEqual(dir_st.path, "/notes")

        root_entries = provider.list("/")
        self.assertEqual([(e.name, e.kind, e.path) for e in root_entries], [("notes", "dir", "/notes")])

    def test_list_virtual_dirs_and_pagination(self) -> None:
        # Force 2 items per page to exercise continuation-token pagination
        server = FakeS3Server("paged-bucket", page_size=2)
        provider = S3Provider(
            "paged-bucket",
            access_key="ak",
            secret_key="sk",
            transport=server,
        )
        provider.write("/a.txt", b"a")
        provider.write("/b.txt", b"bb")
        provider.write("/dir1/x.txt", b"x")
        provider.write("/dir2/y.txt", b"y")
        provider.write("/c.txt", b"ccc")

        entries = provider.list("/")
        self.assertEqual(
            [(e.name, e.kind) for e in entries],
            [
                ("dir1", "dir"),
                ("dir2", "dir"),
                ("a.txt", "file"),
                ("b.txt", "file"),
                ("c.txt", "file"),
            ],
        )

    def test_spaces_and_unicode_metadata(self) -> None:
        server = FakeS3Server("space-bucket")
        provider = S3Provider(
            "space-bucket",
            access_key="ak",
            secret_key="sk",
            transport=server,
        )
        meta = {"author": "Björn", "tags": ["a", "b"], "nested": {"ok": True}}
        provider.write("/my folder/my file.txt", b"content", metadata=meta)

        res = provider.read("/my folder/my file.txt")
        self.assertEqual(res.data, b"content")
        self.assertEqual(res.metadata, meta)

        entries = provider.list("/my folder")
        self.assertEqual([e.name for e in entries], ["my file.txt"])
        self.assertEqual(entries[0].path, "/my folder/my file.txt")

    def test_delete_single_and_recursive_and_root(self) -> None:
        server = FakeS3Server("del-bucket", page_size=2)
        provider = S3Provider("del-bucket", transport=server)
        provider.write("/tree/1.txt", b"1")
        provider.write("/tree/2.txt", b"2")
        provider.write("/tree/sub/3.txt", b"3")
        provider.write("/keep.txt", b"k")

        with self.assertRaises(IsADirectoryError):
            provider.delete("/tree", recursive=False)

        self.assertTrue(provider.delete("/tree", recursive=True))
        self.assertFalse(provider.delete("/tree", recursive=True))
        self.assertEqual(provider.read("/keep.txt").data, b"k")

        with self.assertRaises(IsADirectoryError):
            provider.delete("/", recursive=False)
        self.assertTrue(provider.delete("/", recursive=True))
        self.assertEqual(provider.list("/"), [])

    def test_error_mapping(self) -> None:
        def make_provider(status: int, xml_code: str = "", message: str = "") -> S3Provider:
            body = b""
            if xml_code:
                body = (
                    f"<Error><Code>{xml_code}</Code><Message>{message}</Message></Error>"
                ).encode("utf-8")

            def fake_transport(method, path, query, headers, payload):
                return status, {}, body

            return S3Provider("err-bucket", transport=fake_transport)

        p403 = make_provider(403, "AccessDenied", "Access Denied")
        with self.assertRaises(PermissionDeniedError):
            p403.read("/secret.txt")
        with self.assertRaises(PermissionDeniedError):
            p403.write("/secret.txt", b"x")
        with self.assertRaises(PermissionDeniedError):
            p403.stat("/secret.txt")
        with self.assertRaises(PermissionDeniedError):
            p403.list("/")
        with self.assertRaises(PermissionDeniedError):
            p403.delete("/secret.txt")

        p401 = make_provider(401, "InvalidAccessKeyId", "Bad key")
        with self.assertRaises(PermissionDeniedError):
            p401.read("/secret.txt")

        p500 = make_provider(500, "InternalError", "Boom")
        with self.assertRaises(VFSError):
            p500.read("/fail.txt")

        # 404 on object + empty list -> NotFoundError
        server = FakeS3Server("empty-bucket")
        p_empty = S3Provider("empty-bucket", transport=server)
        with self.assertRaises(NotFoundError):
            p_empty.read("/missing.txt")
        with self.assertRaises(NotFoundError):
            p_empty.stat("/missing.txt")
        with self.assertRaises(NotFoundError):
            p_empty.list("/missing-dir")

        # Invalid paths
        with self.assertRaises(InvalidPathError):
            p_empty.read("relative/path.txt")
        with self.assertRaises(InvalidPathError):
            p_empty.read("/a/../b.txt")

        # Root stat & errors
        root_st = p_empty.stat("/")
        self.assertEqual(root_st.kind, "dir")
        self.assertEqual(root_st.name, "/")
        with self.assertRaises(IsADirectoryError):
            p_empty.read("/")
        with self.assertRaises(IsADirectoryError):
            p_empty.write("/", b"nope")


if __name__ == "__main__":
    unittest.main()
