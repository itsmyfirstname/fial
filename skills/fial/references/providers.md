# Fial Storage Providers Reference

All providers implement the same `VFSProvider` contract (`read`, `write`, `list`, `stat`, `delete`) using only the Python standard library.

## Quick Matrix

| Provider | Flag | Primary Config | Notes |
| :--- | :--- | :--- | :--- |
| `local` | `--provider local` | `--root <dir>` | Atomic writes; metadata stored in hidden `.fial_meta/` |
| `memory` | `--provider memory` | *(none)* | Ephemeral in-memory dict; ideal for tests |
| `gcs` | `--provider gcs` | `--bucket <name>` `[--prefix <p>]` | Uses `FIAL_GCS_TOKEN` or `gcloud` ADC token over HTTPS |
| `s3` | `--provider s3` | `--bucket <name>` `[--region <r>]` `[--endpoint <url>]` | SigV4 over HTTPS; works with AWS S3, MinIO, R2, TrueNAS |
| `nfs` | `--provider nfs` | `--root <mount>` `[--subdir <s>]` | Verifies active `nfs`/`nfs4` mount; retries `ESTALE` |
| `smb` | `--provider smb` | `--root <mount>` `[--subdir <s>]` | Verifies active `cifs`/`smb3`/`smbfs` mount; rejects SMB-illegal chars |

## Provider Setup Details

### Local Disk (`local`)
```bash
python3 -m fial daemon --provider local --root ~/.fial/data
```

### Google Cloud Storage (`gcs`)
Authenticate once with Application Default Credentials, or export a short-lived token:
```bash
gcloud auth application-default login
# or: export FIAL_GCS_TOKEN="$(gcloud auth print-access-token)"
python3 -m fial daemon --provider gcs --bucket mehays-fial
```
Tip: if bucket versioning is enabled, add a GCS lifecycle rule to prune noncurrent versions so frequent overwrites do not accumulate storage costs.

### S3 / MinIO / R2 (`s3`)
Export standard AWS credentials:
```bash
export AWS_ACCESS_KEY_ID="..."
export AWS_SECRET_ACCESS_KEY="..."
export AWS_REGION="us-east-1"

# AWS S3
python3 -m fial daemon --provider s3 --bucket my-bucket --prefix fial

# MinIO / TrueNAS / R2 (path-style addressing)
python3 -m fial daemon --provider s3 --bucket my-bucket --endpoint http://minio.local:9000
```

### NFS (`nfs`)
Mount the NAS share via the OS first (e.g. `/mnt/nas`), then point `fiald` at it:
```bash
python3 -m fial daemon --provider nfs --root /mnt/nas --subdir fial
```
By default `NFSProvider` refuses to start or write if `/proc/mounts` does not show an active `nfs`/`nfs4` mount (preventing accidental writes to local disk). Pass `--no-require-mount` only for local testing.

### SMB / CIFS (`smb`)
Mount the SMB share via the OS first (e.g. `/mnt/smb_nas`), then point `fiald` at it:
```bash
python3 -m fial daemon --provider smb --root /mnt/smb_nas --subdir fial
```
Verifies an active `cifs`/`smb3`/`smbfs` mount and rejects SMB-illegal filename characters (`< > : " | ? *`). Pass `--no-require-mount` only for local testing.
