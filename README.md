# Fial

A **VFS-agnostic, zero-dependency** JSON-RPC 2.0 daemon (`fiald`), client SDK, and CLI built purely on the Python standard library.

> **Status: pre-1.0.** Fial works and is used daily, but the protocol, CLI and plugin layout can still change in breaking ways between releases. Pin a commit if you depend on it.

## Known limitations

- **Last writer wins.** There are no conditional writes yet ([#6](https://github.com/itsmyfirstname/fial/issues/6)): two agents or machines writing the same file can silently overwrite each other. Give each user their own `--prefix` on shared buckets.
- **Whole-file reads and writes.** Files move in one request, so very large files are slow ([#5](https://github.com/itsmyfirstname/fial/issues/5)).
- **Local socket only, by design.** `fiald` listens on a Unix socket; access control comes from the socket's permissions and your storage backend's own permissions. See [SECURITY.md](SECURITY.md).
- **Linux and macOS.** On Windows, run Fial inside WSL or a container.

## Architecture

Fial separates the **protocol**, **transport**, **storage provider**, and **application layout** into clean boundaries:

```text
  [ fial CLI ]   [ Python SDK / Agent ]   [ curl --unix-socket ]
        \                  |                       /
         +-----------------+----------------------+
                           |
              JSON-RPC 2.0 over HTTP
                (unix://~/.fial/fial.sock)
                           |
                   [ fiald (daemon) ]
                    ├── URI & path normalizer (fial:///... or /...)
                    ├── JSON-RPC 2.0 dispatcher
                    └── VFSProvider interface
                          ├── LocalProvider   (local directory)
                          ├── MemoryProvider  (in-memory dict)
                          ├── GCSProvider     (Google Cloud Storage HTTPS JSON API)
                          ├── S3Provider      (AWS S3 / MinIO / R2 via SigV4 HTTPS)
                          ├── NFSProvider     (mounted NFS/NFSv4 share w/ mount check & ESTALE retry)
                          └── SMBProvider     (mounted CIFS/SMB3 share w/ mount check & char validation)
```

- **Layout-agnostic:** The protocol only knows normalized POSIX paths (`/any/path/you/want`) and an optional opaque `metadata` dict. Whatever directory structure your memory system or agent uses lives *above* the protocol.
- **Socket-only:** `fiald` listens only on a local Unix domain socket (`~/.fial/fial.sock`, permissions `0600`, just like `docker.sock`), so only the user who started it can connect. What that user can read or write is decided by the storage backend's own permissions (S3/GCS IAM, or filesystem and share permissions). `fiald` has no network listener: to share data between machines, point each machine's `fiald` at the same backend.
- **Pluggable backends (all pure Python stdlib):**
  ```bash
  fiald --provider local --root ./fial_storage
  fiald --provider gcs --bucket my-bucket
  fiald --provider s3 --bucket my-bucket --endpoint http://minio.local:9000
  fiald --provider nfs --root /mnt/nas --subdir fial
  fiald --provider smb --root /mnt/smb_nas --subdir fial
  ```

## Requirements

- **Linux or macOS.** On Windows, run Fial inside WSL or a container.
- **Python 3.13+**
- **[uv](https://docs.astral.sh/uv/)** (recommended for installing the `fial` and `fiald` CLI tools onto your `PATH`)

## Quickstart

Install `fial` and `fiald` onto your `PATH` with `uv`:

```bash
# From a local clone (editable, picks up changes immediately)
uv tool install --editable .

# Or directly from GitHub
uv tool install git+https://github.com/itsmyfirstname/fial.git
```

Start the daemon on the default Unix socket (`~/.fial/fial.sock`):

```bash
fiald --root ./fial_storage
```

In another terminal, navigate and manipulate the VFS:

```bash
fial ping
fial write fial:///notes/hello.txt "hello over unix socket" --meta '{"tag":"demo"}'
fial ls fial:///notes
fial read fial:///notes/hello.txt
fial stat fial:///notes/hello.txt
fial rm fial:///notes/hello.txt
```

Or talk to the exact same socket directly with `curl`:

```bash
curl --unix-socket ~/.fial/fial.sock http://localhost/rpc \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"vfs.list","params":{"path":"/"}}'
```

## Python Client

```python
from fial import FialClient

client = FialClient()  # uses $FIAL_HOST or unix://~/.fial/fial.sock
client.write("fial:///anything/you/want.txt", "hello", metadata={"kind": "note"})
print(client.read("fial:///anything/you/want.txt"))
print(client.list("/anything"))
```

## Protocol Methods (JSON-RPC 2.0)

| Method | Params | Result |
| :--- | :--- | :--- |
| `rpc.ping` | `{}` | `{"ok": true, "protocol": "fial-jsonrpc/1.0"}` |
| `vfs.read` | `{"path", "encoding"?: "utf-8"\|"base64"}` | `{"path", "content", "encoding", "metadata"}` |
| `vfs.write` | `{"path", "content", "encoding"?, "metadata"?}` | `{"path", "bytes_written"}` |
| `vfs.list` | `{"path"?: "/"}` | `{"path", "entries": [...]}` |
| `vfs.stat` | `{"path"}` | `{"name", "path", "kind", "size", "mtime", "metadata"}` |
| `vfs.delete` | `{"path", "recursive"?: false}` | `{"path", "deleted"}` |

Batch requests (a JSON array of request objects) get an array of responses. Notifications (requests with no `id` member) are executed but get no reply: HTTP `204 No Content`, or no entry in a batch response.

## Change Events

Every top-level namespace (`fial`, `daily-herd`, and so on) has its own event stream, and `fiald` publishes to it after every successful write or delete beneath it. Files at the root, such as `LEGEND.md`, are on the root namespace `/`.

```bash
fial watch fial          # one JSON line per change under fial:///fial/
fial watch /             # changes to files at the root
fial watch fial --last-event-id 3f9a1c2e-41   # resume after the last event you handled
```

```json
{"id": "3f9a1c2e-42", "op": "write", "namespace": "fial", "path": "/fial/decisions/0003.md", "ts": 1798772439.31, "origin": "my-laptop"}
```

- **`op`** is `write` or `delete`. Every stream begins with a `ready` event.
- **`resync`** means the daemon can no longer replay what you missed: the gap outgrew its buffer of recent events, or the daemon restarted. Re-read whatever you depend on.
- **Only changes made through this daemon are reported.** Edits made directly in the storage backend are not. Changes made by other developers' daemons on the same bucket aren't reported yet either ([#44](https://github.com/itsmyfirstname/fial/issues/44)).

The stream is Server-Sent Events at `GET /events?ns=<namespace>` on the same socket (`curl -N --unix-socket ~/.fial/fial.sock 'http://localhost/events?ns=fial'`). From Python, use `for event in FialClient().watch("fial"): ...`.

## Agent Plugin Installation

**Claude Code** installs Fial as a plugin from this repo's marketplace:

```text
/plugin marketplace add itsmyfirstname/fial
/plugin install fial@fial
```

Then type `/fial` to start the guided setup. Use either the plugin or `./scripts/install.sh --agent claude`, not both, or Claude Code loads the skill twice.

This repo is also packaged as a plugin bundle (`plugin.json`, `.claude-plugin/plugin.json`, `rules/AGENTS.md`, and `skills/fial/SKILL.md`) with a single installer for **AGY**, **Claude Code**, **GitHub Copilot**, **Pi Dev**, and **OpenCode**:

```bash
# Install for all five agents (user scope, symlinks by default)
./scripts/install.sh --agent all

# Or pick specific agents / project scope
./scripts/install.sh --agent agy --agent claude
./scripts/install.sh --agent copilot --scope project --target /path/to/repo
./scripts/install.sh --agent all --with-cli    # also installs `fial` & `fiald` via `uv tool install -e`
./scripts/install.sh --agent all --uninstall   # clean removal
```

| Agent | User Scope Path | Project Scope Path | Native Install |
| :--- | :--- | :--- | :--- |
| **AGY** | `~/.gemini/config/plugins/fial` | `.agents/plugins/fial` | `agy plugin install /path/to/fial` |
| **Claude Code** | `~/.claude/skills/fial` | `.claude/skills/fial` | `/plugin install fial@fial` (after `/plugin marketplace add itsmyfirstname/fial`) |
| **Copilot** | `~/.copilot/skills/fial` | `.github/skills/fial` | `./scripts/install.sh --agent copilot` |
| **Pi Dev** | `~/.pi/agent/skills/fial` | `.pi/skills/fial` | `./scripts/install.sh --agent pi` |
| **OpenCode** | `~/.config/opencode/skills/fial` | `.opencode/skills/fial` | `./scripts/install.sh --agent opencode` |

### Daemon Setup Helper

Write `~/.fial/config.env` and optionally install a `systemd --user` service (`fiald.service`):

```bash
./scripts/setup-daemon.sh --provider local --root ~/.fial/data --systemd
./scripts/setup-daemon.sh --provider gcs --bucket my-bucket --systemd --enable
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

Fial is licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for attribution. The license does not grant rights to the Fial name (section 6).
