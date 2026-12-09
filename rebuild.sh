#!/usr/bin/env bash
# 驾鹤集 · 唯一重建入口
# 用法:
#   ./rebuild.sh              # 全链路：建库→笔记→阅读器→星图→站点（不推送）
#   ./rebuild.sh --push       # 上面全部 + 推送 master / gh-pages
#   ./rebuild.sh --step notes # 只跑单步（db|merge|notes|reader|star|site|push）
#   ./rebuild.sh --dry        # 只打印命令，不执行
#
# 设计：所有输出路径在此集中定义并显式传参，不依赖各脚本的默认值
# （历史坑：gen_obsidian_notes.py 默认值指向不存在的 Noteshelf 路径）
set -e
cd "$(dirname "$0")"
ROOT="$(pwd)"

# ===== 单一路径真源 =====
# 2026-12-09 收敛：三端输出统一落到 Bookshelf/驾鹤集/ 一个目录
DB="$ROOT/data/jiaheji.db"
JH="$HOME/Obsidian/Bookshelf/驾鹤集"
NOTES="$JH/名人逝世"
READER="$JH/阅读器"
STAR="$JH/星图/data"
SITE="$ROOT/out/site"

DRY=0; PUSH=0; STEP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --push)  PUSH=1; shift ;;
    --dry)   DRY=1; shift ;;
    --step)  STEP="$2"; shift 2 ;;
    -h|--help) head -12 "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 1 ;;
  esac
done

run() {
  if [ "$DRY" = 1 ]; then
    echo "[DRY] $*"
  else
    echo ">>> $*"
    "$@"
  fi
}

step_db()    { echo "[1/6] 建库";     run python3 src/jiaheji/build_db.py; }
step_merge() { echo "[2/6] 合并正文"; run python3 src/jiaheji/build_db.py merge; }
step_notes() { echo "[3/6] 笔记 → $NOTES"; run python3 scripts/gen_obsidian_notes.py --out "$NOTES"; }
step_reader(){ echo "[4/6] 阅读器 → $READER"; run python3 reader/build_jiahe.py --src "$NOTES" --out "$READER"; }
step_star()  { echo "[5/6] 星图 → $STAR"; run python3 starmap/build_starmap.py --out "$STAR"; }
step_site()  { echo "[6/6] 站点 → $SITE"; run python3 src/jiaheji/render_site.py; }
step_push()  {
  echo "[发布] master + gh-pages"
  run python3 scripts/publish.py
}

case "$STEP" in
  db)     step_db ;;
  merge)  step_merge ;;
  notes)  step_notes ;;
  reader) step_reader ;;
  star)   step_star ;;
  site)   step_site ;;
  push)   step_push ;;
  "")
    step_db
    step_merge
    step_notes
    step_reader
    step_star
    step_site
    [ "$PUSH" = 1 ] && step_push
    ;;
  *) echo "未知步骤: $STEP" >&2; exit 1 ;;
esac

echo "完成。入口：$SITE/index.html"
