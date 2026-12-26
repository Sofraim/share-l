import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from threading import Event
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, PngImagePlugin
from PyQt6.QtGui import QImage, QColor
import pytest

from share_l import config, backends, recorder, pipeline
from share_l.config import cfg


@pytest.fixture
def shot(tmp_path, monkeypatch):
    cfg.data.update(
        save_dir=str(tmp_path / "shots"), filename_pattern="shot", task_copy_image=False, task_show_notification=False
    )
    monkeypatch.setattr(backends, "notify", lambda *args: None)
    image = QImage(64, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    image.setText("Comment", "private")
    return image


@pytest.mark.parametrize("action", ["auto", "pin", "run_ocr", "scan_qr", "upload"])
def test_no_save(shot, action, monkeypatch):
    cfg.data.update(task_save_file=False, task_copy_image=True)
    calls = []

    def reader(path, *args, **kwargs):
        assert Path(path).exists()
        calls.append(path)
        return "ok"

    monkeypatch.setattr(backends, "clipboard", lambda data, mime: bool(data))
    for name in ["run_ocr", "decode_qr", "upload_file"]:
        monkeypatch.setattr(backends, name, reader)
    assert pipeline.process(shot, action, interactive=False) == ("", True)
    assert not cfg.history and not Path(cfg.get("save_dir")).exists()
    assert all(not Path(path).exists() for path in calls)
    assert bool(calls) == (action not in ("auto", "pin"))


def test_background_and_collisions(shot, qapp):
    first, _ = pipeline.process(shot)
    second, _ = pipeline.process(shot)
    assert first != second and len(cfg.history) == 2
    for path in (first, second):
        assert os.stat(path).st_mode & 0o777 == 0o600
        with Image.open(path) as image:
            assert "Comment" not in image.info
            assert image.getpixel((0, 0))[:3] == (255, 0, 0)


def test_failed_save_stops_tasks(shot, monkeypatch):
    cfg.data.update(task_upload=True, task_copy_image=True, filename_pattern="../bad")
    monkeypatch.setattr(backends, "upload_file", lambda *a, **k: pytest.fail())
    monkeypatch.setattr(backends, "clipboard", lambda *a: pytest.fail())
    with pytest.raises(ValueError):
        pipeline.process(shot, interactive=False)
    assert not cfg.history


def test_private(shot, monkeypatch):
    cfg.data.update(private_mode=True, task_upload=True)
    monkeypatch.setattr(backends, "upload_file", lambda *a, **k: pytest.fail())
    path, ok = pipeline.process(shot, interactive=False)
    assert ok and Path(path).exists() and not cfg.history


@pytest.mark.parametrize("valid,status,expected", [(True, 200, True), (True, 500, False), (False, 200, False)])
def test_upload_copy(tmp_path, monkeypatch, valid, status, expected):
    src = tmp_path / "file.png"
    meta = PngImagePlugin.PngInfo()
    meta.add_text("private", "yes")
    Image.new("RGB", (64, 32), "red").save(src, pnginfo=meta)
    if not valid:
        src.write_bytes(b"broken")
    before = src.read_bytes()
    monkeypatch.setattr(backends.shutil, "which", lambda name: name)
    monkeypatch.setattr(backends, "public_destination", lambda url: "mock")

    def send(cmd, **kwargs):
        assert valid
        with Image.open(f"/proc/self/fd/{kwargs['pass_fds'][0]}") as image:
            assert "private" not in image.info
        return SimpleNamespace(returncode=0, stdout=f"https://example.org/file\n{status}".encode())

    monkeypatch.setattr(subprocess, "run", send)
    assert bool(backends.upload_file(src)) == expected
    assert not backends.upload_file(src, "unknown")
    assert before == src.read_bytes()


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.2", "::1", "169.254.1.1", "100.64.0.1", "224.0.0.1"])
def test_nonpublic_destination(address, monkeypatch):
    monkeypatch.setattr(
        backends.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, 0, (ip, 443)) for ip in ["8.8.8.8", address]]
    )
    assert not backends.is_safe_public_url("https://example.org")


def test_token_migration(monkeypatch):
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text(json.dumps({"tg_bot_token": "dummy", "task_upload": "false"}))

    def unavailable(*a):
        raise ImportError

    monkeypatch.setattr(config, "token_store", unavailable)
    assert cfg.pending_token and not cfg.get("task_upload")
    assert cfg.set("task_copy_url", False)
    assert "dummy" in config.CONFIG_PATH.read_text()
    saved = []
    monkeypatch.setattr(config, "token_store", lambda value: saved.append(value))
    assert not config.ConfigManager().pending_token
    assert saved == ["dummy"] and "dummy" not in config.CONFIG_PATH.read_text()


