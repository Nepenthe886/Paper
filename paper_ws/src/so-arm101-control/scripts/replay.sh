#!/usr/bin/env bash
# 回放记录好的姿态（会驱动机械臂运动！）
# 用法: ./replay.sh POSES.json [--run] [--legacy] [--port PORT] [--speed N]
#   不带 --run 只做只读预览（推荐先预览）
#   --legacy 用于原厂 3.10 固件；默认 replay 需要 Robonine v9 扩展固件
#   首次运行会生成 tools/poses/replay.local.json，需先编辑 followerPort 与 profiles
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"
POSES="${1:-}"; [ $# -gt 0 ] && shift
[ -n "$POSES" ] || { echo "用法: $0 POSES.json [--run] [--legacy] [--port PORT] [--speed N]"; exit 2; }
RUN=0; LEGACY=0; PORT=""; PASS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --run) RUN=1; shift;;
    --legacy) LEGACY=1; shift;;
    --port) PORT="$2"; shift 2;;
    *) PASS+=("$1"); shift;;
  esac
done
cd "$REPO" || exit 1
[ -f "$POSES" ] || { echo "✗ 找不到姿态文件: $POSES"; exit 1; }
if [ "$LEGACY" -eq 1 ]; then
  [ "$RUN" -eq 1 ] && echo "⚠ 即将回放并驱动机械臂（legacy 模式）" || echo "（只读预览，不会运动）"
  export NODE_OPTIONS="${NODE_OPTIONS:-} --require $HERE/lib/cli-preload.cjs"
  exec node tools/poses/legacy.js "$POSES" ${PORT:+--port "$PORT"} ${RUN:+--run} "${PASS[@]}"
fi
CONFIG=tools/poses/replay.local.json
if [ ! -f "$CONFIG" ]; then
  if ! cp tools/poses/replay.example.json "$CONFIG" 2>/dev/null; then
    echo "✗ 无法创建 $CONFIG（目录只读？请手动执行: cp tools/poses/replay.example.json $CONFIG）"
    exit 1
  fi
  echo "已生成 $CONFIG"
  echo "请先编辑 followerPort 和 profiles（每个电机的 profile），再重新运行本脚本。"
  exit 1
fi
[ "$RUN" -eq 1 ] && echo "⚠ 即将回放并驱动机械臂：Ctrl+C 只是中断，不是急停，请手放电源/急停附近" || echo "（只读预览，不会运动）"
export NODE_OPTIONS="${NODE_OPTIONS:-} --require $HERE/lib/cli-preload.cjs"
exec node tools/poses/replay-cli.js "$CONFIG" "$POSES" ${RUN:+--run} "${PASS[@]}"
