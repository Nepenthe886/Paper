#!/usr/bin/env bash
# 生成 SO-ARM101 串口 udev 规则：固定权限 + 稳定设备名（/dev/<name>）。
# 只打印规则内容和安装命令，不会自动执行 sudo。
# 用法:
#   ./make-udev-rule.sh [--name soarm101] [--serial 5C93131397] [--port-path 1-2] [--mode 0666|0660]
set -uo pipefail
NAME=soarm101; SERIAL=""; PORT_PATH=""; MODE=0666
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="${2:-}"; shift 2;;
    --serial) SERIAL="${2:-}"; shift 2;;
    --port-path) PORT_PATH="${2:-}"; shift 2;;
    --mode) MODE="${2:-}"; shift 2;;
    -h|--help) sed -n '2,8p' "$0"; exit 0;;
    *) echo "未知参数: $1"; exit 2;;
  esac
done
if [ -z "$SERIAL" ] && [ -z "$PORT_PATH" ]; then
  T="$(ls -d /sys/class/tty/ttyACM* 2>/dev/null | head -1)"
  [ -n "$T" ] || T="$(ls -d /sys/class/tty/ttyUSB* 2>/dev/null | head -1)"
  if [ -z "$T" ]; then
    echo "✗ 未发现串口适配器；请用 --serial <序列号> 或 --port-path <USB端口> 指定" >&2
    exit 1
  fi
  PROPS="$(udevadm info -q property -p "$T" 2>/dev/null)"
  SERIAL="$(printf '%s\n' "$PROPS" | sed -n 's/^ID_SERIAL_SHORT=//p')"
  DEVPATH="$(printf '%s\n' "$PROPS" | sed -n 's/^DEVPATH=//p')"
  PORT_PATH="$(printf '%s\n' "$DEVPATH" | grep -oE 'usb[0-9]+/[0-9]+-[0-9]+' | tail -1 | cut -d/ -f2)"
  echo "# 自动识别: $(basename "$T")   serial=${SERIAL:-无}   usb端口=${PORT_PATH:-无}"
fi
if [ -n "$SERIAL" ]; then
  MATCH="$(printf 'ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", ATTRS{serial}=="%s"' "$SERIAL")"
else
  MATCH="$(printf 'KERNELS=="%s"' "$PORT_PATH")"
fi
RULE="SUBSYSTEM==\"tty\", $MATCH, MODE=\"$MODE\", GROUP=\"dialout\", SYMLINK+=\"$NAME\""
cat <<OUT
# ---- 规则文件内容（/etc/udev/rules.d/99-$NAME.rules）----
$RULE

# ---- 安装方法：把上面的规则行粘进下面命令执行（需要 sudo）----
sudo tee /etc/udev/rules.d/99-$NAME.rules >/dev/null <<'RULE'
$RULE
RULE
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty

# ---- 验证 ----
ls -l /dev/$NAME /dev/ttyACM* 2>/dev/null
udevadm info -q property -n /dev/$NAME 2>/dev/null | grep -E 'DEVNAME|ID_SERIAL'
OUT
