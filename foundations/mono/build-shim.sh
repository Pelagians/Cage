set -Eeuo pipefail
zig="${1:?verified Zig executable}"
scoop="${2:?verified Scoop source tree}"
adapter="${3:?adapter source}"
assets="$(dirname "$adapter")"
arch="${4:-x86_64}"
export SOURCE_DATE_EPOCH=0
cp "$scoop/zig/version" .
python3 "$assets/adapt-scoop.py" "$scoop/zig/shim.zig"
# Reserve the resource directory in both templates. The adapter replaces the
# placeholder in a temporary copy before atomically publishing the launcher.
printf '%s\n' 'LANGUAGE 9, 1' '103 RCDATA { 0 }' > template.rc
"$zig" rc /fo template.res template.rc
for subsystem in console windows; do
    "$zig" build-exe shim.zig template.res -target "$arch-windows-gnu" -O ReleaseSmall -fstrip \
        --subsystem "$subsystem" -l shell32 -femit-bin="shim-$subsystem.exe"
done
printf '%s\n' '101 RCDATA "shim-console.exe"' '102 RCDATA "shim-windows.exe"' > shim.rc
"$zig" rc /fo shim.res shim.rc
"$zig" cc -target "$arch-windows-gnu" -O2 -s -municode "$adapter" shim.res -o shimgen.exe
sha256sum shim-console.exe shim-windows.exe shimgen.exe
