"""Command-line interface for Fial (`fial` and `fiald`)."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from collections.abc import Sequence

from .cli_args import (
    CLICommand,
    DaemonArgs,
    LsArgs,
    PingArgs,
    ReadArgs,
    RmArgs,
    StatArgs,
    WatchArgs,
    WriteArgs,
    from_namespace,
)
from .client import FialClient
from .errors import CLIValidationError, VFSError
from .providers import (
    GCSProvider,
    LocalProvider,
    MemoryProvider,
    NFSProvider,
    S3Provider,
    SMBProvider,
    VFSProvider,
)
from .server import DEFAULT_ENDPOINT, FialServer


def _build_provider(args: DaemonArgs) -> VFSProvider:
    match args.provider:
        case "memory":
            return MemoryProvider()
        case "local":
            return LocalProvider(args.root)
        case "gcs":
            assert args.bucket is not None
            if args.endpoint is not None:
                return GCSProvider(args.bucket, prefix=args.prefix, endpoint=args.endpoint)
            return GCSProvider(args.bucket, prefix=args.prefix)
        case "s3":
            assert args.bucket is not None
            return S3Provider(
                args.bucket,
                prefix=args.prefix,
                region=args.region,
                endpoint=args.endpoint,
            )
        case "nfs":
            return NFSProvider(
                args.root,
                subdir=args.subdir,
                require_mount=not args.no_require_mount,
            )
        case "smb":
            return SMBProvider(
                args.root,
                subdir=args.subdir,
                require_mount=not args.no_require_mount,
            )


def _cmd_daemon(args: DaemonArgs) -> int:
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


def _cmd_ping(args: PingArgs) -> int:
    client = FialClient(args.host)
    print(json.dumps(client.ping()))
    return 0


def _cmd_ls(args: LsArgs) -> int:
    client = FialClient(args.host)
    entries = client.list(args.path)
    if args.as_json:
        print(json.dumps([e.to_dict() for e in entries], indent=2))
        return 0
    for entry in entries:
        suffix = "/" if entry.kind == "dir" else ""
        size = "-" if entry.kind == "dir" else str(entry.size)
        print(f"{entry.kind:<4} {size:>8}  {entry.name}{suffix}")
    return 0


def _cmd_read(args: ReadArgs) -> int:
    client = FialClient(args.host)
    res = client.read_bytes(args.path)
    sys.stdout.buffer.write(res.data)
    if res.data and not res.data.endswith(b"\n") and sys.stdout.isatty():
        sys.stdout.buffer.write(b"\n")
    return 0


def _cmd_write(args: WriteArgs) -> int:
    client = FialClient(args.host)
    if args.content is None or args.content == "-":
        data = sys.stdin.buffer.read()
    else:
        data = args.content.encode("utf-8")

    written = client.write_bytes(args.path, data, metadata=args.metadata)
    print(f"wrote {written} bytes to {args.path}")
    return 0


def _cmd_stat(args: StatArgs) -> int:
    client = FialClient(args.host)
    entry = client.stat(args.path)
    print(json.dumps(entry.to_dict(), indent=2))
    return 0


def _cmd_rm(args: RmArgs) -> int:
    client = FialClient(args.host)
    deleted = client.delete(args.path, recursive=args.recursive)
    if not deleted:
        print(f"not found: {args.path}", file=sys.stderr)
        return 1
    return 0


def _cmd_watch(args: WatchArgs) -> int:
    client = FialClient(args.host)
    try:
        for event in client.watch(args.namespace, last_event_id=args.last_event_id):
            print(json.dumps(event.to_json()), flush=True)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        # The reader went away (e.g. `fial watch fial | head -1`).
        sys.stderr.close()
        return 0
    print("event stream closed by the daemon", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fial",
        description="Fial VFS client and daemon (JSON-RPC 2.0 over a Unix socket)",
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
        help=f"Unix socket URI to listen on (default: {DEFAULT_ENDPOINT})",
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

    sub.add_parser("ping", help="Check daemon connectivity")

    p_ls = sub.add_parser("ls", help="List directory entries")
    p_ls.add_argument("path", nargs="?", default="/", help="Path or fial:// URI (default: /)")
    p_ls.add_argument("--json", action="store_true", help="Output raw JSON")

    p_read = sub.add_parser("read", help="Read file contents")
    p_read.add_argument("path", help="Path or fial:// URI")

    p_write = sub.add_parser("write", help="Write file contents (or pipe via stdin)")
    p_write.add_argument("path", help="Path or fial:// URI")
    p_write.add_argument("content", nargs="?", default=None, help="Text content, or '-' for stdin")
    p_write.add_argument("--meta", default=None, help="Optional JSON object of opaque metadata")

    p_stat = sub.add_parser("stat", help="Inspect file or directory metadata")
    p_stat.add_argument("path", help="Path or fial:// URI")

    p_rm = sub.add_parser("rm", help="Delete a file or directory")
    p_rm.add_argument(
        "-r", "--recursive", action="store_true", help="Delete directories recursively"
    )
    p_rm.add_argument("path", help="Path or fial:// URI")

    p_watch = sub.add_parser(
        "watch",
        help="Print one JSON line per change in a top-level namespace",
        description=(
            "Stream change events for one top-level namespace (e.g. 'fial'), or '/' for "
            "files at the root. Only changes made through this daemon are reported."
        ),
    )
    p_watch.add_argument("namespace", help="Namespace: fial, /fial, fial:///fial/, or / for root")
    p_watch.add_argument(
        "--last-event-id",
        default=None,
        help="Resume after this event id; prints resync if it can no longer be replayed",
    )

    return parser


def parse_command(argv: Sequence[str] | None = None) -> CLICommand:
    """Parse CLI arguments into a validated `CLICommand` dataclass."""
    parser = build_parser()
    ns = parser.parse_args(argv)
    return from_namespace(ns)


def dispatch_command(cmd: CLICommand) -> int:
    """Execute a validated `CLICommand` dataclass."""
    match cmd:
        case DaemonArgs():
            return _cmd_daemon(cmd)
        case PingArgs():
            return _cmd_ping(cmd)
        case LsArgs():
            return _cmd_ls(cmd)
        case ReadArgs():
            return _cmd_read(cmd)
        case WriteArgs():
            return _cmd_write(cmd)
        case StatArgs():
            return _cmd_stat(cmd)
        case RmArgs():
            return _cmd_rm(cmd)
        case WatchArgs():
            return _cmd_watch(cmd)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        cmd = parse_command(argv)
        return dispatch_command(cmd)
    except CLIValidationError as exc:
        print(f"argument error: {exc}", file=sys.stderr)
        return 2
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
