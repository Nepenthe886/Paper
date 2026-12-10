#!/usr/bin/env bash
# 查看串口：/dev 节点、sysfs、udev 属性、lsusb、稳定链接、Node/Python 视角
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"

echo "== 1) /dev 下的串口节点与权限 =="
found=0
for d in /dev/soarm101* /dev/ttyACM* /dev/ttyUSB*; do
  [ -e "$d" ] || continue
  found=1; ls -l "$d"
done
if [ "$found" -eq 0 ]; then
  echo "  (看不到 /dev 串口节点——DSH 沙箱会隐藏 /dev；请在你自己的普通终端运行本脚本)"
fi

echo
echo "== 2) sysfs / udev（内核视角，任何环境都可靠）=="
if ls /sys/class/tty 2>/dev/null | grep -qE 'ttyACM|ttyUSB'; then
  for t in /sys/class/tty/ttyACM* /sys/class/tty/ttyUSB*; do
    [ -e "$t" ] || continue
    echo "--- $(basename "$t")"
    udevadm info -q property -p "$t" 2>/dev/null | \
      grep -E 'DEVNAME|ID_VENDOR_ID|ID_MODEL_ID|ID_SERIAL=|ID_SERIAL_SHORT|ID_USB_INTERFACE_NUM' | sed 's/^/  /'
  done
else
  echo "  (无 ttyACM/ttyUSB)"
fi

echo
echo "== 3) USB 设备（lsusb）=="
if command -v lsusb >/dev/null 2>&1; then
  lsusb 2>/dev/null | grep -iE '1a86|ch34|serial' || echo "  (未发现 1a86/CH34x 设备)"
else
  echo "  (系统没有 lsusb)"
fi

echo
echo "== 4) 稳定链接 /dev/serial/by-id（若可见）=="
if [ -d /dev/serial/by-id ]; then ls -l /dev/serial/by-id/; else echo "  (当前环境不可见；宿主机终端里通常存在)"; fi

echo
echo "== 5) Node serialport 视角 =="
if [ -d "$REPO/node_modules" ]; then
  ( cd "$REPO" && node -e '
    require("serialport").SerialPort.list().then(list => {
      const usb = list.filter(p => p.vendorId || /ACM|USB/.test(p.path))
      if (!usb.length) console.log("  (未发现 USB 串口)")
      usb.forEach(p => console.log("  ", p.path, "vendor=" + (p.vendorId || "?"),
        "product=" + (p.productId || "?"), "serial=" + (p.serialNumber || "?")))
    }).catch(e => console.log("  错误:", e.message))
  ' ) 2>/dev/null || echo "  (Node 调用失败)"
else
  echo "  (工具链 node_modules 未安装)"
fi

echo
echo "== 6) Python 视角（flash venv / pyserial）=="
if [ -x "$REPO/tools/flash/.venv/bin/python" ]; then
  "$REPO/tools/flash/.venv/bin/python" -c 'from serial.tools import list_ports
for p in list_ports.comports():
    print("  ", p.device, "vid=", p.vid, "pid=", p.pid, "serial=", p.serial_number)' 2>/dev/null \
    || echo "  (pyserial 调用失败)"
else
  echo "  (flash venv 未安装)"
fi

echo
echo "提示：绑定固定权限 + 稳定设备名（/dev/soarm101*）请运行: scripts/make-udev-rule.sh"
echo "     说明见 README「1.5 查看串口与绑定稳定设备名」"
