# 19 · Host maintenance jobs

Two small launchd jobs that keep the Mac healthy without anyone logging in.

## Automated

```bash
cd ~/home-server && ./scripts/19-host-maintenance.sh
```

| Job | When | What |
|---|---|---|
| `uk.noblehaus.boot-recover` | at login (the Mac auto-logs-in after a reboot) | Waits up to 15 min for `/Volumes/HomeServer` and Docker, then starts containers that stopped between 15 min before boot and 30 min after it |
| `uk.noblehaus.media-analysis-restart` | 04:00 daily | `killall -9` macOS's media-analysis daemons; launchd respawns them on demand |

Logs: `~/Library/Logs/boot-recover.log`, `~/Library/Logs/media-analysis-restart.log`.

## Why

**Boot recovery.** OrbStack can start before macOS mounts the external drive. Every
container that bind-mounts `/Volumes/HomeServer` then fails with
`mkdir /Volumes/HomeServer: permission denied`, and Docker's restart policy never
retries it. On the 2026-12-20 reboot, 10 of 37 containers (Immich, Nextcloud,
qBittorrent, the *arrs, Seerr, Audiobookshelf, butler-api) stayed down until started by hand.
Containers stopped on purpose outside the boot window are left alone.

Check what it would do without starting anything:

```bash
DRY_RUN=1 ./scripts/boot-recover.sh
```

**Media analysis.** `mediaanalysisd-access` grew to 4.3 GB (and `sandboxd` to 3 GB)
in ~18 days on this headless Mac, with an empty Photos library: it's macOS's own
leak, and it pushed the Mac into swap. With SIP on, Apple's services can't be
disabled: `launchctl disable` is dropped at reboot and `launchctl bootout` fails
with "Operation not permitted while System Integrity Protection is engaged".
The daemons also ignore SIGTERM, so the job uses SIGKILL (they're designed to be
killed under memory pressure). `sandboxd` is a system daemon and isn't touched;
a reboot clears it.

## Remove

```bash
for l in uk.noblehaus.boot-recover uk.noblehaus.media-analysis-restart; do
  launchctl bootout gui/$(id -u)/$l; rm ~/Library/LaunchAgents/$l.plist
done
```

---

Back to [README](../README.md)
