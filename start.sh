#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${1:-127.0.0.1}"
PORT="${2:-8899}"

PYTHON_BIN="$(command -v python3 || command -v python)"
if [[ -z "${PYTHON_BIN}" ]]; then
  echo "Error: python3 not found in PATH." >&2
  exit 1
fi

mkdir -p "${APP_DIR}/logs"
exec "${PYTHON_BIN}" -u "${APP_DIR}/server.py" --host "${HOST}" --port "${PORT}"
