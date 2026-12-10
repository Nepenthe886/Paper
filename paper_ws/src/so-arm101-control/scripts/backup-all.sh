#!/usr/bin/env bash
# 只读备份所有舵机的持久设置到 STS32XX-Firmware/tools/settings/backups/<臂名>/
# 用法: ./backup-all.sh [PORT] [臂名，默认按端口推断 follower/leader]
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SOARM_REPO:-$(cd "$HERE/../.." && pwd)/STS32XX-Firmware}"
PORT="${1:-}"
if [ -z "$PORT" ]; then for d in /dev/soarm101* /dev/ttyACM* /dev/ttyUSB*; do [ -e "$d" ] && PORT="$d" && break; done; fi
ARM="${2:-}"
if [ -z "$ARM" ]; then
  case "$PORT" in
    *leader*) ARM=leader;;
    *follower*) ARM=follower;;
    *) ARM="$(basename "$PORT" | tr -c 'a-zA-Z0-9_-' '_')";;
  esac
fi
if [ -z "$PORT" ]; then echo "✗ 未发现串口设备"; exit 1; fi
[ -r "$PORT" ] && [ -w "$PORT" ] || { echo "✗ $PORT 权限不足（见 README「0. 串口权限」）"; exit 2; }
IDS="$(node "$HERE/read-bus.js" --port "$PORT" --ids-only)" || { echo "✗ 总线发现失败"; exit 1; }
if [ -z "$IDS" ]; then echo "✗ 未发现舵机（检查供电/接线/波特率）"; exit 1; fi
echo "发现舵机 ID: $IDS（开始逐个只读备份）"
cd "$REPO" || exit 1
OUTDIR="tools/settings/backups/$ARM"
mkdir -p "$OUTDIR"
rc=0
for id in ${IDS//,/ }; do
  echo "--- 备份 ID $id"
  NODE_OPTIONS="${NODE_OPTIONS:-} --require $HERE/lib/cli-preload.cjs" node tools/settings/cli.js backup --port "$PORT" --id "$id" --file "$OUTDIR/servo-$id.json" || rc=1
done
echo "完成（臂: $ARM）。备份目录: $REPO/$OUTDIR/"
exit $rc
