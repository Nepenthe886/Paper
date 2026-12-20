#!/usr/bin/env bash
# 安装并启动 Ollama 的用户级 systemd 服务（无需 sudo，运行用户 nepenthe）。
# 模型目录 / 运行时路径固定在 service/ollama.service 中，改路径请编辑该 unit。
# 用法: bash scripts/install_user_service.sh [--no-start]
set -euo pipefail

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_SRC="$BASE/service/ollama.service"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_DST="$UNIT_DIR/ollama.service"
NO_START=0
[ "${1:-}" = "--no-start" ] && NO_START=1

if [ ! -x "$BASE/ollama/bin/ollama" ]; then
  echo "[错误] 未找到 $BASE/ollama/bin/ollama，请先下载并解压 Ollama 运行时" >&2
  exit 1
fi
mkdir -p "$UNIT_DIR"
install -m 644 "$UNIT_SRC" "$UNIT_DST"
echo "[信息] 已安装 unit: $UNIT_DST"
systemctl --user daemon-reload
if [ "$NO_START" = "1" ]; then
  systemctl --user enable ollama
  echo "[信息] 已 enable（未启动）"
else
  systemctl --user enable --now ollama
  sleep 2
  systemctl --user --no-pager status ollama || true
  echo "[信息] 服务已启动: systemctl --user status ollama"
fi
