#!/bin/bash
# Run the same installed Notepad++ proof in each native desktop job.
set -euo pipefail
if command -v wine || command -v cage; then
    echo "Flatpak consumer requires a host without Wine or Cage" >&2
    exit 1
fi
CAGE_TEST_EVIDENCE="$1" exec python scripts/test-flatpak.py "$2"
