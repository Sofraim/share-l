from types import SimpleNamespace
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QWidget
from PyQt6 import sip
from share_l.dashboard import ShareLDashboard


def test_closed_overlay_is_disposed_without_forgetting_replacement(qapp):
    owner = SimpleNamespace()
    first = QWidget()
    second = QWidget()
    ShareLDashboard._track_overlay(owner, first)
    first.close()
    ShareLDashboard._track_overlay(owner, second)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(first)
    assert owner.active_overlay is second
    second.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(second)
    assert owner.active_overlay is None
