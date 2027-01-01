"""Stdlib HTTP + JSON-RPC 2.0 daemon (`fiald`) over a Unix domain socket."""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import threading
import urllib.parse
from pathlib import Path
from typing import Literal

from .errors import InvalidPathError
from .events import SSE_KEEPALIVE, Broker, ChangeEvent, encode_sse, parse_namespace
from .protocol import PROTOCOL_VERSION, FialDispatcher
from .providers.base import VFSProvider
from .types import UnixListenAddress

DEFAULT_SOCKET_PATH = Path("~/.fial/fial.sock")
DEFAULT_ENDPOINT = f"unix://{DEFAULT_SOCKET_PATH}"
DEFAULT_KEEPALIVE_SECONDS = 15.0


def parse_listen_address(listen: str) -> UnixListenAddress:
    """Parse a `unix://` listen URI into a `UnixListenAddress`.

    Supported forms:
        unix:///tmp/fial.sock
        unix://~/.fial/fial.sock

    `fiald` only listens on a Unix socket: the socket's file permissions decide
    who can connect, and the storage backend's own permissions decide what they
    can do. There is deliberately no TCP listener.
    """
    if not listen.startswith("unix://"):
        raise ValueError(
            f"Unsupported listen URI {listen!r}: fiald only listens on a Unix socket "
            f"(expected unix:///path/to/fial.sock, default {DEFAULT_ENDPOINT})"
        )
    raw_path = listen[len("unix://") :]
    if not raw_path:
        raise ValueError("Unix socket path cannot be empty")
    return UnixListenAddress(path=Path(raw_path).expanduser())


class _ThreadingUnixHTTPServer(
    socketserver.ThreadingMixIn,
    socketserver.UnixStreamServer,
):
    """Threading HTTP server bound to a Unix Domain Socket."""

    daemon_threads = True
    allow_reuse_address = True
    server_name: str = "localhost"
    server_port: int = 0

    def server_bind(self) -> None:
        super().server_bind()
        if isinstance(self.server_address, (str, bytes)):
            os.chmod(self.server_address, 0o600)
        self.server_name = "localhost"
        self.server_port = 0


def _make_handler(
    dispatcher: FialDispatcher,
    broker: Broker,
    quiet: bool,
    keepalive: float,
) -> type[http.server.BaseHTTPRequestHandler]:
    class FialHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def address_string(self) -> str:
            # UnixStreamServer sets client_address to "" (a str, not a tuple).
            if isinstance(self.client_address, str):
                return "unix"
            return super().address_string()

        def log_message(self, format: str, *args: object) -> None:
            if not quiet:
                super().log_message(format, *args)

        def _send_json(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _send_no_content(self) -> None:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()

        def do_GET(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/health":
                payload = json.dumps({"status": "ok", "protocol": PROTOCOL_VERSION}).encode("utf-8")
                self._send_json(200, payload)
                return
            if url.path == "/events":
                self._stream_events(urllib.parse.parse_qs(url.query))
                return
            self._send_json(404, b'{"error":"not found"}')

        def _stream_events(self, query: dict[str, list[str]]) -> None:
            """Stream one namespace's change events as Server-Sent Events until it ends."""
            raw_ns = query.get("ns", [""])[0]
            try:
                namespace = parse_namespace(raw_ns)
            except InvalidPathError as exc:
                body = json.dumps({"error": exc.message}).encode("utf-8")
                self._send_json(400, body)
                return

            last_id = self.headers.get("Last-Event-ID") or query.get("last_event_id", [None])[0]
            after, resync = broker.resolve_last_id(namespace, last_id)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            def control(op: str) -> ChangeEvent:
                return ChangeEvent(
                    id=f"{broker.epoch}-{after}",
                    op="resync" if op == "resync" else "ready",
                    namespace=namespace,
                    origin=broker.origin,
                )

            try:
                if resync:
                    self.wfile.write(encode_sse(control("resync")))
                self.wfile.write(encode_sse(control("ready")))
                self.wfile.flush()
                while not broker.closed:
                    batch = broker.wait(namespace, after, timeout=keepalive)
                    if batch.resync:
                        after = batch.last_seq
                        self.wfile.write(encode_sse(control("resync")))
                    elif batch.events:
                        for event in batch.events:
                            self.wfile.write(encode_sse(event))
                        after = batch.last_seq
                    else:
                        self.wfile.write(SSE_KEEPALIVE)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

        def do_POST(self) -> None:
            if self.path not in ("/rpc", "/"):
                self._send_json(404, b'{"error":"not found"}')
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, b'{"error":"invalid Content-Length"}')
                return

            raw_body = self.rfile.read(length)
            response_bytes = dispatcher.dispatch_bytes(raw_body)
            if not response_bytes:
                self._send_no_content()
                return
            self._send_json(200, response_bytes)

    return FialHTTPRequestHandler


class FialServer:
    """Long-running Fial JSON-RPC server on a Unix domain socket."""

    def __init__(
        self,
        provider: VFSProvider,
        listen: str = DEFAULT_ENDPOINT,
        *,
        quiet: bool = False,
        broker: Broker | None = None,
        keepalive: float = DEFAULT_KEEPALIVE_SECONDS,
    ) -> None:
        self.provider = provider
        self.broker = broker or Broker()
        self.dispatcher = FialDispatcher(provider, on_change=self._publish)
        self.listen = listen
        self.quiet = quiet
        self.keepalive = keepalive
        self._address: UnixListenAddress = parse_listen_address(listen)
        self._httpd: _ThreadingUnixHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def endpoint(self) -> str:
        """Resolved endpoint URI clients should connect to."""
        return f"unix://{self._address.path}"

    def _publish(self, op: Literal["write", "delete"], path: str) -> None:
        self.broker.publish(op, path)

    def _build_server(self) -> _ThreadingUnixHTTPServer:
        if self.broker.closed:
            # A restart is a new epoch: old event ids must lead to a resync.
            self.broker = Broker(origin=self.broker.origin)
        handler_cls = _make_handler(
            self.dispatcher,
            self.broker,
            quiet=self.quiet,
            keepalive=self.keepalive,
        )
        sock_path = self._address.path
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        if sock_path.exists():
            sock_path.unlink()
        return _ThreadingUnixHTTPServer(str(sock_path), handler_cls)

    def start(self) -> str:
        """Start serving in a background daemon thread and return the endpoint."""
        if self._httpd is not None:
            return self.endpoint
        self._httpd = self._build_server()
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="fiald",
            daemon=True,
        )
        self._thread.start()
        return self.endpoint

    def serve_forever(self) -> None:
        """Block and serve requests until interrupted."""
        self._httpd = self._build_server()
        try:
            self._httpd.serve_forever()
        finally:
            self.close()

    def close(self) -> None:
        """Stop the server, end every event stream, and clean up any Unix socket file."""
        self.broker.close()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._address.path.exists():
            try:
                self._address.path.unlink()
            except OSError:
                pass

    def __enter__(self) -> FialServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
