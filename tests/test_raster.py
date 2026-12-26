import pytest
from PyQt6.QtGui import QColor, QImage
from share_l.raster import encode


@pytest.mark.parametrize("fmt", ["RGB32", "RGBA8888", "ARGB32_Premultiplied", "Grayscale8"])
def test_png_preserves_pixels_without_metadata(fmt):
    image = QImage(641, 360, getattr(QImage.Format, "Format_" + fmt))
    image.fill(QColor(40, 110, 230, 120))
    image.setText("Comment", "private")
    data = encode(image, "png")
    assert len(data) < 30000
    result = QImage.fromData(data)
    assert result.size() == image.size()
    assert result.pixelColor(640, 359) == image.convertToFormat(QImage.Format.Format_RGBA8888).pixelColor(640, 359)
    assert not result.textKeys()
    assert image.text("Comment") == "private"
