---
name: fial
description: "Configure, run, and use the Fial JSON-RPC 2.0 VFS daemon and client. Use when setting up fiald, choosing a storage provider (local, memory, gcs, s3, nfs, smb), installing the Fial plugin for agy/claude/copilot/pi/opencode, or navigating fial:// paths."
---

# Fial VFS Setup & Usage

Fial is a zero-dependency Python stdlib JSON-RPC 2.0 daemon (`fiald`) and client (`fial`) over Unix Domain Sockets (`unix://~/.fial/fial.sock`) or HTTP(S). Paths (`fial:///...` or `/...`) are layout-agnostic.

## Branch Guide

Reach for the matching reference before acting:

- **Choosing or configuring a storage backend (`local`, `memory`, `gcs`, `s3`, `nfs`, `smb`)** → read [`references/providers.md`](references/providers.md).
- **Installing or removing this plugin for AGY, Claude Code, Copilot, Pi Dev, or OpenCode** → read [`references/agents.md`](references/agents.md).

## 1. Install the CLI

Requires **Python 3.13+** and **`uv`**. Install `fial` and `fiald` onto `PATH`:

```bash
uv tool install --editable /path/to/fial
# or from GitHub:
uv tool install git+https://github.com/itsmyfirstname/fial.git
```

Done when `fial --help` and `fiald --help` exit `0`.

## 2. Configure and Start `fiald`

Run the setup script to write `~/.fial/config.env` (and optionally register a `systemd --user` service on Linux):

```bash
./scripts/setup-daemon.sh --provider local --root ~/.fial/data
```

Or launch `fiald` directly in the foreground:

```bash
fiald --listen unix://~/.fial/fial.sock --provider local --root ~/.fial/data
```

Done when `fial ping` returns `{"ok": true, "protocol": "fial-jsonrpc/1.0"}`.

## 3. Use Fial from CLI, Python, or `curl`

Set `FIAL_HOST` to target a non-default socket or remote HTTP(S) daemon (default: `unix://~/.fial/fial.sock`). If `fial:///LEGEND.md` exists, read it before creating new paths to match the VFS's bucket vocabulary.

```bash
# CLI
fial write fial:///notes/hello.txt "hello" --meta '{"tag":"demo"}'
fial ls /notes
fial read fial:///notes/hello.txt
fial stat /notes/hello.txt
fial rm /notes/hello.txt

# Raw JSON-RPC over Unix socket
curl --unix-socket ~/.fial/fial.sock http://localhost/rpc \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"vfs.list","params":{"path":"/"}}'
```

```python
from fial import FialClient

client = FialClient()  # honors $FIAL_HOST
client.write("/notes/hello.txt", "hello", metadata={"tag": "demo"})
print(client.read("/notes/hello.txt"))
```

Done when the requested read/write/list/stat/delete succeeds with exit code `0`.
