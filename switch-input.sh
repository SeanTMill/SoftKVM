#!/usr/bin/env bash
# Switch video inputs on a Lenovo L32p-30 monitor via DDC/CI (VCP 0x60) using betterdisplaycli.
#
# Verified from L32p-30 DDC capabilities string: 60(11 0F 31)
#   DisplayPort : 0x0F (15)
#   HDMI        : 0x11 (17)
#   USB-C       : 0x31 (49)

set -euo pipefail

DISPLAY_NAME="${DISPLAY_NAME:-L32p-30}"
CLI="${BETTERDISPLAY_CLI:-betterdisplaycli}"

VAL_DP=15    # 0x0F
VAL_HDMI=17  # 0x11
VAL_USBC=49  # 0x31

usage() {
  cat <<EOF
Usage: $(basename "$0") <command> [args]

Commands:
  status | get          Show the current active input
  dp | displayport      Switch to DisplayPort (0x0F / 15)
  hdmi                  Switch to HDMI (0x11 / 17)
  usbc | usb-c          Switch to USB-C (0x31 / 49)
  toggle [a b]          Toggle between two inputs (default: dp and usbc)
  cycle                 Cycle through dp -> usbc -> hdmi -> dp

Environment:
  DISPLAY_NAME          BetterDisplay target name (default: L32p-30)
EOF
}

name_for_val() {
  case "$1" in
    "$VAL_DP")   echo "dp (DisplayPort, 0x0F / 15)" ;;
    "$VAL_HDMI") echo "hdmi (HDMI, 0x11 / 17)" ;;
    "$VAL_USBC") echo "usbc (USB-C, 0x31 / 49)" ;;
    *)           echo "unknown ($1)" ;;
  esac
}

val_for_name() {
  case "$(echo "$1" | tr '[:upper:]' '[:lower:]')" in
    dp|displayport)  echo "$VAL_DP" ;;
    hdmi)            echo "$VAL_HDMI" ;;
    usbc|usb-c|typec|type-c) echo "$VAL_USBC" ;;
    *)
      echo "Unknown input: $1 (expected: dp, hdmi, or usbc)" >&2
      exit 1
      ;;
  esac
}

get_current() {
  "$CLI" get -name="$DISPLAY_NAME" -ddc -vcp=0x60 | tr -d '[:space:]'
}

set_input() {
  local val="$1"
  echo "Switching ${DISPLAY_NAME} to $(name_for_val "$val")..."
  "$CLI" set -name="$DISPLAY_NAME" -ddc -vcp=0x60 -value="$val"
}

if ! command -v "$CLI" >/dev/null 2>&1; then
  echo "Error: '$CLI' not found. Install with: brew install waydabber/betterdisplay/betterdisplaycli" >&2
  exit 1
fi

cmd="${1:-status}"
case "$(echo "$cmd" | tr '[:upper:]' '[:lower:]')" in
  status|get)
    cur="$(get_current)"
    echo "${DISPLAY_NAME} current input: $(name_for_val "$cur")"
    ;;
  dp|displayport)
    set_input "$VAL_DP"
    ;;
  hdmi)
    set_input "$VAL_HDMI"
    ;;
  usbc|usb-c|typec|type-c)
    set_input "$VAL_USBC"
    ;;
  toggle)
    a="$(val_for_name "${2:-dp}")"
    b="$(val_for_name "${3:-usbc}")"
    cur="$(get_current)"
    if [[ "$cur" == "$a" ]]; then
      set_input "$b"
    else
      set_input "$a"
    fi
    ;;
  cycle)
    cur="$(get_current)"
    case "$cur" in
      "$VAL_DP")   set_input "$VAL_USBC" ;;
      "$VAL_USBC") set_input "$VAL_HDMI" ;;
      *)           set_input "$VAL_DP" ;;
    esac
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    usage >&2
    exit 1
    ;;
esac
