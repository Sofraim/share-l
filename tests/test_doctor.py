import os
import subprocess
import sys

import pytest
from share_l import backends


@pytest.mark.parametrize("desktop,first", [
    ("GNOME", "gnome-screenshot"), ("KDE", "spectacle"), ("Hyprland", "grim"), ("sway", "grim")
])
def test_capture_priority(monkeypatch, desktop, first):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.delenv("KDE_FULL_SESSION", raising=False)
    monkeypatch.delenv("DESKTOP_SESSION", raising=False)
    assert backends.capture_tools()[0] == first


def test_doctor_does_not_capture_or_create_history(tmp_path):
    tool = tmp_path / "grim"
    tool.write_text('#!/bin/sh\n: > "$HOME/captured"\n')
    tool.chmod(0o700)
    result = subprocess.run(
        [sys.executable, "-m", "share_l.main", "--doctor"], timeout=8, capture_output=True, text=True,
        env=dict(os.environ, HOME=str(tmp_path), PATH=str(tmp_path), QT_QPA_PLATFORM="offscreen",
                 DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent", XDG_SESSION_TYPE="wayland"),
    )
    assert result.returncode == 0, result.stderr
    assert "grim" in result.stdout and "Wayland" in result.stdout
    assert not (tmp_path / "captured").exists()
    assert not list(tmp_path.rglob("history.sqlite3"))
