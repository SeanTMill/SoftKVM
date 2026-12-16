#!/usr/bin/env python3
"""SoftVidSwitch — Pure-Python macOS KVM switcher, auto-follow watcher, & iPad mini hub.

Zero third-party dependencies (Python stdlib + macOS IOKit/CoreFoundation via ctypes).

Modes:
  - status : Inspect current L32p-30 input and connected Logitech HID++ devices
  - switch : Option A — Switch MX Master + MX Keys (0x1814) & L32p-30 input together
  - watch  : Option B — Auto-follow L32p-30 when MX Keys/Master connects via Bluetooth
  - server : Run the LAN hub + iPad mini 3-button touch console (on Mac Studio)
  - agent  : Outbound SSE client for each Mac (Mac Studio, Work Air, Personal Air)
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import pathlib
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Set

import ddc_macos
import logi_hidpp

# Generic 3-Mac defaults (override via hosts.json next to kvm.py or --config)
DEFAULT_HOSTS = {
    1: {"name": "Mac 1", "input": "dp", "subtitle": "DisplayPort · Ch 1"},
    2: {"name": "Mac 2", "input": "usbc", "subtitle": "USB-C · Ch 2"},
    3: {"name": "Mac 3", "input": "hdmi", "subtitle": "HDMI · Ch 3"},
}


def load_hosts_config(config_path: Optional[str] = None) -> Dict[int, dict]:
    """Load channel -> host mapping from --config or sibling hosts.json."""
    path = pathlib.Path(config_path) if config_path else (pathlib.Path(__file__).resolve().parent / "hosts.json")
    if not path.is_file():
        return {k: dict(v) for k, v in DEFAULT_HOSTS.items()}
    raw = json.loads(path.read_text(encoding="utf-8"))
    hosts: Dict[int, dict] = {}
    for k, v in raw.items():
        ch = int(k)
        inp = str(v.get("input", "dp"))
        name = str(v.get("name", f"Mac {ch}"))
        sub = str(v.get("subtitle") or f"{inp.upper()} · Ch {ch}")
        hosts[ch] = {"name": name, "input": inp, "subtitle": sub}
    return hosts or {k: dict(v) for k, v in DEFAULT_HOSTS.items()}

# ---------------------------------------------------------------------------
# Event-driven IORegistry watcher (IOServiceAddMatchingNotification)
# Never calls IOHIDDeviceOpen -> immune to Karabiner seize & needs no TCC!
# ---------------------------------------------------------------------------
cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")

c_void_p = ctypes.c_void_p
c_char_p = ctypes.c_char_p
c_uint32 = ctypes.c_uint32
c_int32 = ctypes.c_int32
c_int64 = ctypes.c_int64
c_ssize_t = ctypes.c_ssize_t
c_double = ctypes.c_double
c_bool = ctypes.c_bool

kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt64Type = 4
kIOMainPortDefault = 0

cf.CFRelease.argtypes = [c_void_p]
cf.CFRelease.restype = None
cf.CFGetTypeID.argtypes = [c_void_p]
cf.CFGetTypeID.restype = ctypes.c_ulong
cf.CFStringGetTypeID.argtypes = []
cf.CFStringGetTypeID.restype = ctypes.c_ulong
cf.CFNumberGetTypeID.argtypes = []
cf.CFNumberGetTypeID.restype = ctypes.c_ulong
cf.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
cf.CFStringCreateWithCString.restype = c_void_p
cf.CFStringGetCString.argtypes = [c_void_p, c_char_p, c_ssize_t, c_uint32]
cf.CFStringGetCString.restype = c_bool
cf.CFNumberGetValue.argtypes = [c_void_p, c_ssize_t, c_void_p]
cf.CFNumberGetValue.restype = c_bool
cf.CFRunLoopGetCurrent.argtypes = []
cf.CFRunLoopGetCurrent.restype = c_void_p
cf.CFRunLoopAddSource.argtypes = [c_void_p, c_void_p, c_void_p]
cf.CFRunLoopAddSource.restype = None
cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, c_bool]
cf.CFRunLoopRunInMode.restype = c_int32
cf.CFRunLoopStop.argtypes = [c_void_p]
cf.CFRunLoopStop.restype = None
kCFRunLoopDefaultMode = c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")

iokit.IONotificationPortCreate.argtypes = [c_uint32]
iokit.IONotificationPortCreate.restype = c_void_p
iokit.IONotificationPortDestroy.argtypes = [c_void_p]
iokit.IONotificationPortDestroy.restype = None
iokit.IONotificationPortGetRunLoopSource.argtypes = [c_void_p]
iokit.IONotificationPortGetRunLoopSource.restype = c_void_p

iokit.IOServiceMatching.argtypes = [c_char_p]
iokit.IOServiceMatching.restype = c_void_p

IOServiceMatchingCallback = ctypes.CFUNCTYPE(None, c_void_p, c_uint32)

iokit.IOServiceAddMatchingNotification.argtypes = [
    c_void_p,
    c_char_p,
    c_void_p,
    IOServiceMatchingCallback,
    c_void_p,
    ctypes.POINTER(c_uint32),
]
iokit.IOServiceAddMatchingNotification.restype = c_int32

iokit.IOIteratorNext.argtypes = [c_uint32]
iokit.IOIteratorNext.restype = c_uint32

iokit.IOObjectRelease.argtypes = [c_uint32]
iokit.IOObjectRelease.restype = c_int32

iokit.IORegistryEntryCreateCFProperty.argtypes = [c_uint32, c_void_p, c_void_p, c_uint32]
iokit.IORegistryEntryCreateCFProperty.restype = c_void_p


def _reg_str(service: int, key: str) -> str:
    k = cf.CFStringCreateWithCString(None, key.encode("utf-8"), kCFStringEncodingUTF8)
    try:
        ref = iokit.IORegistryEntryCreateCFProperty(service, k, None, 0)
        if not ref:
            return ""
        try:
            if cf.CFGetTypeID(ref) != cf.CFStringGetTypeID():
                return ""
            buf = ctypes.create_string_buffer(256)
            if cf.CFStringGetCString(ref, buf, len(buf), kCFStringEncodingUTF8):
                return buf.value.decode("utf-8", errors="replace")
            return ""
        finally:
            cf.CFRelease(ref)
    finally:
        cf.CFRelease(k)


def _reg_int(service: int, key: str) -> int:
    k = cf.CFStringCreateWithCString(None, key.encode("utf-8"), kCFStringEncodingUTF8)
    try:
        ref = iokit.IORegistryEntryCreateCFProperty(service, k, None, 0)
        if not ref:
            return 0
        try:
            if cf.CFGetTypeID(ref) != cf.CFNumberGetTypeID():
                return 0
            out = c_int64(0)
            if cf.CFNumberGetValue(ref, kCFNumberSInt64Type, ctypes.byref(out)):
                return int(out.value)
            return 0
        finally:
            cf.CFRelease(ref)
    finally:
        cf.CFRelease(k)


def _ts() -> str:
    return time.strftime("%H:%M:%S")


def _wake_display() -> None:
    """Declare user activity to wake a locked/sleeping Mac's external display signal."""
    try:
        subprocess.Popen(
            ["caffeinate", "-u", "-t", "5"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def _set_ddc_with_retry(
    val: int,
    backend: str,
    display_name: str,
    wake: bool = False,
    skip_if_same: bool = True,
) -> tuple[str, bool]:
    """Switch monitor input via DDC/CI, returning (backend_used, changed).

    When skip_if_same is True, queries VCP 0x60 first and skips the write if the
    monitor is already on `val` (avoids blanking the screen on a no-op switch).
    """
    if wake:
        _wake_display()
        time.sleep(0.35)
    if skip_if_same:
        try:
            cur, used = ddc_macos.get_input(backend=backend, display_name=display_name)
            if cur == val:
                return used, False
        except Exception:
            pass
    try:
        return ddc_macos.set_input(val, backend=backend, display_name=display_name), True
    except Exception:
        time.sleep(0.35)
        return ddc_macos.set_input(val, backend=backend, display_name=display_name), True


def _local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


# ---------------------------------------------------------------------------
# Subcommand: status
# ---------------------------------------------------------------------------
def cmd_status(args: argparse.Namespace) -> int:
    print("=== Monitor (DDC/CI) ===")
    try:
        val, used = ddc_macos.get_input(backend=args.backend, display_name=args.display)
        print(f"  {args.display}: {ddc_macos.format_input(val)} [via {used}]")
    except Exception as exc:
        print(f"  {args.display}: ERROR: {exc}")

    print("\n=== Logitech HID++ Devices ===")
    infos = logi_hidpp.probe_devices()
    if not infos:
        print("  (none connected)")
    for i in infos:
        if i.error:
            print(f"  - {i.product} (0x{i.vendor_id:04X}:0x{i.product_id:04X}): {i.error}")
        else:
            ch = f"0x{i.change_host_idx:02X}" if i.change_host_idx is not None else "n/a"
            print(
                f"  - {i.product} (0x{i.vendor_id:04X}:0x{i.product_id:04X}, {i.transport}): "
                f"channel={i.current_host}/{i.num_hosts} (0x1814={ch})"
            )
    return 0


# ---------------------------------------------------------------------------
# Subcommand: switch (Option A)
# ---------------------------------------------------------------------------
def cmd_switch(args: argparse.Namespace) -> int:
    target_val = ddc_macos.parse_input(args.input)

    if args.channel is not None:
        print(f"[{_ts()}] Switching Logitech devices to channel {args.channel}...")
        outcomes = logi_hidpp.switch_devices(
            args.channel,
            name_filter=args.device,
            dry_run=args.dry_run,
        )
        if not outcomes:
            print("  (no matching Logitech HID++ devices connected)")
        for prod, msg in outcomes:
            print(f"  - {prod}: {msg}")

    if args.dry_run:
        print(f"[{_ts()}] [dry-run] Would switch {args.display} to {ddc_macos.format_input(target_val)}")
    else:
        used = ddc_macos.set_input(target_val, backend=args.backend, display_name=args.display)
        print(f"[{_ts()}] Switched {args.display} to {ddc_macos.format_input(target_val)} [via {used}]")
    return 0


# ---------------------------------------------------------------------------
# Subcommand: watch (Option B — Bluetooth Auto-Follow)
# ---------------------------------------------------------------------------
def cmd_watch(args: argparse.Namespace) -> int:
    target_val = ddc_macos.parse_input(args.input)
    watch_names: List[str] = args.device or ["MX Keys"]
    watch_lower = [w.lower() for w in watch_names]
    debounce_s = args.debounce
    last_switch = [0.0]
    armed = [False]
    stop_flag = [False]

    def _matches(prod: str, vid: int) -> bool:
        if vid != logi_hidpp.LOGITECH_VID:
            return False
        p = prod.lower()
        return any(w in p for w in watch_lower)

    def _trigger_monitor(reason: str) -> None:
        now = time.monotonic()
        if now - last_switch[0] < debounce_s:
            return
        last_switch[0] = now
        if args.dry_run:
            print(
                f"[{_ts()}] [dry-run] {reason} -> would switch {args.display} to {ddc_macos.format_input(target_val)}",
                flush=True,
            )
            return
        try:
            used, changed = _set_ddc_with_retry(
                target_val,
                backend=args.backend,
                display_name=args.display,
                wake=False,
            )
            if changed:
                print(
                    f"[{_ts()}] {reason} -> switched {args.display} to {ddc_macos.format_input(target_val)} [via {used}]",
                    flush=True,
                )
            else:
                print(
                    f"[{_ts()}] {reason} -> skipped {args.display} (already on {ddc_macos.format_input(target_val)}) [via {used}]",
                    flush=True,
                )
        except Exception as exc:
            print(f"[{_ts()}] {reason} -> DDC switch error: {exc}", file=sys.stderr, flush=True)

    def _drain_iterator(iterator: int, event_type: str) -> None:
        seen_this_batch: Set[str] = set()
        while True:
            svc = iokit.IOIteratorNext(iterator)
            if not svc:
                break
            try:
                vid = _reg_int(svc, "VendorID")
                pid = _reg_int(svc, "ProductID")
                prod = _reg_str(svc, "Product")
                if _matches(prod, vid):
                    label = f"{prod} (0x{vid:04X}:0x{pid:04X})"
                    if not armed[0]:
                        print(f"[{_ts()}] Already connected at startup: {label}", flush=True)
                    elif event_type == "connected" and label not in seen_this_batch:
                        seen_this_batch.add(label)
                        _trigger_monitor(f"Bluetooth connect: {label}")
                    elif event_type == "disconnected" and args.verbose:
                        print(f"[{_ts()}] Disconnected: {label}", flush=True)
            finally:
                iokit.IOObjectRelease(svc)

    port = iokit.IONotificationPortCreate(kIOMainPortDefault)
    if not port:
        print("Error: IONotificationPortCreate failed", file=sys.stderr)
        return 1

    runloop = cf.CFRunLoopGetCurrent()
    rl_source = iokit.IONotificationPortGetRunLoopSource(port)
    cf.CFRunLoopAddSource(runloop, rl_source, kCFRunLoopDefaultMode)

    cb_match = IOServiceMatchingCallback(lambda _ref, it: _drain_iterator(it, "connected"))
    cb_term = IOServiceMatchingCallback(lambda _ref, it: _drain_iterator(it, "disconnected"))

    it_match = c_uint32(0)
    it_term = c_uint32(0)

    kr1 = iokit.IOServiceAddMatchingNotification(
        port,
        b"IOServiceFirstMatch",
        iokit.IOServiceMatching(b"IOHIDUserDevice"),
        cb_match,
        None,
        ctypes.byref(it_match),
    )
    kr2 = iokit.IOServiceAddMatchingNotification(
        port,
        b"IOServiceTerminate",
        iokit.IOServiceMatching(b"IOHIDUserDevice"),
        cb_term,
        None,
        ctypes.byref(it_term),
    )
    if kr1 != 0 or kr2 != 0:
        print(f"Error: IOServiceAddMatchingNotification failed (0x{kr1:X}, 0x{kr2:X})", file=sys.stderr)
        return 1

    print(
        f"[{_ts()}] Watching for Bluetooth connect of {watch_names} -> "
        f"switch {args.display} to {ddc_macos.format_input(target_val)} "
        f"(backend={args.backend})",
        flush=True,
    )

    _drain_iterator(it_match.value, "connected")
    _drain_iterator(it_term.value, "disconnected")
    armed[0] = True
    print(f"[{_ts()}] Armed and waiting for Easy-Switch connect events... (Ctrl+C to stop)", flush=True)

    def _on_sig(_signum, _frame):
        stop_flag[0] = True
        cf.CFRunLoopStop(runloop)

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    deadline = time.monotonic() + args.duration if args.duration else None
    try:
        while not stop_flag[0]:
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                cf.CFRunLoopRunInMode(kCFRunLoopDefaultMode, min(0.5, rem), True)
            else:
                cf.CFRunLoopRunInMode(kCFRunLoopDefaultMode, 1.0, True)
    finally:
        if it_match.value:
            iokit.IOObjectRelease(it_match.value)
        if it_term.value:
            iokit.IOObjectRelease(it_term.value)
        iokit.IONotificationPortDestroy(port)

    return 0


# ---------------------------------------------------------------------------
# Subcommand: server (iPad mini Virtual Macro Pad + SSE Hub)
# ---------------------------------------------------------------------------
IPAD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>Desk KVM</title>
<style>
  :root {
    --bg: #0b0e14;
    --card: #151b26;
    --card-border: #253045;
    --active-bg: #17335e;
    --active-border: #4da3ff;
    --text: #eef3fb;
    --muted: #8b9bb4;
    --ok: #34d399;
    --warn: #fbbf24;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; user-select: none; }
  html, body {
    margin: 0; height: 100%; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", sans-serif;
    display: flex; flex-direction: column; padding: 18px;
  }
  header {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 16px; padding: 0 4px;
  }
  header h1 { margin: 0; font-size: 20px; font-weight: 600; letter-spacing: 0.3px; }
  #conn { font-size: 13px; color: var(--muted); display: flex; align-items: center; gap: 7px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--warn); }
  .dot.ok { background: var(--ok); }
  .grid {
    flex: 1; display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px;
  }
  @media (orientation: portrait) {
    .grid { grid-template-columns: 1fr; }
  }
  button.host {
    background: var(--card); border: 2px solid var(--card-border); border-radius: 22px;
    color: var(--text); display: flex; flex-direction: column; align-items: center;
    justify-content: center; gap: 10px; padding: 24px 16px; cursor: pointer;
    transition: transform 0.08s ease, background 0.15s ease, border-color 0.15s ease;
  }
  button.host:active { transform: scale(0.97); }
  button.host.active {
    background: var(--active-bg); border-color: var(--active-border);
    box-shadow: 0 0 28px rgba(77, 163, 255, 0.22);
  }
  .num {
    width: 44px; height: 44px; border-radius: 50%; background: rgba(255,255,255,0.08);
    display: flex; align-items: center; justify-content: center;
    font-size: 20px; font-weight: 700;
  }
  button.host.active .num { background: var(--active-border); color: #081221; }
  .title { font-size: 26px; font-weight: 700; }
  .sub { font-size: 14px; color: var(--muted); }
  .agent-pill {
    margin-top: 6px; font-size: 12px; padding: 4px 10px; border-radius: 999px;
    background: rgba(255,255,255,0.06); color: var(--muted);
  }
  .agent-pill.online { background: rgba(52,211,153,0.16); color: var(--ok); }
  footer {
    margin-top: 14px; display: flex; justify-content: space-between; align-items: center;
    gap: 12px; font-size: 12px; color: var(--muted); min-height: 22px; padding: 0 4px;
  }
  a.dl {
    color: var(--active-border); text-decoration: none; font-weight: 600;
    padding: 5px 11px; border-radius: 999px; background: rgba(77,163,255,0.12);
    border: 1px solid rgba(77,163,255,0.3); white-space: nowrap;
  }
  a.dl:active { opacity: 0.75; }
</style>
</head>
<body>
  <header>
    <h1>Lenovo L32p-30 · Desk KVM</h1>
    <div id="conn"><span id="dot" class="dot"></span><span id="connText">Connecting…</span></div>
  </header>
  <div class="grid" id="grid"></div>
  <footer>
    <span id="toast"></span>
    <a id="dlLink" class="dl" href="/download/softvidswitch-agent.zip">⬇ Download Mac Agent (.zip)</a>
  </footer>
<script>
const HOSTS = __HOSTS_JSON__;
const TOKEN = new URLSearchParams(location.search).get("token") || "";
const grid = document.getElementById("grid");
const dot = document.getElementById("dot");
const connText = document.getElementById("connText");
const toast = document.getElementById("toast");

let state = { active_channel: 1, agents: {} };

function render() {
  grid.innerHTML = "";
  Object.entries(HOSTS).forEach(([ch, info]) => {
    const chNum = Number(ch);
    const btn = document.createElement("button");
    btn.className = "host" + (state.active_channel === chNum ? " active" : "");
    const online = Boolean(state.agents && state.agents[ch]);
    btn.innerHTML = `
      <div class="num">${ch}</div>
      <div class="title">${info.name}</div>
      <div class="sub">${info.subtitle}</div>
      <div class="agent-pill ${online ? "online" : ""}">${online ? "Agent online" : "Agent offline"}</div>
    `;
    btn.onclick = () => triggerSwitch(chNum, info.name);
    grid.appendChild(btn);
  });
}

async function triggerSwitch(ch, name) {
  toast.textContent = "Switching to " + name + "…";
  const headers = TOKEN ? { "X-KVM-Token": TOKEN } : {};
  try {
    const r = await fetch("/switch/" + ch, { method: "POST", headers });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const data = await r.json();
    state.active_channel = data.channel;
    render();
    toast.textContent = "Switched to " + name + " (" + new Date().toLocaleTimeString() + ")";
  } catch (e) {
    toast.textContent = "Switch failed: " + e.message;
  }
}

function connectSSE() {
  const qs = TOKEN ? "?token=" + encodeURIComponent(TOKEN) : "";
  const es = new EventSource("/events" + qs);
  es.onopen = () => { dot.classList.add("ok"); connText.textContent = "Live"; };
  es.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.active_channel !== undefined) state.active_channel = msg.active_channel;
      if (msg.agents !== undefined) state.agents = msg.agents;
      render();
    } catch (_) {}
  };
  es.onerror = () => {
    dot.classList.remove("ok");
    connText.textContent = "Reconnecting…";
  };
}

render();
connectSSE();
if (TOKEN) {
  document.getElementById("dlLink").href = "/download/softvidswitch-agent.zip?token=" + encodeURIComponent(TOKEN);
}
</script>
</body>
</html>
"""


def _build_agent_zip(server_url: str, hosts: Dict[int, dict], token: str = "") -> bytes:
    """Build an in-memory .zip bundle for client Macs with LaunchAgent installer."""
    src_dir = pathlib.Path(__file__).resolve().parent
    token_plist = (
        f"    <string>--token</string>\n    <string>{token}</string>\n" if token else ""
    )

    menu_lines = "\n".join(
        f'  echo "  {ch}) {info["name"]} ({info["subtitle"]})"'
        for ch, info in sorted(hosts.items())
    )
    case_lines = "\n".join(
        f'  {ch}) INPUT="{info["input"]}"; NAME="{info["name"]}" ;;'
        for ch, info in sorted(hosts.items())
    )

    install_sh = f"""#!/usr/bin/env bash
set -euo pipefail

SERVER_URL="${{SERVER_URL:-{server_url}}}"
INSTALL_DIR="$HOME/.local/share/softvidswitch"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.local.softvidswitch.agent.plist"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "=== SoftKVM Mac Agent Installer ==="
echo "Hub server: $SERVER_URL"
echo ""

CHANNEL="${{1:-}}"
if [[ -z "$CHANNEL" ]]; then
  echo "Which computer is this?"
{menu_lines}
  read -r -p "Enter channel number [2]: " CHANNEL
  CHANNEL="${{CHANNEL:-2}}"
fi

case "$CHANNEL" in
{case_lines}
  *) echo "Invalid channel: $CHANNEL" >&2; exit 1 ;;
