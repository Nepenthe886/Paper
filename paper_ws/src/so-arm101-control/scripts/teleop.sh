#!/usr/bin/env bash
# 主从遥操作（leader 手摆，follower 跟随）。需要主从两条独立串口总线。
# 用法: ./teleop.sh [--run] [--port-leader P] [--port-follower P]
#   不带 --run 时只做只读预检/预览
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"
RUN=0; PRIMARY=""; SECONDARY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --run) RUN=1; shift;;
    --port-leader) PRIMARY="$2"; shift 2;;
    --port-follower) SECONDARY="$2"; shift 2;;
    *) echo "未知参数: $1"; exit 2;;
  esac
done
cd "$REPO" || exit 1
CONFIG=tools/teleoperation/controller.local.json
if [ ! -f "$CONFIG" ]; then
  if ! cp tools/teleoperation/example.json "$CONFIG" 2>/dev/null; then
    echo "✗ 无法创建 $CONFIG（目录只读？请手动执行: cp tools/teleoperation/example.json $CONFIG）"
    exit 1
  fi
  echo "已生成 $CONFIG"
  echo "请先编辑 leaderPort / followerPort / joints 映射 / profiles，再重新运行本脚本。"
  exit 1
fi
if [ -n "$PRIMARY" ] || [ -n "$SECONDARY" ]; then
  echo "提示：端口以 $CONFIG 中的 leaderPort/followerPort 为准，本脚本参数仅作记录。"
fi
[ "$RUN" -eq 1 ] && echo "⚠ 即将进入主从遥操作（follower 会跟随主臂运动）" || echo "（只读预检/预览，不会运动）"
export NODE_OPTIONS="${NODE_OPTIONS:-} --require $HERE/lib/cli-preload.cjs"
exec node tools/teleoperation/cli.js "$CONFIG" ${RUN:+--run}
