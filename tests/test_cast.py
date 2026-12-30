import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from PyQt6.QtGui import QImage

SOURCE = """
import os, sys
os.umask(0o077)
from share_l.cast_helper import serve, Gst
Gst.init(None)
serve('videotestsrc is-live=true pattern=red ! video/x-raw,width=320,height=180,framerate=15/1',
      sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
"""


@pytest.mark.parametrize("mode", ["still", "cancel", "record"])
def test_record_chosen_region(tmp_path, monkeypatch, qapp, mode):
    from share_l import cast

    pytest.importorskip("gi")
    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe required")
    import gi

    try:
        gi.require_version("Gst", "1.0")
    except ValueError:
        pytest.skip("GStreamer unavailable")
    from gi.repository import Gst

    Gst.init(None)
    if not all(
        Gst.ElementFactory.find(n) for n in ("videotestsrc", "vp8enc", "webmmux", "appsink", "videocrop", "videorate")
    ):
        pytest.skip("GStreamer plugins unavailable")
    png = tmp_path / "preview.png"
    video = tmp_path / "raw.webm"
    monkeypatch.setattr(cast, "HELPER", (sys.executable, "-c", SOURCE))

    monkeypatch.setattr(cast, "use_cast", lambda: True)
    monkeypatch.setattr(cast, "get_secure_temp_file", lambda *_: str(video))
    ok, recording = cast.preview(str(png), "fullscreen" if mode == "still" else "record_mp4", None)
    assert ok
    if mode == "still":
        assert recording is None
        assert QImage(str(png)).pixelColor(25, 25).name() == "#ff0000"
        assert not video.exists()
        return
    if mode == "cancel":
        from PyQt6.QtCore import QObject, QCoreApplication, QEvent

        overlay = QObject()
        recording.attach(overlay)
        overlay.deleteLater()
        QCoreApplication.sendPostedEvents(overlay, QEvent.Type.DeferredDelete)
        assert recording.proc.poll() is not None
        assert not video.exists()
        return
    p = recording.proc
    try:
        assert QImage(str(png)).pixelColor(25, 25).name() == "#ff0000"
        assert not video.exists()
        recording.start((20, 10, 160, 90), 15)
        time.sleep(1.2)
        p.terminate()
        assert p.wait(timeout=6) == 0
    finally:
        recording.close()
    info = json.loads(
        subprocess.check_output(
            ["ffprobe", "-loglevel", "error", "-show_streams", "-show_format", "-of", "json", video]
        )
    )
    stream = info["streams"][0]
    assert (stream["width"], stream["height"]) == (160, 90)
    assert float(info["format"]["duration"]) >= 1
    assert os.stat(video).st_mode & 0o077 == 0
