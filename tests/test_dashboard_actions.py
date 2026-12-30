from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QMessageBox, QSystemTrayIcon
from PyQt6.QtCore import QFile
from share_l.dashboard import ShareLDashboard


@pytest.mark.parametrize('tray', [True, False])
def test_close_without_tray_keeps_dashboard_reachable(monkeypatch, tray):
    calls = []
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: tray)
    win = SimpleNamespace(force_quit=False, hide=lambda: calls.append('hide'),
                          showMinimized=lambda: calls.append('minimize'))
    ShareLDashboard.closeEvent(win, SimpleNamespace(ignore=lambda: None))
    assert calls == ['hide' if tray else 'minimize']


@pytest.mark.parametrize('confirm,success', [(False, False), (True, False), (True, True)])
def test_trash_never_unlinks_original(monkeypatch, tmp_path, confirm, success):
    fp = tmp_path / 'screen.png'
    fp.write_bytes(b'original')
    calls = []
    win = SimpleNamespace(current_file=lambda: str(fp), load_history=lambda: calls.append('reload'))
    answer = QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: answer)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: calls.append('warn'))
    monkeypatch.setattr(QFile, 'moveToTrash', lambda path: (calls.append(path) or success, ''))
    ShareLDashboard.delete_current(win)
    assert fp.read_bytes() == b'original'
    assert calls == ([str(fp), 'reload' if success else 'warn'] if confirm else [])


def test_cancel_returns_to_dashboard(qapp, monkeypatch):
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QWidget
    from share_l import dashboard

    class Overlay(QWidget):
        capture_completed = dashboard.pyqtSignal(str)

        def __init__(self, *args, **kwargs):
            super().__init__()

    monkeypatch.setattr(dashboard, 'capture_screen_qt', lambda *a, **kw: True)
    monkeypatch.setattr(dashboard, 'ShareLOverlay', Overlay)
    win = SimpleNamespace(force_quit=False, isVisible=lambda: False, show_window=lambda: calls.append('show'))
    calls = []
    win._track_overlay = lambda overlay: ShareLDashboard._track_overlay(win, overlay)
    ShareLDashboard._do_capture(win, 'region', True)
    win.active_overlay.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert calls == ['show']
