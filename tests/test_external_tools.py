"""Exercise real local tools on generated data, without touching a desktop."""

import shutil
import subprocess

import pytest
from PyQt6.QtGui import QImage, QPainter, QFont
from share_l import backends


@pytest.mark.skipif(not all(map(shutil.which, ["qrencode", "zbarimg"])), reason="QR tools unavailable")
@pytest.mark.parametrize("message", ["Share-L 123", "Проверка 2026"])
def test_qr_round_trip(tmp_path, message):
    path = str(tmp_path / "code.png")
    assert backends.generate_qr(message, path)
    assert backends.decode_qr(path) == message


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Tesseract unavailable")
@pytest.mark.parametrize("message,lang", [("HELLO WORLD", "eng"), ("ПРИВЕТ МИР", "rus")])
def test_ocr_round_trip(tmp_path, qapp, message, lang):
    if lang not in subprocess.check_output(["tesseract", "--list-langs"], text=True).split():
        pytest.skip(f"{lang} unavailable")
    image = QImage(600, 100, QImage.Format.Format_RGB32)
    image.fill(0xFFFFFFFF)
    painter = QPainter(image)
    painter.setFont(QFont("DejaVu Sans", 32))
    painter.drawText(30, 65, message)
    painter.end()
    path = str(tmp_path / "ocr.png")
    assert image.save(path)
    assert backends.run_ocr(path) == message
    assert not list(tmp_path.rglob("ocr_*.png"))
