#!/bin/bash
# 19-host-maintenance.sh — install the Mac's maintenance launchd jobs:
#   uk.noblehaus.boot-recover            at login: wait for the drive, start containers that failed
#   uk.noblehaus.media-analysis-restart  04:00 daily: restart macOS's leaking media-analysis daemons
# See docs/19-host-maintenance.md. Idempotent: re-run to update.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
GREEN='\033[0;32m'; BLUE='\033[0;34m'; NC='\033[0m'

echo -e "${BLUE}==>${NC} Host maintenance jobs"
mkdir -p "$AGENTS"
chmod +x "${SCRIPT_DIR}/boot-recover.sh" "${SCRIPT_DIR}/restart-media-analysis.sh"

install_agent() {  # label, script, schedule-xml
    local label="$1" script="$2" schedule="$3" plist="$AGENTS/$1.plist"
    cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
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

install_agent uk.noblehaus.boot-recover "${SCRIPT_DIR}/boot-recover.sh" \
"    <key>RunAtLoad</key>
    <true/>"

install_agent uk.noblehaus.media-analysis-restart "${SCRIPT_DIR}/restart-media-analysis.sh" \
"    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>4</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>"

echo -e "${GREEN}✓${NC} Logs: ~/Library/Logs/boot-recover.log, ~/Library/Logs/media-analysis-restart.log"
