set -eu
echo "[cage] Install Chocolatey packages"
wine_prefix="${WINEPREFIX:-$HOME/.wine}"
choco_exe="${CFW_CHOCOLATEY_PREFIX_PATH:?CFW Chocolatey interface is missing}"
choco_exe_win="${CFW_CHOCOLATEY_WINDOWS_PATH:?CFW Chocolatey interface is missing}"
choco_launcher=("${CFW_CHOCOLATEY_PACKAGE_LAUNCHER:?CFW Chocolatey package launcher is missing}" "$choco_exe_win")
export ChocolateyInstall='C:\ProgramData\chocolatey'
export ChocolateyToolsLocation='C:\tools'
diagnostic_json="${CAGE_BUNDLE_MOUNT:-/opt/cage}/metadata/chocolatey-diagnostic.json"
if [ ! -f "$choco_exe" ]; then
  echo "[cage] ERROR: choco.exe is missing before package install: $choco_exe"
  exit 1
fi
choco_diag_status="$(python3 - "$diagnostic_json" <<'PY'
import json
import sys
from pathlib import Path
print(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")).get("status", "failed"))
PY
)"
if [ "$choco_diag_status" != "passed" ]; then
  echo "[cage] ERROR: refusing package install because Chocolatey diagnostics did not pass: $choco_diag_status"
  exit 69
fi
logs_dir="${CAGE_BUNDLE_MOUNT:-/opt/cage}/logs/chocolatey"
policy_json="${CAGE_BUNDLE_MOUNT:-/opt/cage}/metadata/chocolatey-feature-policy.json"
mkdir -p "$logs_dir"
policy_status="$(python3 - "$policy_json" <<'PY'
import json
import sys
from pathlib import Path
print(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")).get("status", "failed"))
PY
)"
if [ "$policy_status" != "passed" ]; then
  echo "[cage] ERROR: refusing package install because Chocolatey feature policy did not pass: $policy_status"
  exit 70
fi
echo "[cage] Installing Chocolatey packages: {{PACKAGE_ARGS}}"
choco_working_directory="$wine_prefix/drive_c"
test -d "$choco_working_directory"
cd "$choco_working_directory"
# Selkies desktop interposers are native Linux session concerns and include
# 64-bit-only libraries that must not be inherited by Wine's 32-bit children.
unset LD_PRELOAD
{{CHOCOLATEY_IDENTITY_CHECK}}

set +e
if {{EXACT_INSTALL}}; then
  install_packages() (
    {{CHOCOLATEY_IDENTITY_CHECK}}
    if [[ -n "${CAGE_CHOCOLATEY_VERIFIED_FEED:-}" ]]; then
      drive="$wine_prefix/dosdevices/q:"
      test ! -e "$drive" && test ! -L "$drive" && test ! -e "$drive:" && test ! -L "$drive:" || exit 78
      ln -s -- "$CAGE_CHOCOLATEY_VERIFIED_FEED" "$drive" || exit "$?"
      trap 'unlink -- "$drive"' EXIT
      timeout "${CAGE_CHOCOLATEY_INSTALL_TIMEOUT:-1800s}" "${choco_launcher[@]}" install \
        "$@" -y --use-system-powershell -s 'Q:\' "${unofficial[@]}"
      exit "$?"
    fi
    timeout "${CAGE_CHOCOLATEY_INSTALL_TIMEOUT:-1800s}" "${choco_launcher[@]}" install \
      "$@" -y --use-system-powershell{{SOURCE_ARG}} "${unofficial[@]}"
  )
  install_rc=0
  while true; do
{{EXACT_INSTALL_COMMANDS}}
    break
  done
else
  timeout "${CAGE_CHOCOLATEY_INSTALL_TIMEOUT:-1800s}" "${choco_launcher[@]}" install \
    {{PACKAGE_ARGS}} -y --use-system-powershell{{SOURCE_ARG}} "${unofficial[@]}"
  install_rc="$?"
fi
if {{EXACT_INSTALL}} && [ "$install_rc" -eq 0 ]; then
  {{CHOCOLATEY_IDENTITY_CHECK}}
  inventory="$logs_dir/${CAGE_CHOCOLATEY_EVIDENCE_NAME:-chocolatey-package-evidence.json}.inventory"
  timeout "${CAGE_CHOCOLATEY_VERIFY_TIMEOUT:-120s}" \
    "${CFW_CHOCOLATEY_QUERY_LAUNCHER:?}" "$choco_exe_win" list --limit-output "${unofficial[@]}" > "$inventory"
  install_rc="$?"
  if [ "$install_rc" -eq 0 ]; then
    python3 - "$inventory" '{{EXACT_VERSIONS_JSON}}' <<'PY'
import json
from pathlib import Path
import sys

rows = [row.casefold() for row in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()]
for package, version in json.loads(sys.argv[2]).items():
    matches = [row for row in rows if row.startswith(package.casefold() + "|")]
    if matches != [f"{package}|{version}".casefold()]:
        raise SystemExit(f"Chocolatey inventory does not match exact request {package} {version}")
PY
    install_rc="$?"
  fi
fi
timeout "${CAGE_CHOCOLATEY_SETTLE_TIMEOUT:-120s}" wineserver -w
settle_rc="$?"
# The qualified package launcher is wineconsole: its GUI output need not reach
# the parent log. Retain bounded native Chocolatey diagnostics on failure,
# without retrying the command or changing its exit status.
if [ "$install_rc" -ne 0 ] || [ "$settle_rc" -ne 0 ]; then
  package_log="$(dirname "$choco_exe")/logs/chocolatey.log"
  if [ -f "$package_log" ] && [ ! -L "$package_log" ]; then
    tail -c 1048576 "$package_log" > "$logs_dir/package-install-failure.log"
  fi
fi
lib_dir="$(dirname "$choco_exe")/lib"
evidence_dir="${CAGE_BUNDLE_MOUNT:-/opt/cage}/metadata"
helper_path="$(mktemp)"
printf '%s' '{{PACKAGE_EVIDENCE_HELPER_BASE64}}' | base64 -d > "$helper_path"
python3 "$helper_path" --lib "$lib_dir" --output "$evidence_dir/${CAGE_CHOCOLATEY_EVIDENCE_NAME:-chocolatey-package-evidence.json}" \
  --requested '{{REQUESTED_PACKAGES_JSON}}' --install-rc "$install_rc" --settle-rc "$settle_rc" \
  --source-url '{{PACKAGE_SOURCE}}'
query_rc="$?"
rm -f "$helper_path"
if [ "$install_rc" -ne 0 ]; then
  cp "$(dirname "$choco_exe")/logs/chocolatey.log" "$logs_dir/failed-package-install.log" || :
  exit "$install_rc"
fi
if [ "$settle_rc" -ne 0 ]; then
  exit "$settle_rc"
fi
if [ "$query_rc" -ne 0 ]; then
  exit "$query_rc"
fi
set -e
echo "[cage] Chocolatey package install and evidence completed"
