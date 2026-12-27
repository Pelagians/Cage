#!/bin/bash
# Shared setup for the disposable X11, Wayland and installed OCI jobs.
set -euo pipefail
evidence=$1
shift
install=(-e)
if [[ ${1:-} == --wheel ]]; then
    install=()
    shift
fi
bash scripts/prepare-capability-ci.sh bubblewrap libseccomp2 squashfs-tools patchelf \
    flatpak podman crun uidmap slirp4netns fuse-overlayfs xvfb openbox xdotool xauth apparmor-utils "$@"
python -m pip install "${install[@]}" '.[releases]'

test "$(cat /sys/module/apparmor/parameters/enabled)" = Y
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
mkdir -p "$RUNNER_TEMP/cage-tools" "$evidence"
cp /usr/bin/bwrap "$RUNNER_TEMP/cage-tools/bwrap"
sed "s|@EXECUTABLE@|$RUNNER_TEMP/cage-tools/bwrap|g" packaging/apparmor/cage-v1-userns.profile.in \
    > "$evidence/namespace-profile.txt"
sudo apparmor_parser -r "$evidence/namespace-profile.txt"
echo "$RUNNER_TEMP/cage-tools" >> "$GITHUB_PATH"

uname -a > "$evidence/kernel.txt"
cat /etc/os-release > "$evidence/os-release.txt"
for tool in podman crun flatpak bwrap; do
    "$tool" --version > "$evidence/$tool-version.txt"
done
/usr/bin/python3 --version > "$evidence/native-python-version.txt"
dpkg-query -W libseccomp2 > "$evidence/libseccomp-version.txt"
