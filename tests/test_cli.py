import os
import subprocess
import sys
import pytest


@pytest.mark.parametrize("action", ["auto", "escape", "pin"])
def test_region_cli_finishes(tmp_path, action):
    code = """
import sys
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QImage,QColor
from share_l import backends, main,overlay
from share_l.config import cfg
cfg.data.update(task_save_file=False,task_copy_image=False,task_show_notification=False)
def capture(path, **kwargs):
    image=QImage(200,100,QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    return image.save(path,"PNG")
backends.capture_screen_qt=capture
from share_l import logging_setup
logging_setup.setup_logging=lambda **kw:None
action=sys.argv[1]
sys.argv=["share-l","--region"]
show=overlay.ShareLOverlay.showFullScreen
def begin(self):
    show(self)
    def finish():
        if action=="escape":
            self.close()
        elif action=="pin":
            self.pin_selection()
            assert len(overlay._pins)==1
            QTimer.singleShot(100,next(iter(overlay._pins)).close)
        else:
            self.execute_after_capture_tasks()
    QTimer.singleShot(5,finish)
overlay.ShareLOverlay.showFullScreen=begin
from types import SimpleNamespace
main.os=SimpleNamespace(geteuid=lambda:1000,umask=main.os.umask)
main.main()
"""
    subprocess.run(
        [sys.executable, "-c", code, action],
        check=True,
        timeout=6,
        env=dict(os.environ, HOME=str(tmp_path), XDG_RUNTIME_DIR=str(tmp_path), QT_QPA_PLATFORM="offscreen"),
    )
    assert not list(tmp_path.rglob("raw_*"))
