#!/usr/bin/env bash
# Isolated virtual outputs only. Never inherit a display or session bus.
set -euo pipefail
cd "$(dirname "$0")/.."
home="$(mktemp -d)"
trap 'rm -rf -- "$home"' EXIT
cat >"$home/sway.conf" <<'EOF'
xwayland disable
output HEADLESS-1 mode 960x640 pos 0 0
output HEADLESS-2 mode 960x640 pos 960 0
output HEADLESS-1 bg #33aa55 solid_color
output HEADLESS-2 bg #ad2266 solid_color
EOF
env -i HOME="$home" XDG_RUNTIME_DIR="$home" PATH="$PATH" LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}" \
    LANG=C.UTF-8 WLR_BACKENDS=headless WLR_HEADLESS_OUTPUTS=2 WLR_RENDERER=pixman \
    XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=sway QT_QPA_PLATFORM=wayland \
    DBUS_SESSION_BUS_ADDRESS="unix:path=$home/unused" SHARE_L_AUDIO="${SHARE_L_AUDIO:-0}" PULSE_MODULE_DIR="${PULSE_MODULE_DIR:-}" SHARE_L_SOAK="${SHARE_L_SOAK:-0}" timeout 180 bash -eu <<'EOF'
sway --config "$HOME/sway.conf" >"$HOME/log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
for i in {1..80}; do
    for socket in "$HOME"/wayland-*; do
        if [[ -S "$socket" ]]; then
            export WAYLAND_DISPLAY="${socket##*/}"
            break 2
        fi
    done
    sleep 0.1
done
if [[ -z "${WAYLAND_DISPLAY:-}" ]]; then cat "$HOME/log"; exit 1; fi
if [[ "$SHARE_L_AUDIO" = 1 ]]; then
    export PULSE_SERVER="unix:$HOME/test-pulse" PULSE_SOURCE=sharetest.monitor PULSE_SINK=sharetest
    modules=()
    if [[ -n "$PULSE_MODULE_DIR" ]]; then modules=(-p "$PULSE_MODULE_DIR"); fi
    pulseaudio -n --daemonize=no --exit-idle-time=-1 "${modules[@]}" \
        -L "module-native-protocol-unix socket=$HOME/test-pulse" \
        -L "module-null-sink sink_name=sharetest" \
        -L "module-sine sink=sharetest frequency=997" >"$HOME/audio.log" 2>&1 &
    audio_pid=$!
    trap 'kill "$audio_pid" "$pid" 2>/dev/null || true; wait || true' EXIT
    for i in {1..50}; do [[ -S "$HOME/test-pulse" ]] && break; sleep .1; done
    if [[ ! -S "$HOME/test-pulse" ]]; then cat "$HOME/audio.log"; exit 1; fi
    test "$(pactl list short sources | cut -f2)" = sharetest.monitor
fi
if [[ "$SHARE_L_SOAK" = 1 ]]; then
    python3 -m scripts.daemon_smoke
else
    python3 -m scripts.wayland_smoke
fi
EOF
