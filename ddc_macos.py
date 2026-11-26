#!/usr/bin/env python3
"""Pure-Python macOS DDC/CI control for Lenovo L32p-30 (and other DDC monitors).

Backends (tried in order unless --backend is specified):
  1. betterdisplaycli (if installed and BetterDisplay is running)
  2. Native Apple Silicon IOAVService via ctypes (zero third-party tools needed —
     ideal for locked-down work MacBook Airs!)

Verified Lenovo L32p-30 VCP 0x60 (Input Select) values from MCCS capabilities:
  dp   (DisplayPort) : 15 (0x0F)
  hdmi (HDMI)        : 17 (0x11)
  usbc (USB-C)       : 49 (0x31)
"""

from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
import time
from typing import Optional

INPUT_MAP = {
    "dp": 15,
    "displayport": 15,
    "hdmi": 17,
    "usbc": 49,
    "usb-c": 49,
    "typec": 49,
    "type-c": 49,
}

VALUE_TO_NAME = {
    15: "dp (DisplayPort, 0x0F / 15)",
    17: "hdmi (HDMI, 0x11 / 17)",
    49: "usbc (USB-C, 0x31 / 49)",
}

DEFAULT_DISPLAY_NAME = "L32p-30"
VCP_INPUT_SELECT = 0x60


# ---------------------------------------------------------------------------
# Backend 1: betterdisplaycli
# ---------------------------------------------------------------------------
def _betterdisplay_available() -> bool:
    if not shutil.which("betterdisplaycli"):
        return False
    res = subprocess.run(["pgrep", "-x", "BetterDisplay"], capture_output=True)
    return res.returncode == 0


