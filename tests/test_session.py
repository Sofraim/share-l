import pytest
from share_l import backends


def test_session_addresses_are_preserved(monkeypatch, tmp_path):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:abstract=isolated")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-3")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.delenv("DISPLAY", raising=False)
    (tmp_path / "wayland-0").touch()
    env = backends.get_wayland_env()
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:abstract=isolated"
    assert env["WAYLAND_DISPLAY"] == "wayland-3"
    assert "DISPLAY" not in env


@pytest.mark.parametrize("desktop,first", [("KDE", "spectacle"), ("GNOME", "gnome-screenshot"), ("sway", "grim")])
def test_wayland_avoids_x11_helpers(desktop, first, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    monkeypatch.delenv("KDE_FULL_SESSION", raising=False)
    monkeypatch.delenv("DESKTOP_SESSION", raising=False)
    checked = []
    monkeypatch.setattr(backends.shutil, "which", lambda name: checked.append(name))
    assert not backends.capture_full_screen(str(tmp_path / "missing.png"))
    assert checked[0] == first
    assert not {"maim", "scrot"}.intersection(checked)


def test_wayland_recording_never_opens_unrelated_x_display(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtCore import QRect
    from share_l import recorder

    stopped = []
    bar = SimpleNamespace(
        btn_stop=SimpleNamespace(setEnabled=lambda enabled: None),
        capture_rect=QRect(0, 0, 100, 100),
        fmt="mp4",
        cancel_recording=lambda: stopped.append(True),
    )
    monkeypatch.setattr(recorder, "get_wayland_env", lambda: {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":8"})
    monkeypatch.setattr(recorder.shutil, "which", lambda name: name if name != "wf-recorder" else None)
    monkeypatch.setattr(recorder, "notify", lambda *args: None)

    def unavailable(args, **kwargs):
        assert args[0] == "python3"
        raise FileNotFoundError()

    monkeypatch.setattr(recorder.subprocess, "Popen", unavailable)
    recorder.RecordControlBar.start_backend(bar)
    assert stopped == [True]
