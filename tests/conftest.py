import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from share_l import config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    directory = tmp_path / "config"
    monkeypatch.setattr(config, "USER_HOME", tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", directory)
    monkeypatch.setattr(config, "CONFIG_PATH", directory / "settings.json")
    monkeypatch.setattr(config, "HISTORY_DB_PATH", directory / "history.sqlite3")
    monkeypatch.setattr(config.cfg, "_instance", None)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    config.get_secure_runtime_dir.cache_clear()
    yield
    config.get_secure_runtime_dir.cache_clear()