def _bd_get_vcp(vcp: int, display_name: str = DEFAULT_DISPLAY_NAME) -> int:
    out = subprocess.check_output(
        ["betterdisplaycli", "get", f"-name={display_name}", "-ddc", f"-vcp=0x{vcp:02X}"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()
    return int(out)


def _bd_set_vcp(vcp: int, value: int, display_name: str = DEFAULT_DISPLAY_NAME) -> None:
    subprocess.run(
        [
            "betterdisplaycli",
            "set",
            f"-name={display_name}",
            "-ddc",
            f"-vcp=0x{vcp:02X}",
            f"-value={value}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )


# ---------------------------------------------------------------------------
# Backend 2: Pure-Python Apple Silicon IOAVService (zero dependencies)
# ---------------------------------------------------------------------------
def _load_ioav_funcs():
    iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    c_void_p = ctypes.c_void_p
    c_uint32 = ctypes.c_uint32
    c_int32 = ctypes.c_int32
    c_uint8 = ctypes.c_uint8

    iokit.IOAVServiceCreate.argtypes = [c_void_p]
    iokit.IOAVServiceCreate.restype = c_void_p

    iokit.IOAVServiceWriteI2C.argtypes = [
        c_void_p,
        c_uint32,
        c_uint32,
        ctypes.POINTER(c_uint8),
        c_uint32,
    ]
    iokit.IOAVServiceWriteI2C.restype = c_int32

    iokit.IOAVServiceReadI2C.argtypes = [
        c_void_p,
        c_uint32,
        c_uint32,
        ctypes.POINTER(c_uint8),
        c_uint32,
    ]
    iokit.IOAVServiceReadI2C.restype = c_int32

    cf.CFRelease.argtypes = [c_void_p]
    cf.CFRelease.restype = None

    return iokit, cf


def _ddc_checksum(chk_init: int, data: bytes) -> int:
    chk = chk_init
    for b in data:
        chk ^= b
    return chk & 0xFF


def _native_get_vcp(vcp: int) -> int:
    iokit, cf = _load_ioav_funcs()
    av = iokit.IOAVServiceCreate(None)
    if not av:
        raise RuntimeError(
            "IOAVServiceCreate returned NULL (no external Apple Silicon DP/USB-C display found)."
        )
    try:
        # DDC/CI Get VCP Feature request: [0x82, 0x01, vcp, checksum]
        # Sent to I2C chip address 0x37, data address 0x51
        body = bytes([0x82, 0x01, vcp & 0xFF])
        chk = _ddc_checksum(0x6E ^ 0x51, body)
        pkt = body + bytes([chk])
        out_buf = (ctypes.c_uint8 * len(pkt))(*pkt)

        for _ in range(3):
            kr = iokit.IOAVServiceWriteI2C(av, 0x37, 0x51, out_buf, len(pkt))
            if kr == 0:
                break
            time.sleep(0.05)
        else:
            raise OSError(f"IOAVServiceWriteI2C failed: 0x{kr & 0xFFFFFFFF:08X}")

        time.sleep(0.05)

        in_buf = (ctypes.c_uint8 * 12)()
        for _ in range(3):
            kr = iokit.IOAVServiceReadI2C(av, 0x37, 0x00, in_buf, 12)
            if kr == 0:
                resp = bytes(in_buf)
                # Standard DDC/CI VCP reply:
                # [0x6E, 0x88, 0x02, rc, vcp, type, mh, ml, sh, sl, chk]
                if len(resp) >= 10 and resp[2] == 0x02 and resp[4] == (vcp & 0xFF):
                    return (resp[8] << 8) | resp[9]
            time.sleep(0.05)
        raise RuntimeError(f"Failed to read valid DDC/CI VCP 0x{vcp:02X} reply (raw={bytes(in_buf).hex()})")
    finally:
        cf.CFRelease(av)


def _native_set_vcp(vcp: int, value: int) -> None:
    iokit, cf = _load_ioav_funcs()
    av = iokit.IOAVServiceCreate(None)
    if not av:
        raise RuntimeError(
            "IOAVServiceCreate returned NULL (no external Apple Silicon DP/USB-C display found)."
        )
    try:
        # DDC/CI Set VCP Feature: [0x84, 0x03, vcp, value_hi, value_lo, checksum]
        body = bytes([0x84, 0x03, vcp & 0xFF, (value >> 8) & 0xFF, value & 0xFF])
        chk = _ddc_checksum(0x6E ^ 0x51, body)
        pkt = body + bytes([chk])
        out_buf = (ctypes.c_uint8 * len(pkt))(*pkt)

        # Send twice with brief delay (standard practice for Apple Silicon DDC/CI reliability)
        last_kr = 0
        for _ in range(2):
            last_kr = iokit.IOAVServiceWriteI2C(av, 0x37, 0x51, out_buf, len(pkt))
            time.sleep(0.05)
        if last_kr != 0:
            raise OSError(f"IOAVServiceWriteI2C failed: 0x{last_kr & 0xFFFFFFFF:08X}")
    finally:
        cf.CFRelease(av)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def parse_input(name_or_val: str) -> int:
    key = name_or_val.strip().lower()
    if key in INPUT_MAP:
        return INPUT_MAP[key]
    try:
        return int(key, 0)
    except ValueError as exc:
        raise ValueError(f"Unknown input '{name_or_val}'. Use: dp, hdmi, usbc (or a numeric VCP 0x60 value).") from exc


def format_input(val: int) -> str:
    return VALUE_TO_NAME.get(val, f"unknown ({val} / 0x{val:02X})")


def get_input(backend: str = "auto", display_name: str = DEFAULT_DISPLAY_NAME) -> tuple[int, str]:
    if backend == "betterdisplay":
        return _bd_get_vcp(VCP_INPUT_SELECT, display_name), "betterdisplaycli"
    if backend == "auto" and _betterdisplay_available():
        try:
            return _bd_get_vcp(VCP_INPUT_SELECT, display_name), "betterdisplaycli"
        except Exception:
            pass
    return _native_get_vcp(VCP_INPUT_SELECT), "native-IOAVService"


def set_input(value: int, backend: str = "auto", display_name: str = DEFAULT_DISPLAY_NAME) -> str:
    if backend == "betterdisplay":
        _bd_set_vcp(VCP_INPUT_SELECT, value, display_name)
        return "betterdisplaycli"
    if backend == "auto" and _betterdisplay_available():
        try:
            _bd_set_vcp(VCP_INPUT_SELECT, value, display_name)
            return "betterdisplaycli"
        except Exception:
            pass
    _native_set_vcp(VCP_INPUT_SELECT, value)
    return "native-IOAVService"


def main() -> int:
    args = sys.argv[1:]
    backend = "auto"
    filtered = []
    for a in args:
        if a.startswith("--backend="):
            backend = a.split("=", 1)[1]
        elif a == "--native":
            backend = "native"
        else:
            filtered.append(a)

    cmd = filtered[0] if filtered else "status"
    if cmd in ("status", "get"):
        val, used = get_input(backend=backend)
        print(f"Current input: {format_input(val)} [via {used}]")
        return 0
    if cmd == "set" and len(filtered) >= 2:
        val = parse_input(filtered[1])
        used = set_input(val, backend=backend)
        print(f"Switched monitor to {format_input(val)} [via {used}]")
        return 0

    print("Usage: ddc_macos.py [status | set <dp|hdmi|usbc>] [--native | --backend=auto|betterdisplay|native]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
