from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QMessageBox
import pytest
from share_l import backends, portal
from share_l.config import cfg


@pytest.fixture
def wayland(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(backends, "capture_full_screen", lambda *a, **kw: False)


@pytest.mark.parametrize("allow,private,save", [(False, False, True), (True, True, True), (True, False, False)])
def test_no_unexpected_portal(allow, private, save, wayland, tmp_path, monkeypatch):
    cfg.data.update(private_mode=private, task_save_file=save)
    monkeypatch.setattr(portal, "offer_capture", lambda path: pytest.fail("unexpected prompt"))
    assert not backends.capture_screen_qt(str(tmp_path / "out.png"), allow_portal=allow)


def test_decline_does_not_request_capture(qapp, wayland, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    monkeypatch.setattr(portal, "request_screenshot", lambda: pytest.fail("unexpected request"))
    assert not backends.capture_screen_qt(str(tmp_path / "out.png"))


@pytest.mark.parametrize("cancel", [True, False])
def test_portal_preserves_original(qapp, wayland, tmp_path, monkeypatch, cancel):
    source = tmp_path / "portal.png"
    output = tmp_path / "share.png"
    image = QImage(320, 180, QImage.Format.Format_RGB32)
    image.fill(0xFF33AA55)
    image.setText("private", "secret")
    assert image.save(str(source))
    original = source.read_bytes()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(portal, "request_screenshot", lambda: "" if cancel else str(source))
    assert backends.capture_screen_qt(str(output)) is not cancel
    assert source.read_bytes() == original
    assert output.exists() is not cancel
    if not cancel:
        result = QImage(str(output))
        assert result.pixelColor(10, 10).name() == "#33aa55"
        assert not result.textKeys()
        assert output.stat().st_mode & 0o777 == 0o600
