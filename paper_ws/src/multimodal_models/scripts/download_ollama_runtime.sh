#!/usr/bin/env bash
# 下载 Ollama 0.40.24 Linux x86_64 官方运行时压缩包（分块并行 + 多镜像回退）。
# 用法: bash scripts/download_ollama_runtime.sh
set -euo pipefail

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DL="$BASE/.downloads"
OUT="$DL/ollama-linux-amd64-v0.40.24.tar.zst"
SIZE=1727167319
mkdir -p "$DL" "$BASE/logs"

exec python3 "$BASE/scripts/parallel_download.py" \
  --out "$OUT" --size "$SIZE" --chunks 4 \
  --url "https://gh-proxy.org/https://github.com/ollama/ollama/releases/download/v0.40.24/ollama-linux-amd64.tar.zst" \
  --url "https://github.com/ollama/ollama/releases/download/v0.40.24/ollama-linux-amd64.tar.zst" \
  --url "https://ollama.com/download/ollama-linux-amd64.tar.zst" \
  --url "https://gh-proxy.com/https://github.com/ollama/ollama/releases/download/v0.40.24/ollama-linux-amd64.tar.zst"
