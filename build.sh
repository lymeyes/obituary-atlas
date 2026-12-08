#!/usr/bin/env bash
# 兼容入口 · 已废弃
# 请改用 ./rebuild.sh（四端全链路编排）
echo "[注意] build.sh 已废弃，自动转发到 rebuild.sh（全链路）" >&2
echo "[提示] 用法：./rebuild.sh [--push] [--step notes] [--dry]" >&2
exec "$(dirname "$0")/rebuild.sh" "$@"
