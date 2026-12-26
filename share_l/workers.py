"""Run blocking work off the GUI thread with cooperative cancellation."""

from threading import Event
from PyQt6.QtCore import QEventLoop, QThread, Qt
from PyQt6.QtWidgets import QProgressDialog


class Job(QThread):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.cancel = Event()
        self.error = None
        self.result = None

    def run(self):
        try:
            self.result = self.function(self.cancel)
        except Exception as exc:
            self.error = exc


def background(label, function):
    job = Job(function)
    loop = QEventLoop()
    progress = QProgressDialog(label, "Отменить", 0, 0)
    progress.setWindowModality(Qt.WindowModality.ApplicationModal)
    progress.setMinimumDuration(500)
    progress.setValue(0)
    progress.canceled.connect(job.cancel.set)
    job.finished.connect(loop.quit)
    job.start()
    loop.exec()
    job.wait()
    progress.reset()
    progress.deleteLater()
    if job.error:
        raise job.error
    return job.result


def run_process(args, *, timeout, input=None, capture_output=False, check=False, **kwargs):
    """Cancel a running helper and reap it before releasing its temporary files."""
    import subprocess
    from time import monotonic

    job = QThread.currentThread()
    if not isinstance(job, Job):
        return subprocess.run(args, timeout=timeout, input=input, capture_output=capture_output, check=check, **kwargs)
    if job.cancel.is_set():
        raise InterruptedError("Cancelled")
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE
    deadline = monotonic() + timeout
    with subprocess.Popen(args, **kwargs) as proc:
        try:
            while True:
                if job.cancel.is_set():
                    raise InterruptedError("Cancelled")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    out, err = proc.communicate(input, timeout=min(0.15, remaining))
                    break
                except subprocess.TimeoutExpired:
                    input = None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        result = subprocess.CompletedProcess(args, proc.returncode, out, err)
        if check:
            result.check_returncode()
        return result
