#!/usr/bin/env bash
# Stop and remove the permanent SoftKVM Hub (server + local agent) LaunchAgents.

set -euo pipefail

UID_NUM="$(id -u)"
PLIST_DIR="$HOME/Library/LaunchAgents"

for name in com.local.softvidswitch.server.plist com.local.softvidswitch.agent.plist; do
  plist="$PLIST_DIR/$name"
  launchctl bootout "gui/${UID_NUM}" "$plist" 2>/dev/null || true
  rm -f "$plist"
done

echo "SoftKVM Hub & local agent LaunchAgents stopped and removed."
