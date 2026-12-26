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
    DBUS_SESSION_BUS_ADDRESS="unix:path=$home/unused" timeout 30 bash -eu <<'EOF'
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
python3 - <<'PY'
from pathlib import Path
from time import sleep
from PyQt6.QtGui import QImage
from share_l.backends import capture_screen_qt
sleep(1)
path=str(Path.home()/"test.png")
assert capture_screen_qt(path,allow_portal=False)
image=QImage(path)
colors=[image.pixelColor(x,320).name() for x in (480,1440)]
print("Wayland",image.width(),image.height(),colors)
assert (image.width(),image.height())==(1920,640)
assert set(colors)=={"#33aa55","#ad2266"}
PY
EOF
