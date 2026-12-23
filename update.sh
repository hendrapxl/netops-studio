#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${APP_DIR}"

if ! command -v git >/dev/null 2>&1; then
  echo "Error: git not found in PATH." >&2
  exit 1
fi

PYTHON_BIN="$(command -v python3 || command -v python)"
if [[ -z "${PYTHON_BIN}" ]]; then
  echo "Error: python3 not found in PATH." >&2
  exit 1
fi

echo "[1/2] Pulling latest updates from GitHub (local data/ is preserved)..."
git pull --ff-only origin main

echo "[2/2] Updating Python dependencies..."
"${PYTHON_BIN}" -m pip install -r "${APP_DIR}/requirements.txt"

echo ""
echo "Updated safely - your local data/ folder was preserved."
echo "Restart NetOps Studio with: ./start.sh"
