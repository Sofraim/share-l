from types import SimpleNamespace
import pytest
from share_l import dashboard


@pytest.mark.parametrize("raw", ["unexpected", "@as ['other']", "42", "[3]"])
def test_unrecognized_shortcuts_leave_settings_alone(monkeypatch, raw):
    writes = []
    monkeypatch.setattr(dashboard.subprocess, "check_output", lambda *a, **kw: raw)
    monkeypatch.setattr(dashboard.subprocess, "run", lambda args, **kw: writes.append(args))
    dashboard.ShareLDashboard.bind_gnome_hotkey(None, silent=True)
    assert not writes


@pytest.mark.parametrize("raw", ["@as []", "['/custom/sharex/', '/other/']"])
def test_keep_existing_keybindings(monkeypatch, raw):
    writes = []
    monkeypatch.setattr(dashboard.subprocess, "check_output", lambda *a, **kw: raw)
    monkeypatch.setattr(dashboard.subprocess, "run", lambda args, **kw: writes.append(args))
    dashboard.ShareLDashboard.bind_gnome_hotkey(None, silent=True)
    result = next(args[-1] for args in writes if args[3] == "custom-keybindings")
    assert "share-l-region" in result
    if "sharex" in raw:
        assert "/custom/sharex/" in result and "/other/" in result


def test_delayed_capture_cannot_be_queued_twice(qapp, monkeypatch):
    timers = []
    monkeypatch.setattr(dashboard.QTimer, "singleShot", lambda ms, fn: timers.append(fn))
    win = SimpleNamespace(_last_trigger_ts=0, _capture_pending=False, active_overlay=None,
                          isVisible=lambda: True, hide=lambda: None, _do_capture=lambda *args: None)
    dashboard.ShareLDashboard.trigger_capture(win, delay=5)
    win._last_trigger_ts = 0
    dashboard.ShareLDashboard.trigger_capture(win, delay=5)
    assert len(timers) == 1
    timers[0]()
    assert not win._capture_pending


def test_release_only_conflicting_shell_shortcuts(monkeypatch):
    values = {
        "custom-keybindings": "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/share-l-video/']",
        "show-screenshot-ui": "['Print', '<Super>s']",
        "screenshot": "['<Shift>Print']",
        "screenshot-window": "['<Alt>Print', '<Super>w']",
        "show-screen-recording-ui": "['<Ctrl><Shift><Alt>R']",
    }
    writes = []
    monkeypatch.setattr(dashboard.subprocess, "check_output", lambda args, **kw: values[args[3]])
    monkeypatch.setattr(dashboard.subprocess, "run", lambda args, **kw: writes.append(args))
    dashboard.ShareLDashboard.bind_gnome_hotkey(None, silent=True)
    assert {a[3]: a[4] for a in writes if a[2] == "org.gnome.shell.keybindings"} == {
        "show-screenshot-ui": "['<Super>s']",
        "screenshot": "[]",
        "screenshot-window": "['<Super>w']",
    }
    assert [a[4] for a in writes if a[3] == "binding" and a[2].endswith("share-l-video/")] == ["''", "<Shift>Print"]


def test_rebind_print_after_shell_conflict_already_cleared(monkeypatch):
    path = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/share-l-region/"
    writes = []

    def read(args, **kwargs):
        return str([path]) if args[3] == "custom-keybindings" else "@as []"

    monkeypatch.setattr(dashboard.subprocess, "check_output", read)
    monkeypatch.setattr(dashboard.subprocess, "run", lambda args, **kw: writes.append(args))
    dashboard.ShareLDashboard.bind_gnome_hotkey(None, silent=True)
    assert [a[4] for a in writes if a[3] == "binding" and a[2].endswith(path)] == ["''", "Print"]
    assert not any(a[2] == "org.gnome.shell.keybindings" for a in writes)
