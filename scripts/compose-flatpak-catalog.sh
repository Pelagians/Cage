#!/usr/bin/env bash
# Compose one staged shared app before flatpak build-export. Publisher only.
set -euo pipefail
files=$(realpath -e -- "${1:?path to the staged files directory}")
id=${2:?Flatpak app ID}
if [[ ! $id =~ ^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*){2,}$ ]]; then
    echo "Expected a Flatpak application ID" >&2
    exit 2
fi
require_file() {
    if [[ ! -f $1 || -L $1 || ! -s $1 ]]; then
        echo "Expected a nonempty regular file: $1" >&2
        exit 1
    fi
}
require_file "$files/share/applications/$id.desktop"
require_file "$files/share/metainfo/$id.metainfo.xml"
theme=$files/share/icons/hicolor
sizes=(64x64 128x128)
if [[ -e $theme/scalable/apps/$id.svg || -L $theme/scalable/apps/$id.svg ]]; then
    require_file "$theme/scalable/apps/$id.svg"
else
    for size in "${sizes[@]}"; do
        require_file "$theme/$size/apps/$id.png"
    done
fi
desktop-file-validate "$files/share/applications/$id.desktop"
appstreamcli validate --no-net "$files/share/metainfo/$id.metainfo.xml"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
appstreamcli compose --no-net --prefix=/ --origin="$id" --result-root="$tmp" \
    --icon-policy=64x64=cached,128x128=cached "$files"
src=$tmp/share/swcatalog
# Check the complete set before replacing any staged file.
require_file "$src/xml/$id.xml.gz"
for size in "${sizes[@]}"; do
    require_file "$src/icons/$id/$size/$id.png"
done
dest=$files/share/app-info
for size in "${sizes[@]}"; do
    install -Dm644 "$src/icons/$id/$size/$id.png" "$dest/icons/flatpak/$size/$id.png"
done
install -Dm644 "$src/xml/$id.xml.gz" "$dest/xmls/$id.xml.gz"
