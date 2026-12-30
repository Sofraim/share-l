"""GNOME Wayland capture with an explicit per-monitor portal grant."""

import os
import select
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtGui import QGuiApplication, QImage

from . import backends
from .config import get_secure_temp_file

HELPER = (sys.executable, "-I", str(Path(__file__).with_name("cast_helper.py")))


@lru_cache(maxsize=1)
def available():
    try:
        result = subprocess.run([*HELPER, "--check"], stderr=subprocess.DEVNULL, timeout=5)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def use_cast():
    return (
        QGuiApplication.platformName() not in ("offscreen", "minimal")
        and os.environ.get("WAYLAND_DISPLAY")
        and not backends.is_x11_session()
        and backends.detect_desktop_environment() == "gnome"
        and available()
    )


class Recording:
    def __init__(self, proc, path):
        self.proc = proc
        self.path = path

    def attach(self, overlay):
        overlay.portal_recording = self
        overlay.destroyed.connect(self.close)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdin.close()
        self.proc.stdout.close()

    def start(self, rect, fps):
        self.proc.stdin.write(" ".join(map(str, (*rect, fps))) + "\n")
        self.proc.stdin.flush()
        if not select.select([self.proc.stdout], [], [], 4)[0] or self.proc.stdout.readline().strip() != "recording":
            raise OSError("Portal recording failed")


def preview(path, mode, capture, *, silent=False):
    video = mode.startswith("record_")
    if not use_cast():
        return capture(path, allow_portal=not video and not silent), None
    args = [*HELPER, path]
    if video:
        args.append(get_secure_temp_file("rec_portal_", "webm"))
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    except OSError:
        return False, None
    stream = Recording(proc, args[-1])
    loop = QEventLoop()
    timer = QTimer()
    deadline = QTimer()
    ready = False

    def check():
        nonlocal ready
        if proc.poll() is not None:
            ready = not video and proc.returncode == 0
        elif video and select.select([proc.stdout], [], [], 0)[0]:
            ready = proc.stdout.readline().strip() == "preview"
        else:
            return
        loop.quit()

    timer.timeout.connect(check)
    deadline.timeout.connect(loop.quit)
    timer.start(30)
    deadline.start(110000)
    try:
        loop.exec()
        return ready, stream if ready and video else None
    finally:
        timer.stop()
        deadline.stop()
        if not (ready and video):
            stream.close()


def reopen(overlay):
    """Recording selected from a still image needs a fresh grant."""
    path = get_secure_temp_file("raw_")
    try:
        ok, stream = preview(path, "record_mp4", backends.capture_screen_qt)
        if not ok or not stream:
            return False
        if QImage(path).size() != overlay.native_image.size():
            stream.close()
            return False
        stream.attach(overlay)
        return True
    finally:
        Path(path).unlink(missing_ok=True)
