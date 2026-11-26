#!/usr/bin/env python3
"""Pure-Python macOS IOKit HID++ 2.0 client for Logitech Easy-Switch devices.

Uses only Python's standard library (ctypes -> IOKit / CoreFoundation).
No pip packages, no C compiler, no third-party binaries required.

Supports:
  - Discovering connected Logitech HID++ 2.0 devices (BLE & Logi Bolt/Unifying)
  - Querying feature 0x1814 (ChangeHost): number of hosts & active channel
  - Switching Easy-Switch channel (1, 2, or 3) on MX Keys / MX Master devices
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import json
import os
import pathlib
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Callable, Iterator, List, Optional

# ---------------------------------------------------------------------------
# CoreFoundation & IOKit ctypes bindings
# ---------------------------------------------------------------------------
cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")

c_void_p = ctypes.c_void_p
c_char_p = ctypes.c_char_p
c_uint8 = ctypes.c_uint8
c_uint32 = ctypes.c_uint32
c_int32 = ctypes.c_int32
c_int64 = ctypes.c_int64
c_ssize_t = ctypes.c_ssize_t
c_double = ctypes.c_double
c_bool = ctypes.c_bool

kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt32Type = 3
kCFNumberSInt64Type = 4
kIOHIDOptionsTypeNone = 0x00
kIOHIDManagerOptionIndependentDevices = 0x02
kIOHIDReportTypeOutput = 1

LOGITECH_VID = 0x046D
HIDPP_LONG_REPORT_ID = 0x11
HIDPP_LONG_REPORT_LEN = 20
HIDPP_SHORT_REPORT_ID = 0x10
HIDPP_SHORT_REPORT_LEN = 7
FEATURE_CHANGE_HOST = 0x1814
SW_ID = 0x0A  # Arbitrary software ID (1..15) to match our own responses

# CoreFoundation prototypes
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

cf.CFNumberCreate.argtypes = [c_void_p, c_ssize_t, c_void_p]
cf.CFNumberCreate.restype = c_void_p

cf.CFNumberGetValue.argtypes = [c_void_p, c_ssize_t, c_void_p]
cf.CFNumberGetValue.restype = c_bool

cf.CFDictionaryCreateMutable.argtypes = [c_void_p, c_ssize_t, c_void_p, c_void_p]
cf.CFDictionaryCreateMutable.restype = c_void_p

cf.CFDictionarySetValue.argtypes = [c_void_p, c_void_p, c_void_p]
cf.CFDictionarySetValue.restype = None

cf.CFSetGetCount.argtypes = [c_void_p]
cf.CFSetGetCount.restype = c_ssize_t

cf.CFSetGetValues.argtypes = [c_void_p, ctypes.POINTER(c_void_p)]
cf.CFSetGetValues.restype = None

cf.CFRunLoopGetCurrent.argtypes = []
cf.CFRunLoopGetCurrent.restype = c_void_p

cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, c_bool]
cf.CFRunLoopRunInMode.restype = c_int32

cf.CFRunLoopStop.argtypes = [c_void_p]
cf.CFRunLoopStop.restype = None

kCFTypeDictionaryKeyCallBacks = c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
kCFTypeDictionaryValueCallBacks = c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")

# IOKit HID prototypes
iokit.IOHIDManagerCreate.argtypes = [c_void_p, c_uint32]
iokit.IOHIDManagerCreate.restype = c_void_p

iokit.IOHIDManagerSetDeviceMatching.argtypes = [c_void_p, c_void_p]
iokit.IOHIDManagerSetDeviceMatching.restype = None

iokit.IOHIDManagerOpen.argtypes = [c_void_p, c_uint32]
iokit.IOHIDManagerOpen.restype = c_int32

iokit.IOHIDManagerClose.argtypes = [c_void_p, c_uint32]
iokit.IOHIDManagerClose.restype = c_int32

iokit.IOHIDManagerCopyDevices.argtypes = [c_void_p]
iokit.IOHIDManagerCopyDevices.restype = c_void_p

iokit.IOHIDDeviceOpen.argtypes = [c_void_p, c_uint32]
iokit.IOHIDDeviceOpen.restype = c_int32

iokit.IOHIDDeviceClose.argtypes = [c_void_p, c_uint32]
iokit.IOHIDDeviceClose.restype = c_int32

iokit.IOHIDDeviceGetProperty.argtypes = [c_void_p, c_void_p]
iokit.IOHIDDeviceGetProperty.restype = c_void_p

iokit.IOHIDDeviceConformsTo.argtypes = [c_void_p, c_uint32, c_uint32]
iokit.IOHIDDeviceConformsTo.restype = c_bool

iokit.IOHIDDeviceSetReport.argtypes = [
    c_void_p,
    c_uint32,
    c_ssize_t,
    ctypes.POINTER(c_uint8),
    c_ssize_t,
]
iokit.IOHIDDeviceSetReport.restype = c_int32

IOHIDReportCallback = ctypes.CFUNCTYPE(
    None,
    c_void_p,               # context
    c_int32,                # result
    c_void_p,               # sender
    c_uint32,               # report type
    c_uint32,               # report ID
    ctypes.POINTER(c_uint8),# report bytes
    c_ssize_t,              # report length
)

iokit.IOHIDDeviceRegisterInputReportCallback.argtypes = [
    c_void_p,
    ctypes.POINTER(c_uint8),
    c_ssize_t,
    IOHIDReportCallback,
    c_void_p,
]
iokit.IOHIDDeviceRegisterInputReportCallback.restype = None

iokit.IOHIDDeviceScheduleWithRunLoop.argtypes = [c_void_p, c_void_p, c_void_p]
iokit.IOHIDDeviceScheduleWithRunLoop.restype = None

iokit.IOHIDDeviceUnscheduleFromRunLoop.argtypes = [c_void_p, c_void_p, c_void_p]
iokit.IOHIDDeviceUnscheduleFromRunLoop.restype = None


# ---------------------------------------------------------------------------
# CF helpers
# ---------------------------------------------------------------------------
def _cfstr(s: str) -> c_void_p:
    return cf.CFStringCreateWithCString(None, s.encode("utf-8"), kCFStringEncodingUTF8)


def _cfint(val: int) -> c_void_p:
    v = c_int32(val)
    return cf.CFNumberCreate(None, kCFNumberSInt32Type, ctypes.byref(v))


def _get_str_prop(dev: c_void_p, key: str) -> str:
    k = _cfstr(key)
    try:
        ref = iokit.IOHIDDeviceGetProperty(dev, k)
        if not ref or cf.CFGetTypeID(ref) != cf.CFStringGetTypeID():
            return ""
        buf = ctypes.create_string_buffer(256)
        if cf.CFStringGetCString(ref, buf, len(buf), kCFStringEncodingUTF8):
            return buf.value.decode("utf-8", errors="replace")
        return ""
    finally:
        cf.CFRelease(k)


def _get_int_prop(dev: c_void_p, key: str) -> int:
    k = _cfstr(key)
    try:
        ref = iokit.IOHIDDeviceGetProperty(dev, k)
        if not ref or cf.CFGetTypeID(ref) != cf.CFNumberGetTypeID():
            return 0
        out = c_int64(0)
        if cf.CFNumberGetValue(ref, kCFNumberSInt64Type, ctypes.byref(out)):
            return int(out.value)
        return 0
    finally:
        cf.CFRelease(k)


# ---------------------------------------------------------------------------
# HID++ 2.0 device wrapper
# ---------------------------------------------------------------------------
@dataclass
class LogiDeviceInfo:
    product: str
    vendor_id: int
    product_id: int
    transport: str
    serial: str
    device_index: int
    change_host_idx: Optional[int] = None
    num_hosts: Optional[int] = None
    current_host: Optional[int] = None  # 1-based for display
    error: Optional[str] = None


class HIDPPDevice:
    def __init__(self, dev_ref: c_void_p):
        self.dev = dev_ref
        self.product = _get_str_prop(dev_ref, "Product")
        self.vendor_id = _get_int_prop(dev_ref, "VendorID")
        self.product_id = _get_int_prop(dev_ref, "ProductID")
        self.transport = _get_str_prop(dev_ref, "Transport")
        self.serial = _get_str_prop(dev_ref, "SerialNumber")
        self.max_out = _get_int_prop(dev_ref, "MaxOutputReportSize")
        self.max_in = _get_int_prop(dev_ref, "MaxInputReportSize")
        # Direct BLE uses device index 0xFF
        self.device_index = 0xFF

    def supports_hidpp_ble(self) -> bool:
        return bool(
            iokit.IOHIDDeviceConformsTo(self.dev, 0xFF43, 0x0202)
            or iokit.IOHIDDeviceConformsTo(self.dev, 0xFF00, 0x0001)
            or iokit.IOHIDDeviceConformsTo(self.dev, 0xFF00, 0x0002)
        )

    def send_and_recv(
        self,
        feature_idx: int,
        func_id: int,
        params: bytes = b"",
        expect_reply: bool = True,
        timeout: float = 1.0,
    ) -> Optional[bytes]:
        kr = iokit.IOHIDDeviceOpen(self.dev, kIOHIDOptionsTypeNone)
        if kr != 0:
            code = kr & 0xFFFFFFFF
            if code == 0xE00002C5:
                hint = "Exclusive access is held by another app (e.g., Karabiner-Elements or Logi Options+)."
            elif code == 0xE00002E2:
                hint = "Grant Input Monitoring permission to your terminal/Python in System Settings -> Privacy & Security."
            else:
                hint = "Check Bluetooth connection and macOS Input Monitoring permissions."
            raise PermissionError(f"IOHIDDeviceOpen failed (0x{code:08X}) for {self.product}. {hint}")

        mode = _cfstr("SoftVidSwitchHIDPP")
        runloop = cf.CFRunLoopGetCurrent()
        received: List[bytes] = []
        in_buf = (c_uint8 * 64)()

        def _on_report(_ctx, _res, _sender, _rtype, report_id, report_ptr, report_len):
            data = bytes(report_ptr[:report_len])
            # macOS BLE IOHIDDevice may omit or include report_id in data[0]
            if report_id == HIDPP_LONG_REPORT_ID:
                pkt = data if (data and data[0] == HIDPP_LONG_REPORT_ID) else (bytes([report_id]) + data)
                # Match our software ID in byte 3 low nibble, or error packet (0x8F)
                if len(pkt) >= 5 and (
                    (pkt[2] == feature_idx and (pkt[3] & 0x0F) == SW_ID)
                    or (pkt[2] == 0x8F and pkt[3] == feature_idx)
                ):
                    received.append(pkt)
                    cf.CFRunLoopStop(runloop)

        cb = IOHIDReportCallback(_on_report)
        try:
            if expect_reply:
                iokit.IOHIDDeviceRegisterInputReportCallback(
                    self.dev, in_buf, ctypes.sizeof(in_buf), cb, None
                )
                iokit.IOHIDDeviceScheduleWithRunLoop(self.dev, runloop, mode)

            payload = bytearray(HIDPP_LONG_REPORT_LEN)
            payload[0] = HIDPP_LONG_REPORT_ID
            payload[1] = self.device_index
            payload[2] = feature_idx & 0xFF
            payload[3] = ((func_id & 0x0F) << 4) | (SW_ID & 0x0F)
            payload[4 : 4 + len(params)] = params[: HIDPP_LONG_REPORT_LEN - 4]

            out_buf = (c_uint8 * HIDPP_LONG_REPORT_LEN)(*payload)
            kr = iokit.IOHIDDeviceSetReport(
                self.dev,
                kIOHIDReportTypeOutput,
                HIDPP_LONG_REPORT_ID,
                out_buf,
                HIDPP_LONG_REPORT_LEN,
            )
            if kr != 0:
                raise OSError(
                    f"IOHIDDeviceSetReport failed (0x{kr & 0xFFFFFFFF:08X}) for {self.product}"
                )

            if not expect_reply:
                return None

            deadline = time.monotonic() + timeout
            while not received and time.monotonic() < deadline:
                remaining = max(0.05, deadline - time.monotonic())
                cf.CFRunLoopRunInMode(mode, remaining, True)

            return received[0] if received else None
        finally:
            if expect_reply:
                null_cb = IOHIDReportCallback(0)
                iokit.IOHIDDeviceRegisterInputReportCallback(
                    self.dev, in_buf, ctypes.sizeof(in_buf), null_cb, None
                )
                iokit.IOHIDDeviceUnscheduleFromRunLoop(self.dev, runloop, mode)
            cf.CFRelease(mode)
            iokit.IOHIDDeviceClose(self.dev, kIOHIDOptionsTypeNone)

    def get_feature_index(self, feature_id: int) -> Optional[int]:
        params = bytes([(feature_id >> 8) & 0xFF, feature_id & 0xFF])
        resp = self.send_and_recv(0x00, 0x00, params=params, expect_reply=True)
        if not resp or len(resp) < 5 or resp[2] == 0x8F:
            return None
        idx = resp[4]
        return idx if idx != 0 else None

    def get_host_info(self, change_host_idx: int) -> Optional[tuple[int, int]]:
        resp = self.send_and_recv(change_host_idx, 0x00, expect_reply=True)
        if not resp or len(resp) < 6 or resp[2] == 0x8F:
            return None
        num_hosts = resp[4]
        current_host = resp[5] + 1  # Convert 0-based -> 1-based channel
        return (num_hosts, current_host)

    def set_host(self, change_host_idx: int, channel_1based: int) -> None:
        if channel_1based < 1 or channel_1based > 3:
            raise ValueError(f"Channel must be 1, 2, or 3 (got {channel_1based})")
        # ChangeHost.setCurrentHost (function 1) disconnects immediately; do not wait for reply
        self.send_and_recv(
            change_host_idx,
            0x01,
            params=bytes([channel_1based - 1]),
            expect_reply=False,
        )


def _open_logitech_manager():
    mgr = iokit.IOHIDManagerCreate(None, kIOHIDManagerOptionIndependentDevices)
    match = cf.CFDictionaryCreateMutable(
        None, 0, ctypes.byref(kCFTypeDictionaryKeyCallBacks), ctypes.byref(kCFTypeDictionaryValueCallBacks)
    )
    k_vid = _cfstr("VendorID")
    v_vid = _cfint(LOGITECH_VID)
    cf.CFDictionarySetValue(match, k_vid, v_vid)
    iokit.IOHIDManagerSetDeviceMatching(mgr, match)
    cf.CFRelease(k_vid)
    cf.CFRelease(v_vid)
    cf.CFRelease(match)
    kr = iokit.IOHIDManagerOpen(mgr, kIOHIDOptionsTypeNone)
    # 0xE00002C5 (kIOReturnExclusiveAccess) can occur if another app (e.g. Karabiner)
    # seized one matched device; individual devices may still be openable.
    if kr != 0 and (kr & 0xFFFFFFFF) != 0xE00002C5:
        cf.CFRelease(mgr)
        raise OSError(f"IOHIDManagerOpen failed: 0x{kr & 0xFFFFFFFF:08X}")
    return mgr


def enumerate_devices(
    name_filter: Optional[str] = None,
) -> tuple[c_void_p, Optional[c_void_p], List[HIDPPDevice]]:
    mgr = _open_logitech_manager()
    dev_set = iokit.IOHIDManagerCopyDevices(mgr)
    devices: List[HIDPPDevice] = []
    if dev_set:
        count = cf.CFSetGetCount(dev_set)
        if count > 0:
            arr = (c_void_p * count)()
            cf.CFSetGetValues(dev_set, arr)
            seen_serials = set()
            for ptr in arr:
                d = HIDPPDevice(ptr)
                if not d.supports_hidpp_ble():
                    continue
                key = (d.product_id, d.serial or d.product)
                if key in seen_serials:
                    continue
                if name_filter and name_filter.lower() not in d.product.lower():
                    continue
                seen_serials.add(key)
                devices.append(d)
    return mgr, dev_set, devices


def probe_devices(name_filter: Optional[str] = None) -> List[LogiDeviceInfo]:
    mgr, dev_set, devices = enumerate_devices(name_filter=name_filter)
    results: List[LogiDeviceInfo] = []
    try:
        for d in devices:
            info = LogiDeviceInfo(
                product=d.product,
                vendor_id=d.vendor_id,
                product_id=d.product_id,
                transport=d.transport,
                serial=d.serial,
                device_index=d.device_index,
            )
            try:
                ch_idx = d.get_feature_index(FEATURE_CHANGE_HOST)
                info.change_host_idx = ch_idx
                if ch_idx is not None:
                    host_info = d.get_host_info(ch_idx)
                    if host_info:
                        info.num_hosts, info.current_host = host_info
            except Exception as exc:
                info.error = str(exc)
            results.append(info)
    finally:
        if dev_set:
            cf.CFRelease(dev_set)
        iokit.IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone)
        cf.CFRelease(mgr)
    return results


# ---------------------------------------------------------------------------
# Karabiner-Elements temporary yield-and-restore (for BLE 0xE00002C5 locks)
# ---------------------------------------------------------------------------
KARABINER_CFG = pathlib.Path.home() / ".config" / "karabiner" / "karabiner.json"


def _atomic_write_bytes(path: pathlib.Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".karabiner_tmp_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _yield_karabiner_device(vendor_id: int, product_id: int) -> Iterator[bool]:
    """Temporarily set ignore=true for (vendor_id, product_id) in karabiner.json,
    then unconditionally restore the exact original bytes on exit.
    Yields True if a Karabiner entry was temporarily ignored, else False.
    """
    if not KARABINER_CFG.is_file():
        yield False
        return

    orig_bytes = KARABINER_CFG.read_bytes()
    try:
        cfg = json.loads(orig_bytes.decode("utf-8"))
    except Exception:
        yield False
        return

    changed = False
    for prof in cfg.get("profiles", []):
        for dev in prof.get("devices", []):
            ident = dev.get("identifiers", {})
            if (
                ident.get("vendor_id") == vendor_id
                and ident.get("product_id") == product_id
                and dev.get("ignore") is False
            ):
                dev["ignore"] = True
                changed = True

    if not changed:
        yield False
        return

    new_bytes = json.dumps(cfg, indent=4).encode("utf-8")
    _atomic_write_bytes(KARABINER_CFG, new_bytes)
    try:
        yield True
    finally:
        # Always restore the exact original karabiner.json bytes
        _atomic_write_bytes(KARABINER_CFG, orig_bytes)


def _retry_while_seized(fn: Callable[[], object], timeout: float = 1.5):
    """Retry an HID++ operation while Karabiner finishes releasing the seize lock."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fn()
        except PermissionError as exc:
            if "0xE00002C5" in str(exc) and time.monotonic() < deadline:
                time.sleep(0.1)
                continue
            raise


