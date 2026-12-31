#!/bin/bash
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive
install -d /tmp/cage-apt/sources /tmp/cage-apt/lists /inputs/debs
printf 'deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] %s trixie main\n' \
    "$1" > /tmp/cage-apt/sources/snapshot.list
expected="$2"
shift 2
apt_config=(
    -o Dir::Etc::sourcelist=/dev/null
    -o Dir::Etc::sourceparts=/tmp/cage-apt/sources
    -o Dir::State::lists=/tmp/cage-apt/lists
    -o Acquire::Retries=2
    -o APT::Sandbox::User=root
    -o Acquire::http::Timeout=30
    -o Acquire::https::Timeout=30
)
if [[ $(dpkg --print-architecture) == amd64 ]]; then
    dpkg --add-architecture i386
else
    apt_config+=(-o Acquire::https::CaInfo=/etc/ssl/certs/ca-certificates.crt)
fi
apt-get "${apt_config[@]}" update
mapfile -t releases < <(find /tmp/cage-apt/lists -maxdepth 1 -type f -name '*_InRelease')
test "${#releases[@]}" -eq 1
printf '%s  %s\n' "$expected" "${releases[0]}" | sha256sum -c -
shopt -s nullglob
wine=(/inputs/wine/*.deb)
apt-get "${apt_config[@]}" -o Dir::Cache::archives=/inputs/debs \
    --download-only --no-install-recommends -y install "$@" "${wine[@]}"
for package in /inputs/debs/*.deb; do
    printf '%s\t' "${package##*/}"
    dpkg-deb --show --showformat='${Package}\t${Architecture}\t${Version}\n' "$package"
done > /inputs/dependencies.tsv
# Use neutral names because apt percent-encodes epochs in its archive cache.
mkdir -p /inputs/repo
index=0
for package in /inputs/debs/*.deb "${wine[@]}"; do
    index=$((index + 1))
    ln -f "$package" "/inputs/repo/$index.deb"
    dpkg-deb --field "$package"
    printf 'Filename: %s.deb\nSize: %s\nSHA256: %s\n\n' \
        "$index" "$(stat -c %s "$package")" "$(sha256sum "$package" | cut -d ' ' -f1)"
done > /inputs/repo/Packages
