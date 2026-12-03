#!/usr/bin/env bash
# Run after qualify-apps.sh; all mutations happen on disposable prefix copies.
set -Eeuo pipefail
umask 077
proof="${1:?qualification directory}"
mode="${2:-run}"
files=(receipt-files.json 7zip-uninstall.log jq-uninstall.log jq-upgrade.log)
policy="$(sha256sum -- "${BASH_SOURCE[0]}")"
checksums() {
    printf '%s  qualify-mono-lifecycle.sh\n' "${policy%% *}"
    sha256sum "${files[@]}"
}
cd "$proof"
if [[ "$mode" == check ]]; then
    for file in "${files[@]}" lifecycle.sha256; do
        [[ -f "$file" && ! -L "$file" ]] || exit 1
    done
    checksums | cmp - lifecycle.sha256
    exit
fi
[[ "$mode" == run ]]

temporary="$(mktemp -d "$PWD/.lifecycle.XXXXXX")"
trap 'rm -rf -- "$temporary"' EXIT
old=30ee9de1d2e37c70b0729eeaca57570ec2ac2435605a7e75f6c4e6abe26503aba307d54413e096575e55182f62aa8b05fe33f3b7ed2b9dff4d776a51979f1ee5
new="$(jq -er '.modules[0].install.packages[0].sha512' jq.json)"
[[ "$new" =~ ^[0-9a-f]{128}$ ]]

for trial in 7zip-uninstall jq-uninstall jq-upgrade; do
    task="$temporary/$trial"
    mkdir "$task"
    network=none
    case "$trial" in
        7zip-uninstall) app=7zip package=7zip.install version=26.6.0 ;;
        jq-uninstall|jq-upgrade) app=jq package=jq version=1.8.1 ;;
    esac
    build="$app.build.json"
    bundle="$(jq -er .bundle "$build")"
    image="$(jq -er .baseImage "$build")"
    sha256sum "$bundle"/metadata/cfw-runtime{,-manifest}.json "$bundle"/prefix/{user,system}.reg > "$task/seed.sha256"
    cp -a --reflink=auto "$bundle/prefix" "$task/prefix"
    if [[ "$trial" == jq-upgrade ]]; then
        # Work entirely in this clone. The public install scripts still need
        # bridge networking for their checksummed upstream executables.
        network=bridge
        feed="$task/prefix/drive_c/CageFeed"
        mkdir "$feed"
        cp "$bundle/prefix/drive_c/ProgramData/chocolatey/lib/jq/jq.nupkg" "$feed/jq.1.8.1.nupkg"
        curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
            --max-time 120 --output "$feed/jq.1.7.1.nupkg" \
            https://community.chocolatey.org/api/v2/package/jq/1.7.1 > jq-upgrade.log 2>&1
        printf '%s  %s\n' "$old" "$feed/jq.1.7.1.nupkg" "$new" "$feed/jq.1.8.1.nupkg" |
            sha512sum --strict -c - >> jq-upgrade.log
    else
        : > "$trial.log"
    fi
    cat > "$task/run.sh" <<'SH'
set -Eeuo pipefail
export HOME=/work/home WINEPREFIX=/work/prefix WINEDEBUG=-all
export ChocolateyInstall='C:\ProgramData\chocolatey' PWSH_PATH='C:\Program Files\PowerShell\7\pwsh.exe'
mkdir "$HOME"
trap 'wineserver -k || :' EXIT
xset q >/dev/null
cd "$WINEPREFIX/drive_c"
choco='C:\ProgramData\chocolatey\choco.exe'
lib=ProgramData/chocolatey/lib
shim=ProgramData/chocolatey/bin/jq.exe
exec_windows() {
    printf '%s\r\n' '@echo off' 'cd /d C:\ || exit /b 91' "$1 > C:\CageResult.txt 2>&1" \
        'set "rc=%errorlevel%"' '>C:\CageStatus.txt echo %rc%' 'exit /b %rc%' > CageCommand.cmd
    local status=0
    timeout --kill-after=10s 150 wineconsole cmd /d /c 'C:\CageCommand.cmd' || status=$?
    tr -d '\r' < CageResult.txt | tee CageUnixResult.txt
    printf 'exit unix=%s windows=%s\n' "$status" "$(tr -d '\r\n' < CageStatus.txt)"
    test "$status" = 0
    grep -Fxq 0 <(tr -d '\r' < CageStatus.txt)
}
package="$1" version="$2"
inventory="\"$choco\" list --exact $package --allow-unofficial-build --limit-output"
flags='-y --use-system-powershell --allow-unofficial-build'
remove_package() {
    exec_windows "\"$choco\" uninstall $package $flags"
    exec_windows "$inventory"
    test ! -s CageUnixResult.txt
    test ! -e "$lib/$package"
    if [[ "$package" == jq ]]; then
        test ! -e "$shim"
        test ! -e "${shim%.exe}.shim"
    else
        test ! -e 'Program Files/7-Zip/7z.exe'
        local status=0
        timeout 40 wine reg query 'HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\7-Zip' || status=$?
        test "$status" = 1
    fi
}
inspect_jq() {
    exec_windows "$inventory"
    grep -Fxq "jq|$1" CageUnixResult.txt
    printf '%s  %s\n' "$2" "$lib/jq/jq.nupkg" | sha512sum --strict -c -
    exec_windows 'C:\ProgramData\chocolatey\bin\jq.exe --version'
    grep -Fxq "jq-$1" CageUnixResult.txt
}
exec_windows "$inventory"
grep -Fxq "$package|$version" CageUnixResult.txt
if [[ -d CageFeed ]]; then
    remove_package
    exec_windows "\"$choco\" install jq --version 1.7.1 --source C:\\CageFeed $flags"
    inspect_jq 1.7.1 "$3"
    before="$(sha256sum "$lib/jq/tools/jq.exe")"
    exec_windows "\"$choco\" upgrade jq --version 1.8.1 --source C:\\CageFeed $flags"
    inspect_jq 1.8.1 "$4"
    printf '%s  %s\n' '23cb60a1354eed6bcc8d9b9735e8c7b388cd1fdcb75726b93bc299ef22dd9334' \
        "$lib/jq/tools/jq.exe" | sha256sum --strict -c -
    # The deterministic shim can stay byte-identical when its target path
    # is unchanged. Check the payload changed and the shim ran the new one.
    [[ "$(sha256sum "$lib/jq/tools/jq.exe")" != "$before" ]]
fi
remove_package
timeout 45 wineboot --shutdown
timeout 45 wineserver -w
SH
    podman run --rm --pull=never --network="$network" --read-only --userns=keep-id \
        --cap-drop=ALL --security-opt=no-new-privileges --http-proxy=false --image-volume=ignore \
        --tmpfs /tmp:rw,exec,mode=1777 --volume "$task:/work:Z" --entrypoint /bin/bash "$image" -ec '
        xvfb-run -a -s "-screen 0 1024x768x24 -nolisten tcp" /bin/bash /work/run.sh "$@"
        exit "$?"
    ' lifecycle "$package" "$version" "$old" "$new" >> "$trial.log" 2>&1
    sha256sum --strict -c "$task/seed.sha256" >> "$trial.log"
done
checksums > "$temporary/lifecycle.sha256"
mv -- "$temporary/lifecycle.sha256" lifecycle.sha256
