from PyQt6.QtWidgets import QGraphicsDropShadowEffect, QGraphicsScene, QGraphicsPixmapItem
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QPainter, QPixmap, QImage, QColor, QFont
from .config import cfg


def apply_image_effects(pixmap: QPixmap) -> QPixmap:
    if not cfg.get("task_add_effects"):
        return pixmap

    res = pixmap

    if cfg.get("fx_border"):
        b_size = int(cfg.get("fx_border_size") or 2)
        b_col = QColor(cfg.get("fx_border_color") or "#00a8fc")
        bordered = QPixmap(res.width() + b_size * 2, res.height() + b_size * 2)
        bordered.fill(b_col)
        p = QPainter(bordered)
        p.drawPixmap(b_size, b_size, res)
        p.end()
        res = bordered

    if cfg.get("fx_watermark"):
        wm_text = (cfg.get("fx_watermark_text") or "").strip()
        if wm_text:
            p = QPainter(res)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = QFont("Sans", 11, QFont.Weight.Bold)
            p.setFont(font)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(wm_text) + 16
            th = fm.height() + 8
            rx = max(4, res.width() - tw - 10)
            ry = max(4, res.height() - th - 10)
            p.fillRect(rx, ry, tw, th, QColor(0, 0, 0, 140))
            p.setPen(QColor(255, 255, 255, 220))
            p.drawText(rx, ry, tw, th, int(Qt.AlignmentFlag.AlignCenter), wm_text)
            p.end()

    if cfg.get("fx_shadow"):
        blur = int(cfg.get("fx_shadow_blur") or 14)
        pad = blur + 10
        img = QImage(
            res.width() + pad * 2,
            res.height() + pad * 2,
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        img.fill(Qt.GlobalColor.transparent)

        scene = QGraphicsScene()
        item = QGraphicsPixmapItem(res)
        item.setPos(pad, pad)

        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(blur)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 160))
        item.setGraphicsEffect(shadow)
        scene.addItem(item)

        p = QPainter(img)
        scene.render(p, QRectF(), QRectF(0, 0, img.width(), img.height()))
        p.end()
        res = QPixmap.fromImage(img)

    return res
