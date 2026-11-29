#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
CLI="${REPO_ROOT}/plugins/codex-enhanced/scripts/ce_cli.py"

if [[ "${1:-}" == "--uninstall" ]]; then
  shift
  exec python3 "${CLI}" uninstall "$@"
else
  exec python3 "${CLI}" install "$@"
fi
