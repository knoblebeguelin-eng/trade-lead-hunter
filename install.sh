#!/usr/bin/env bash
# Install the trade-lead-hunter skill into AI coding agents.
#   ./install.sh                       # all agents (claude, codex, antigravity, ~/.agents)
#   ./install.sh --with-maps           # also install Playwright + Chromium for Google Maps
#   ./install.sh claude codex          # selected agents only
#   PROJECT=/path/to/repo ./install.sh # project level (.agents/skills + .claude/skills)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
SRC="$ROOT/skills/trade-lead-hunter"
NAME="trade-lead-hunter"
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

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [[ -z "$PY" ]]; then
  echo "WARNING: python3 (3.9+) not found. Install Python from https://www.python.org/downloads/"
elif [[ "$WITH_MAPS" -eq 1 ]]; then
  "$PY" -m pip install -r "$ROOT/requirements-maps.txt"
  "$PY" -m playwright install chromium
fi

echo "Done. Start visual CRM dashboard anytime with: ./start-dashboard.sh"
