#!/usr/bin/env bash
# Read-only check of the stable /dev camera bindings:
#
#   D435 (RealSense) : /dev/d435-color, /dev/d435-camera, /dev/d435-depth, /dev/d435-ir
#   Sonix wrist cam  : /dev/soarm101-camera
#
# Usage:
#   bash scripts/check_camera_bindings.sh              # check both cameras
#   bash scripts/check_camera_bindings.sh --d435-only  # only the RealSense D435
#   bash scripts/check_camera_bindings.sh --sonix-only # only the Sonix wrist camera
#
# The D435 aliases require the udev rules installed by
# scripts/install_udev_rules.sh; the Sonix alias is managed by
# ../real/bring_up (scripts/setup_camera_udev.sh) and is already installed on
# this host.  No root privileges are needed for this check.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_BRING_UP="$(cd "${HERE}/../.." && pwd)/real/bring_up"

CHECK_D435=1
CHECK_SONIX=1
case "${1:-}" in
  --d435-only)  CHECK_SONIX=0 ;;
  --sonix-only) CHECK_D435=0 ;;
  -h|--help)
    sed -n '2,17p' "$0"
    exit 0
    ;;
  "")
    ;;
  *)
    echo "usage: bash scripts/check_camera_bindings.sh [--d435-only|--sonix-only]" >&2
    exit 2
    ;;
