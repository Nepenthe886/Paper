#!/usr/bin/env bash
# 手动示教记录姿态：会先关闭力矩，机械臂将失去支撑，必须用手扶住！
# 用法: ./record-poses.sh <IDs> [PORT]    例如: ./record-poses.sh 1,2,3,4,5,6 /dev/ttyACM0
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"
IDS="${1:-}"; PORT="${2:-}"
if [ -z "$IDS" ]; then echo "用法: $0 <IDs> [PORT]   例如: $0 1,2,3,4,5,6 /dev/ttyACM0"; exit 2; fi
if [ -z "$PORT" ]; then for d in /dev/soarm101* /dev/ttyACM* /dev/ttyUSB*; do [ -e "$d" ] && PORT="$d" && break; done; fi
if [ -z "$PORT" ]; then echo "✗ 未发现串口设备"; exit 1; fi
cat <<WARN
⚠ 即将关闭舵机力矩，机械臂会失去支撑掉下来。
  1) 先用手扶住机械臂，确认周围无障碍、电源稳定；
  2) 记录过程中手动摆姿，按 Enter 捕获；输入 done 结束。
WARN
read -r -p "确认继续？输入 yes: " a
[ "$a" = "yes" ] || { echo "已取消"; exit 1; }
cd "$REPO" || exit 1
export NODE_OPTIONS="${NODE_OPTIONS:-} --require $HERE/lib/cli-preload.cjs"
exec node tools/poses/record.js --port "$PORT" --ids "$IDS"