esac

PYTHON_BIN="$(command -v python3)"
echo "Installing files to $INSTALL_DIR ..."
mkdir -p "$INSTALL_DIR" "$PLIST_DIR"
cp "$SCRIPT_DIR/kvm.py" "$SCRIPT_DIR/ddc_macos.py" "$SCRIPT_DIR/logi_hidpp.py" "$INSTALL_DIR/"
chmod +x "$INSTALL_DIR/kvm.py" "$INSTALL_DIR/ddc_macos.py" "$INSTALL_DIR/logi_hidpp.py"

cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.softvidswitch.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON_BIN</string>
    <string>$INSTALL_DIR/kvm.py</string>
    <string>agent</string>
    <string>--server</string>
    <string>$SERVER_URL</string>
    <string>-c</string>
    <string>$CHANNEL</string>
    <string>-i</string>
    <string>$INPUT</string>
    <string>--name</string>
    <string>$NAME</string>
{token_plist}  </array>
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

echo "Loading LaunchAgent ($PLIST_PATH)..."
launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"

echo ""
echo "Installed & started! Logs: /tmp/softvidswitch-agent.log"
echo "Quick status check:"
"$PYTHON_BIN" "$INSTALL_DIR/kvm.py" status || true
echo ""
echo "Note: If macOS prompts for 'Input Monitoring' permission for Python/Terminal,"
echo "enable it in System Settings -> Privacy & Security -> Input Monitoring so"
echo "MX Keys / MX Master channel switching works."
"""

    uninstall_sh = """#!/usr/bin/env bash
