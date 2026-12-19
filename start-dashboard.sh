#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$ROOT/trade-leads"
PY="$(command -v python3 || command -v python)"
exec "$PY" "$ROOT/skills/trade-lead-hunter/scripts/dashboard.py" --root "$ROOT/trade-leads" "$@"
