#!/usr/bin/env bash
# SO-ARM101 本地控制台启动脚本
#   ./start.sh            真实硬件 · 只读模式（默认）；在页面右上角点「解锁运动」即可校准/遥操作
#   ./start.sh --mock     模拟模式（无硬件安全演示）
# 进阶（一般不需要）：--port 8231 --host 0.0.0.0 --allow-motion（启动即解锁）
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"
# 结束本应用之前的实例，避免旧版本占着端口/浏览器连到旧页面
if pkill -f 'server/index[.]mjs' 2>/dev/null; then
  echo "已停止旧的本地控制台实例"
  sleep 0.4
fi
exec node "$APP_DIR/server/index.mjs" "$@"
