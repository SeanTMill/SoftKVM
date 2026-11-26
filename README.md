# SoftKVM — Zero-Hardware Software KVM for macOS

Switch your **external monitor (DDC/CI)**, **Logitech MX keyboard**, and **Logitech MX mouse** across multiple Macs with **one keypress** (using your keyboard's physical `1 / 2 / 3` Easy-Switch keys) or **one tap** from an iPad / phone widget — with **zero extra KVM hardware, zero `pip` packages, and zero compiled binaries**.

Built in pure Python (standard library + macOS `IOKit` / `CoreFoundation` via `ctypes`), designed to run cleanly even on locked-down corporate MacBooks where you can run Python scripts without admin rights or third-party installs.

![SoftKVM Web Console](docs/screenshot.png)

---

## How It Works

```text
  Press Easy-Switch 1/2/3 on MX Keys        OR        Tap iPad / Phone Widget / Web UI
                 │                                                   │
                 ▼                                                   ▼
    Destination Mac detects BLE connect                 POST /switch/<1|2|3>
    (IOServiceAddMatchingNotification)                              │
                 │                                                   │
                 └──────────────────►  Hub Server (kvm.py server)  ◄─┘
                                       (runs on your primary Mac)
                                                   │
                              Outbound SSE stream  │  (no inbound ports on work Macs!)
                     ┌─────────────────────────────┼─────────────────────────────┐
                     ▼                             ▼                             ▼
               Mac 1 (Ch 1)                  Mac 2 (Ch 2)                  Mac 3 (Ch 3)
            kvm.py agent (DP)            kvm.py agent (USB-C)          kvm.py agent (HDMI)
                     │                             │                             │
                     └─► Whoever currently holds MX Master / MX Keys pushes them ─► Target Ch (HID++ 0x1814)
                     └─► Target Mac (and/or Hub) switches monitor input ──────────► Target Input (DDC/CI 0x60)
```

### Key Features
- **Zero dependencies**: Only Python 3 standard library (`ctypes`, `http.server`, `urllib`, `zipfile`). No `pip`, no `brew`, no Xcode/clang required on client Macs.
- **Native Apple Silicon DDC/CI fallback**: Uses `betterdisplaycli` if installed and running, and automatically falls back to pure-Python Apple Silicon `IOAVService` (`IOAVServiceWriteI2C` / `IOAVServiceReadI2C`) on Macs without BetterDisplay.
- **Native Logitech HID++ 2.0 `ChangeHost` (`0x1814`)**: Switches Bluetooth Low Energy Logitech Easy-Switch keyboards and mice directly via macOS `IOKit`.
- **Karabiner-Elements compatible**: Automatically detects `0xE00002C5` (`kIOReturnExclusiveAccess`), atomically yields Karabiner's grab for ~250ms, sends `ChangeHost`, and unconditionally restores `karabiner.json` byte-for-byte.
- **Physical keyboard trigger**: Press `1`, `2`, or `3` on your MX Keys and the destination Mac notifies the hub so your **monitor + MX Master mouse** follow automatically in ~0.5–1s.
- **Built-in Web Console + Self-Hosted `.zip` Installer**: Open the hub URL on any MacBook to download a pre-configured `softvidswitch-agent.zip` with a one-command `LaunchAgent` installer.
- **Firewall / Work-Mac friendly**: Client Macs only open an **outbound** HTTP/SSE connection to the hub — no listening ports on your work laptop.

---

## Reference Hardware (Tested Defaults)
Out of the box, the defaults match a 3-Mac setup sharing a **Lenovo L32p-30** 4K monitor and **Logitech MX Keys + MX Master** over Bluetooth:

| Channel | Default Host Name | Video Input | Lenovo L32p-30 VCP `0x60` Value |
| :---: | :--- | :--- | :--- |
| **1** | Mac Studio | `dp` (DisplayPort) | `15` (`0x0F`) |
| **2** | Work Air | `usbc` (USB-C) | `49` (`0x31` — Lenovo vendor-specific) |
| **3** | Personal Air | `hdmi` (HDMI) | `17` (`0x11`) |

*(See the [AI Agent Adaptation Guide](#-guide-for-ai-coding-agents-adapting-to-your-hardware) below to map your own monitor's VCP `0x60` values and devices in minutes.)*

---

## Quick Start

### 1. Start the Hub on Your Primary Mac
Clone this repo on the Mac that stays on your desk (e.g., a Mac Studio or desktop Mac) and start the hub:

```bash
git clone <your-repo-url> softvidswitch
cd softvidswitch
python3 kvm.py server --port 8766 --local-ddc
```
It will print your LAN URL, e.g.:
```text
SoftVidSwitch server listening on http://192.168.1.50:8766/
```
*(Optional: add `--token your-secret` to require a shared secret on API/SSE requests.)*

> **macOS Firewall Note**: If the macOS Application Firewall is enabled (*System Settings → Network → Firewall*), make sure **Python** is set to **Allow incoming connections** so your other Macs, iPad, or phone can reach the hub.

### 2. Install the Agent on Your Other Macs (One-Click `.zip`)
On each additional Mac (e.g., Work MacBook Air, Personal MacBook Air):
1. Open **`http://<hub-ip>:8766/`** in Safari or Chrome.
2. Click **⬇ Download Mac Agent (.zip)** in the bottom-right corner.
3. Unzip `softvidswitch-agent.zip` and run:
   ```bash
   cd ~/Downloads/softvidswitch-agent
   ./install-agent.sh
   ```
   - Choose which channel (`1`, `2`, or `3`) this Mac is on.
   - The installer copies the 3 Python files into `~/.local/share/softvidswitch` (no `sudo` needed), pre-fills your hub's URL, and installs + starts a macOS `LaunchAgent` (`~/Library/LaunchAgents/com.local.softvidswitch.agent.plist`) so it runs automatically at login.
   - To uninstall cleanly anytime: `./uninstall-agent.sh`.

### 3. Grant Input Monitoring Permission (For `LaunchAgent` HID++ Switching)
When `kvm.py agent` runs in the background under `launchd`, macOS requires **Input Monitoring** permission for the `python3` binary so it can send Logitech HID++ `ChangeHost` commands (without it, `/tmp/softvidswitch-agent.err` will log `0xE00002E2`).

1. Find your exact Python binary path:
   ```bash
   realpath "$(which python3)"
   ```
2. Open **System Settings → Privacy & Security → Input Monitoring**.
3. Click **`+`**, press **`Cmd+Shift+G`**, paste the exact `realpath` path, and toggle it **ON**.

### 4. Make the Hub & Agent Permanent on Your Primary Mac
Create two `LaunchAgent` plists in `~/Library/LaunchAgents/` (adjusting the paths to your repo and `which python3`):

**`~/Library/LaunchAgents/com.local.softvidswitch.server.plist`**:
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.softvidswitch.server</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/python3</string>
    <string>/path/to/softvidswitch/kvm.py</string>
    <string>server</string>
    <string>--port</string>
    <string>8766</string>
    <string>--local-ddc</string>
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
```

**`~/Library/LaunchAgents/com.local.softvidswitch.agent.plist`**:
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.softvidswitch.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/python3</string>
    <string>/path/to/softvidswitch/kvm.py</string>
    <string>agent</string>
    <string>--server</string>
    <string>http://127.0.0.1:8766</string>
    <string>-c</string>
    <string>1</string>
    <string>-i</string>
    <string>dp</string>
    <string>--name</string>
    <string>Mac Studio</string>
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
```

Load both:
```bash
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.local.softvidswitch.server.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.local.softvidswitch.agent.plist
```

---

## Using the Web Console & iPad / iPhone Home Screen Widgets

### Option 1: Always-On Web Console (iPad, iPhone, Android, or Desktop Browser)
1. Open **`http://<hub-ip>:8766/`** in Safari (or Chrome on Android).
   - If you enabled `--token`, append `?token=your-secret`.
   - Each card lights up blue when active and shows a live green **Agent online** badge for each connected Mac.
2. **Full-Screen Desk Console (PWA)**:
   - **iPad / iPhone (Safari)**: Tap **Share → Add to Home Screen**.
   - **Android (Chrome)**: Tap **⋮ → Add to Home screen**.

### Option 2: Native iPad / iPhone Home Screen Widget (via Apple Shortcuts)
Turn your iPad or iPhone Home Screen into a silent, native **3-button virtual macro pad** that never opens Safari:
1. Open the **Shortcuts** app on your iPad/iPhone and create a new folder named **`Desk KVM`**.
2. Inside **`Desk KVM`**, create 3 shortcuts (**Mac Studio**, **Work Air**, **Personal Air**). Each shortcut needs just **1 action**:
   - Action: **Get Contents of URL**
   - URL: `http://<hub-ip>:8766/switch/1` *(use `/2` and `/3` for the other two)*
   - Method: **`POST`**
   - *(Optional, if using `--token`)* Add Header: `X-KVM-Token` = `your-secret`
3. Long-press your iPad/iPhone Home Screen → tap **`+`** → search **Shortcuts** → add a **Medium (4-button) Folder Widget** → tap the widget to set its Folder to **`Desk KVM`**.
4. Tapping any tile immediately fires `POST /switch/N` silently in the background!

---

## All CLI Commands

```bash
# Inspect current monitor input + connected Logitech HID++ devices & channels
python3 kvm.py status

# One-shot manual switch (Logitech devices + monitor input)
python3 kvm.py switch usbc --channel 2
python3 kvm.py switch hdmi --channel 3 --dry-run

# Standalone Bluetooth auto-follow watcher (no hub/network needed — useful if VPN blocks LAN)
python3 kvm.py watch --input usbc -d "MX Keys" -d "MX Master"

# Run the LAN hub + web UI
python3 kvm.py server --port 8766 --local-ddc [--token SECRET]

# Run the outbound SSE agent (with physical MX Keys Easy-Switch trigger enabled by default)
python3 kvm.py agent --server http://<hub-ip>:8766 -c 2 -i usbc [--no-kb-trigger] [--kb-device "MX Keys S"]
```

---

## 🤖 Guide for AI Coding Agents (Adapting to Your Hardware)

If you are using an AI coding agent (Antigravity, Claude Code, Codex, Copilot, etc.) to adapt this repo to a **different monitor** or **different Logitech keyboard/mouse**, point your agent to this section:

### 1. Discover the User's Monitor VCP `0x60` Input Values
Every monitor uses VCP code `0x60` (*Input Select*), but **USB-C values vary wildly by vendor** (e.g., Lenovo L32p-30 uses `0x31` / `49`, Dell/LG often use `0x1B` / `27` or `0xD0`, some LG monitors use vendor-specific `0xF4`/`0x50` via alternate addressing).
- **If BetterDisplay is installed (macOS)**:
  ```bash
  betterdisplaycli get -identifiers
  betterdisplaycli get -name="<DisplayName>" -ddcCapabilitiesString
  betterdisplaycli get -name="<DisplayName>" -ddc -vcp=0x60
  ```
  Look for `60(XX YY ZZ)` inside the capabilities string — those hex values are the exact inputs the monitor firmware accepts!
- **Without BetterDisplay (macOS Apple Silicon)**: Run `python3 ddc_macos.py status --native` while switching inputs manually on the monitor OSD to read back each input's exact decimal value.
- **Linux**: `ddcutil capabilities | grep -A 5 "Feature: 60"`
- **Where to update**: Edit `INPUT_MAP`, `VALUE_TO_NAME`, and `DEFAULT_DISPLAY_NAME` in [`ddc_macos.py`](ddc_macos.py), and `DEFAULT_HOSTS` in [`kvm.py`](kvm.py).

### 2. Discover the User's Logitech HID++ 2.0 Devices
Run this read-only `ioreg` inspection on macOS to verify VendorID (`1133` / `0x046D`), Product Name, ProductID, Transport (`Bluetooth Low Energy` vs `USB`), and `DeviceUsagePairs`:
```bash
ioreg -r -c IOHIDDevice -l | grep -E 'Product"|ProductID|VendorID|Transport|DeviceUsagePairs|MaxOutputReportSize'
```
- **BLE Logitech devices** (MX Keys, MX Keys S, MX Mechanical, MX Master 2S/3/3S, MX Anywhere) expose `DeviceUsagePage = 65347 (0xFF43)`, `DeviceUsage = 514 (0x0202)`, `MaxOutputReportSize = 20`, and use **device index `0xFF`** with **long report `0x11`**.
- **Logi Bolt (`046D:C548`) / Unifying (`046D:C52B`) USB receivers** proxy devices at **device indices `1..6`** instead of `0xFF` on Usage Page `0xFF00`. (`logi_hidpp.py` currently targets direct BLE `0xFF`; to support Bolt/Unifying receivers, iterate device indices `1..6` and send `IRoot.getFeature(0x1814)` on each slot.)
- **Different keyboard name**: Pass `--kb-device "MX Mechanical"` (or edit the default `["MX Keys"]` in `kvm.py` `cmd_agent`).

### 3. Known macOS Pitfalls (Already Solved Here — Don't Re-Introduce!)
1. **`IOHIDManagerCreate` flags**: `kIOHIDManagerOptionIndependentDevices` is **`0x02`** (NOT `0x01`, which is `kIOHIDOptionsTypeSeizeDevice` and causes `0xE00002C1`!). Pass `0x02` to `IOHIDManagerCreate` and `0x00` to `IOHIDManagerOpen`.
2. **`0xE00002C5` (`kIOReturnExclusiveAccess`)**: Caused by Karabiner-Elements or Logi Options+ seizing the single BLE `IOHIDUserDevice`. Handled automatically by `_yield_karabiner_device()` in [`logi_hidpp.py`](logi_hidpp.py).
3. **`0xE00002E2` (`kIOReturnNotPermitted`)**: Happens under `launchd` when the `python3` binary lacks **Input Monitoring** permission. Always wrap `switch_devices()` in `try/except` so an HID permission error never drops the SSE loop.
4. **`HTTPServer` startup stall**: Python's default `HTTPServer.server_bind()` calls `socket.getfqdn()`, which can block for seconds on macOS. Keep `FastHTTPServer` overriding `server_bind()`.
5. **`launchd` `PATH`**: Always set `EnvironmentVariables.PATH` in `LaunchAgent` plists to include `/opt/homebrew/bin` so `betterdisplaycli` is found.
6. **Display Sleep**: `IOAVServiceCreate` returns `NULL` if the Mac's display is asleep (monitor powered down/asleep). If remote wake is needed, run `caffeinate -u -t 2` before DDC.

---

## Security Notes
- Designed for trusted home/office LANs or Tailscale networks.
- Use `--token <secret>` on `kvm.py server` (and pass `--token <secret>` to agents / `?token=<secret>` on the iPad URL) if running on a shared network.
- No telemetry, no cloud dependencies, no secrets stored in the repository.

## License
MIT — see [`LICENSE`](LICENSE).
