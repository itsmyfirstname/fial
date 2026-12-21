# Running `fiald` as a Background Service

Use this when the user wants `fiald` running at login without a terminal. Start from the exact `fiald` command that passed the storage round trip in the foreground; stop that foreground `fiald` before installing the service, since both would claim the same socket.

## 1. Gather the Pieces

1. **Binary:** `command -v fiald`. Use this absolute path below as `<fiald>`.
2. **Arguments:** the provider flags from the working foreground command, as `<args>`, with `~` written out as the absolute home path: systemd does not expand it.
3. **Environment:** a service does not inherit the user's shell. Write whatever the provider needs into `~/.fial/fiald.env` and restrict it:
   ```bash
   umask 077 && cat > ~/.fial/fiald.env <<'EOF'
   PATH=/usr/local/bin:/usr/bin:/bin
   # s3:  AWS_ACCESS_KEY_ID=...  AWS_SECRET_ACCESS_KEY=...
   # gcs: add the directory of `command -v gcloud` to PATH above
   EOF
   ```
   Credentials that expire (exported SSO sessions, `FIAL_GCS_TOKEN`) break a service within hours. For those users, keep `fiald` in the foreground, or use long-lived keys scoped to their prefix.

## 2. Linux: systemd User Service

Write `~/.config/systemd/user/fiald.service`:

```ini
[Unit]
Description=Fial VFS daemon
After=network-online.target

[Service]
EnvironmentFile=%h/.fial/fiald.env
ExecStart=<fiald> <args>
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
```

Then `systemctl --user daemon-reload && systemctl --user enable --now fiald.service`. Logs: `journalctl --user -u fiald`.

## 3. macOS: launchd Agent

Write `~/Library/LaunchAgents/dev.fial.fiald.plist`, replacing `<home>` with the absolute home path (launchd does not expand `~`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>dev.fial.fiald</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>set -a; . <home>/.fial/fiald.env; exec <fiald> <args></string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string><home>/.fial/fiald.log</string>
</dict>
</plist>
```

Then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.fial.fiald.plist`. Logs: `~/.fial/fiald.log`.

Done when the service manager reports `fiald` running and the storage round trip from the guided setup passes again.
