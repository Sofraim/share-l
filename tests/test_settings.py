import sys
import json
from types import SimpleNamespace

import pytest
from share_l import config
from share_l.config import cfg


@pytest.mark.parametrize("obj", [[], None, {"schema_version": 100}])
def test_unknown_config_disables_output(obj):
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text(json.dumps(obj))
    assert cfg.get("private_mode")
    assert not cfg.get("task_save_file")
    assert not cfg.set("task_save_file", True)
    assert json.loads(config.CONFIG_PATH.read_text()) == obj


def test_validate_settings():
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text(json.dumps(dict(video_fps=10000, image_format="bad", task_save_file=1, uploader=42)))
    assert cfg.get("video_fps") == 60
    assert cfg.get("image_format") == "png"
    assert not cfg.get("task_save_file")
    assert cfg.get("uploader") == ""
    assert not cfg.set("task_upload", "true")


def test_token_store(monkeypatch):
    entries = {}

    class Vault:
        __module__ = "keyring.backends.SecretService"

        def set_password(self, service, user, value):
            entries[service, user] = value

        def get_password(self, service, user):
            return entries.get((service, user))

        def delete_password(self, service, user):
            del entries[service, user]

    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_keyring=Vault))
    assert cfg.set("tg_bot_token", "sample")
    assert cfg.get("tg_bot_token") == "sample"
    assert "sample" not in config.CONFIG_PATH.read_text()
    assert cfg.set("tg_bot_token", "")
    assert not entries
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert not cfg.set("tg_bot_token", "private")
    assert not cfg.get("tg_bot_token")
    assert "private" not in config.CONFIG_PATH.read_text()


def test_invalid_history_preserved():
    config.CONFIG_DIR.mkdir()
    old = config.CONFIG_DIR / "history.json"
    old.write_text("{}")
    assert not cfg.load_history()
    assert old.exists()
