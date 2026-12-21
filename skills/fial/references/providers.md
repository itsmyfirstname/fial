# Fial Storage Providers Reference

Every provider serves the same VFS (`read`, `write`, `list`, `stat`, `delete`). `fiald` holds no users or roles of its own: every process that can open the socket can do whatever the backend credentials allow. Scope access in the backend.

Work through one provider's lists in order: **Ask** the user, run each **Check** until it passes, then **Start**. Always pass every flag shown: `fiald`'s defaults (`--root ./fial_storage`, `--region us-east-1`) are rarely what the user wants.

## Quick Matrix

| Provider | Stores data in | Credentials come from |
| :--- | :--- | :--- |
| `local` | A folder on this machine | Filesystem permissions |
| `memory` | `fiald`'s memory; lost on stop | None |
| `gcs` | A Google Cloud Storage bucket | `FIAL_GCS_TOKEN`, or `gcloud` Application Default Credentials |
| `s3` | An S3 bucket (AWS, MinIO, R2, TrueNAS) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN` |
| `nfs` | An NFS share mounted by the OS | The mount's permissions |
| `smb` | An SMB/CIFS share mounted by the OS | The mount's permissions |

## Shared Buckets and Prefixes

When several people or machines share one bucket, give each a prefix (`--prefix users/<name>`) and scope their credentials to it: an S3 bucket policy on `arn:aws:s3:::<bucket>/users/<name>/*`, or a GCS IAM condition on `resource.name.startsWith("projects/_/buckets/<bucket>/objects/users/<name>/")`. If users share credentials, every user can read and change everyone's data.

## `local`

- **Ask:** Which folder should hold the data? Suggest `~/.fial/data`.
- **Check:** The parent folder exists and is writable (`test -w "$(dirname <root>)"`).
- **Start:**
  ```bash
  fiald --provider local --root ~/.fial/data
  ```
- **Troubleshooting:** `PermissionDeniedError` means the user cannot write the folder.

## `memory`

- **Ask:** Confirm the user understands the data disappears when `fiald` stops.
- **Start:**
  ```bash
  fiald --provider memory
  ```

## `gcs`

- **Ask:**
  1. Bucket name. Does it already exist? `fiald` does not create buckets.
  2. Prefix inside the bucket (see **Shared Buckets and Prefixes**), or none.
- **Check:**
  1. `gcloud auth application-default print-access-token >/dev/null` succeeds. If not, have the user run `gcloud auth application-default login`. Without `gcloud`, export `FIAL_GCS_TOKEN`; it expires after about an hour, so it suits trials only.
  2. `gcloud storage ls gs://<bucket>/<prefix>` succeeds (an empty listing is fine).
- **Start:**
  ```bash
  fiald --provider gcs --bucket <bucket> --prefix <prefix>
  ```
- **Troubleshooting:** `PermissionDeniedError` (HTTP 401/403) means the account lacks object read/write on the bucket or prefix. `NotFoundError` on every path usually means a misspelled bucket.
- **Cost tip:** If bucket versioning is on, add a lifecycle rule that prunes noncurrent versions, or frequent overwrites pile up storage costs.

## `s3`

- **Ask:**
  1. Which service: AWS S3, or an S3-compatible server (MinIO, R2, TrueNAS)? For compatible servers, ask for the endpoint URL.
  2. Bucket name and region. Does the bucket already exist? `fiald` does not create buckets.
  3. Prefix inside the bucket (see **Shared Buckets and Prefixes**), or none.
- **Check:**
  1. `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are set in the shell that will run `fiald`. Fial reads only these variables, not `AWS_PROFILE` or `~/.aws/config`. Users on profiles or SSO can export them: `eval "$(aws configure export-credentials --profile <profile> --format env)"`. Exported SSO credentials expire with the session.
  2. If the AWS CLI is installed: `aws s3 ls s3://<bucket>/<prefix>` succeeds (add `--endpoint-url <endpoint>` for compatible servers).
- **Start:**
  ```bash
  # AWS S3
  fiald --provider s3 --bucket <bucket> --region <region> --prefix <prefix>

  # MinIO / R2 / TrueNAS (path-style addressing)
  fiald --provider s3 --bucket <bucket> --region <region> --endpoint <endpoint>
  ```
- **Troubleshooting:** `PermissionDeniedError` means the keys lack access to the bucket or prefix. Signature errors usually mean the wrong `--region`.

## `nfs`

- **Ask:** Where is the share mounted (for example `/mnt/nas`), and which subfolder should Fial use?
- **Check:** `findmnt -t nfs,nfs4 <mount>` lists the mount (macOS: `mount | grep <mount>`). If not, the user mounts the share through the OS first; Fial does not mount shares.
- **Start:**
  ```bash
  fiald --provider nfs --root <mount> --subdir <subdir>
  ```
- **Troubleshooting:** `fiald` refuses to start or write when the mount is missing, so data never lands on local disk by accident. `--no-require-mount` exists only for local tests.

## `smb`

- **Ask:** Where is the share mounted (for example `/mnt/smb_nas`), and which subfolder should Fial use?
- **Check:** `findmnt -t cifs,smb3 <mount>` lists the mount (macOS: `mount | grep smbfs`). If not, the user mounts the share through the OS first.
- **Start:**
  ```bash
  fiald --provider smb --root <mount> --subdir <subdir>
  ```
- **Troubleshooting:** SMB rejects the characters `< > : " | ? *` in paths, so `fial` returns `InvalidPathError` for them. `--no-require-mount` exists only for local tests.
