# Fial Plugin Rules

- Use the `fial` skill when configuring `fiald`, choosing or switching storage providers (`local`, `memory`, `gcs`, `s3`, `nfs`, `smb`), installing the Fial plugin into an agent, or reading/writing `fial://` paths.
- Keep `fial` protocol paths layout-agnostic: treat `fial:///...` paths as opaque POSIX paths and let the calling application own directory conventions.
- If `fial:///LEGEND.md` exists, read it before creating new paths so bucket naming stays consistent.
- Prefer `FIAL_HOST` (default `unix://~/.fial/fial.sock`) rather than hardcoding socket paths or hostnames.
