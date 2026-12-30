"""Exercise a hidden dashboard in the isolated Sway session."""

import os
import sys
import time
from pathlib import Path
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon
from share_l.config import cfg, get_secure_runtime_dir
from share_l.dashboard import ShareLDashboard


def main():
    if os.environ.get("WLR_BACKENDS") != "headless" or os.environ.get("HOME") != os.environ.get("XDG_RUNTIME_DIR"):
        raise SystemExit("Use scripts/test-wayland.sh")
    app = QApplication([sys.argv[0], "--daemon"])
    cfg.data.update(task_copy_image=False, task_show_notification=False, task_save_file=False, task_upload=False)
    expect_tray = QSystemTrayIcon.isSystemTrayAvailable()
    dashboard = ShareLDashboard()
    dashboard.hide()
    start = time.monotonic()
    completed = 0
    failed = False

    def step():
        nonlocal completed, failed
        try:
            if completed % 10 == 0:
                status = Path("/proc/self/status").read_text()
                rss = status.split("VmRSS:")[1].split()[0]
                print(
                    f"{time.monotonic() - start:.1f}s captures={completed} RSS={rss}KiB fds={len(list(Path('/proc/self/fd').iterdir()))} widgets={len(app.allWidgets())} tray={dashboard.tray.contextMenu() is not None}",
                    flush=True,
                )
            if completed == 60:
                assert dashboard.active_overlay is None
                assert (dashboard.tray.contextMenu() is not None) == expect_tray
                dashboard.quit_app()
                return
            previous = dashboard.active_overlay
            dashboard._do_capture("fullscreen")
            assert dashboard.active_overlay is not previous
            assert not dashboard.isVisible()
            assert not cfg.history
            assert not list(get_secure_runtime_dir().glob("raw_*"))
            completed += 1
            QTimer.singleShot(1000, step)
        except Exception:
            import traceback

            traceback.print_exc()
            failed = True
            app.quit()

    QTimer.singleShot(1000, step)
    app.exec()
    assert completed == 60 and not failed


if __name__ == "__main__":
    main()
