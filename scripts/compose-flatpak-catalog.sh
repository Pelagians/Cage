#!/usr/bin/env bash
# Compose one staged shared app before flatpak build-export. Publisher only.
set -euo pipefail
files=$(realpath -e -- "${1:?path to the staged files directory}")
id=${2:?Flatpak app ID}
if [[ ! $id =~ ^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$ ]]; then
    echo "Expected a Flatpak application ID" >&2
    exit 2
fi
desktop-file-validate "$files/share/applications/$id.desktop"
appstreamcli validate --no-net "$files/share/metainfo/$id.metainfo.xml"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
appstreamcli compose --no-net --prefix=/ --origin="$id" --result-root="$tmp" \
    --icon-policy=64x64=cached,128x128=cached "$files"
src=$tmp/share/swcatalog
dest=$files/share/app-info
for size in 64x64 128x128; do
    install -Dm644 "$src/icons/$id/$size/$id.png" "$dest/icons/flatpak/$size/$id.png"
done
install -Dm644 "$src/xml/$id.xml.gz" "$dest/xmls/$id.xml.gz"
