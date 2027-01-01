#!/bin/bash
# Both native desktop jobs require a real composition, even on minimal images.
set -euo pipefail
uname -m
getconf PAGESIZE
appstreamcli compose --version
test_id=tests/test_desktop_export.py::test_compose_shared_flatpak_catalog
python -m pytest -v --color=no "$test_id" | tee "$RUNNER_TEMP/catalog.log"
grep -Fq "$test_id PASSED" "$RUNNER_TEMP/catalog.log"
