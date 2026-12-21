---
name: fial
description: "Configure, run, and use the Fial JSON-RPC 2.0 VFS daemon and client. Use when setting up fiald, designing a Fial VFS layout, wiring a project's AGENTS.md to Fial, choosing a storage provider (local, memory, gcs, s3, nfs, smb), installing the plugin for agy/claude/copilot/pi/opencode, or navigating fial:// paths."
---

# Fial VFS Setup & Usage

Fial is a zero-dependency Python stdlib JSON-RPC 2.0 daemon (`fiald`) and client (`fial`) over Unix Domain Sockets (`unix://~/.fial/fial.sock`) or HTTP(S). Paths (`fial:///...` or `/...`) are layout-agnostic.

## Branch Guide

Choose the branch that matches the user's request before acting:

- **Direct VFS operation** (user asked to read, write, list, stat, or delete specific `fial://` paths) → jump to **Quick Usage**.
- **Interactive setup / onboarding** (user invoked `/fial` without a specific path, asked to configure Fial, or asked to wire a project to Fial) → run the **Guided Setup Interview** below.
- **Storage provider configuration** (`local`, `memory`, `gcs`, `s3`, `nfs`, `smb`) → read [`references/providers.md`](references/providers.md).
- **Plugin install/uninstall** (`agy`, `claude`, `copilot`, `pi`, `opencode`) → read [`references/agents.md`](references/agents.md).

---

## Guided Setup Interview

Ask one focused question at a time; skip any step that is already satisfied.

### Step 1: Verify CLI & Daemon
1. Check `fial ping`.
2. If `fial` is missing, install via `uv tool install --editable /path/to/fial` (or `uv tool install git+https://github.com/itsmyfirstname/fial.git`). Requires **Python 3.13+** and **`uv`**.
3. If `fiald` is not running, ask which storage provider the user wants (consult [`references/providers.md`](references/providers.md)) and configure it with `./scripts/setup-daemon.sh` (or `fiald ...`).

Done when `fial ping` returns `{"ok": true, "protocol": "fial-jsonrpc/1.0"}`.

### Step 2: Design the VFS Layout (`fial:///LEGEND.md`)
1. Check whether `fial:///LEGEND.md` already exists (`fial stat fial:///LEGEND.md`).
2. If it exists, summarize it and ask whether the user wants to keep it as-is, add a new namespace/bucket, or redesign it.
3. If it does not exist (or the user wants to design/update it), read [`references/layouts.md`](references/layouts.md) and interview the user:
   - **Layout style:** Offer the 4 options — **Hybrid: flat roots + composable buckets (Recommended)**, **Scope-first (`work/` vs `personal/`)**, **Repo-mirrored (`projects/<repo>/`)**, or **Flat knowledge-type**.
   - **Namespaces & buckets:** Ask which projects/worlds they want to organize and whether to customize the default bucket vocabulary (`infra/`, `repos/`, `lib/`, `features/`, `meetings/`, `decisions/`, `scratch/`).
   - **Scratch policy:** Confirm hybrid (`<namespace>/scratch/` + global `/scratch/`), project-only, or global-only.
4. Once confirmed, write `fial:///LEGEND.md` (and starter `<namespace>/index.md` files if requested).

Done when `fial read fial:///LEGEND.md` reflects the agreed layout.

### Step 3: Wire the Current Project's `AGENTS.md` / `CLAUDE.md`
Ask the user whether they want to configure the current workspace so agents use Fial automatically without being prompted:
1. Ask which namespace this repo maps to (e.g. `fial:///daily-herd/`) and what agents should read/write there (e.g. infra runbooks, repo memories, ADRs, session handoffs).
2. Detect the repo's instruction file (`AGENTS.md`, `CLAUDE.md`, or `GEMINI.md`; create `AGENTS.md` if none exists and the user agrees).
3. Add or update the `## Fial Context` section using the template in [`references/layouts.md`](references/layouts.md).

Done when the project's instruction file contains the agreed `## Fial Context` section (or the user opts out).

---

## Quick Usage

Set `FIAL_HOST` to target a non-default socket or remote HTTP(S) daemon (default: `unix://~/.fial/fial.sock`). If `fial:///LEGEND.md` exists, read it before creating new paths so bucket naming stays consistent.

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
