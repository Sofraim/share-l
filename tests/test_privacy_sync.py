import pytest
from PyQt6.QtGui import QImage
from share_l import backends, config, pipeline
from share_l.config import cfg


@pytest.fixture
def shot(tmp_path, monkeypatch):
    cfg.set("save_dir", str(tmp_path / "shots"))
    monkeypatch.setattr(backends, "notify", lambda *args: None)
    image = QImage(64, 32, QImage.Format.Format_RGB32)
    image.fill(0)
    return image


def test_daemon_observes_external_privacy_changes(shot, monkeypatch):
    cfg.set("task_upload", True)
    cfg.set("task_save_file", True)
    cfg.set("task_copy_image", False)
    other = config.ConfigManager()
    other.set("private_mode", True)
    other.set("task_save_file", False)
    monkeypatch.setattr(backends, "upload_file", lambda *a, **kw: pytest.fail("stale upload"))
    assert pipeline.process(shot, interactive=False) == ("", True)
    assert not cfg.history


def test_revoke_upload_during_ocr(shot, monkeypatch):
    cfg.set("task_upload", True)
    cfg.set("task_run_ocr", True)
    cfg.set("task_copy_image", False)
    cfg.set("task_save_file", False)
    other = config.ConfigManager()

    def recognize(path):
        assert other.set("task_upload", False)
        return "text"

    monkeypatch.setattr(backends, "run_ocr", recognize)
    monkeypatch.setattr(backends, "copy_text_to_clipboard", lambda text: True)
    monkeypatch.setattr(backends, "upload_file", lambda *a, **kw: pytest.fail("revoked upload"))
    assert pipeline.process(shot, interactive=False)[0] == ""


@pytest.mark.parametrize(
    "key,value", [("uploader", "telegram"), ("tg_chat_id", "new"), ("private_mode", True), ("task_upload", False)]
)
def test_changed_upload_settings_cancel_auto_send(key, value):
    assert cfg.set("task_upload", True)
    original = cfg.snapshot()
    assert cfg.upload_still_allowed(original)
    assert config.ConfigManager().set(key, value)
    assert not cfg.upload_still_allowed(original)


def test_deleted_settings_cannot_restore_default_saving():
    assert cfg.set("task_upload", True)
    original = cfg.snapshot()
    config.CONFIG_PATH.unlink()
    assert not cfg.upload_still_allowed(original)
    assert not cfg.get("task_save_file")
