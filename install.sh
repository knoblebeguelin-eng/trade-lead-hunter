#!/usr/bin/env bash
# Install the trade-lead-hunter skill into AI coding agents with component readiness checks.
#   ./install.sh                       # all agents (claude, codex, antigravity, ~/.agents)
#   ./install.sh --with-maps           # also install Playwright + Chromium for Google Maps
#   ./install.sh claude codex          # selected agents only
#   PROJECT=/path/to/repo ./install.sh # project level (.agents/skills + .claude/skills)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
SRC="$ROOT/skills/trade-lead-hunter"
NAME="trade-lead-hunter"
TLH_HOME_DIR="${TLH_HOME:-$HOME/.trade-lead-hunter}"
WITH_MAPS=0
TARGETS=()

for arg in "$@"; do
  case "$arg" in
    --with-maps) WITH_MAPS=1 ;;
    *) TARGETS+=("$arg") ;;
  esac
done

copy_skill() {
  mkdir -p "$1"
  rm -rf "$1/$NAME"
  cp -R "$SRC" "$1/$NAME"
  find "$1/$NAME" -name "__pycache__" -type d -prune -exec rm -rf {} +
  echo "  installed -> $1/$NAME"
}

if [[ -n "${PROJECT:-}" ]]; then
  copy_skill "$PROJECT/.agents/skills"
  copy_skill "$PROJECT/.claude/skills"
else
  [[ ${#TARGETS[@]} -eq 0 ]] && TARGETS=(claude codex antigravity agents)
  for t in "${TARGETS[@]}"; do
    case "$t" in
      claude) copy_skill "$HOME/.claude/skills" ;;
      codex) copy_skill "$HOME/.codex/skills" ;;
      antigravity) copy_skill "$HOME/.gemini/config/skills" ;;
      agents) copy_skill "$HOME/.agents/skills" ;;
      *) echo "unknown target: $t" >&2; exit 1 ;;
    esac
  done
fi
SKILL_STATE="成功"

PY=""
PY_VER=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    if ver="$("$c" -c 'import sys; assert sys.version_info>=(3,9); print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null)"; then
      PY="$(command -v "$c")"
      PY_VER="$ver"
      break
    fi
  fi
done

MAPS_STATE="未安装（可选，不影响基础客户管理功能）"
if [[ -n "$PY" ]]; then
  mkdir -p "$TLH_HOME_DIR"
  printf '%s\n' "$PY" > "$TLH_HOME_DIR/python_path.txt"
  PANEL_STATE="成功（Python $PY_VER: $PY）"
  if [[ "$WITH_MAPS" -eq 1 ]]; then
    if "$PY" -m pip install -r "$ROOT/requirements-maps.txt" && "$PY" -m playwright install chromium; then
      MAPS_STATE="可用"
    else
      MAPS_STATE="需修复（地图组件安装失败，不影响基础客户管理功能）"
    fi
  elif "$PY" -c 'import os,sys; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); e=p.chromium.executable_path; p.stop(); sys.exit(0 if os.path.exists(e) else 1)' >/dev/null 2>&1; then
    MAPS_STATE="可用"
  fi
else
  PANEL_STATE="需修复（未找到 Python 3.9+）"
fi

echo ""
echo "---------------- 组件就绪状态汇总 ----------------"
echo "  • 技能文件已复制 : $SKILL_STATE"
echo "  • 客户面板可启动 : $PANEL_STATE"
echo "  • 地图组件可用   : $MAPS_STATE"
echo "--------------------------------------------------"

if [[ -z "$PY" ]]; then
  echo "下一步：请先安装 Python 3.9+ (https://www.python.org/downloads/) 后重新运行 ./install.sh" >&2
  exit 2
fi
echo "核心功能已就绪！运行 ./start-dashboard.sh 打开中文可视化客户管理面板。"