set -euo pipefail
PLIST_PATH="$HOME/Library/LaunchAgents/com.local.softvidswitch.agent.plist"
INSTALL_DIR="$HOME/.local/share/softvidswitch"

launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
rm -f "$PLIST_PATH"
rm -rf "$INSTALL_DIR"
echo "SoftVidSwitch agent stopped and removed."
"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        def _add_file(arcname: str, data: bytes, mode: int = 0o755) -> None:
            zi = zipfile.ZipInfo(f"softvidswitch-agent/{arcname}")
            zi.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(zi, data)

        for fname in ("kvm.py", "ddc_macos.py", "logi_hidpp.py"):
            _add_file(fname, (src_dir / fname).read_bytes(), 0o755)
        _add_file("install-agent.sh", install_sh.encode("utf-8"), 0o755)
        _add_file("uninstall-agent.sh", uninstall_sh.encode("utf-8"), 0o755)

    return buf.getvalue()


class KVMHubState:
    def __init__(self, hosts: Dict[int, dict], token: str = ""):
        self.hosts = hosts
        self.token = token
        self.lock = threading.Lock()
        self.active_channel = 1
        self.seq = 0
        self.subscribers: Set[queue.Queue] = set()
        self.agents: Dict[str, str] = {}  # str(channel) -> agent name

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "type": "state",
                "active_channel": self.active_channel,
                "seq": self.seq,
                "agents": dict(self.agents),
            }

    def subscribe(self, agent_channel: Optional[int], agent_name: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=32)
        with self.lock:
            self.subscribers.add(q)
            if agent_channel is not None:
                self.agents[str(agent_channel)] = agent_name
        self.broadcast(self.snapshot())
        return q

    def unsubscribe(self, q: queue.Queue, agent_channel: Optional[int]) -> None:
        with self.lock:
            self.subscribers.discard(q)
            if agent_channel is not None:
                self.agents.pop(str(agent_channel), None)
        self.broadcast(self.snapshot())

    def broadcast(self, payload: dict) -> None:
        data = json.dumps(payload)
        with self.lock:
            subs = list(self.subscribers)
        for q in subs:
            try:
                q.put_nowait(data)
            except queue.Full:
                pass

    def trigger_switch(self, channel: int, hub_ddc: bool = False) -> dict:
        with self.lock:
            self.active_channel = channel
            self.seq += 1
            host_info = self.hosts[channel]
            payload = {
                "type": "switch",
                "channel": channel,
                "active_channel": channel,
                "input": host_info["input"],
                "name": host_info["name"],
                "hub_ddc": hub_ddc,
                "seq": self.seq,
                "agents": dict(self.agents),
            }
        self.broadcast(payload)
        return payload


class FastHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def server_bind(self):
        # Skip slow reverse-DNS socket.getfqdn() lookup on macOS
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        self.server_name, self.server_port = self.socket.getsockname()[:2]


def cmd_server(args: argparse.Namespace) -> int:
    hosts = load_hosts_config(args.config)
    hub = KVMHubState(hosts=hosts, token=args.token or "")
    html_bytes = IPAD_HTML.replace("__HOSTS_JSON__", json.dumps(hosts)).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):
            if args.verbose:
                print(f"[{_ts()}] HTTP {self.address_string()} - {fmt % a}", flush=True)

        def _check_token(self, parsed) -> bool:
            if not hub.token:
                return True
            hdr = self.headers.get("X-KVM-Token", "")
            qs = urllib.parse.parse_qs(parsed.query).get("token", [""])[0]
            return hdr == hub.token or qs == hub.token

        def _send_json(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return

            if not self._check_token(parsed):
                self._send_json(401, {"error": "unauthorized"})
                return

            if parsed.path == "/status":
                self._send_json(200, hub.snapshot())
                return

            if parsed.path == "/download/softvidswitch-agent.zip":
                host_hdr = self.headers.get("Host") or f"{_local_ip()}:{args.port}"
                bundle = _build_agent_zip(f"http://{host_hdr}", hosts=hosts, token=hub.token)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="softvidswitch-agent.zip"')
                self.send_header("Content-Length", str(len(bundle)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(bundle)
                return

            if parsed.path.startswith("/switch/"):
                self._handle_switch(parsed)
                return

            if parsed.path == "/events":
                qs = urllib.parse.parse_qs(parsed.query)
                ch_str = qs.get("channel", [None])[0]
                agent_ch = int(ch_str) if ch_str and ch_str.isdigit() else None
                agent_name = qs.get("name", ["agent"])[0]

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                q = hub.subscribe(agent_ch, agent_name)
                if agent_ch is not None:
                    print(f"[{_ts()}] Agent connected: ch={agent_ch} ({agent_name}) from {self.client_address[0]}", flush=True)
                try:
                    # Immediately send current state
                    self.wfile.write(f"data: {json.dumps(hub.snapshot())}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15.0)
                            self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    hub.unsubscribe(q, agent_ch)
                    if agent_ch is not None:
                        print(f"[{_ts()}] Agent disconnected: ch={agent_ch} ({agent_name})", flush=True)
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if not self._check_token(parsed):
                self._send_json(401, {"error": "unauthorized"})
                return
            if parsed.path.startswith("/switch/"):
                self._handle_switch(parsed)
                return
            self._send_json(404, {"error": "not found"})

        def _handle_switch(self, parsed):
            seg = parsed.path.rsplit("/", 1)[-1]
            if not seg.isdigit() or int(seg) not in hub.hosts:
                self._send_json(400, {"error": "channel must be 1, 2, or 3"})
                return
            ch = int(seg)
            qs = urllib.parse.parse_qs(parsed.query)
            ddc_done = qs.get("ddc_done", ["0"])[0] == "1"
            will_hub_ddc = bool(args.local_ddc and not args.dry_run)
            payload = hub.trigger_switch(ch, hub_ddc=will_hub_ddc)
            print(f"[{_ts()}] Switch requested -> Ch {ch} ({payload['name']} / {payload['input']})", flush=True)

            # Optionally fire local DDC/CI from the hub Mac directly
            if will_hub_ddc:
                if ddc_done:
                    print(f"[{_ts()}] Local DDC skipped (already handled by agent)", flush=True)
                else:
                    def _do_ddc():
                        try:
                            val = ddc_macos.parse_input(payload["input"])
                            used, changed = _set_ddc_with_retry(
                                val, backend=args.backend, display_name=args.display, wake=False
                            )
                            if changed:
                                print(f"[{_ts()}] Local DDC switched {args.display} -> {payload['input']} [via {used}]", flush=True)
                            else:
                                print(f"[{_ts()}] Local DDC skipped {args.display} (already on {payload['input']}) [via {used}]", flush=True)
                        except Exception as exc:
                            print(f"[{_ts()}] Local DDC error: {exc}", file=sys.stderr, flush=True)
                    threading.Thread(target=_do_ddc, daemon=True).start()

            self._send_json(200, payload)

    httpd = FastHTTPServer((args.bind, args.port), Handler)
    ip = _local_ip()
    print(f"[{_ts()}] SoftVidSwitch server listening on http://{ip}:{args.port}/", flush=True)
    print(f"[{_ts()}] Open http://{ip}:{args.port}/ on your iPad mini (or POST /switch/1|2|3)", flush=True)
    if args.token:
        print(f"[{_ts()}] Auth token enabled: append ?token={args.token} on iPad URL", flush=True)

    def _stop(_sig, _frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


# ---------------------------------------------------------------------------
# Subcommand: agent (Outbound SSE client for each Mac)
# ---------------------------------------------------------------------------
def cmd_agent(args: argparse.Namespace) -> int:
    my_ch = args.channel
    my_input_val = ddc_macos.parse_input(args.input)
    my_name = args.name or DEFAULT_HOSTS.get(my_ch, {}).get("name", f"Mac-{my_ch}")
    base = args.server.rstrip("/")
    qs = urllib.parse.urlencode(
        {"channel": my_ch, "name": my_name, **({"token": args.token} if args.token else {})}
    )
    url = f"{base}/events?{qs}"

    stop = threading.Event()
    last_hub_switch_to_us = [0.0]
    last_local_kb_trigger = [0.0]

    def _on_sig(_sig, _frame):
        stop.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    # Background thread: watch for physical MX Keys Easy-Switch connect -> POST /switch/<my_ch>
    def _kb_watch_thread():
        watch_names = [w.lower() for w in (args.kb_device or ["MX Keys"])]
        armed = [False]
        last_post = [0.0]

        def _post_switch(label: str):
            now = time.monotonic()
            if now - last_hub_switch_to_us[0] < 5.0 or now - last_post[0] < 3.0:
                return
            last_post[0] = now
            last_local_kb_trigger[0] = now
            print(f"[{_ts()}] Keyboard arrived ({label}) -> waking display & triggering hub switch to ch {my_ch}", flush=True)
            if args.dry_run:
                return
            # 1. Immediately wake display (crucial if Mac was locked/asleep) and pull monitor locally
            local_ddc_ok = False
            try:
                used, changed = _set_ddc_with_retry(
                    my_input_val, backend=args.backend, display_name=args.display, wake=True
                )
                local_ddc_ok = True
                if changed:
                    print(f"[{_ts()}] Local wake+DDC switched {args.display} -> {args.input} [via {used}]", flush=True)
                else:
                    print(f"[{_ts()}] Local wake+DDC skipped {args.display} (already on {args.input}) [via {used}]", flush=True)
            except Exception as exc:
                print(f"[{_ts()}] Local wake+DDC warning: {exc}", file=sys.stderr, flush=True)
            # 2. Notify hub with retries (handles Wi-Fi still waking from clamshell sleep)
            last_local_kb_trigger[0] = time.monotonic()
            headers = {"X-KVM-Token": args.token} if args.token else {}
            switch_url = f"{base}/switch/{my_ch}" + ("?ddc_done=1" if local_ddc_ok else "")
            for attempt in range(5):
                try:
                    req = urllib.request.Request(switch_url, method="POST", headers=headers)
                    with urllib.request.urlopen(req, timeout=5) as r:
                        r.read()
                    return
                except Exception as exc:
                    if attempt < 4:
                        time.sleep(0.8)
                    else:
                        print(f"[{_ts()}] Hub trigger error after retries: {exc}", file=sys.stderr, flush=True)

        def _drain(iterator: int):
            seen: Set[str] = set()
            while True:
                svc = iokit.IOIteratorNext(iterator)
                if not svc:
                    break
                try:
                    vid = _reg_int(svc, "VendorID")
                    prod = _reg_str(svc, "Product")
                    if vid == logi_hidpp.LOGITECH_VID and any(w in prod.lower() for w in watch_names):
                        if armed[0] and prod not in seen:
                            seen.add(prod)
                            _post_switch(prod)
                finally:
                    iokit.IOObjectRelease(svc)

        port = iokit.IONotificationPortCreate(kIOMainPortDefault)
        if not port:
            return
        rl = cf.CFRunLoopGetCurrent()
        cf.CFRunLoopAddSource(rl, iokit.IONotificationPortGetRunLoopSource(port), kCFRunLoopDefaultMode)
        cb = IOServiceMatchingCallback(lambda _ref, it: _drain(it))
        it_match = c_uint32(0)
        kr = iokit.IOServiceAddMatchingNotification(
            port,
            b"IOServiceFirstMatch",
            iokit.IOServiceMatching(b"IOHIDUserDevice"),
            cb,
            None,
            ctypes.byref(it_match),
        )
        if kr != 0:
            iokit.IONotificationPortDestroy(port)
            return
        _drain(it_match.value)
        armed[0] = True
        print(f"[{_ts()}] Keyboard Easy-Switch trigger armed for {args.kb_device or ['MX Keys']}.", flush=True)
        try:
            while not stop.is_set():
                cf.CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.5, True)
        finally:
            if it_match.value:
                iokit.IOObjectRelease(it_match.value)
            iokit.IONotificationPortDestroy(port)

    if not args.no_kb_trigger:
        threading.Thread(target=_kb_watch_thread, daemon=True).start()

    print(
        f"[{_ts()}] Agent '{my_name}' (ch={my_ch}, input={args.input}) connecting to {base}/events ...",
        flush=True,
    )

    last_seq = -1
    while not stop.is_set():
        try:
            req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                print(f"[{_ts()}] Connected to hub.", flush=True)
                for raw_line in resp:
                    if stop.is_set():
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        msg = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    if msg.get("type") != "switch":
                        continue
                    seq = msg.get("seq", 0)
                    if seq == last_seq:
                        continue
                    last_seq = seq
                    target_ch = int(msg["channel"])
                    target_in = msg["input"]

                    if target_ch != my_ch:
                        # If MX Keys / MX Master are currently on this Mac, push them to target_ch
                        try:
                            outcomes = logi_hidpp.switch_devices(target_ch, dry_run=args.dry_run)
                            for prod, res in outcomes:
                                print(f"[{_ts()}] Push {prod} -> ch {target_ch}: {res}", flush=True)
                        except Exception as exc:
                            print(f"[{_ts()}] HID++ push error: {exc}", file=sys.stderr, flush=True)
                        # Optionally also send DDC from outgoing Mac as backup
                        if args.ddc_on_leave:
                            if args.dry_run:
                                print(f"[{_ts()}] [dry-run] Would switch monitor -> {target_in}", flush=True)
                            else:
                                try:
                                    used = ddc_macos.set_input(
                                        ddc_macos.parse_input(target_in),
                                        backend=args.backend,
                                        display_name=args.display,
                                    )
                                    print(f"[{_ts()}] Switched monitor -> {target_in} [via {used}]", flush=True)
                                except Exception as exc:
                                    print(f"[{_ts()}] DDC error: {exc}", file=sys.stderr, flush=True)
                    else:
                        # This Mac is the destination — wake display (if locked/asleep) & pull monitor!
                        now = time.monotonic()
                        last_hub_switch_to_us[0] = now
                        if now - last_local_kb_trigger[0] < 5.0:
                            print(
                                f"[{_ts()}] Destination is us (ch {my_ch}) -> already handled by local keyboard trigger",
                                flush=True,
                            )
                        elif args.dry_run:
                            print(
                                f"[{_ts()}] [dry-run] Destination is us (ch {my_ch}) -> would wake & switch monitor to {args.input}",
                                flush=True,
                            )
                        elif msg.get("hub_ddc"):
                            _wake_display()
                            print(
                                f"[{_ts()}] Destination is us (ch {my_ch}) -> woke display (hub handling DDC -> {args.input})",
                                flush=True,
                            )
                        else:
                            try:
                                used, changed = _set_ddc_with_retry(
                                    my_input_val,
                                    backend=args.backend,
                                    display_name=args.display,
                                    wake=True,
                                )
                                if changed:
                                    print(
                                        f"[{_ts()}] Destination is us (ch {my_ch}) -> switched monitor to {args.input} [via {used}]",
                                        flush=True,
                                    )
                                else:
                                    print(
                                        f"[{_ts()}] Destination is us (ch {my_ch}) -> skipped monitor (already on {args.input}) [via {used}]",
                                        flush=True,
                                    )
                            except Exception as exc:
                                print(f"[{_ts()}] DDC error: {exc}", file=sys.stderr, flush=True)
        except Exception as exc:
            if not stop.is_set():
                print(f"[{_ts()}] Disconnected ({exc}); reconnecting in 2s...", flush=True)
                stop.wait(2.0)

    return 0


# ---------------------------------------------------------------------------
# CLI Parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Lenovo L32p-30 + Logitech MX Easy-Switch KVM tool (pure Python)")
    p.add_argument("--display", default=ddc_macos.DEFAULT_DISPLAY_NAME, help="BetterDisplay name (default: L32p-30)")
    p.add_argument(
        "--backend",
        choices=["auto", "betterdisplay", "native"],
        default="auto",
        help="DDC/CI backend (default: auto; falls back to native Apple Silicon IOAVService)",
    )

    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show current monitor input and connected Logitech HID++ devices")

    p_sw = sub.add_parser("switch", help="Option A: Switch Logitech devices + monitor input together")
    p_sw.add_argument("input", help="Target monitor input: dp, hdmi, usbc (or VCP 0x60 integer)")
    p_sw.add_argument("-c", "--channel", type=int, choices=[1, 2, 3], help="Logitech Easy-Switch channel (1, 2, or 3)")
    p_sw.add_argument("--device", help="Optional substring filter for Logitech device (e.g. 'MX Master')")
    p_sw.add_argument("--dry-run", action="store_true", help="Print actions without switching")

    p_w = sub.add_parser("watch", help="Option B: Auto-follow monitor when MX Keys/Master connects via Bluetooth")
    p_w.add_argument("-i", "--input", required=True, help="This Mac's monitor input: dp, hdmi, or usbc")
    p_w.add_argument(
        "-d",
        "--device",
        action="append",
        help="Logitech device name substring to watch (repeatable; default: 'MX Keys')",
    )
    p_w.add_argument("--debounce", type=float, default=2.0, help="Seconds between triggers (default: 2.0)")
    p_w.add_argument("--duration", type=float, help="Run for N seconds then exit (useful for testing)")
    p_w.add_argument("--dry-run", action="store_true", help="Log connect events without switching monitor")
    p_w.add_argument("-v", "--verbose", action="store_true", help="Also log Bluetooth disconnects")

    p_srv = sub.add_parser("server", help="Run LAN KVM hub + iPad mini touch console (on primary Mac)")
    p_srv.add_argument("--bind", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    p_srv.add_argument("--port", type=int, default=8766, help="Port (default: 8766)")
    p_srv.add_argument("--config", help="Optional path to hosts.json (default: ./hosts.json if present)")
    p_srv.add_argument("--token", default="", help="Optional shared secret token")
    p_srv.add_argument("--local-ddc", action="store_true", help="Also fire DDC/CI directly from this host on switch")
    p_srv.add_argument("--dry-run", action="store_true", help="Do not fire local DDC/CI")
    p_srv.add_argument("-v", "--verbose", action="store_true", help="Log all HTTP requests")

    p_ag = sub.add_parser("agent", help="Connect to KVM hub via outbound SSE (run on each Mac)")
    p_ag.add_argument("--server", required=True, help="Hub URL, e.g. http://192.168.1.50:8765")
    p_ag.add_argument("-c", "--channel", type=int, required=True, choices=[1, 2, 3], help="This Mac's Easy-Switch channel")
    p_ag.add_argument("-i", "--input", required=True, help="This Mac's monitor input: dp, usbc, or hdmi")
    p_ag.add_argument("--name", help="Display label for this Mac in the iPad UI")
    p_ag.add_argument("--token", default="", help="Shared secret token (if enabled on server)")
    p_ag.add_argument("--ddc-on-leave", action="store_true", help="Also send DDC switch when leaving this Mac")
    p_ag.add_argument("--no-kb-trigger", action="store_true", help="Disable physical MX Keys Easy-Switch hub trigger")
    p_ag.add_argument("--kb-device", action="append", help="Keyboard name substring for Easy-Switch trigger (default: 'MX Keys')")
    p_ag.add_argument("--dry-run", action="store_true", help="Log actions without switching devices or monitor")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "switch":
        return cmd_switch(args)
    if args.cmd == "watch":
        return cmd_watch(args)
    if args.cmd == "server":
        return cmd_server(args)
    if args.cmd == "agent":
        return cmd_agent(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
