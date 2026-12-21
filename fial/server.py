"""Stdlib HTTP + JSON-RPC 2.0 daemon (`fiald`) over Unix sockets or TCP."""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import threading
from pathlib import Path
from urllib.parse import urlparse

from .protocol import PROTOCOL_VERSION, FialDispatcher
from .providers.base import VFSProvider
from .types import ListenAddress, TCPListenAddress, UnixListenAddress

DEFAULT_SOCKET_PATH = Path("~/.fial/fial.sock")
DEFAULT_ENDPOINT = f"unix://{DEFAULT_SOCKET_PATH}"


def parse_listen_address(listen: str) -> ListenAddress:
    """Parse a listen URI into a `UnixListenAddress` or `TCPListenAddress`.

    Supported forms:
        unix:///tmp/fial.sock
        unix://~/.fial/fial.sock
        http://127.0.0.1:7331
        tcp://127.0.0.1:7331
    """
    if listen.startswith("unix://"):
        raw_path = listen[len("unix://") :]
        if not raw_path:
            raise ValueError("Unix socket path cannot be empty")
        return UnixListenAddress(path=Path(raw_path).expanduser())

    if listen.startswith(("http://", "tcp://")):
        parsed = urlparse(listen)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port if parsed.port is not None else 7331
        return TCPListenAddress(host=host, port=port)

    raise ValueError(
        f"Unsupported listen URI {listen!r} (expected unix://..., http://..., or tcp://...)"
    )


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
    quiet: bool,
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
            if self.path == "/health":
                payload = json.dumps({"status": "ok", "protocol": PROTOCOL_VERSION}).encode("utf-8")
                self._send_json(200, payload)
                return
            self._send_json(404, b'{"error":"not found"}')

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
    """Long-running Fial JSON-RPC server over Unix socket or TCP."""

    def __init__(
        self,
        provider: VFSProvider,
        listen: str = DEFAULT_ENDPOINT,
        *,
        quiet: bool = False,
    ) -> None:
        self.provider = provider
        self.dispatcher = FialDispatcher(provider)
        self.listen = listen
        self.quiet = quiet
        self._address: ListenAddress = parse_listen_address(listen)
        self._httpd: http.server.HTTPServer | _ThreadingUnixHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def endpoint(self) -> str:
        """Resolved endpoint URI clients should connect to."""
        match self._address:
            case UnixListenAddress(path=sock_path):
                return f"unix://{sock_path}"
            case TCPListenAddress(host=host, port=port):
                if isinstance(self._httpd, http.server.HTTPServer):
                    bound_host, bound_port = self._httpd.server_address[:2]
                    return f"http://{bound_host}:{bound_port}"
                return f"http://{host}:{port}"

    def _build_server(self) -> http.server.HTTPServer | _ThreadingUnixHTTPServer:
        handler_cls = _make_handler(self.dispatcher, quiet=self.quiet)
        match self._address:
            case UnixListenAddress(path=sock_path):
                sock_path.parent.mkdir(parents=True, exist_ok=True)
                if sock_path.exists():
                    sock_path.unlink()
                return _ThreadingUnixHTTPServer(str(sock_path), handler_cls)
            case TCPListenAddress(host=host, port=port):
                return http.server.ThreadingHTTPServer((host, port), handler_cls)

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
        """Stop the server and clean up any Unix socket file."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if isinstance(self._address, UnixListenAddress) and self._address.path.exists():
            try:
                self._address.path.unlink()
            except OSError:
                pass

    def __enter__(self) -> FialServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
