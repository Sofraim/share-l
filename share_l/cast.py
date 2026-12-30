"""GNOME Wayland capture with an explicit per-monitor portal grant."""

import os
import select
import subprocess
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QEventLoop, QSocketNotifier, QTimer
from PyQt6.QtGui import QGuiApplication, QImage

from . import backends
from .config import get_secure_temp_file
from .preload import HELPER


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
    )


def preview_path():
    return get_secure_temp_file("raw_", "bmp" if use_cast() else "png")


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
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        self.proc.stdout.close()

    def start(self, rect, fps):
        self.proc.stdin.write(" ".join(map(str, (*rect, fps))) + "\n")
        self.proc.stdin.flush()
        if not select.select([self.proc.stdout], [], [], 4)[0] or self.proc.stdout.readline().strip() != "recording":
            raise OSError("Portal recording failed")


def preview(path, mode, capture, *, silent=False, prepared=None):
    video = mode.startswith("record_")
    if not use_cast():
        if prepared is not None:
            Recording(prepared, None).close()
        return capture(path, allow_portal=not video and not silent), None
    args = [path]
    if video:
        args.append(get_secure_temp_file("rec_portal_", "webm"))
    try:
        if prepared is None:
            proc = subprocess.Popen([*HELPER, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        else:
            import json

            proc = prepared
            try:
                proc.stdin.write(json.dumps([os.fspath(p) for p in args]) + "\n")
                proc.stdin.flush()
            except BrokenPipeError:
                # Read the exit status below, including missing dependencies.
                pass
    except OSError:
        return False, None
    stream = Recording(proc, args[-1])
    loop = QEventLoop()
    notifier = QSocketNotifier(proc.stdout.fileno(), QSocketNotifier.Type.Read)
    deadline = QTimer()
    ready = False

    def check():
        nonlocal ready
        # The helper sends a line for video and closes stdout for a still.
        notifier.setEnabled(False)
        line = proc.stdout.readline()
        if video and line.strip() == "preview":
            ready = True
        elif not line:
            try:
                ready = proc.wait(timeout=1) == 0 and not video
            except subprocess.TimeoutExpired:
                pass
        loop.quit()

    notifier.activated.connect(check)
    deadline.timeout.connect(loop.quit)
    deadline.start(110000)
    try:
        loop.exec()
        if proc.returncode == os.EX_CONFIG:
            return capture(path, allow_portal=not video and not silent), None
        return ready, stream if ready and video else None
    finally:
        notifier.setEnabled(False)
        deadline.stop()
        if not (ready and video):
            stream.close()


def reopen(overlay):
    """Recording selected from a still image needs a fresh grant."""
    path = preview_path()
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
