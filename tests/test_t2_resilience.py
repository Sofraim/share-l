"""Tests for T2: logging, subprocess timeout resilience, Pillow EXIF/OCR, and zombie-free recorder."""

import signal
import stat
import subprocess
import sys
from PIL import Image

from share_l import backends, logging_setup, recorder


def test_logging_setup_and_excepthook(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SHARE_L_LOG", "DEBUG")
    logging_setup._LOG_INITIALIZED = False

    notifications = []
    logger = logging_setup.setup_logging(
        notify_callback=lambda title, body: notifications.append((title, body))
    )
    logger.debug("Test debug entry")

    try:
        raise ValueError("simulated slot crash")
    except ValueError:
        exc_type, exc_val, exc_tb = sys.exc_info()
        sys.excepthook(exc_type, exc_val, exc_tb)

    log_file = tmp_path / "share-l" / "share-l.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "Test debug entry" in content
    assert "simulated slot crash" in content
    assert len(notifications) == 1


def test_capture_full_screen_timeout_does_not_raise(tmp_path, monkeypatch):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool in ("gnome-screenshot", "spectacle", "grim", "maim", "scrot"):
        script = fake_bin / tool
        script.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("PATH", str(fake_bin))
    out_img = tmp_path / "out.png"

    result = backends.capture_full_screen(str(out_img), timeout_sec=0.15)
    assert result is False


def test_backends_missing_tools_return_safe_defaults(tmp_path, monkeypatch):
    empty_bin = tmp_path / "empty_bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))

    dummy_img = tmp_path / "dummy.png"
    Image.new("RGB", (32, 32), color=(20, 40, 60)).save(dummy_img, format="PNG")

    assert backends.capture_full_screen(str(tmp_path / "cap.png"), timeout_sec=0.1) is False
    assert backends.get_visible_windows_rects() == []
    assert backends.run_ocr(str(dummy_img)) == ""
    assert backends.decode_qr(str(dummy_img)) == ""
    assert backends.generate_qr("https://example.com", str(tmp_path / "qr.png")) is False
    assert backends.upload_file(str(dummy_img), "0x0.st") == ""


def test_pillow_strip_metadata_removes_exif(tmp_path):
    jpg_path = tmp_path / "with_exif.jpg"
    img = Image.new("RGB", (64, 48), color=(120, 180, 240))
    exif = img.getexif()
    exif[0x010F] = "SecretCameraVendor"
    exif[0x0110] = "PrivateModel"
    img.save(jpg_path, format="JPEG", exif=exif.tobytes())

    with Image.open(jpg_path) as check_before:
        assert check_before.getexif().get(0x010F) == "SecretCameraVendor"

    assert backends.strip_image_metadata(str(jpg_path)) is True

    with Image.open(jpg_path) as check_after:
        assert dict(check_after.getexif()) == {}
        assert check_after.size == (64, 48)


def test_pillow_ocr_preprocessing_preserves_orientation_and_scales(tmp_path):
    src_path = tmp_path / "dark_text.png"
    out_path = tmp_path / "prep_text.png"
    img = Image.new("RGB", (40, 20), color=(15, 15, 15))
    img.save(src_path, format="PNG")

    assert backends.preprocess_image_for_ocr(str(src_path), str(out_path)) is True
    with Image.open(out_path) as prep:
        assert prep.size == (120, 60)


def test_recorder_ffmpeg_cmd_and_zombie_reaping():
    cmd = recorder.build_ffmpeg_x11grab_cmd(":0", 11, 23, 301, 201, 30, "/tmp/test.mp4")
    assert cmd[:4] == ["ffmpeg", "-y", "-f", "x11grab"]
    assert "300x200" in cmd
    assert ":0+10,22" in cmd

    stubborn = subprocess.Popen(
        [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"]
    )
    recorder.terminate_process_safely(stubborn, sig=signal.SIGTERM, timeout_sec=0.2)
    assert stubborn.poll() is not None
