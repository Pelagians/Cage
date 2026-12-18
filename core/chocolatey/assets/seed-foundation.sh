set -eu

echo "[cage] Seed verified foundation prefix"
module_cache="${CAGE_MODULE_CACHE_DIR:-/tmp/cage-module-cache}"
bundle_root="${CAGE_BUNDLE_MOUNT:-/opt/cage}"
runtime_cache="$module_cache/foundation/{{CAGE_FOUNDATION_PROFILE_KEY}}"
archive="$runtime_cache/foundation-prefix.tar.gz"
evidence="$runtime_cache/foundation-evidence.json"
manifest="$runtime_cache/foundation-manifest.json"
profile="$runtime_cache/runtime-profile.json"
helper="$runtime_cache/runtime_artifact.py"
profile_fields_file="$runtime_cache/profile-fields.txt"
manifest_fields_file="$runtime_cache/manifest-fields.txt"
metadata="$bundle_root/metadata/foundation-evidence.json"
manifest_metadata="$bundle_root/metadata/foundation-manifest.json"
CAGE_FOUNDATION_PROFILE_BASE64='{{CAGE_FOUNDATION_PROFILE_BASE64}}'
CAGE_FOUNDATION_HELPER_BASE64='{{CAGE_FOUNDATION_HELPER_BASE64}}'

mkdir -p "$runtime_cache" "$bundle_root/metadata"
printf '%s' "$CAGE_FOUNDATION_PROFILE_BASE64" | base64 -d > "$profile.part"
mv -f "$profile.part" "$profile"
printf '%s' "$CAGE_FOUNDATION_HELPER_BASE64" | base64 -d > "$helper.part"
mv -f "$helper.part" "$helper"

python3 "$helper" profile-fields "$profile" > "$profile_fields_file"
mapfile -t profile_fields < "$profile_fields_file"
if [ "${#profile_fields[@]}" -ne 5 ]; then
  echo "[cage] ERROR: invalid foundation runtime profile field count" >&2
  exit 64
fi
runtime_id="${profile_fields[0]}"
runtime_url="${profile_fields[1]}"
evidence_url="${profile_fields[2]}"
manifest_url="${profile_fields[3]}"
manifest_sha256="${profile_fields[4]}"

