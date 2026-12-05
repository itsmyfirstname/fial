"""Pure Python standard-library S3 storage provider for Fial.

Uses path-style addressing (`/{bucket}/{key}`) and AWS Signature Version 4
(`AWS4-HMAC-SHA256`), so it works out of the box with AWS S3, MinIO,
Cloudflare R2, TrueNAS S3, and any other S3-compatible object store with
zero third-party dependencies.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import email.utils
import hashlib
import hmac
import http.client
import json
import os
from typing import Any
from urllib.parse import quote, urlsplit
import xml.etree.ElementTree as ET

from .base import (
    Entry,
    InvalidPathError,
    IsADirectoryError,
    NotADirectoryError,
    NotFoundError,
    PermissionDeniedError,
    ReadResult,
    VFSError,
    VFSProvider,
)

_METADATA_HEADER = "x-amz-meta-fial-metadata"

TransportFn = Callable[
    [str, str, dict[str, str], dict[str, str], bytes],
    tuple[int, Mapping[str, str], bytes],
]


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _uri_encode(value: str, *, safe: str = "-_.~") -> str:
    return quote(value, safe=safe)


def _canonical_query_string(
    query: Mapping[str, str] | Sequence[tuple[str, str]] | None,
) -> str:
    if not query:
        return ""
    items = list(query.items()) if isinstance(query, Mapping) else list(query)
    encoded = sorted(
        (_uri_encode(str(k)), _uri_encode(str(v))) for k, v in items
    )
    return "&".join(f"{k}={v}" for k, v in encoded)


def sign_s3_request(
    *,
    method: str,
    path: str,
    query: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
    payload: bytes = b"",
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "s3",
    session_token: str | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Sign an S3 HTTP request using AWS Signature Version 4.

    `path` should be the unencoded request path (e.g. `/bucket/dir/file name.txt`).
    Returns a new dictionary of request headers including `x-amz-date`,
    `x-amz-content-sha256`, optional `x-amz-security-token`, and `Authorization`.
    """
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    out_headers: dict[str, str] = dict(headers) if headers else {}

    # Remove any existing case-variants of headers we set authoritatively.
    managed = {"x-amz-date", "x-amz-content-sha256", "authorization"}
    if session_token is not None:
        managed.add("x-amz-security-token")
    out_headers = {
        k: v for k, v in out_headers.items() if k.lower() not in managed
    }
    out_headers["x-amz-date"] = amz_date
    out_headers["x-amz-content-sha256"] = payload_hash
    if session_token:
        out_headers["x-amz-security-token"] = session_token

    normalized = sorted(
        (k.lower(), " ".join(str(v).strip().split()))
        for k, v in out_headers.items()
    )
    canonical_headers = "".join(f"{k}:{v}\n" for k, v in normalized)
    signed_headers = ";".join(k for k, _ in normalized)

    canonical_uri = _uri_encode(path or "/", safe="/-_.~")
    canonical_query = _canonical_query_string(query)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    canonical_request_hash = hashlib.sha256(
        canonical_request.encode("utf-8")
    ).hexdigest()
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            canonical_request_hash,
        ]
    )

    k_date = _hmac_sha256(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(
        k_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    out_headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out_headers


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _parse_iso8601(value: str | None) -> float:
    if not value:
        return 0.0
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _parse_http_date(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return _parse_iso8601(value)
    if dt is None:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _encode_metadata(metadata: dict[str, Any] | None) -> dict[str, str]:
    if not metadata:
        return {}
    encoded = json.dumps(metadata, separators=(",", ":"), ensure_ascii=True)
    return {_METADATA_HEADER: encoded}


def _decode_metadata(headers: Mapping[str, str]) -> dict[str, Any]:
    lowered = {k.lower(): v for k, v in headers.items()}
    raw_json = lowered.get(_METADATA_HEADER)
    result: dict[str, Any] = {}
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                result.update(parsed)
        except json.JSONDecodeError:
            pass
    for key, value in lowered.items():
        if key.startswith("x-amz-meta-") and key != _METADATA_HEADER:
            meta_key = key[len("x-amz-meta-") :]
            result.setdefault(meta_key, value)
    return result


def _parse_s3_error(body: bytes) -> tuple[str | None, str | None]:
    if not body:
        return None, None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None, None
    code: str | None = None
    message: str | None = None
    for child in root:
        tag = _strip_ns(child.tag)
        if tag == "Code" and child.text:
            code = child.text.strip()
        elif tag == "Message" and child.text:
            message = child.text.strip()
    return code, message


class S3Provider(VFSProvider):
    """Stores files in an S3-compatible bucket using path-style HTTP requests."""

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        region: str | None = None,
        endpoint: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        session_token: str | None = None,
        timeout: float = 15.0,
        transport: TransportFn | None = None,
    ) -> None:
        cleaned_bucket = bucket.strip("/")
        if not cleaned_bucket:
            raise ValueError("bucket must not be empty")

        self.bucket = cleaned_bucket
        self.prefix = prefix.strip("/")
        self.region = region or os.environ.get("AWS_REGION") or "us-east-1"
        self.access_key = (
            access_key
            if access_key is not None
            else os.environ.get("AWS_ACCESS_KEY_ID")
        )
        self.secret_key = (
            secret_key
            if secret_key is not None
            else os.environ.get("AWS_SECRET_ACCESS_KEY")
        )
        self.session_token = (
            session_token
            if session_token is not None
            else os.environ.get("AWS_SESSION_TOKEN")
        )
        self.timeout = timeout
        self._transport = transport

        endpoint_url = endpoint or f"https://s3.{self.region}.amazonaws.com"
        if "://" not in endpoint_url:
            endpoint_url = f"https://{endpoint_url}"
        parsed = urlsplit(endpoint_url)
        if not parsed.hostname:
            raise ValueError(f"Invalid S3 endpoint URL: {endpoint_url}")

        self.endpoint = endpoint_url.rstrip("/")
        self._scheme = parsed.scheme.lower()
        if self._scheme not in ("http", "https"):
            raise ValueError(f"Unsupported endpoint scheme: {self._scheme}")
        self._host = parsed.hostname
        self._port = parsed.port
        self._base_path = parsed.path.rstrip("/")

        default_port = 443 if self._scheme == "https" else 80
        if self._port is None or self._port == default_port:
            self._host_header = self._host
        else:
            self._host_header = f"{self._host}:{self._port}"

    def _validate_path(self, path: str) -> None:
        if not path or not path.startswith("/") or "\x00" in path:
            raise InvalidPathError(f"Invalid path: {path!r}", path=path)
        if ".." in path.split("/"):
            raise InvalidPathError(f"Path traversal not allowed: {path}", path=path)

    def _key_for_path(self, path: str) -> str:
        rel = path.lstrip("/")
        if self.prefix:
            return f"{self.prefix}/{rel}" if rel else self.prefix
        return rel

    def _dir_prefix(self, path: str) -> str:
        if path == "/":
            return f"{self.prefix}/" if self.prefix else ""
        return f"{self._key_for_path(path)}/"

    def _path_from_key(self, key: str) -> str:
        rel = key
        if self.prefix:
            pref = f"{self.prefix}/"
            if rel.startswith(pref):
                rel = rel[len(pref) :]
        return "/" + rel.lstrip("/")

    def _raw_bucket_path(self) -> str:
        return f"{self._base_path}/{self.bucket}"

    def _raw_object_path(self, key: str) -> str:
        return f"{self._base_path}/{self.bucket}/{key}"

    def _http_transport(
        self,
        method: str,
        encoded_path: str,
        query: dict[str, str],
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, str], bytes]:
        query_str = _canonical_query_string(query)
        target = f"{encoded_path}?{query_str}" if query_str else encoded_path

        conn: http.client.HTTPConnection
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(
                self._host, self._port, timeout=self.timeout
            )
        else:
            conn = http.client.HTTPConnection(
                self._host, self._port, timeout=self.timeout
            )

        try:
            conn.request(
                method,
                target,
                body=body if body else None,
                headers=headers,
            )
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, resp_body
        except (OSError, http.client.HTTPException) as exc:
            raise VFSError(f"S3 transport error: {exc}") from exc
        finally:
            conn.close()

    def _request(
        self,
        method: str,
        raw_path: str,
        *,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> tuple[int, dict[str, str], bytes]:
        req_query = dict(query) if query else {}
        req_headers = dict(headers) if headers else {}
        req_headers.setdefault("Host", self._host_header)

        if self.access_key and self.secret_key:
            req_headers = sign_s3_request(
                method=method,
                path=raw_path,
                query=req_query,
                headers=req_headers,
                payload=body,
                access_key=self.access_key,
                secret_key=self.secret_key,
                region=self.region,
                session_token=self.session_token,
            )

        encoded_path = _uri_encode(raw_path, safe="/-_.~")
        transport = self._transport or self._http_transport
        status, resp_headers, resp_body = transport(
            method, encoded_path, req_query, req_headers, body
        )
        normalized_headers = {k.lower(): v for k, v in resp_headers.items()}
        return status, normalized_headers, resp_body

    def _raise_for_status(self, status: int, body: bytes, path: str) -> None:
        code, message = _parse_s3_error(body)
        detail = f"{code}: {message}" if code and message else (
            message or code or f"HTTP {status}"
        )

        if status == 404 or code in ("NoSuchKey", "NoSuchBucket"):
            raise NotFoundError(f"Path not found ({detail}): {path}", path=path)
        if status in (401, 403) or code in (
            "AccessDenied",
            "InvalidAccessKeyId",
            "SignatureDoesNotMatch",
            "ExpiredToken",
        ):
            raise PermissionDeniedError(
                f"Access denied ({detail}): {path}", path=path
            )
        raise VFSError(f"S3 request failed ({detail}): {path}", path=path)

    def _list_objects_v2(
        self,
        *,
        prefix: str,
        delimiter: str | None = None,
        max_keys: int | None = None,
        continuation_token: str | None = None,
        path: str = "/",
    ) -> tuple[list[dict[str, Any]], list[str], str | None]:
        query: dict[str, str] = {"list-type": "2"}
        if prefix:
            query["prefix"] = prefix
        if delimiter is not None:
            query["delimiter"] = delimiter
        if max_keys is not None:
            query["max-keys"] = str(max_keys)
        if continuation_token:
            query["continuation-token"] = continuation_token

        status, _, body = self._request(
            "GET", self._raw_bucket_path(), query=query
        )
        if status != 200:
            self._raise_for_status(status, body, path)

        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise VFSError(f"Invalid S3 XML response: {exc}", path=path) from exc

        contents: list[dict[str, Any]] = []
        common_prefixes: list[str] = []
        is_truncated = False
        next_token: str | None = None

        for child in root:
            tag = _strip_ns(child.tag)
            if tag == "Contents":
                item: dict[str, Any] = {}
                for sub in child:
                    sub_tag = _strip_ns(sub.tag)
                    if sub_tag == "Key" and sub.text is not None:
                        item["key"] = sub.text
                    elif sub_tag == "Size" and sub.text is not None:
                        item["size"] = int(sub.text)
                    elif sub_tag == "LastModified" and sub.text is not None:
                        item["mtime"] = _parse_iso8601(sub.text)
                if "key" in item:
                    contents.append(item)
            elif tag == "CommonPrefixes":
                for sub in child:
                    if _strip_ns(sub.tag) == "Prefix" and sub.text:
                        common_prefixes.append(sub.text)
            elif tag == "IsTruncated" and child.text:
                is_truncated = child.text.strip().lower() == "true"
            elif tag == "NextContinuationToken" and child.text:
                next_token = child.text.strip()

        return contents, common_prefixes, (next_token if is_truncated else None)

    def _is_dir(self, path: str) -> bool:
        if path == "/":
            return True
        contents, common_prefixes, _ = self._list_objects_v2(
            prefix=self._dir_prefix(path),
            max_keys=1,
            path=path,
        )
        return bool(contents or common_prefixes)

    def read(self, path: str) -> ReadResult:
        self._validate_path(path)
        if path == "/":
            raise IsADirectoryError("Path is a directory: /", path="/")

        key = self._key_for_path(path)
        status, headers, body = self._request("GET", self._raw_object_path(key))
        if status == 200:
            return ReadResult(
                path=path,
                data=body,
                metadata=_decode_metadata(headers),
            )
        if status == 404:
            if self._is_dir(path):
                raise IsADirectoryError(f"Path is a directory: {path}", path=path)
            raise NotFoundError(f"Path not found: {path}", path=path)

        self._raise_for_status(status, body, path)
        raise AssertionError("unreachable")  # pragma: no cover

    def write(
        self,
        path: str,
        data: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        self._validate_path(path)
        if path == "/":
            raise IsADirectoryError("Cannot write to directory: /", path="/")

        key = self._key_for_path(path)
        headers: dict[str, str] = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(data)),
        }
        headers.update(_encode_metadata(metadata))

        status, _, body = self._request(
            "PUT",
            self._raw_object_path(key),
            headers=headers,
            body=data,
        )
        if status not in (200, 201, 204):
            self._raise_for_status(status, body, path)
        return len(data)

    def list(self, path: str) -> list[Entry]:
        self._validate_path(path)
        dir_prefix = self._dir_prefix(path)
        entries: dict[str, Entry] = {}
        token: str | None = None
        saw_any = False

        while True:
            contents, common_prefixes, token = self._list_objects_v2(
                prefix=dir_prefix,
                delimiter="/",
                continuation_token=token,
                path=path,
            )
            if contents or common_prefixes:
                saw_any = True

            for cp in common_prefixes:
                rel = cp[len(dir_prefix) :].rstrip("/")
                if not rel or "/" in rel:
                    continue
                entry_path = (
                    f"/{rel}" if path == "/" else f"{path.rstrip('/')}/{rel}"
                )
                entries[rel] = Entry(
                    name=rel,
                    path=entry_path,
                    kind="dir",
                    size=0,
                    mtime=0.0,
                )

            for obj in contents:
                key = obj["key"]
                if key == dir_prefix:
                    continue
                rel = key[len(dir_prefix) :]
                if not rel or "/" in rel:
                    continue
                entry_path = self._path_from_key(key)
                entries[rel] = Entry(
                    name=rel,
                    path=entry_path,
                    kind="file",
                    size=int(obj.get("size", 0)),
                    mtime=float(obj.get("mtime", 0.0)),
                )

            if not token:
                break

        if path != "/" and not saw_any:
            key = self._key_for_path(path)
            status, _, body = self._request("HEAD", self._raw_object_path(key))
            if status == 200:
                raise NotADirectoryError(f"Path is a file: {path}", path=path)
            if status == 404:
                raise NotFoundError(f"Directory not found: {path}", path=path)
            self._raise_for_status(status, body, path)

        return sorted(entries.values(), key=lambda e: (e.kind != "dir", e.name))

    def stat(self, path: str) -> Entry:
        self._validate_path(path)
        if path == "/":
            return Entry(name="/", path="/", kind="dir", size=0, mtime=0.0)

        key = self._key_for_path(path)
        status, headers, body = self._request("HEAD", self._raw_object_path(key))
        if status == 200:
            try:
                size = int(headers.get("content-length", "0"))
            except ValueError:
                size = 0
            mtime = _parse_http_date(headers.get("last-modified"))
            return Entry(
                name=path.rsplit("/", 1)[-1],
                path=path,
                kind="file",
                size=size,
                mtime=mtime,
                metadata=_decode_metadata(headers),
            )
        if status == 404:
            if self._is_dir(path):
                return Entry(
                    name=path.rsplit("/", 1)[-1],
                    path=path,
                    kind="dir",
                    size=0,
                    mtime=0.0,
                )
            raise NotFoundError(f"Path not found: {path}", path=path)

        self._raise_for_status(status, body, path)
        raise AssertionError("unreachable")  # pragma: no cover

    def _delete_prefix(self, prefix: str, path: str) -> bool:
        keys: list[str] = []
        token: str | None = None
        while True:
            contents, _, token = self._list_objects_v2(
                prefix=prefix,
                continuation_token=token,
                path=path,
            )
            keys.extend(obj["key"] for obj in contents)
            if not token:
                break

        for key in keys:
            status, _, body = self._request(
                "DELETE", self._raw_object_path(key)
            )
            if status not in (200, 204, 404):
                self._raise_for_status(status, body, self._path_from_key(key))
        return bool(keys)

    def delete(self, path: str, *, recursive: bool = False) -> bool:
        self._validate_path(path)
        if path == "/":
            if not recursive:
                raise IsADirectoryError(
                    "Cannot delete root without recursive=True", path="/"
                )
            return self._delete_prefix(self._dir_prefix("/"), path="/")

        key = self._key_for_path(path)
        status, _, body = self._request("HEAD", self._raw_object_path(key))
        if status == 200:
            del_status, _, del_body = self._request(
                "DELETE", self._raw_object_path(key)
            )
            if del_status not in (200, 204):
                self._raise_for_status(del_status, del_body, path)
            return True

        if status == 404:
            if not self._is_dir(path):
                return False
            if not recursive:
                raise IsADirectoryError(
                    f"Path is a directory (use recursive=True): {path}",
                    path=path,
                )
            return self._delete_prefix(self._dir_prefix(path), path=path)

        self._raise_for_status(status, body, path)
        return False  # pragma: no cover
