#!/usr/bin/env bash
# SO-ARM101 环境自检（只读，不连接、不驱动舵机）
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"
FAIL=0; WARN=0
ok(){   echo "  [OK]   $*"; }
bad(){  echo "  [FAIL] $*"; FAIL=1; }
warn(){ echo "  [WARN] $*"; WARN=1; }

echo "== 系统与运行时 =="
echo "  $(uname -srm)"
if command -v node >/dev/null 2>&1; then ok "node $(node -v)"; else bad "缺少 node（需要 >= 20）"; fi
if command -v npm  >/dev/null 2>&1; then ok "npm $(npm -v)"; else bad "缺少 npm"; fi

echo "== 官方工具链 =="
if [ -d "$REPO" ]; then ok "目录: $REPO"; else bad "找不到 $REPO"; fi
if [ -d "$REPO/node_modules" ]; then ok "npm 依赖已安装"; else bad "未安装依赖：cd \"$REPO\" && npm ci"; fi
if [ -x "$REPO/tools/flash/.venv/bin/python" ]; then
  if "$REPO/tools/flash/.venv/bin/python" -c 'import serial' 2>/dev/null; then ok "flash venv / pyserial 就绪"; else warn "flash venv 存在但缺 pyserial"; fi
else
  warn "flash venv 未就绪（仅烧录固件需要）：cd \"$REPO\" && python3.12 -m venv tools/flash/.venv && tools/flash/.venv/bin/python -m pip install -r tools/flash/requirements.txt"
fi

echo "== 串口设备 =="
DEV=""
for d in /dev/soarm101* /dev/ttyACM* /dev/ttyUSB*; do [ -e "$d" ] && DEV="$DEV $d"; done
if [ -n "$DEV" ]; then
  for d in $DEV; do
    if [ -r "$d" ] && [ -w "$d" ]; then ok "$d 可读写"; else bad "$d 权限不足（见 README「0. 串口权限」）"; fi
  done
else
  if compgen -G "/sys/class/tty/ttyACM*" >/dev/null 2>&1; then
    warn "sysfs 检测到 $(ls /sys/class/tty 2>/dev/null | grep -E 'ttyACM|ttyUSB' | tr '\n' ' ')"
    warn "但 /dev 节点在当前环境不可见（DSH 沙箱会隐藏设备节点）；请在普通终端重新运行本脚本"
  else
    bad "未发现 USB 串口——请检查 USB 适配器是否插好"
  fi
fi
STABLE_N=0
for d in /dev/soarm101*; do
  [ -e "$d" ] || continue
  STABLE_N=$((STABLE_N+1))
  ok "稳定设备名: $(basename "$d") -> $(readlink -f "$d" | sed 's|.*/||')"
done
if [ "$STABLE_N" -eq 0 ]; then warn "未绑定稳定设备名（见 README「1.5」，脚本 make-udev-rule.sh）"; fi
if id -nG 2>/dev/null | grep -qw dialout; then ok "当前用户属于 dialout 组"; else warn "当前用户不在 dialout 组（需 udev 规则或 usermod）"; fi
if [ -f /etc/udev/rules.d/99-soarm101.rules ]; then ok "已安装 99-soarm101.rules"; else warn "未安装 99-soarm101.rules udev 规则"; fi

echo "== 结论 =="
if [ "$FAIL" -ne 0 ]; then echo "  ✗ 有阻塞项（FAIL），按上面提示修复后再运行 first-contact.sh"; exit 1; fi
if [ "$WARN" -ne 0 ]; then echo "  ⚠ 基本就绪，但仍有警告项"; exit 0; fi
echo "  ✓ 环境就绪"; exit 0
