#!/bin/bash
# Nightly restart of macOS's media-analysis daemons, which leak memory.
#
# mediaanalysisd-access reached 4.3 GB (and sandboxd 3 GB) on this headless
# Mac in ~18 days, with an empty Photos library: it's macOS's own leak, not
# real work. With SIP on they can't be disabled ("Operation not permitted
# while System Integrity Protection is engaged"), so restart them daily; launchd
# respawns them on demand. They ignore SIGTERM (it returns 0 but they keep
# running), so use SIGKILL: they're built to be jetsam-killed under pressure.
#
# Runs at 04:00 via launchd (uk.noblehaus.media-analysis-restart).

LOG="${MEDIA_ANALYSIS_LOG:-$HOME/Library/Logs/media-analysis-restart.log}"
mkdir -p "$(dirname "$LOG")"

before=$(ps -axo rss=,comm= | awk '/(mediaanalysisd|photoanalysisd)/ {sum += $1} END {printf "%d", sum / 1024}')
killall -9 -q mediaanalysisd mediaanalysisd-access photoanalysisd
printf '%s restarted media analysis daemons (were using %s MB)\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "${before:-0}" >> "$LOG"