fetch_or_copy_verified() {
  source="$1"
  expected="$2"
  destination="$3"
  case "$source" in
    https://*)
      cage_fetch_verified "$source" "$expected" "$destination" "$runtime_id"
      return "$?"
      ;;
    file://*)
      local_path="${source#file://}"
      cp -f "$local_path" "$destination"
      ;;
    /*)
      cp -f "$source" "$destination"
      ;;
    *)
      echo "[cage] ERROR: foundation runtime source must be https://, file://, or absolute" >&2
      exit 64
      ;;
  esac
  actual="$(sha256sum "$destination" | cut -d ' ' -f 1)"
  if [ "$actual" != "$expected" ]; then
    echo "[cage] ERROR: foundation runtime checksum mismatch: $destination" >&2
    echo "[cage] expected=$expected actual=$actual" >&2
    exit 66
  fi
}

# The pinned manifest digest is the trust root. Archive and evidence digests are
# accepted only from that verified manifest, never from independent loose fields.
if [ "$manifest_url" = file:///opt/cage-foundation/foundation-manifest.json ]; then
  manifest=/opt/cage-foundation/foundation-manifest.json
  archive=/opt/cage-foundation/foundation-prefix.tar.gz
  evidence=/opt/cage-foundation/foundation-evidence.json
  actual="$(sha256sum "$manifest" | cut -d ' ' -f 1)"
  test "$actual" = "$manifest_sha256"
else
  fetch_or_copy_verified "$manifest_url" "$manifest_sha256" "$manifest"
fi
python3 "$helper" manifest-fields "$profile" "$manifest" > "$manifest_fields_file"
mapfile -t manifest_fields < "$manifest_fields_file"
if [ "${#manifest_fields[@]}" -ne 6 ]; then
  echo "[cage] ERROR: invalid foundation manifest field count" >&2
  exit 64
fi
archive_sha256="${manifest_fields[0]}"
evidence_sha256="${manifest_fields[1]}"
export CAGE_CHOCOLATEY_WINDOWS_PATH="${manifest_fields[2]}"
foundation_chocolatey_prefix_relative="${manifest_fields[3]}"
export CAGE_CHOCOLATEY_QUERY_LAUNCHER="${manifest_fields[4]}"
export CAGE_CHOCOLATEY_PACKAGE_LAUNCHER="${manifest_fields[5]}"
export CAGE_CHOCOLATEY_PREFIX_PATH="$WINEPREFIX/$foundation_chocolatey_prefix_relative"

if [ "$manifest" != /opt/cage-foundation/foundation-manifest.json ]; then
  fetch_or_copy_verified "$runtime_url" "$archive_sha256" "$archive"
  fetch_or_copy_verified "$evidence_url" "$evidence_sha256" "$evidence"
fi

# Verification includes schema/provenance/image/Wine checks and safe extraction
# into a temporary directory. The destination prefix is replaced only after all
# members and required runtime files pass validation.
python3 "$helper" verify-extract "$profile" "$manifest" "$evidence" "$archive" "$WINEPREFIX"

test -d "$WINEPREFIX/drive_c"
test -s "$CAGE_CHOCOLATEY_PREFIX_PATH"

# The foundation archive retains the portable C: mapping but excludes Wine's host-specific Z:
# mapping (z: -> /). Recreate it only inside this ephemeral build prefix; the
# export phase removes it before copying the application bundle.
dosdevices="$WINEPREFIX/dosdevices"
mkdir -p "$dosdevices"
if [ -e "$dosdevices/z:" ] || [ -L "$dosdevices/z:" ]; then
  rm -f "$dosdevices/z:"
fi
ln -s / "$dosdevices/z:"

cp -f "$evidence" "$metadata.part"
mv -f "$metadata.part" "$metadata"
cp -f "$manifest" "$manifest_metadata.part"
mv -f "$manifest_metadata.part" "$manifest_metadata"
if [ -L "$WINEPREFIX/.cage-foundation" ]; then
  echo "[cage] ERROR: prepared prefix .cage-foundation metadata path must not be a symlink" >&2
  exit 66
fi
mkdir -p "$WINEPREFIX/.cage-foundation"
cp -f "$evidence" "$WINEPREFIX/.cage-foundation/foundation-evidence.json.part"
mv -f "$WINEPREFIX/.cage-foundation/foundation-evidence.json.part" "$WINEPREFIX/.cage-foundation/foundation-evidence.json"
cp -f "$manifest" "$WINEPREFIX/.cage-foundation/foundation-manifest.json.part"
mv -f "$WINEPREFIX/.cage-foundation/foundation-manifest.json.part" "$WINEPREFIX/.cage-foundation/foundation-manifest.json"
touch "$WINEPREFIX/.cage-prefix-seeded"

# Timed build steps run in a child shell. Pass only the verified interface
# fields back to the parent script after the manifest and prefix checks pass.
foundation_interface_file="${CAGE_BUNDLE_MOUNT:-/opt/cage}/build/foundation-interface.env"
umask 077
mkdir -p "$(dirname "$foundation_interface_file")"
{
  printf 'export CAGE_CHOCOLATEY_WINDOWS_PATH=%q\n' "$CAGE_CHOCOLATEY_WINDOWS_PATH"
  printf 'export CAGE_CHOCOLATEY_QUERY_LAUNCHER=%q\n' "$CAGE_CHOCOLATEY_QUERY_LAUNCHER"
  printf 'export CAGE_CHOCOLATEY_PACKAGE_LAUNCHER=%q\n' "$CAGE_CHOCOLATEY_PACKAGE_LAUNCHER"
  printf 'export CAGE_CHOCOLATEY_PREFIX_PATH=%q\n' "$CAGE_CHOCOLATEY_PREFIX_PATH"
} > "$foundation_interface_file.part"
mv -f "$foundation_interface_file.part" "$foundation_interface_file"

echo "[cage] Foundation prefix seeded"
