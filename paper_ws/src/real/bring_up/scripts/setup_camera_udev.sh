#!/usr/bin/env bash
#
# setup_camera_udev.sh - install the SO-ARM101 wrist-camera udev rule on the host
# and create the stable symlink /dev/soarm101-camera for the capture node
# (video4linux index 0) of the Sonix USB2.0_CAM1 camera (USB 05a3:9230).
#
# The rule itself lives next to this package:
#   ../udev/99-soarm101-camera.rules  ->  /etc/udev/rules.d/99-soarm101-camera.rules
# The existing serial rule /etc/udev/rules.d/99-soarm101.rules is not modified.
#
# Usage:
#   sudo bash scripts/setup_camera_udev.sh            # install + reload + verify
#   bash scripts/setup_camera_udev.sh --dry-run       # preview, changes nothing
#   bash scripts/setup_camera_udev.sh --help
#
# Idempotent: re-running installs the same rule (skipped when already identical),
# reloads udev, re-triggers video4linux, and re-verifies the symlink.
#
# Note: this script must be run on the real host (root + writable /etc and /dev);
# it cannot run inside the development sandbox where /etc is read-only.

set -euo pipefail

RULE_NAME="99-soarm101-camera.rules"
RULE_DST_DIR="/etc/udev/rules.d"
RULE_DST="${RULE_DST_DIR}/${RULE_NAME}"
SYMLINK_PATH="/dev/soarm101-camera"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"
RULE_SRC="${ROOT_DIR}/udev/${RULE_NAME}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/setup_camera_udev.sh [OPTIONS]

Install /etc/udev/rules.d/99-soarm101-camera.rules so that the capture node
(video4linux index 0) of the SO-ARM101 wrist camera (USB 05a3:9230, Sonix
USB2.0_CAM1) is available as /dev/soarm101-camera (mode 0666, group video).

Options:
  --dry-run   Print the rule, target path and commands; change nothing and do
              not require root.
  -h, --help  Show this help and exit.

After installing, the script reloads udev rules, triggers the video4linux
subsystem, waits for udev to settle, prints `ls -l /dev/soarm101-camera` and
verifies that the symlink resolves to a capture node (index 0).  If the symlink
does not appear, re-plug the camera and run the script again.
EOF
}

for arg in "$@"; do
  case "${arg}" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "[camera-udev] ERROR: unknown option '${arg}'" >&2
      usage >&2
      exit 2
      ;;
  esac
done

log() { echo "[camera-udev] $*"; }
fail() { echo "[camera-udev] ERROR: $*" >&2; }

if [ ! -f "${RULE_SRC}" ]; then
  fail "rule file not found: ${RULE_SRC} (run this script from the real_bring_up source or install tree)"
  exit 1
fi
if [ ! -s "${RULE_SRC}" ]; then
  fail "rule file is empty: ${RULE_SRC}"
  exit 1
fi
if ! grep -q 'SYMLINK+="soarm101-camera"' "${RULE_SRC}"; then
  fail "${RULE_SRC} does not contain SYMLINK+=\"soarm101-camera\"; refusing to install a mismatched rule"
  exit 1
fi

if [ "${DRY_RUN}" -eq 1 ]; then
  echo "== DRY RUN: nothing will be changed =="
  echo "rule source : ${RULE_SRC}"
  echo "rule target : ${RULE_DST} (mode 0644, root:root)"
  echo "symlink     : ${SYMLINK_PATH} -> capture node (video4linux index 0)"
  echo "--- rule content ---------------------------------------------------"
  cat "${RULE_SRC}"
  echo "---------------------------------------------------------------------"
  echo "commands that would run (as root):"
  echo "  install -d -m 0755 ${RULE_DST_DIR}"
  echo "  install -m 0644 ${RULE_SRC} ${RULE_DST}   # skipped if already identical"
  echo "  udevadm control --reload-rules"
  echo "  udevadm trigger --subsystem-match=video4linux --action=add"
  echo "  udevadm settle --timeout=10"
  echo "  wait for and verify ${SYMLINK_PATH} (must point to a /dev/videoN with index 0)"
  exit 0
fi

if [ "$(id -u)" -ne 0 ]; then
  fail "must be run as root (try: sudo bash \"$0\")"
  exit 1
fi

if ! command -v udevadm >/dev/null 2>&1; then
  fail "udevadm not found; install systemd/udev (e.g. apt-get install udev) and retry"
  exit 1
fi

log "rule source : ${RULE_SRC}"
log "rule target : ${RULE_DST}"

