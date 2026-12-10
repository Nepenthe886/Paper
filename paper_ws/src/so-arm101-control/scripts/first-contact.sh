#!/usr/bin/env bash
# 只读真机检测：发现舵机 ID + 报警（不发送任何运动指令）
# 用法: ./first-contact.sh [PORT] [额外 discover 参数，如 --baud 500000]
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"
PORT="${1:-}"; [ $# -gt 0 ] && shift
if [ -z "$PORT" ]; then
  for d in /dev/soarm101* /dev/ttyACM* /dev/ttyUSB*; do [ -e "$d" ] && PORT="$d" && break; done
fi
if [ -z "$PORT" ]; then
  if compgen -G "/sys/class/tty/ttyACM*" >/dev/null 2>&1; then PORT=/dev/ttyACM0; else echo "✗ 未发现串口设备，请先接好 USB 适配器"; exit 1; fi
fi
echo "使用端口: $PORT"
if [ ! -r "$PORT" ] || [ ! -w "$PORT" ]; then
  cat <<'HELP'
✗ 无法访问该串口（权限不足）。在普通终端任选一种方案：
  A. 永久 udev 规则（推荐）：
     sudo tee /etc/udev/rules.d/99-soarm101.rules >/dev/null <<'RULE'
     SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", MODE="0666", GROUP="dialout"
     RULE
     sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty
  B. 临时：sudo chmod 666 /dev/ttyACM0
  C. 加组：sudo usermod -aG dialout $USER（需要重新登录）
HELP
  exit 2
fi
cd "$REPO" || exit 1
echo "== 只读总线发现（不会让机械臂运动；请确保机械臂固定/周围无障碍）"
export NODE_OPTIONS="${NODE_OPTIONS:-} --require $HERE/lib/cli-preload.cjs"
exec node tools/settings/cli.js discover --port "$PORT" "$@"
