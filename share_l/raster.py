"""Pixel-only Qt image encoding and OCR preparation."""

from PyQt6.QtCore import QBuffer, QIODevice, Qt
from PyQt6.QtGui import QImage, QImageReader


def read_image(path):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise OSError("Не удалось прочитать изображение")
    return image


def encode(image, ext, quality=95, strip=True):
    fmt = ext.upper()
    if fmt == "JPG":
        fmt = "JPEG"
    buf = QBuffer()
    if not buf.open(QIODevice.OpenModeFlag.WriteOnly) or image.isNull():
        raise OSError("Не удалось подготовить изображение")
    if strip:
        # Construct from raw pixels without text, EXIF or an embedded color profile.
        # Keep the owner alive until Qt finishes reading the borrowed buffer.
        owner = image
        if image.format() not in (QImage.Format.Format_RGB32, QImage.Format.Format_RGBA8888):
            owner = image.convertToFormat(QImage.Format.Format_RGBA8888)
        image = QImage(owner.constBits(), owner.width(), owner.height(), owner.bytesPerLine(), owner.format())
    if not image.save(buf, fmt, 80 if fmt == "PNG" else quality):
        raise OSError("Ошибка кодирования изображения")
    return bytes(buf.data())


def grayscale(image):
    return image.convertToFormat(QImage.Format.Format_Grayscale8)


def mean_lightness(image):
    sample = image.scaled(128, 128, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    # Keep the image alive while reading its buffer.
    grey = grayscale(sample)
    return sum(grey.constBits().asstring(grey.sizeInBytes())) / grey.sizeInBytes()


def ocr_image(image):
    grey = grayscale(image)
    if mean_lightness(grey) < 128:
        grey.invertPixels()
    scale = min(3, (64_000_000 / (grey.width() * grey.height())) ** 0.5)
    result = grey.scaled(
        max(1, int(grey.width() * scale)),
        max(1, int(grey.height() * scale)),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    size = result.sizeInBytes()
    pixels = result.bits()
    pixels.setsize(size)
    raw = bytes(pixels)
    lo, hi = min(raw), max(raw)
    if hi > lo:
        table = bytes(max(0, min(255, (v - lo) * 255 // (hi - lo))) for v in range(256))
        pixels[:] = raw.translate(table)
    return result
