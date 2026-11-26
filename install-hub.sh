#!/usr/bin/env bash
# Interactive installer for the SoftKVM Hub (server + local agent LaunchAgents).
#
# Configures hosts.json (your computer names & monitor inputs) and installs
# permanent macOS LaunchAgents that auto-start at login.
#
# Usage:
#   ./install-hub.sh [--reconfigure] [--port 8766] [--token SECRET]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
HOSTS_JSON="$SCRIPT_DIR/hosts.json"
PLIST_DIR="$HOME/Library/LaunchAgents"
SERVER_PLIST="$PLIST_DIR/com.local.softvidswitch.server.plist"
AGENT_PLIST="$PLIST_DIR/com.local.softvidswitch.agent.plist"

PORT="8766"
TOKEN=""
RECONFIGURE=0
HUB_CHANNEL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)        PORT="$2"; shift 2 ;;
    --token)       TOKEN="$2"; shift 2 ;;
    --channel)     HUB_CHANNEL="$2"; shift 2 ;;
    --reconfigure) RECONFIGURE=1; shift ;;
    -h|--help)
      echo "Usage: $(basename "$0") [--reconfigure] [--port 8766] [--channel 1] [--token SECRET]"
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

echo "=== SoftKVM Hub Installer ==="
echo ""

if [[ ! -f "$HOSTS_JSON" || "$RECONFIGURE" -eq 1 ]]; then
  echo "Let's configure your 3 computers (matching Logitech Easy-Switch channels 1, 2, 3)."
  echo "For video input, enter: dp, usbc, hdmi (or a numeric DDC VCP 0x60 value)."
  echo ""

  read -r -p "Channel 1 name  [Mac 1]: " C1_NAME; C1_NAME="${C1_NAME:-Mac 1}"
  read -r -p "Channel 1 input [dp]:    " C1_IN;   C1_IN="${C1_IN:-dp}"

  read -r -p "Channel 2 name  [Mac 2]: " C2_NAME; C2_NAME="${C2_NAME:-Mac 2}"
  read -r -p "Channel 2 input [usbc]:  " C2_IN;   C2_IN="${C2_IN:-usbc}"

  read -r -p "Channel 3 name  [Mac 3]: " C3_NAME; C3_NAME="${C3_NAME:-Mac 3}"
  read -r -p "Channel 3 input [hdmi]:  " C3_IN;   C3_IN="${C3_IN:-hdmi}"

  "$PYTHON_BIN" - "$HOSTS_JSON" "$C1_NAME" "$C1_IN" "$C2_NAME" "$C2_IN" "$C3_NAME" "$C3_IN" <<'PY'
import json, sys
out_path, n1, i1, n2, i2, n3, i3 = sys.argv[1:]
labels = {"dp": "DisplayPort", "usbc": "USB-C", "hdmi": "HDMI"}
def sub(inp, ch):
    return f"{labels.get(inp.lower(), inp.upper())} · Ch {ch}"
data = {
    "1": {"name": n1, "input": i1, "subtitle": sub(i1, 1)},
    "2": {"name": n2, "input": i2, "subtitle": sub(i2, 2)},
    "3": {"name": n3, "input": i3, "subtitle": sub(i3, 3)},
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
PY
  echo ""
  echo "Saved host mapping to $HOSTS_JSON"
else
  echo "Using existing $HOSTS_JSON (pass --reconfigure to change host names/inputs)."
fi

if [[ -z "$HUB_CHANNEL" ]]; then
  echo ""
  echo "Which channel is THIS hub computer?"
  "$PYTHON_BIN" - "$HOSTS_JSON" <<'PY'
import json, sys
cfg = json.load(open(sys.argv[1]))
for ch in sorted(cfg, key=int):
    print(f"  {ch}) {cfg[ch]['name']} ({cfg[ch]['subtitle']})")
PY
  read -r -p "Enter channel number [1]: " HUB_CHANNEL
  HUB_CHANNEL="${HUB_CHANNEL:-1}"
fi

HUB_NAME="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]]["name"])' "$HOSTS_JSON" "$HUB_CHANNEL")"
HUB_INPUT="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]]["input"])' "$HOSTS_JSON" "$HUB_CHANNEL")"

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
    <string>--config</string>
    <string>${HOSTS_JSON}</string>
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
    <string>${HUB_CHANNEL}</string>
    <string>-i</string>
    <string>${HUB_INPUT}</string>
    <string>--name</string>
    <string>${HUB_NAME}</string>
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

echo ""
echo "Loading LaunchAgents..."
launchctl bootout "gui/${UID_NUM}" "$SERVER_PLIST" 2>/dev/null || true
launchctl bootout "gui/${UID_NUM}" "$AGENT_PLIST" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$SERVER_PLIST"
launchctl bootstrap "gui/${UID_NUM}" "$AGENT_PLIST"

sleep 1.5
echo ""
echo "SoftKVM Hub & local agent (${HUB_NAME}, ch ${HUB_CHANNEL} / ${HUB_INPUT}) running on port ${PORT}!"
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
echo "Reminders:"
echo "  1. If macOS Firewall is enabled, allow incoming connections for Python."
echo "  2. If HID++ switching logs 0xE00002E2, add this binary to"
echo "     System Settings -> Privacy & Security -> Input Monitoring:"
echo "       ${PYTHON_REAL}"
