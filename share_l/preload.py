"""Load the single-use ScreenCast helper alongside Qt, before requesting a frame."""

import os
import subprocess
import sys

HELPER = (sys.executable, "-I", os.path.join(os.path.dirname(__file__), "cast_helper.py"))


def prepare():
    desktop = (os.getenv("XDG_CURRENT_DESKTOP", "") + " " + os.getenv("DESKTOP_SESSION", "")).lower()
    if not os.getenv("WAYLAND_DISPLAY") or not ("gnome" in desktop or "ubuntu" in desktop):
        return None
    try:
        return subprocess.Popen([*HELPER, "--prepare"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    except OSError:
        return None
