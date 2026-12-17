#!/usr/bin/env bash
# Install the RealSense D435 udev rules and create stable device aliases:
#
#   /etc/udev/rules.d/99-realsense-libusb.rules
#       USB device-node permissions (mode 0666, group plugdev) for RealSense
#   /etc/udev/rules.d/99-d435-camera.rules
#       stable /dev/d435-color, /dev/d435-camera, /dev/d435-depth, /dev/d435-ir
#
# The Sonix wrist camera binding (/dev/soarm101-camera) is installed by
# ../real/bring_up/scripts/setup_camera_udev.sh and is NOT modified here.
# This script only installs the two D435 rule files above, reloads udev and
# verifies the D435 side; it then reports the Sonix binding status.
#
#   bash scripts/install_udev_rules.sh --dry-run   # preview, no root needed
#   sudo bash scripts/install_udev_rules.sh        # install + reload + verify
#
# If the D435 aliases do not appear after the trigger, replug the D435 and run
# scripts/check_camera_bindings.sh again.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/.." && pwd)"
RULE_DIR="${ROOT}/udev"
RULE_FILES=(
  "99-realsense-libusb.rules"
  "99-d435-camera.rules"
)
DEST_DIR="/etc/udev/rules.d"

DRY_RUN=0
case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  "") ;;
  -h|--help)
    sed -n '2,20p' "$0"
    exit 0
    ;;
  *)
    echo "usage: sudo bash scripts/install_udev_rules.sh [--dry-run]" >&2
    exit 2
    ;;
esac
if [[ $# -gt 1 ]]; then
  echo "usage: sudo bash scripts/install_udev_rules.sh [--dry-run]" >&2
  exit 2
fi

for name in "${RULE_FILES[@]}"; do
  if [[ ! -f "${RULE_DIR}/${name}" ]]; then
    echo "[realsense-udev] rule source not found: ${RULE_DIR}/${name}" >&2
    exit 1
  fi
done

echo "[realsense-udev] rule files:"
for name in "${RULE_FILES[@]}"; do
  echo "  ${RULE_DIR}/${name}"
  echo "    -> ${DEST_DIR}/${name}"
done

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[realsense-udev] DRY RUN: would install the rule files above, then run:"
  echo "    udevadm control --reload-rules"
  echo "    udevadm trigger --subsystem-match=usb --attr-match=idVendor=8086 --action=add"
  echo "    udevadm trigger --subsystem-match=video4linux --action=add"
  echo "    udevadm settle --timeout=10"
  echo "[realsense-udev] current symlinks:"
  for link in /dev/d435-color /dev/d435-camera /dev/d435-depth /dev/d435-ir /dev/soarm101-camera; do
    if [[ -L "${link}" ]]; then
      printf '    %-22s -> %s\n' "${link}" "$(readlink -f "${link}")"
    else
      printf '    %-22s (missing)\n' "${link}"
    fi
  done
  echo "[realsense-udev] current D435 USB nodes:"
  if command -v lsusb >/dev/null 2>&1; then
    lsusb -d 8086:0b07 || true
    while read -r bus dev; do
      node="/dev/bus/usb/${bus}/${dev}"
      [[ -e "${node}" ]] && stat -c '    %n  mode=%a owner=%U:%G' "${node}" || true
    done < <(lsusb -d 8086:0b07 2>/dev/null | sed -n 's/^Bus \([0-9][0-9]*\) Device \([0-9][0-9]*\):.*/\1 \2/p')
  fi
  echo "[realsense-udev] DRY RUN: no changes made."
  exit 0
fi

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "[realsense-udev] ERROR: root is required. Run: sudo bash $0" >&2
  exit 1
fi

# ---- install rule files (with timestamped backup of differing old files) ----
for name in "${RULE_FILES[@]}"; do
  src="${RULE_DIR}/${name}"
  dst="${DEST_DIR}/${name}"
  if [[ -f "${dst}" ]] && cmp -s "${src}" "${dst}"; then
    echo "[realsense-udev] ${dst} already up to date."
    continue
  fi
  if [[ -f "${dst}" ]]; then
    backup="${dst}.bak.$(date +%Y%m%d-%H%M%S)"
    cp -a "${dst}" "${backup}"
    echo "[realsense-udev] backed up previous ${name} to ${backup}"
  fi
  install -m 0644 -o root -g root "${src}" "${dst}"
  echo "[realsense-udev] installed ${dst}"
done

# ---- reload and trigger ----------------------------------------------------
echo "[realsense-udev] reloading udev rules and re-triggering devices..."
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --attr-match=idVendor=8086 --action=add || true
udevadm trigger --subsystem-match=video4linux --action=add || true
udevadm settle --timeout=10

# ---- verify D435 (aliases + USB permissions) -------------------------------
d435_ok=0
out=""
for _ in 1 2 3 4 5; do
  if out="$(bash "${HERE}/check_camera_bindings.sh" --d435-only 2>&1)"; then
    d435_ok=1
    break
  fi
  sleep 1
done

if [[ "${d435_ok}" -eq 1 ]]; then
  printf '%s\n' "${out}"
else
  printf '%s\n' "${out}"
  echo "[realsense-udev] ERROR: D435 rules are installed but the aliases/USB permissions are not active yet." >&2
  echo "[realsense-udev] Replug the D435, wait 2 seconds, then run:" >&2
  echo "    bash ${HERE}/check_camera_bindings.sh --d435-only" >&2
  exit 1
fi

# ---- report Sonix wrist camera (managed by real_bring_up) ------------------
echo
if bash "${HERE}/check_camera_bindings.sh" --sonix-only; then
  echo "[realsense-udev] Sonix /dev/soarm101-camera is also active."
else
  echo "[realsense-udev] WARN: Sonix /dev/soarm101-camera is not active; install its rule separately:" >&2
  echo "    sudo bash ${ROOT}/../real/bring_up/scripts/setup_camera_udev.sh" >&2
fi

echo
echo "[realsense-udev] SUCCESS: D435 udev rules installed and verified."
echo "[realsense-udev] To check both cameras at any time: bash ${HERE}/check_camera_bindings.sh"
