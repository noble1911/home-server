#!/bin/bash
# 19-host-maintenance.sh — install the Mac's maintenance launchd jobs:
#   uk.noblehaus.boot-recover            at login: wait for the drive, start containers that failed
#   uk.noblehaus.media-analysis-restart  04:00 daily: restart macOS's leaking media-analysis daemons
#   uk.noblehaus.kids-movies             05:00 daily: move kids' films into the Kids Movies library
#   uk.noblehaus.mam-dynamic-ip          at login + 06:00 daily: tell MyAnonamouse our current IP
#   uk.noblehaus.docker-watchdog         every 2 min: restart OrbStack if its Docker VM has frozen
# See docs/19-host-maintenance.md. Idempotent: re-run to update.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
GREEN='\033[0;32m'; BLUE='\033[0;34m'; NC='\033[0m'

echo -e "${BLUE}==>${NC} Host maintenance jobs"
mkdir -p "$AGENTS"
chmod +x "${SCRIPT_DIR}/boot-recover.sh" "${SCRIPT_DIR}/restart-media-analysis.sh"

install_agent() {  # label, program, script, schedule-xml
    local label="$1" program="$2" script="$3" schedule="$4" plist="$AGENTS/$1.plist"
    cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${program}</string>
        <string>${script}</string>
    </array>
${schedule}
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/opt/homebrew/bin:${HOME}/.orbstack/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>StandardOutPath</key>
    <string>${HOME}/Library/Logs/${label}.out.log</string>
    <key>StandardErrorPath</key>
    <string>${HOME}/Library/Logs/${label}.out.log</string>
</dict>
</plist>
PLIST
    launchctl bootout "gui/$(id -u)/${label}" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$plist"
    echo -e "  ${GREEN}✓${NC} ${label}"
}

install_agent uk.noblehaus.boot-recover /bin/bash "${SCRIPT_DIR}/boot-recover.sh" \
"    <key>RunAtLoad</key>
    <true/>"

install_agent uk.noblehaus.media-analysis-restart /bin/bash "${SCRIPT_DIR}/restart-media-analysis.sh" \
"    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>4</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>"

# Runs with host-agent's Python, which has Full Disk Access (macOS grants it per
# executable, so it must be the job's own program, not called from bash).
HOST_PY="${SCRIPT_DIR}/../docker/host-agent/.venv/bin/python3"
if [[ -x "$HOST_PY" ]]; then
    install_agent uk.noblehaus.kids-movies "$(cd "$(dirname "$HOST_PY")" && pwd)/python3" "${SCRIPT_DIR}/kids-movies.py" \
"    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>5</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>"
else
    echo "  ! host-agent venv not found; run scripts/16-host-agent.sh first, then re-run this for kids-movies"
fi

install_agent uk.noblehaus.mam-dynamic-ip /usr/bin/python3 "${SCRIPT_DIR}/mam-dynamic-ip.py" \
"    <key>RunAtLoad</key>
    <true/>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>6</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>"

install_agent uk.noblehaus.docker-watchdog /usr/bin/python3 "${SCRIPT_DIR}/docker-watchdog.py" \
"    <key>StartInterval</key>
    <integer>120</integer>"

echo -e "${GREEN}✓${NC} Logs: ~/Library/Logs/boot-recover.log, ~/Library/Logs/media-analysis-restart.log, ~/Library/Logs/kids-movies.log, ~/Library/Logs/mam-dynamic-ip.log, ~/Library/Logs/docker-watchdog/"