esac
if [[ $# -gt 1 ]]; then
  echo "usage: bash scripts/check_camera_bindings.sh [--d435-only|--sonix-only]" >&2
  exit 2
fi

failures=0
pass() { printf '[PASS] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*"; failures=$((failures + 1)); }
info() { printf '[INFO] %s\n' "$*"; }

# Print one udev property of a video4linux sysfs node.
video_prop() {
  udevadm info -q property -p "$1" 2>/dev/null | sed -n "s/^$2=//p" | head -n 1
}

# check_alias <alias> <label> <vendor> <product> <serial> <iface|""> <index>
check_alias() {
  local alias="$1" label="$2" exp_vendor="$3" exp_product="$4" exp_serial="$5"
  local exp_iface="$6" exp_index="$7"

  if [[ ! -L "${alias}" ]]; then
    if [[ -e "${alias}" ]]; then
      fail "${alias} 存在但不是符号链接（${label}）"
    else
      fail "${alias} 不存在（${label}；规则未安装或未生效）"
    fi
    return 0
  fi

  local target base sys vendor product serial caps iface index errs
  target="$(readlink -f "${alias}" 2>/dev/null || true)"
  if [[ -z "${target}" || ! -e "${target}" ]]; then
    fail "${alias} 指向的设备不存在（${label}）"
    return 0
  fi
  base="$(basename "${target}")"
  if [[ "${base}" != video* ]]; then
    fail "${alias} -> ${target}（不是 /dev/video* 设备）"
    return 0
  fi
  sys="/sys/class/video4linux/${base}"
  if [[ ! -d "${sys}" ]]; then
    fail "${alias} -> ${target}，但 sysfs 节点 ${sys} 不存在"
    return 0
  fi

  vendor="$(video_prop "${sys}" ID_VENDOR_ID)"
  product="$(video_prop "${sys}" ID_MODEL_ID)"
  serial="$(video_prop "${sys}" ID_SERIAL_SHORT)"
  caps="$(video_prop "${sys}" ID_V4L_CAPABILITIES)"
  iface="$(video_prop "${sys}" ID_USB_INTERFACE_NUM)"
  index="$(cat "${sys}/index" 2>/dev/null || true)"

  errs=""
  [[ "${vendor}" == "${exp_vendor}" ]] || errs+=" vendor=${vendor:-?}(期望 ${exp_vendor})"
  [[ "${product}" == "${exp_product}" ]] || errs+=" product=${product:-?}(期望 ${exp_product})"
  [[ "${serial}" == "${exp_serial}" ]] || errs+=" serial=${serial:-?}(期望 ${exp_serial})"
  [[ "${caps}" == ":capture:" ]] || errs+=" capabilities=${caps:-?}(期望 :capture:)"
  [[ -z "${exp_iface}" || "${iface}" == "${exp_iface}" ]] || errs+=" interface=${iface:-?}(期望 ${exp_iface})"
  [[ "${index}" == "${exp_index}" ]] || errs+=" v4l2_index=${index:-?}(期望 ${exp_index})"

  if [[ -z "${errs}" ]]; then
    local iface_note=""
    [[ -n "${exp_iface}" ]] && iface_note=", interface=${iface}"
    pass "${alias} -> ${target}（${label}${iface_note}, v4l2 index=${index}）"
  else
    fail "${alias} -> ${target} 属性不符：${errs# }"
  fi
}

# D435 USB device node permissions (companion 99-realsense-libusb.rules).
check_d435_usb_permissions() {
  if ! command -v lsusb >/dev/null 2>&1; then
    fail "lsusb 未安装，无法检查 D435 USB 节点权限"
    return
  fi
  local pairs=()
  mapfile -t pairs < <(lsusb -d 8086:0b07 2>/dev/null | sed -n 's/^Bus \([0-9][0-9]*\) Device \([0-9][0-9]*\):.*/\1 \2/p')
  if [[ ${#pairs[@]} -eq 0 ]]; then
    fail "未发现 RealSense D435 USB 设备（8086:0b07）"
    return
  fi
  local pair bus dev node mode group
  for pair in "${pairs[@]}"; do
    read -r bus dev <<<"${pair}"
    node="/dev/bus/usb/${bus}/${dev}"
    if [[ ! -e "${node}" ]]; then
      fail "D435 USB 设备节点 ${node} 不存在"
      continue
    fi
    read -r mode group < <(stat -c '%a %G' "${node}")
    if [[ "${group}" == "plugdev" && ( "${mode}" == "666" || "${mode}" == "660" ) ]]; then
      pass "D435 USB 节点 ${node} 权限正确（mode=${mode}, group=${group}）"
    else
      fail "D435 USB 节点 ${node} 权限为 mode=${mode}, group=${group}；期望 mode=666, group=plugdev（99-realsense-libusb.rules）"
    fi
  done
}

D435_COLOR_TGT=""
D435_DEPTH_TGT=""
D435_IR_TGT=""
SONIX_TGT=""

if [[ "${CHECK_D435}" -eq 1 ]]; then
  echo "=== RealSense D435 绑定检查 ==="
  check_alias /dev/d435-color  "D435 彩色 RGB 采集节点" 8086 0b07 350623020061 03 0
  check_alias /dev/d435-camera "D435 相机级别名（指向 RGB 采集节点）" 8086 0b07 350623020061 03 0
  check_alias /dev/d435-depth  "D435 深度 Z16 采集节点" 8086 0b07 350623020061 00 0
  check_alias /dev/d435-ir     "D435 红外采集节点" 8086 0b07 350623020061 00 2

  if [[ -L /dev/d435-color ]]; then D435_COLOR_TGT="$(readlink -f /dev/d435-color 2>/dev/null || true)"; fi
  if [[ -L /dev/d435-depth ]]; then D435_DEPTH_TGT="$(readlink -f /dev/d435-depth 2>/dev/null || true)"; fi
  if [[ -L /dev/d435-ir ]]; then D435_IR_TGT="$(readlink -f /dev/d435-ir 2>/dev/null || true)"; fi

  if [[ -n "${D435_COLOR_TGT}" && -e "${D435_COLOR_TGT}" && -n "${D435_DEPTH_TGT}" && -e "${D435_DEPTH_TGT}" && -n "${D435_IR_TGT}" && -e "${D435_IR_TGT}" ]]; then
    uniq_count="$(printf '%s\n' "${D435_COLOR_TGT}" "${D435_DEPTH_TGT}" "${D435_IR_TGT}" | sort -u | wc -l)"
    if [[ "${uniq_count}" -eq 3 ]]; then
      pass "D435 三个采集别名指向三个不同的 video 节点"
    else
      fail "D435 的 color/depth/ir 别名指向了重复节点（${D435_COLOR_TGT}, ${D435_DEPTH_TGT}, ${D435_IR_TGT}）"
    fi
  fi
  if [[ -L /dev/d435-camera && -n "${D435_COLOR_TGT}" ]]; then
    if [[ "$(readlink -f /dev/d435-camera)" == "${D435_COLOR_TGT}" ]]; then
      pass "/dev/d435-camera 与 /dev/d435-color 指向同一 RGB 节点"
    else
      fail "/dev/d435-camera 与 /dev/d435-color 指向不同节点"
    fi
  fi
  check_d435_usb_permissions
  echo
fi

if [[ "${CHECK_SONIX}" -eq 1 ]]; then
  echo "=== Sonix 腕部相机绑定检查 ==="
  check_alias /dev/soarm101-camera "Sonix 腕部 RGB 采集节点" 05a3 9230 USB2.0_CAM1 "" 0
  if [[ -L /dev/soarm101-camera ]]; then SONIX_TGT="$(readlink -f /dev/soarm101-camera 2>/dev/null || true)"; fi
  if [[ -n "${SONIX_TGT}" && -e "${SONIX_TGT}" && -n "${D435_COLOR_TGT}" && -e "${D435_COLOR_TGT}" && "${SONIX_TGT}" == "${D435_COLOR_TGT}" ]]; then
    fail "Sonix 腕部相机与 D435 彩色别名指向了同一节点"
  elif [[ -n "${SONIX_TGT}" && -e "${SONIX_TGT}" && -n "${D435_COLOR_TGT}" && -e "${D435_COLOR_TGT}" ]]; then
    pass "Sonix 腕部相机与 D435 使用不同的 video 节点"
  fi
  echo
fi

if [[ "${failures}" -eq 0 ]]; then
  echo "PASS: 相机稳定设备绑定检查全部通过。"
  exit 0
fi

echo "FAIL: ${failures} 项检查未通过。"
if [[ "${CHECK_D435}" -eq 1 ]]; then
  echo "  - 安装/修复 D435 绑定与 USB 权限：sudo bash ${HERE}/install_udev_rules.sh"
  echo "    （安装后若未立即出现符号链接，请重新插拔 D435 再检查）"
fi
if [[ "${CHECK_SONIX}" -eq 1 ]]; then
  echo "  - 安装/修复 Sonix 腕部相机绑定：sudo bash ${REAL_BRING_UP}/scripts/setup_camera_udev.sh"
fi
echo "  - 注意：D435 的 /dev/d435-* 别名只用于 V4L2/OpenCV；ROS 2 驱动通过 serial_no 绑定（见 README）。"
exit 1
