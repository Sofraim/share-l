"""Run python3 -m scripts.benchmark in the checkout. Uses only generated pixels."""

import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time


def measure(width):
    from PyQt6.QtGui import QColor, QImage, QPainter
    from share_l import pipeline
    from share_l.config import cfg

    height = width * 9 // 16
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#263043"))
    painter = QPainter(image)
    for y in range(10, height, 18):
        for x in range(16, width, 256):
            painter.fillRect(x, y, 30 + (x + y) % 190, 10, QColor(90 + y % 140, 100 + x % 120, 188))
    painter.end()
    cfg.data.update(save_dir=os.environ["HOME"], task_copy_image=False, task_show_notification=False)
    samples = []
    for _ in range(11):
        start = time.perf_counter()
        path, ok = pipeline.process(image, interactive=False)
        samples.append((time.perf_counter() - start) * 1000)
        if not ok:
            raise RuntimeError("Save failed")
        os.unlink(path)
    print(
        f"{width}x{height} median={statistics.median(samples[1:]):.1f} ms "
        f"max={max(samples[1:]):.1f} ms peak={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.1f} MiB"
    )


if __name__ == "__main__":
    if len(sys.argv) == 1:
        for width in (1920, 3840):
            with tempfile.TemporaryDirectory() as home:
                subprocess.run(
                    [sys.executable, "-m", "scripts.benchmark", str(width)],
                    check=True,
                    env=dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home),
                )
    else:
        measure(int(sys.argv[1]))
