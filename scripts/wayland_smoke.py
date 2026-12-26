"""Synthetic Wayland test. Launch with scripts/test-wayland.sh only."""

import os
from pathlib import Path
from time import sleep
import subprocess
from threading import Event
from types import SimpleNamespace
from PyQt6.QtCore import QRect
from share_l.config import cfg
from share_l.recorder import RecordControlBar
from PyQt6.QtGui import QColor, QImage
from share_l.backends import capture_screen_qt


def main():
    if os.environ.get("WLR_BACKENDS") != "headless" or os.environ.get("HOME") != os.environ.get("XDG_RUNTIME_DIR"):
        raise SystemExit("Use scripts/test-wayland.sh")
    sleep(1)
    path = str(Path.home() / "test.png")
    assert capture_screen_qt(path, allow_portal=False)
    image = QImage(path)
    colors = [image.pixelColor(x, 320).name() for x in (480, 1440)]
    print("Wayland", image.width(), image.height(), colors)
    assert (image.width(), image.height()) == (1920, 640)
    assert set(colors) == {"#33aa55", "#ad2266"}
    cfg.data.update(save_dir=str(Path.home() / "results"), task_show_notification=False)
    for offset, expected in [(32, "#33aa55"), (992, "#ad2266")]:
        bar = SimpleNamespace(
            initial_options=cfg.snapshot(),
            fmt="mp4",
            capture_rect=QRect(offset, 32, 320, 240),
            audio_proc=None,
            raw_audio_path="",
            btn_stop=SimpleNamespace(setEnabled=lambda value: None),
            ui_timer=SimpleNamespace(start=lambda interval: None),
            cleanup_temp=lambda: None,
        )
        RecordControlBar.start_backend(bar)
        try:
            assert bar.backend_type == "wf"
            sleep(1.5)
            assert bar.proc.poll() is None, bar.proc.returncode
            result = RecordControlBar._finish(bar, Event())
        finally:
            if bar.proc.poll() is None:
                bar.proc.kill()
                bar.proc.wait()
        frames = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=nb_frames",
                "-of",
                "csv=p=0",
                result,
            ],
            timeout=5,
        )
        assert int(frames) > 10
        frame = str(Path.home() / f"frame-{offset}.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", result, "-frames:v", "1", frame], check=True, timeout=5)
        decoded = QImage(frame)
        color = decoded.pixelColor(160, 120)
        print("Recording", decoded.size(), color.name())
        assert decoded.width() == 320 and decoded.height() == 240
        assert all(abs(a - b) < 8 for a, b in zip(color.getRgb()[:3], QColor(expected).getRgb()[:3]))


if __name__ == "__main__":
    main()
