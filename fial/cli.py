"""Command-line interface for Fial (`fial` and `fiald`)."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from typing import Sequence

from .client import FialClient
from .providers import (
    GCSProvider,
    LocalProvider,
    MemoryProvider,
    NFSProvider,
    S3Provider,
    SMBProvider,
    VFSError,
    VFSProvider,
)
from .server import DEFAULT_ENDPOINT, FialServer


def _build_provider(args: argparse.Namespace) -> VFSProvider:
    name = args.provider
    if name == "memory":
        return MemoryProvider()
    if name == "local":
        return LocalProvider(args.root)
    if name == "gcs":
        if not args.bucket:
            raise ValueError("--bucket is required when --provider=gcs")
        kwargs = {"prefix": args.prefix}
        if args.endpoint:
            kwargs["endpoint"] = args.endpoint
        return GCSProvider(args.bucket, **kwargs)
    if name == "s3":
        if not args.bucket:
            raise ValueError("--bucket is required when --provider=s3")
        return S3Provider(
            args.bucket,
            prefix=args.prefix,
            region=args.region,
            endpoint=args.endpoint,
        )
    if name == "nfs":
        return NFSProvider(
            args.root,
            subdir=args.subdir,
            require_mount=not args.no_require_mount,
        )
    if name == "smb":
        return SMBProvider(
            args.root,
            subdir=args.subdir,
            require_mount=not args.no_require_mount,
        )
    raise ValueError(f"Unknown provider: {name!r}")


def _cmd_daemon(args: argparse.Namespace) -> int:
    provider = _build_provider(args)
    server = FialServer(provider, listen=args.listen, quiet=args.quiet)

    def _handle_signal(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_signal)

    print(
        f"fiald listening on {server.endpoint} (provider={args.provider})",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nfiald shutting down.", file=sys.stderr)
    return 0


def _cmd_ping(args: argparse.Namespace) -> int:
    client = FialClient(args.host)
    print(json.dumps(client.ping()))
    return 0


def _cmd_ls(args: argparse.Namespace) -> int:
    client = FialClient(args.host)
    entries = client.list(args.path)
    if args.json:
        print(json.dumps([e.to_dict() for e in entries], indent=2))
        return 0
    for entry in entries:
        suffix = "/" if entry.kind == "dir" else ""
        size = "-" if entry.kind == "dir" else str(entry.size)
        print(f"{entry.kind:<4} {size:>8}  {entry.name}{suffix}")
    return 0


def _cmd_read(args: argparse.Namespace) -> int:
    client = FialClient(args.host)
    res = client.read_bytes(args.path)
    sys.stdout.buffer.write(res.data)
    if res.data and not res.data.endswith(b"\n") and sys.stdout.isatty():
        sys.stdout.buffer.write(b"\n")
    return 0


def _cmd_write(args: argparse.Namespace) -> int:
    client = FialClient(args.host)
    if args.content is None or args.content == "-":
        data = sys.stdin.buffer.read()
    else:
        data = args.content.encode("utf-8")

    metadata = json.loads(args.meta) if args.meta else None
    written = client.write_bytes(args.path, data, metadata=metadata)
    print(f"wrote {written} bytes to {args.path}")
    return 0


def _cmd_stat(args: argparse.Namespace) -> int:
    client = FialClient(args.host)
    entry = client.stat(args.path)
    print(json.dumps(entry.to_dict(), indent=2))
    return 0


def _cmd_rm(args: argparse.Namespace) -> int:
    client = FialClient(args.host)
    deleted = client.delete(args.path, recursive=args.recursive)
    if not deleted:
        print(f"not found: {args.path}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fial",
        description="Fial VFS client and daemon (JSON-RPC 2.0 over Unix socket or HTTP)",
    )
    parser.add_argument(
        "-H",
        "--host",
        default=None,
        help=f"Server endpoint (defaults to $FIAL_HOST or {DEFAULT_ENDPOINT})",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_daemon = sub.add_parser("daemon", help="Run the fiald JSON-RPC server")
    p_daemon.add_argument(
        "--listen",
        default=DEFAULT_ENDPOINT,
        help=f"Listen URI: unix:///path.sock or http://host:port (default: {DEFAULT_ENDPOINT})",
    )
    p_daemon.add_argument(
        "--provider",
        choices=["local", "memory", "gcs", "s3", "nfs", "smb"],
        default="local",
        help="Storage provider backend (default: local)",
    )
    p_daemon.add_argument(
        "--root",
        default="./fial_storage",
        help="Root directory or mount path for local/nfs/smb providers (default: ./fial_storage)",
    )
    p_daemon.add_argument(
        "--subdir",
        default="",
        help="Optional subdirectory inside an nfs/smb mount",
    )
    p_daemon.add_argument(
        "--no-require-mount",
        action="store_true",
        help="Allow nfs/smb providers to run without verifying an active OS mount",
    )
    p_daemon.add_argument(
        "--bucket",
        default=None,
        help="Bucket name for gcs/s3 providers",
    )
    p_daemon.add_argument(
        "--prefix",
        default="",
        help="Optional key prefix inside a gcs/s3 bucket",
    )
    p_daemon.add_argument(
        "--endpoint",
        default=None,
        help="Optional custom HTTP(S) endpoint for s3/gcs (e.g. http://minio.local:9000)",
    )
    p_daemon.add_argument(
        "--region",
        default="us-east-1",
        help="AWS region for the s3 provider (default: us-east-1)",
    )
    p_daemon.add_argument("-q", "--quiet", action="store_true", help="Suppress request logs")
    p_daemon.set_defaults(func=_cmd_daemon)

    p_ping = sub.add_parser("ping", help="Check daemon connectivity")
    p_ping.set_defaults(func=_cmd_ping)

    p_ls = sub.add_parser("ls", help="List directory entries")
    p_ls.add_argument("path", nargs="?", default="/", help="Path or fial:// URI (default: /)")
    p_ls.add_argument("--json", action="store_true", help="Output raw JSON")
    p_ls.set_defaults(func=_cmd_ls)

    p_read = sub.add_parser("read", help="Read file contents")
    p_read.add_argument("path", help="Path or fial:// URI")
    p_read.set_defaults(func=_cmd_read)

    p_write = sub.add_parser("write", help="Write file contents (or pipe via stdin)")
    p_write.add_argument("path", help="Path or fial:// URI")
    p_write.add_argument("content", nargs="?", default=None, help="Text content, or '-' for stdin")
    p_write.add_argument("--meta", default=None, help="Optional JSON object of opaque metadata")
    p_write.set_defaults(func=_cmd_write)

    p_stat = sub.add_parser("stat", help="Inspect file or directory metadata")
    p_stat.add_argument("path", help="Path or fial:// URI")
    p_stat.set_defaults(func=_cmd_stat)

    p_rm = sub.add_parser("rm", help="Delete a file or directory")
    p_rm.add_argument("-r", "--recursive", action="store_true", help="Delete directories recursively")
    p_rm.add_argument("path", help="Path or fial:// URI")
    p_rm.set_defaults(func=_cmd_rm)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except VFSError as exc:
        print(f"error ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"connection error: {exc}", file=sys.stderr)
        return 1


def main_daemon(argv: Sequence[str] | None = None) -> int:
    """Entry point for `fiald` console script."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    return main(["daemon", *args_list])