def switch_devices(
    channel: int,
    name_filter: Optional[str] = None,
    dry_run: bool = False,
) -> List[tuple[str, str]]:
    """Switch all matching Logitech Easy-Switch devices to 1-based `channel`."""
    mgr, dev_set, devices = enumerate_devices(name_filter=name_filter)
    outcomes: List[tuple[str, str]] = []
    try:
        # Switch mouse(s) first, keyboard last so you keep control if anything fails
        devices.sort(key=lambda d: 1 if "key" in d.product.lower() else 0)
        for d in devices:
            def _do_switch(dev: HIDPPDevice) -> str:
                ch_idx = dev.get_feature_index(FEATURE_CHANGE_HOST)
                if ch_idx is None:
                    return "skipped (no ChangeHost 0x1814 feature)"
                if dry_run:
                    host_info = dev.get_host_info(ch_idx)
                    cur = host_info[1] if host_info else "?"
                    return f"[dry-run] would switch channel {cur} -> {channel} (0x1814 idx=0x{ch_idx:02X})"
                dev.set_host(ch_idx, channel)
                return f"switched -> channel {channel}"

            try:
                msg = _do_switch(d)
                outcomes.append((d.product, msg))
            except PermissionError as exc:
                if "0xE00002C5" in str(exc):
                    try:
                        with _yield_karabiner_device(d.vendor_id, d.product_id) as yielded:
                            if not yielded:
                                outcomes.append((d.product, f"error: {exc}"))
                                continue
                            msg = _retry_while_seized(lambda: _do_switch(d))
                            outcomes.append((d.product, f"{msg} (via Karabiner yield)"))
                    except Exception as exc2:
                        outcomes.append((d.product, f"error: {exc2}"))
                else:
                    outcomes.append((d.product, f"error: {exc}"))
            except Exception as exc:
                outcomes.append((d.product, f"error: {exc}"))
    finally:
        if dev_set:
            cf.CFRelease(dev_set)
        iokit.IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone)
        cf.CFRelease(mgr)
    return outcomes


