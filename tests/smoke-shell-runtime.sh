#!/bin/bash
# Exercise Wine through Cage's real inherited /init and consumer hook.
set -Eeuo pipefail
engine=${CONTAINER_ENGINE:-docker}
image=${1:?image required}
# Pin the shared test contract separately from the production Shell image.
shell_revision=${PELAGIAN_SHELL_CONFORMANCE_COMMIT:-0ceaa7c012367e0999c14f7f715726213f138723}
shell_source=$(mktemp -d)
git -C "$shell_source" init -q
git -C "$shell_source" fetch -q --depth 1 https://github.com/Pelagians/pelagian-shell.git "$shell_revision"
test "$(git -C "$shell_source" rev-parse FETCH_HEAD)" = "$shell_revision"
git -C "$shell_source" checkout -q --detach FETCH_HEAD
conformance="$shell_source/tests/consumer-conformance"
name="cage-shell-smoke-$$"
phase=graphicsStartup
record_phase() {
    if [[ -n "${CAGE_GRAPHICS_EVIDENCE:-}" && -n "$phase" ]]; then
        printf '%s\t%s\n' "$phase" "$1" >> "$CAGE_GRAPHICS_EVIDENCE"
    fi
}
# shellcheck disable=SC2317,SC2329
cleanup() {
    result=$?
    trap - EXIT
    if (( result != 0 )); then
        record_phase FAIL
        "$engine" logs "$name" >&2 || true
        # The container shell expands diagnostic paths.
        # shellcheck disable=SC2016
        "$engine" exec "$name" sh -c 'for f in /config/.local/state/pelagian-shell/*.log; do test ! -f "$f" || tail -n 80 "$f"; done' >&2 || true
    fi
    "$engine" rm -f "$name" >/dev/null 2>&1 || true
    "$engine" volume rm -f "$name-config" >/dev/null 2>&1 || true
    rm -rf "$shell_source"
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
# Expanded inside the consumer's session, not by the host.
# shellcheck disable=SC2016
script='set -Eeuo pipefail
export WINEPREFIX=/tmp/cage-prefix/shell-smoke
mkdir -p "$WINEPREFIX"
export WINEDLLOVERRIDES="mscoree,mshtml="
wineboot --init
/usr/local/libexec/cage-select-wine-graphics
wine reg query "HKCU\Control Panel\Colors" /v Window | grep -q "24 26 29"
exec wine notepad'
encoded=$(printf '%s' "$script" | base64 -w0)
"$engine" volume create "$name-config" >/dev/null
"$engine" run -d --name "$name" --shm-size=2g \
    --env "PUID=$(id -u)" --env "PGID=$(id -g)" \
    --env CAGE_SESSION_MODE=selkies --env CAGE_WINE_GRAPHICS=xwayland \
    --env "CAGE_LAUNCH_SCRIPT_B64=$encoded" \
    --env SELKIES_MANUAL_WIDTH=1920 --env SELKIES_MANUAL_HEIGHT=1080 \
    --volume "$name-config:/config" "$image" >/dev/null
"$engine" cp "$conformance/verify-shell-session.py" "$name:/tmp/verify-shell-session.py"
CONTAINER_ENGINE="$engine" "$conformance/start-shell-stream.sh" "$name" "$shell_source/tests/selkies-smoke-client.py"
"$engine" exec "$name" sh -c '
    test "$XDG_RUNTIME_DIR" = /run/pelagian-shell
    test -S /run/pelagian-shell/labwc.sock
    test -S /run/pelagian-shell/bus
    test -S /run/pelagian-shell/wayland-1
'
record_phase PASS
phase=graphicsReadiness
"$engine" exec --user abc "$name" python3 /tmp/verify-shell-session.py notepad
record_phase PASS
if [[ -n "${CAGE_GRAPHICS_EVIDENCE:-}" ]]; then
    phase=graphicsInteraction
    interaction=0
    "$engine" cp "$(dirname "$0")/probes/runtime-graphics-interaction.py" "$name:/tmp/cage-graphics-interaction.py"
    timeout 35 "$engine" exec --user abc "$name" /lsiopy/bin/python /tmp/cage-graphics-interaction.py || interaction=$?
    if (( interaction == 0 )); then record_phase PASS; else record_phase FAIL; fi
    phase=graphicsShutdown
    timeout 25 "$engine" stop --time 15 "$name"
    test "$("$engine" inspect --format '{{.State.ExitCode}}' "$name")" = 0
    "$engine" logs "$name" 2>&1 | grep -F 'All desktop processes terminated cleanly.'
    record_phase PASS
    if (( interaction != 0 )); then
        # Interaction was recorded separately; cleanup must not overwrite
        # a proven shutdown merely because input failed.
        phase=
        exit "$interaction"
    fi
fi
printf 'Cage Wine shell smoke: PASS image=%s engine=%s\n' "$image" "$engine"