def test_concurrent_storage(tmp_path):
    a, b = config.ConfigManager(), config.ConfigManager()
    assert a.set("video_fps", 24) and b.set("gif_fps", 12)
    other = config.ConfigManager()
    assert other.get("video_fps") == 24 and other.get("gif_fps") == 12
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: (a if i % 2 else b).add_history_entry(tmp_path / str(i), ocr_text="secret"), range(20)))
    assert other.load_history() and len(other.history) == 20
    assert all(not row["ocr"] for row in other.history)


def test_history_migration_and_retention(tmp_path):
    config.CONFIG_DIR.mkdir()
    old = config.CONFIG_DIR / "history.json"
    old.write_text(
        json.dumps(
            [dict(filepath=name, timestamp=ts, ocr="secret") for name, ts in [("old", 1), ("recent", time.time())]]
        )
    )
    assert [row["filepath"] for row in cfg.history] == ["recent"]
    assert not old.exists() and not cfg.history[0]["ocr"]
    assert cfg.load_history(clear=True) and not cfg.history


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
@pytest.mark.parametrize("fmt", ["gif", "mp4"])
@pytest.mark.parametrize("valid", [True, False])
def test_recording(shot, tmp_path, fmt, valid, monkeypatch):
    monkeypatch.setattr(recorder, "copy_text_to_clipboard", lambda text: True)
    src = tmp_path / "input.mp4"
    if valid:
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=red:size=64x64:duration=0.5",
                "-c:v",
                "mpeg4",
                str(src),
            ],
            check=True,
        )
    else:
        src.write_bytes(b"invalid" * 100)
    bar = SimpleNamespace(
        initial_options=cfg.snapshot(),
        proc=None,
        audio_proc=None,
        fmt=fmt,
        raw_video_path=str(src),
        raw_audio_path="",
        cleanup_temp=src.unlink,
    )
    if valid:
        path = recorder.RecordControlBar._finish(bar, Event())
        assert Path(path).is_file() and not src.exists()
    else:
        with pytest.raises((OSError, subprocess.SubprocessError)):
            recorder.RecordControlBar._finish(bar, Event())
        assert src.exists() and not cfg.history


def test_dashboard(shot, qapp, monkeypatch):
    monkeypatch.setattr(config, "token_store", lambda: "")
    from share_l.dashboard import ShareLDashboard

    for name in ("init_global_hotkeys", "init_tray"):
        monkeypatch.setattr(ShareLDashboard, name, lambda self: None)
    dashboard = ShareLDashboard()
    assert dashboard.list_widget.count() == 0
    pipeline.process(shot)
    dashboard.load_history()
    assert dashboard.list_widget.count() == 1
    dashboard.deleteLater()


@pytest.mark.parametrize("save", [False, True])
def test_upload_uses_selected_format(shot, save, monkeypatch):
    cfg.data.update(image_format="jpg", task_save_file=save, task_upload=True, task_copy_url=False)
    sent = []

    def capture(path, *args, **kwargs):
        assert path.endswith(".jpg")
        sent.append(Path(path).read_bytes())
        return "https://example.org/picture"

    monkeypatch.setattr(backends, "upload_file", capture)
    path, ok = pipeline.process(shot, interactive=False)
    assert ok and sent[0].startswith(b"\xff\xd8")
    if save:
        assert sent[0] == Path(path).read_bytes()


def test_revoke_recording_output_during_validation(tmp_path, monkeypatch, shot):
    cfg.set("save_dir", str(tmp_path / "shots"))
    cfg.set("task_upload", True)
    other = config.ConfigManager()
    src = tmp_path / "recording.mp4"
    src.write_bytes(b"video" * 100)
    bar = SimpleNamespace(
        initial_options=cfg.snapshot(),
        proc=None,
        audio_proc=None,
        fmt="mp4",
        raw_video_path=str(src),
        raw_audio_path="",
        cleanup_temp=src.unlink,
    )

    def probe(*args, **kwargs):
        assert other.set("task_save_file", False)
        assert other.set("task_upload", False)
        return SimpleNamespace(stdout=b"video", stderr=b"")

    monkeypatch.setattr(recorder, "run_process", probe)
    monkeypatch.setattr(recorder, "upload_file", lambda *a: pytest.fail("revoked upload"))
    with pytest.raises(OSError, match="No destination"):
        recorder.RecordControlBar._finish(bar, Event())
    assert src.exists()
    assert not list((tmp_path / "shots").rglob("*.mp4"))
    assert not cfg.history
