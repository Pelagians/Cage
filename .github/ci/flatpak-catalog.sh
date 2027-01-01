#!/bin/bash
# Both native desktop jobs require a real composition, even on minimal images.
set -euo pipefail
uname -m
getconf PAGESIZE
appstreamcli compose --version
test_id=tests/test_desktop_export.py::test_compose_shared_flatpak_catalog
python -m pytest -v --color=no "$test_id" | tee "$RUNNER_TEMP/catalog.log"
grep -Fq "$test_id PASSED" "$RUNNER_TEMP/catalog.log"

# GI is provided for the distro interpreter only. Require the signed import on both hosts.
test_id=tests/test_flatpak_install.py::test_signed_local_preview_import
CAGE_NATIVE_COMPONENT_TESTS=1 /usr/bin/python3 -m pytest -v --color=no "$test_id" | tee "$RUNNER_TEMP/preview.log"
grep -Fq "$test_id PASSED" "$RUNNER_TEMP/preview.log"
