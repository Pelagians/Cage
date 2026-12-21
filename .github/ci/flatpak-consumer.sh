#!/bin/bash
# Run the same installed Notepad++ proof in each native desktop job.
set -euo pipefail
if command -v wine || command -v cage; then
    echo "Flatpak consumer requires a host without Wine or Cage" >&2
    exit 1
fi
export FLATPAK_USER_DIR="$1" CAGE_TEST_EVIDENCE="$2"
mkdir "$FLATPAK_USER_DIR"
flatpak remote-add --user flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user --noninteractive -y "$3"
flatpak list --user > "$CAGE_TEST_EVIDENCE/consumer-installed.txt"
python scripts/test-flatpak.py 2>&1 | tee "$CAGE_TEST_EVIDENCE/gui-test.log"
