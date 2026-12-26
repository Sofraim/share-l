import subprocess
import sys
import time
import pytest
from share_l.workers import background, run_process
from PyQt6.QtCore import QTimer


def test_cancel_running_helper(qapp):
    started = time.monotonic()

    def run(cancel):
        from threading import Timer

        Timer(0.2, cancel.set).start()
        return run_process([sys.executable, "-c", "import time; time.sleep(10)"], timeout=8)

    with pytest.raises(InterruptedError):
        background("Отмена", run)
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("code", [0, 1])
def test_worker_return_code(qapp, code):
    tick = []
    QTimer.singleShot(10, lambda: tick.append(True))

    def run(cancel):
        return run_process(
            [sys.executable, "-c", f"import time,sys; time.sleep(.25); print(input()); sys.exit({code})"],
            input=b"hello\n",
            capture_output=True,
            timeout=5,
            check=True,
        )

    if code:
        with pytest.raises(subprocess.CalledProcessError):
            background("Обработка", run)
    else:
        assert background("Обработка", run).stdout.strip() == b"hello"
    assert tick