install -d -m 0755 "${RULE_DST_DIR}"
if [ -f "${RULE_DST}" ] && cmp -s "${RULE_SRC}" "${RULE_DST}"; then
  log "rule already installed and up to date; leaving ${RULE_DST} unchanged"
else
  install -m 0644 -o root -g root "${RULE_SRC}" "${RULE_DST}"
  log "installed ${RULE_DST}"
fi

# Keep the serial rule intact (informational only; never modified here).
if [ -f "${RULE_DST_DIR}/99-soarm101.rules" ]; then
  log "existing serial rule ${RULE_DST_DIR}/99-soarm101.rules left untouched"
fi

log "reloading udev rules..."
udevadm control --reload-rules

log "triggering video4linux devices (add events; no replug required)..."
udevadm trigger --subsystem-match=video4linux --action=add

log "waiting for udev to settle..."
if ! udevadm settle --timeout=10; then
  log "WARNING: udevadm settle timed out after 10 s; continuing to verification"
fi

# Give udev up to ~5 s to create the symlink (trigger + settle is usually enough).
for _ in $(seq 1 25); do
  if [ -L "${SYMLINK_PATH}" ] && [ -e "${SYMLINK_PATH}" ]; then
    break
  fi
  sleep 0.2
done

if [ -L "${SYMLINK_PATH}" ] && [ -e "${SYMLINK_PATH}" ]; then
  log "SUCCESS: ${SYMLINK_PATH} is available"
  ls -l "${SYMLINK_PATH}"
  TARGET="$(readlink -f "${SYMLINK_PATH}" 2>/dev/null || true)"
  if [ -n "${TARGET}" ]; then
    log "resolves to: ${TARGET}"
    if command -v stat >/dev/null 2>&1; then
      stat -c '[camera-udev] %n mode=%a group=%G' "${TARGET}" 2>/dev/null || true
    fi
    SYS_INDEX="/sys/class/video4linux/$(basename -- "${TARGET}")/index"
    if [ -r "${SYS_INDEX}" ]; then
      INDEX_VALUE="$(cat "${SYS_INDEX}")"
      if [ "${INDEX_VALUE}" = "0" ]; then
        log "verified: capture node (video4linux index 0) -> ${TARGET}"
      else
        fail "${SYMLINK_PATH} resolves to ${TARGET} whose index is ${INDEX_VALUE}, expected 0 (capture node)"
        fail "check whether another video device/symlink is interfering; see udev/README-camera-binding.md"
        exit 1
      fi
    else
      log "note: ${SYS_INDEX} not readable; skipped the index==0 sysfs check"
    fi
  else
    fail "could not resolve ${SYMLINK_PATH}"
    exit 1
  fi
  log "camera node ready: /dev/soarm101-camera (use this as the camera device/port)"
  exit 0
fi

fail "${SYMLINK_PATH} did not appear after reloading/triggering udev."
cat >&2 <<'EOF'

Troubleshooting (run on the host):
  1. Re-plug the wrist camera (USB 05a3:9230), wait ~2 s, then re-run:
         sudo bash scripts/setup_camera_udev.sh
  2. Is the camera enumerated and is its capture node present?
         lsusb -d 05a3:9230
         ls -l /dev/video*
         ls -l /dev/v4l/by-id/
  3. What does udev see for the node?  (expected: ID_VENDOR_ID=05a3,
     ID_MODEL_ID=9230, ID_SERIAL_SHORT=USB2.0_CAM1, ID_PATH=...-usb-0:1:1.0,
     ID_V4L_CAPABILITIES=:capture:)
         udevadm info -q property -p /sys/class/video4linux/video0 | \
           grep -E 'ID_VENDOR_ID|ID_MODEL_ID|ID_SERIAL_SHORT|ID_PATH|ID_V4L_CAPABILITIES'
  4. Did the new rule match?  (look for 99-soarm101-camera.rules and
     "LINK 'soarm101-camera'")
         udevadm test /sys/class/video4linux/video0 2>&1 | \
           grep -E '99-soarm101-camera|soarm101-camera'
  5. The installed rule is:
         cat /etc/udev/rules.d/99-soarm101-camera.rules
     If the camera reports a different serial than USB2.0_CAM1, edit the
     ATTRS{serial}=="..." match.  If you have two identical cameras, switch to
     the commented port-based (KERNELS) rule in udev/99-soarm101-camera.rules
     and re-run this script.  See udev/README-camera-binding.md.
  6. Check the udev daemon log:
         journalctl -u systemd-udevd -b | tail -50
EOF
exit 1
