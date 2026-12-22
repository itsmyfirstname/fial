---
name: fial
description: "Configure, run, and use the Fial JSON-RPC 2.0 VFS daemon and client. Use when setting up fiald, designing a Fial VFS layout, wiring a project's AGENTS.md to Fial, choosing a storage provider (local, memory, gcs, s3, nfs, smb), installing the plugin for agy/claude/copilot/pi/opencode, or navigating fial:// paths."
---

# Fial VFS Setup & Usage

Fial is a zero-dependency Python stdlib JSON-RPC 2.0 daemon (`fiald`) and client (`fial`) over a Unix socket (`unix://~/.fial/fial.sock`). Access control comes from the socket's file permissions and the backend's own permissions (IAM, filesystem, share ACLs). Paths (`fial:///...` or `/...`) are layout-agnostic.

## Branch Guide

Choose the branch that matches the user's request before acting:

- **Direct VFS operation** (user asked to read, write, list, stat, or delete specific `fial://` paths) → jump to **Quick Usage**.
- **Interactive setup / onboarding** (user invoked `/fial` without a specific path, asked to configure Fial, or asked to wire a project to Fial) → run the **Guided Setup Interview** below.
- **Storage provider configuration** (`local`, `memory`, `gcs`, `s3`, `nfs`, `smb`) → read [`references/providers.md`](references/providers.md).
- **Plugin install/uninstall** (`agy`, `claude`, `copilot`, `pi`, `opencode`) → read [`references/agents.md`](references/agents.md).

---

## Guided Setup Interview

Ask one focused question at a time; skip any step that is already satisfied.

### Step 1: Install the CLI
1. Check `fial --help`.
2. If `fial` is missing, install it with `uv tool install git+https://github.com/itsmyfirstname/fial.git` (or `uv tool install --editable <clone>` for a local clone). Requires **Python 3.13+**, **`uv`**, and Linux or macOS; on Windows, run Fial inside WSL or a container.

Done when `fial --help` and `fiald --help` both exit `0`.

### Step 2: Choose and Check the Storage Backend
If `fial ping` already succeeds, skip to the **storage round trip** at the end of this step: a running daemon is not proof that its backend works.

1. Ask which backend the user wants: `local` (a folder on this machine), `gcs`, `s3` (AWS, MinIO, R2), `nfs`, or `smb`. Offer `memory` only for a throwaway trial; its contents vanish when `fiald` stops.
2. Read the provider's section in [`references/providers.md`](references/providers.md) and work through its **Ask**, **Check**, and **Start** lists in order. Each **Check** must pass before you start `fiald`.
3. Start `fiald` in the foreground with the provider's command, or, if the user wants it always running, install it as a background service with [`references/daemon.md`](references/daemon.md).
4. Run the storage round trip:
   ```bash
   fial write fial:///.fial-setup-check "ok" && fial read fial:///.fial-setup-check && fial rm fial:///.fial-setup-check
   ```

Done when the round trip prints `ok` and exits `0`. If it fails, map the error with the provider's **Troubleshooting** line and repeat from the failing **Check**.

### Step 3: Design the VFS Layout (`fial:///LEGEND.md`)
1. Check whether `fial:///LEGEND.md` already exists (`fial stat fial:///LEGEND.md`).
2. If it exists, summarize it and ask whether the user wants to keep it as-is, add a new namespace/bucket, or redesign it.
3. If it does not exist (or the user wants to design/update it), read [`references/layouts.md`](references/layouts.md) and interview the user:
   - **Layout style:** Offer the 4 options — **Hybrid: flat roots + composable buckets (Recommended)**, **Scope-first (`work/` vs `personal/`)**, **Repo-mirrored (`projects/<repo>/`)**, or **Flat knowledge-type**.
   - **Namespaces & buckets:** Ask which projects/worlds they want to organize and whether to customize the default bucket vocabulary (`infra/`, `repos/`, `lib/`, `features/`, `meetings/`, `decisions/`, `scratch/`).
   - **Scratch policy:** Confirm hybrid (`<namespace>/scratch/` + global `/scratch/`), project-only, or global-only.
4. Once confirmed, write `fial:///LEGEND.md` (and starter `<namespace>/index.md` files if requested).

Done when `fial read fial:///LEGEND.md` reflects the agreed layout.

### Step 4: Wire the Current Project's `AGENTS.md` / `CLAUDE.md`
Ask the user whether they want to configure the current workspace so agents use Fial automatically without being prompted:
1. Ask which namespace this repo maps to (e.g. `fial:///daily-herd/`) and what agents should read/write there (e.g. infra runbooks, repo memories, ADRs, session handoffs).
2. Detect the repo's instruction file (`AGENTS.md`, `CLAUDE.md`, or `GEMINI.md`; create `AGENTS.md` if none exists and the user agrees).
3. Add or update the `## Fial Context` section using the template in [`references/layouts.md`](references/layouts.md). Keep it to the shared namespace and `$FIAL_HOST`; add the optional **Backend** line only if the user confirms the backend's location may be committed to this repo.

Done when the project's instruction file contains the agreed `## Fial Context` section (or the user opts out).

---

## Quick Usage

Set `FIAL_HOST` to target a non-default socket (default: `unix://~/.fial/fial.sock`). If `fial:///LEGEND.md` exists, read it before creating new paths so bucket naming stays consistent.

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