def main() -> int:
    args = sys.argv[1:]
    cmd = args[0] if args else "status"

    if cmd in ("status", "probe", "list"):
        infos = probe_devices()
        if not infos:
            print("No Logitech HID++ BLE devices found.")
            return 1
        for i in infos:
            if i.error:
                print(f"- {i.product} (0x{i.vendor_id:04X}:0x{i.product_id:04X}, {i.transport}): ERROR: {i.error}")
            else:
                ch = f"0x{i.change_host_idx:02X}" if i.change_host_idx is not None else "n/a"
                print(
                    f"- {i.product} (0x{i.vendor_id:04X}:0x{i.product_id:04X}, {i.transport}): "
                    f"ChangeHost(0x1814)={ch}, channel={i.current_host}/{i.num_hosts}"
                )
        return 0

    if cmd == "switch" and len(args) >= 2:
        channel = int(args[1])
        dry_run = "--dry-run" in args
        filt = None
        for a in args[2:]:
            if a.startswith("--device="):
                filt = a.split("=", 1)[1]
        for prod, msg in switch_devices(channel, name_filter=filt, dry_run=dry_run):
            print(f"{prod}: {msg}")
        return 0

    print("Usage: logi_hidpp.py [status | switch <1|2|3> [--dry-run] [--device=NAME]]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
