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
from share_l.cast_helper import serve, Gst, capture_paths
sys.argv[1:] = capture_paths(sys.argv[1:])
Gst.init(None)
serve('videotestsrc is-live=true pattern=smpte ! video/x-raw,width=320,height=180,framerate=15/1',
      sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
"""


@pytest.mark.parametrize("mode", ["still", "cancel", "record"])
@pytest.mark.parametrize("early", [True, False])
def test_record_chosen_region(tmp_path, monkeypatch, qapp, mode, early):
    from share_l import cast, preload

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
    bmp = tmp_path / "preview.bmp"
    video = tmp_path / "raw.webm"
    monkeypatch.setattr(cast, "HELPER", (sys.executable, "-c", SOURCE))

    monkeypatch.setattr(cast, "use_cast", lambda: True)
    monkeypatch.setattr(cast, "get_secure_temp_file", lambda *_: str(video))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    monkeypatch.setenv("WAYLAND_DISPLAY", "test")
    monkeypatch.setattr(preload, "HELPER", cast.HELPER)
    prepared = preload.prepare() if early else None
    if early:
        assert prepared is not None
    ok, recording = cast.preview(str(bmp), "fullscreen" if mode == "still" else "record_mp4", None, prepared=prepared)
    assert ok
    if mode == "still":
        assert recording is None
        image = QImage(str(bmp))
        assert image.pixelColor(250, 25).name() == "#ff0000"
        assert image.pixelColor(25, 128).name() == "#0000ff"
        assert os.stat(bmp).st_mode & 0o077 == 0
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
        assert QImage(str(bmp)).pixelColor(250, 25).name() == "#ff0000"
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


@pytest.mark.parametrize("code,expected", [(os.EX_CONFIG, True), (1, False)])
def test_only_missing_dependencies_allow_fallback(tmp_path, monkeypatch, qapp, code, expected):
    from share_l import cast

    calls = []

    def capture(path, allow_portal):
        calls.append(allow_portal)
        return True

    monkeypatch.setattr(cast, "use_cast", lambda: True)
    monkeypatch.setattr(cast, "HELPER", (sys.executable, "-c", f"raise SystemExit({code})"))
    ok, stream = cast.preview(str(tmp_path / "test.bmp"), "region", capture)
    assert ok is expected
    assert stream is None
    assert calls == ([True] if expected else [])


def test_native_canvas_shares_pixels_without_dimming_original(qapp):
    from types import SimpleNamespace
    from PyQt6.QtGui import QPixmap, QColor
    from share_l.overlay import ShareLOverlay

    image = QPixmap(320, 180)
    image.fill(QColor("white"))
    overlay = SimpleNamespace(native_pixmap=image, is_edit_mode=False)
    ShareLOverlay._fit_canvas(overlay, 320, 180)
    assert overlay.bg_pixmap.cacheKey() == image.cacheKey()
    assert image.toImage().pixelColor(10, 10).name() == "#ffffff"
    assert overlay.dim_pixmap.toImage().pixelColor(10, 10).name() != "#ffffff"
    ShareLOverlay._fit_canvas(overlay, 160, 100)
    assert overlay.bg_pixmap.width() == 160
    assert overlay.bg_pixmap.toImage().pixelColor(10, 0).name() == "#000000"


def test_prepared_helper_exits_without_portal_when_parent_closes(tmp_path):
    from share_l.preload import HELPER

    result = subprocess.run(
        [*HELPER, "--prepare"],
        input=b"",
        timeout=6,
        env=dict(os.environ, HOME=str(tmp_path), DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent"),
    )
    if result.returncode == os.EX_CONFIG:
        pytest.skip("GStreamer unavailable")
    assert result.returncode == 0
    assert not (tmp_path / ".config/share-l/monitor.token").exists()
