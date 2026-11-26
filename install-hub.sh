#!/usr/bin/env bash
# Install and start permanent macOS LaunchAgents for the SoftKVM Hub (server + local agent).
#
# Usage:
#   ./install-hub.sh [--port 8766] [--channel 1] [--input dp] [--name "Mac Studio"] [--token SECRET]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST_DIR="$HOME/Library/LaunchAgents"
SERVER_PLIST="$PLIST_DIR/com.local.softvidswitch.server.plist"
AGENT_PLIST="$PLIST_DIR/com.local.softvidswitch.agent.plist"

PORT="8766"
CHANNEL="1"
INPUT="dp"
NAME="Mac Studio"
TOKEN=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)    PORT="$2"; shift 2 ;;
    --channel) CHANNEL="$2"; shift 2 ;;
    --input)   INPUT="$2"; shift 2 ;;
    --name)    NAME="$2"; shift 2 ;;
    --token)   TOKEN="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $(basename "$0") [--port 8766] [--channel 1] [--input dp] [--name 'Mac Studio'] [--token SECRET]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

PYTHON_BIN="$(command -v python3)"
PYTHON_REAL="$(realpath "$PYTHON_BIN" 2>/dev/null || echo "$PYTHON_BIN")"
UID_NUM="$(id -u)"

TOKEN_XML=""
if [[ -n "$TOKEN" ]]; then
  TOKEN_XML="    <string>--token</string>
    <string>${TOKEN}</string>"
fi

mkdir -p "$PLIST_DIR"

cat > "$SERVER_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.softvidswitch.server</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${SCRIPT_DIR}/kvm.py</string>
    <string>server</string>
    <string>--port</string>
    <string>${PORT}</string>
    <string>--local-ddc</string>
${TOKEN_XML}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/softvidswitch-server.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/softvidswitch-server.err</string>
</dict>
</plist>
PLIST

cat > "$AGENT_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.softvidswitch.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${SCRIPT_DIR}/kvm.py</string>
    <string>agent</string>
    <string>--server</string>
    <string>http://127.0.0.1:${PORT}</string>
    <string>-c</string>
    <string>${CHANNEL}</string>
    <string>-i</string>
    <string>${INPUT}</string>
    <string>--name</string>
    <string>${NAME}</string>
${TOKEN_XML}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/softvidswitch-agent.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/softvidswitch-agent.err</string>
</dict>
</plist>
PLIST

echo "Loading LaunchAgents..."
launchctl bootout "gui/${UID_NUM}" "$SERVER_PLIST" 2>/dev/null || true
launchctl bootout "gui/${UID_NUM}" "$AGENT_PLIST" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$SERVER_PLIST"
launchctl bootstrap "gui/${UID_NUM}" "$AGENT_PLIST"

sleep 1.5
echo ""
echo "SoftKVM Hub & local agent installed and running on port ${PORT}!"
if [[ -n "$TOKEN" ]]; then
  curl -sS -H "X-KVM-Token: ${TOKEN}" "http://127.0.0.1:${PORT}/status" && echo ""
else
  curl -sS "http://127.0.0.1:${PORT}/status" && echo ""
fi
echo ""
echo "Logs:"
echo "  Server: /tmp/softvidswitch-server.log (/tmp/softvidswitch-server.err)"
echo "  Agent:  /tmp/softvidswitch-agent.log  (/tmp/softvidswitch-agent.err)"
echo ""
echo "Reminder:"
echo "  1. If macOS Firewall is enabled, allow incoming connections for Python."
echo "  2. If HID++ switching logs 0xE00002E2, add this binary to"
echo "     System Settings -> Privacy & Security -> Input Monitoring:"
echo "       ${PYTHON_REAL}"
