"""Interactive screenshot fallback for a Wayland session."""

import os
from pathlib import Path
from secrets import token_hex

from PyQt6.QtCore import QEventLoop, QObject, QTimer, QUrl, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusMessage, QDBusObjectPath, QDBus

from . import raster

SERVICE = "org.freedesktop.portal.Desktop"
DESKTOP = "/org/freedesktop/portal/desktop"
REQUEST = "org.freedesktop.portal.Request"


class Response(QObject):
    def __init__(self):
        super().__init__()
        self.loop = QEventLoop()
        self.status = None
        self.uri = ""

    @pyqtSlot("uint", "QVariantMap")
    def receive(self, status, results):
        self.status = status
        self.uri = results.get("uri", "")
        self.loop.quit()


def request_screenshot(timeout_ms=60000):
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return ""
    token = "share_l_" + token_hex(16)
    sender = bus.baseService().lstrip(":").replace(".", "_")
    path = f"{DESKTOP}/request/{sender}/{token}"
    response = Response()

    def listen():
        return bus.connect(SERVICE, path, REQUEST, "Response", response.receive)

    if not listen():
        return ""
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(response.loop.quit)
    try:
        message = QDBusMessage.createMethodCall(SERVICE, DESKTOP, "org.freedesktop.portal.Screenshot", "Screenshot")
        message.setArguments(["", {"handle_token": token, "interactive": True}])
        reply = bus.call(message, QDBus.CallMode.BlockWithGui, 5000)
        if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
            return ""
        handle = reply.arguments()[0]
        if isinstance(handle, QDBusObjectPath):
            handle = handle.path()
        if not isinstance(handle, str) or not handle.startswith(f"{DESKTOP}/request/"):
            return ""
        if handle != path:
            bus.disconnect(SERVICE, path, REQUEST, "Response", response.receive)
            path = handle
            if not listen():
                return ""
        if response.status is None:
            timer.start(timeout_ms)
            response.loop.exec()
        if response.status is None:
            bus.send(QDBusMessage.createMethodCall(SERVICE, path, REQUEST, "Close"))
        if response.status != 0 or not isinstance(response.uri, str):
            return ""
        url = QUrl(response.uri)
        if not url.isLocalFile() or url.host() or not os.path.isabs(url.toLocalFile()):
            return ""
        return url.toLocalFile()
    finally:
        timer.stop()
        bus.disconnect(SERVICE, path, REQUEST, "Response", response.receive)


def capture(tmp_path):
    source = request_screenshot()
    if not source or not Path(source).is_file():
        return False
    # The portal owns the original. Never rename or remove it.
    try:
        data = raster.encode(raster.read_image(source), "PNG")
        with open(tmp_path, "xb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
        return True
    except (OSError, ValueError):
        return False


def offer_capture(tmp_path):
    from PyQt6.QtWidgets import QApplication, QMessageBox

    if not isinstance(QApplication.instance(), QApplication):
        return False
    answer = QMessageBox.question(
        None,
        "Share-L — системный снимок",
        "Не удалось получить снимок напрямую. Открыть системный диалог Wayland?\n"
        "Система может сохранить отдельную копию всего снимка до обрезки в Share-L.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes and capture(tmp_path)
