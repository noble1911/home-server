#!/bin/bash
# Boot recovery: start containers that failed because the external drive
# wasn't mounted yet.
#
# On boot OrbStack can start before macOS mounts /Volumes/HomeServer. Every
# container that bind-mounts the drive then fails with "mkdir /Volumes/...:
# permission denied", and Docker never retries that. Seen on 2026-12-20: 10 of
# 37 containers (Immich, Nextcloud, qBittorrent, the *arrs, butler-api) stayed down.
#
# Runs once at login via launchd (uk.noblehaus.boot-recover). Waits for the
# drive and Docker, then starts only containers that were running up to this
# boot: they stopped between BOOT_WINDOW_MIN before boot (shutdown) and
# BOOT_GRACE_MIN after it (failed starts). Containers stopped on purpose outside
# that window are left alone. Safe to run by hand any time; DRY_RUN=1 only lists.

set -uo pipefail

DRIVE="${DRIVE_PATH:-/Volumes/HomeServer}"
WAIT_SECS="${BOOT_RECOVER_WAIT:-900}"      # give up after 15 min
BOOT_WINDOW_MIN="${BOOT_WINDOW_MIN:-15}"
BOOT_GRACE_MIN="${BOOT_GRACE_MIN:-30}"
DRY_RUN="${DRY_RUN:-0}"
LOG="${BOOT_RECOVER_LOG:-$HOME/Library/Logs/boot-recover.log}"
export PATH="/usr/local/bin:/opt/homebrew/bin:$HOME/.orbstack/bin:$PATH"

mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$*" >> "$LOG"; echo "$*"; }

waited=0
until [[ -d "$DRIVE" ]] && mount | grep -q " on ${DRIVE} " && docker info >/dev/null 2>&1; do
    if (( waited >= WAIT_SECS )); then
        log "gave up after ${WAIT_SECS}s: drive mounted=$([[ -d $DRIVE ]] && echo yes || echo no), docker=$(docker info >/dev/null 2>&1 && echo up || echo down)"
        exit 1
    fi
    sleep 10; waited=$((waited + 10))
done
log "drive ${DRIVE} and docker ready after ${waited}s"

# Give Docker's own restart policies a moment to bring up what they can.
[[ "$DRY_RUN" == "1" ]] || sleep 30

boot_epoch=$(sysctl -n kern.boottime | sed -E 's/^\{ sec = ([0-9]+),.*/\1/')
cutoff=$(( boot_epoch - BOOT_WINDOW_MIN * 60 ))
upper=$(( boot_epoch + BOOT_GRACE_MIN * 60 ))

ids=$(docker ps -aq --filter status=exited --filter status=created)
[[ -z "$ids" ]] && { log "nothing to start"; exit 0; }

to_start=$(docker inspect -f '{{.Name}}|{{.HostConfig.RestartPolicy.Name}}|{{.State.FinishedAt}}' $ids \
  | python3 -c '
import sys, datetime
cutoff, upper = int(sys.argv[1]), int(sys.argv[2])
for line in sys.stdin:
    name, policy, finished = line.strip().split("|")
    if policy not in ("always", "unless-stopped"):
        continue
    ts = finished[:19]  # 2026-12-20T15:05:12.123456789Z -> seconds precision
    try:
        t = datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        t = 0  # never ran (created) -> 0001-01-01
    if finished.startswith("0001-") or cutoff <= t <= upper:
        print(name.lstrip("/"))
' "$cutoff" "$upper")

if [[ -z "$to_start" ]]; then
    log "no containers stopped around this boot; nothing to start"
    exit 0
fi

if [[ "$DRY_RUN" == "1" ]]; then echo "would start: $(echo $to_start)"; exit 0; fi
log "starting: $(echo $to_start)"
for c in $to_start; do
    if docker start "$c" >/dev/null 2>&1; then log "  started $c"; else log "  FAILED $c: $(docker inspect -f '{{.State.Error}}' "$c")"; fi
done
