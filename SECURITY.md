# Security Policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue for a security problem.

Include what you found, how to reproduce it, and the commit you tested. Expect an acknowledgement within a week.

## Supported versions

Fial is pre-1.0. Only the latest commit on `main` gets security fixes.

## Security model in brief

- **The daemon is local-only.** `fiald` listens on a Unix socket (default `~/.fial/fial.sock`) created with mode `0600`, so only your user can talk to it. It never opens a network port.
- **`fiald` has no users or roles of its own.** Every process that can open the socket can do whatever the storage backend's credentials allow.
- **Access control belongs to the backend.** Scope credentials with your backend's own permissions: IAM policies or conditions on a per-user `--prefix` for S3 and GCS, filesystem permissions for `local`, share permissions for NFS and SMB. Denials reach clients as `PermissionDeniedError` (JSON-RPC code -32005).
- **Shared credentials share everything.** If several people use the same keys, each of them can read and change everyone's data.

A fuller write-up with policy examples is tracked in [#20](https://github.com/itsmyfirstname/fial/issues/20).

## In scope

- Reaching or controlling `fiald` as a user other than its owner.
- Reading or writing outside the configured root, bucket or prefix (path traversal).
- Malformed JSON-RPC or HTTP input that crashes the daemon or corrupts stored data.

## Out of scope

- Anything that requires access to the socket owner's account or credentials.
- Running `fiald` with credentials broader than you meant to grant.
