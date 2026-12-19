#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
TLH_HOME_DIR="${TLH_HOME:-$HOME/.trade-lead-hunter}"
PY=""
if [[ -f "$TLH_HOME_DIR/python_path.txt" ]]; then
  CAND="$(cat "$TLH_HOME_DIR/python_path.txt")"
  if "$CAND" -c 'import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)' >/dev/null 2>&1; then
    PY="$CAND"
  fi
fi
if [[ -z "$PY" ]]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)' >/dev/null 2>&1; then
      PY="$(command -v "$c")"
      break
    fi
  done
fi
if [[ -z "$PY" ]]; then
  echo "[需修复] 未检测到 Python 3.9+，请先安装 Python 3.9+ 后运行 ./install.sh" >&2
  exit 2
fi
exec "$PY" "$ROOT/skills/trade-lead-hunter/scripts/dashboard.py" "$@"
