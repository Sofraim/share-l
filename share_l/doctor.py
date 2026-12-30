"""Read-only diagnostics. Do not capture, load user history or run capture tools."""

import shutil

from PyQt6.QtCore import QCoreApplication, QT_VERSION_STR
from PyQt6.QtDBus import QDBusConnection, QDBusMessage

from . import __version__, backends
from .portal import DESKTOP, SERVICE


def report():
    app = QCoreApplication.instance() or QCoreApplication(["share-l"])
    bus = QDBusConnection.sessionBus()
    desktop = backends.detect_desktop_environment()
    env = backends.get_wayland_env()
    x11 = backends.is_x11_session()
    session = "X11" if x11 else "Wayland" if env.get("WAYLAND_DISPLAY") else "не определён"
    print(f"Share-L {__version__} · Qt {QT_VERSION_STR} · {session} · {desktop}")
    tools = [tool for tool in backends.capture_tools() if shutil.which(tool)]
    if x11:
        tools.insert(0, "Qt X11")
    print("Прямой захват (порядок попыток):", " → ".join(tools) or "нет инструментов")
    if bus.isConnected():
        tray = bus.interface().isServiceRegistered("org.kde.StatusNotifierWatcher")
        print("Трей StatusNotifier:", "есть" if tray.value() else "не обнаружен")
        for interface in ("Screenshot", "ScreenCast"):
            msg = QDBusMessage.createMethodCall(SERVICE, DESKTOP, "org.freedesktop.DBus.Properties", "Get")
            msg.setArguments(["org.freedesktop.portal." + interface, "version"])
            reply = bus.call(msg, timeout=2000)
            if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
                print(f"Портал {interface}: версия", reply.arguments()[0])
            else:
                print(f"Портал {interface}: недоступен")
    else:
        print("Трей и портал: нет соединения с D-Bus")
    if not x11:
        if desktop == "gnome":
            from .cast import available

            print("Модули ScreenCast:", "найдены, выбор монитора через GNOME" if available() else "недоступны")
        print("Портал Screenshot требует согласия и сохранения, недоступен в приватном режиме и для --fullscreen.")
        print("Подсветка окон через xdotool отключена на Wayland.")
    print("Горячие клавиши:", "настройки GNOME" if desktop == "gnome" else "настройки рабочего стола")
    for group, names in (("Видео", ["ffmpeg", "ffprobe"]), ("OCR", ["tesseract"]),
                         ("QR", ["qrencode", "zbarimg"]), ("Буфер обмена", ["xclip" if x11 else "wl-copy"])):
        missing = [name for name in names if not shutil.which(name)]
        print(group + ":", "отсутствуют " + ", ".join(missing) if missing else "инструменты найдены")
    print("Снимок экрана не выполнялся.")
    del app
