#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if ! command -v codex >/dev/null || ! command -v python3 >/dev/null; then
  echo 'Python 3.11+ and the Codex CLI must be installed first. See README.md.'
  read -r -p 'Press Return to close.' _
  exit 1
fi
workspace=$(osascript -e 'POSIX path of (choose folder with prompt "Choose the project folder Terminal Genius should use:")') || exit 1
python=$(command -v python3)
if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3,11))'; then
  echo 'Python 3.11 or newer is required.'; exit 1
fi
if codex mcp get terminal-genius >/dev/null 2>&1; then
  echo 'Terminal Genius already exists in your Codex configuration. No changes made.'
else
  codex mcp add terminal-genius -- "$python" "$PWD/terminal_genius.py" --workspace "$workspace"
  echo 'Terminal Genius added. Restart Codex or open a new session.'
fi
codex mcp list
read -r -p 'Press Return to close.' _
