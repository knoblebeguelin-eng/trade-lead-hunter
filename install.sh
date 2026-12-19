#!/usr/bin/env bash
# Install the trade-lead-hunter skill into AI coding agents.
#   ./install.sh                 # all agents (user level)
#   ./install.sh claude codex    # selected agents
#   PROJECT=/path/to/repo ./install.sh   # project level (.agents/skills + .claude/skills)
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)/skills/trade-lead-hunter"
NAME="trade-lead-hunter"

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
  targets=("$@"); [[ ${#targets[@]} -eq 0 ]] && targets=(claude codex antigravity)
  for t in "${targets[@]}"; do
    case "$t" in
      claude) copy_skill "$HOME/.claude/skills" ;;
      codex) copy_skill "$HOME/.codex/skills" ;;
      antigravity) copy_skill "$HOME/.gemini/config/skills" ;;
      *) echo "unknown target: $t" >&2; exit 1 ;;
    esac
  done
fi
command -v python3 >/dev/null || echo "WARNING: python3 not found"
echo "Done. Optional Google Maps source: pip install playwright && python3 -m playwright install chromium"
