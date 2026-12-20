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
| `uk.noblehaus.kids-movies` | 05:00 daily | Moves kids' films from Movies into the Kids Movies library (see below) |
| `uk.noblehaus.mam-dynamic-ip` | at login + 06:00 daily | Tells MyAnonamouse the server's current IP, so Prowlarr's mam_id survives ISP IP changes (see below) |

Logs: `~/Library/Logs/boot-recover.log`, `~/Library/Logs/media-analysis-restart.log`, `~/Library/Logs/kids-movies.log`, `~/Library/Logs/mam-dynamic-ip.log`.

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

**Kids Movies.** Jellyfin libraries are folder-based, so kids' films live in
`Media/Kids Movies` on each drive (Radarr: `/kids-movies`, `/kids-movies-hs2`).
`scripts/kids-movies.py` moves a film there when in Radarr it is tagged `kids`,
or has genres Animation + Family and a G/PG/U rating. A `not-kids` tag
overrides both, so tag a film in Radarr to force it either way. The folder is
renamed on the Mac (instant, same drive) and Radarr is given the exact new path:
inside Radarr's container the two folders are separate mounts, so Radarr would
copy and delete instead. Films still downloading are skipped. Requests still
land in Movies first (Butler's Radarr tool never picks a kids folder).

```bash
# list what would move (must run as host-agent's Python, which has Full Disk Access)
launchctl submit -l kids-dry -o /tmp/kids.out -e /tmp/kids.out -- \
  ~/home-server/docker/host-agent/.venv/bin/python3 ~/home-server/scripts/kids-movies.py --dry-run
sleep 10; cat /tmp/kids.out; launchctl remove kids-dry
```

**MyAnonamouse.** Prowlarr's MAM indexer logs in with a `mam_id` session
cookie tied to the home connection. If the ISP changes our IP, MAM rejects it
with "mam_id expired or invalid" and book searches quietly lose MAM (this went
unnoticed from July to December 2026). `scripts/mam-dynamic-ip.py` reads the
mam_id from Prowlarr, calls MAM's dynamic-seedbox endpoint, and saves a rotated
mam_id back into Prowlarr. If the log shows it failing, the session itself is
gone: at myanonamouse.net, Preferences -> Security, create a session with the
**ASN** lock and **Allow session to set dynamic seedbox** ticked (the mam_id is
shown only once), and paste it into Prowlarr -> Indexers -> MyAnonamouse.

## Remove

```bash
for l in uk.noblehaus.boot-recover uk.noblehaus.media-analysis-restart uk.noblehaus.kids-movies uk.noblehaus.mam-dynamic-ip; do
  launchctl bootout gui/$(id -u)/$l; rm ~/Library/LaunchAgents/$l.plist
done
```

---

Back to [README](../README.md)
