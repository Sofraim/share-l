"""Entry point for Share-L."""

import os
import sys
from pathlib import Path
from .config import get_secure_temp_file
from .logging_setup import setup_logging


def _run_silent_fullscreen():
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QApplication
    from .backends import capture_screen_qt, notify
    from .cast import preview
    from .effects import apply_image_effects
    from .pipeline import process

    _app = QApplication(sys.argv)
    tmp = get_secure_temp_file("raw_")
    try:
        if not preview(tmp, "fullscreen", capture_screen_qt, silent=True)[0]:
            raise OSError("Не удалось захватить экран")
        image = apply_image_effects(QPixmap(tmp)).toImage()
        _, ok = process(image, interactive=False)
        sys.exit(0 if ok else 1)
    except (OSError, ValueError) as exc:
        notify("Share-L", str(exc))
        sys.exit(1)
    finally:
        Path(tmp).unlink(missing_ok=True)


def main():
    if os.geteuid() == 0:
        sys.exit("Запускайте Share-L от обычного пользователя без sudo.")
    os.umask(0o077)
    if "--forget-monitor" in sys.argv:
        from .config import CONFIG_DIR, private_dir

        (private_dir(CONFIG_DIR) / "monitor.token").unlink(missing_ok=True)
        print("При следующем захвате Share-L запросит выбор монитора.")
        return
    if "--doctor" in sys.argv:
        from .doctor import report

        report()
        return

    from .backends import bind_kde_shortcuts, capture_screen_qt, notify

    setup_logging(notify_callback=lambda title, body: notify(title, body))

    if "--bind-kde" in sys.argv:
        ok, msg = bind_kde_shortcuts()
        print(msg)
        notify("Share-L KDE", msg)
        sys.exit(0 if ok else 1)

    from .cast import preview

    if "--fullscreen" in sys.argv:
        _run_silent_fullscreen()

    for flag, mode in (("--region", "region"), ("--video", "record_mp4"), ("--gif", "record_gif")):
        if flag in sys.argv:
            from PyQt6.QtWidgets import QApplication
            from .overlay import ShareLOverlay, _pins
            from PyQt6.QtCore import Qt

            app = QApplication(sys.argv)
            tmp_file = get_secure_temp_file("raw_", "png")
            try:
                ok, stream = preview(tmp_file, mode, capture_screen_qt)
                if not ok:
                    notify("Share-L", "Не удалось захватить экран.")
                    sys.exit(1)
                ov = ShareLOverlay(tmp_file, mode=mode)
                if stream:
                    stream.attach(ov)
            finally:
                Path(tmp_file).unlink(missing_ok=True)
            app.setQuitOnLastWindowClosed(False)
            ov.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

            def finish():
                if not _pins:
                    app.quit()
                else:
                    for pin in tuple(_pins):
                        pin.destroyed.connect(finish)

            ov.destroyed.connect(finish)
            ov.showFullScreen()
            ov.activateWindow()
            sys.exit(app.exec())

    from PyQt6.QtWidgets import QApplication
    from .dashboard import ShareLDashboard

    app = QApplication(sys.argv)
    win = ShareLDashboard()
    if "--daemon" in sys.argv:
        win.hide()
    else:
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
