"""Fullscreen multi-monitor capture overlay and annotation editor."""

import logging
import os
from . import pipeline
from PyQt6.QtWidgets import QWidget, QPushButton, QHBoxLayout, QInputDialog, QColorDialog
from PyQt6.QtCore import Qt, QRect, QPoint, QPointF, pyqtSignal
from PyQt6.QtGui import QPainter, QPixmap, QImage, QColor, QPen, QFont, QPolygonF, QCursor, QPainterPath
from .config import cfg
from .effects import apply_image_effects
from .recorder import RecordControlBar
from .screens import (
    get_virtual_desktop,
    compute_display_rect,
    logical_rect_to_physical_crop,
)
from .backends import copy_text_to_clipboard, notify, get_visible_windows_rects

_pins = set()

log = logging.getLogger("share_l.overlay")


def build_edit_save_path(source_path: str, overwrite: bool = False) -> str:
    """Return output path for an edited file: original path on overwrite, else sibling with _edit suffix."""
    if overwrite:
        return source_path
    root, ext = os.path.splitext(source_path)
    if not ext:
        ext = ".png"
    candidate = f"{root}_edit{ext}"
    counter = 2
    while os.path.exists(candidate):
        candidate = f"{root}_edit_{counter}{ext}"
        counter += 1
    return candidate


class PinnedWindow(QWidget):
    def __init__(self, pixmap: QPixmap, pos: QPoint):
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.pixmap = pixmap
        self.opacity_level = 1.0
        self.resize(pixmap.width() + 4, pixmap.height() + 4)
        self.move(pos)
        self.drag_pos = QPoint()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 174, 255))
        p.drawPixmap(2, 2, self.pixmap)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        elif event.button() == Qt.MouseButton.RightButton:
            self.close()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_pos)

    def wheelEvent(self, event):
        delta = 0.1 if event.angleDelta().y() > 0 else -0.1
        self.opacity_level = max(0.2, min(1.0, self.opacity_level + delta))
        self.setWindowOpacity(self.opacity_level)


class ShareLOverlay(QWidget):
    capture_completed = pyqtSignal(str)

    def __init__(self, img_path: str, mode: str = "region", virtual_desktop=None):
        super().__init__()
        self.mode = mode
        self.source_path = img_path
        self.is_edit_mode = mode == "edit"
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self.vd = virtual_desktop or get_virtual_desktop()
        self.setGeometry(self.vd.x, self.vd.y, self.vd.width, self.vd.height)

        self.native_image = QImage(img_path)
        if self.native_image.isNull():
            log.warning("Failed to load image for overlay: %s", img_path)
            self.native_image = QImage(self.vd.width, self.vd.height, QImage.Format.Format_ARGB32)
            self.native_image.fill(Qt.GlobalColor.black)
        self.native_pixmap = QPixmap.fromImage(self.native_image)

        self._fit_canvas(self.vd.width, self.vd.height)

        if self.is_edit_mode or not cfg.get("smart_window_snap"):
            self.window_rects = []
        else:
            self.window_rects = [QRect(*r) for r in get_visible_windows_rects()]
        self.hovered_window = QRect()

        self.mouse_pos = self.mapFromGlobal(QCursor.pos())
        self.selecting = False
        self.drawing = False
        self.selection = QRect(self.display_rect) if self.is_edit_mode else QRect()
        self.start_pt = QPoint()

        self.current_tool = None
        self.draw_color = QColor(255, 45, 45)
        self.stroke_width = 4
        self.step_counter = 1
        self.annotations = []
        self.current_action = None
        self.rec_bar = None

        self.init_toolbar()
        if self.is_edit_mode:
            self.position_toolbar()

    def _fit_canvas(self, width, height):
        dx, dy, dw, dh = compute_display_rect(
            (width, height),
            (self.native_pixmap.width(), self.native_pixmap.height()),
            allow_upscale=not self.is_edit_mode,
            padding=80 if self.is_edit_mode else 0,
        )
        self._display_rect_tuple = (dx, dy, dw, dh)
        self.display_rect = QRect(dx, dy, dw, dh)

        # At 1:1 Qt can share the original pixels until a painter writes to them.
        if not self.is_edit_mode and (width, height) == (self.native_pixmap.width(), self.native_pixmap.height()):
            self.bg_pixmap = QPixmap(self.native_pixmap)
        else:
            self.bg_pixmap = QPixmap(width, height)
            self.bg_pixmap.fill(QColor(18, 19, 22) if self.is_edit_mode else Qt.GlobalColor.black)
            scaled_for_view = self.native_pixmap.scaled(
                dw,
                dh,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            bp = QPainter(self.bg_pixmap)
            bp.drawPixmap(dx, dy, scaled_for_view)
            bp.end()

        # Pre-render dimmed backdrop once so dragging is 60+ FPS with zero allocations
        self.dim_pixmap = QPixmap(self.bg_pixmap)
        dp = QPainter(self.dim_pixmap)
        dp.fillRect(self.dim_pixmap.rect(), QColor(0, 0, 0, 140 if self.is_edit_mode else 115))
        dp.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Wayland may assign fullscreen to just one output. Keep the entire
        # captured desktop reachable and preserve original pixel coordinates.
        if (
            hasattr(self, "toolbar")
            and event.size() != self.bg_pixmap.size()
            and not self.annotations
            and not self.selecting
            and not self.drawing
        ):
            was_full = self.selection == self.display_rect
            if self.selection.isNull() or was_full:
                self._fit_canvas(event.size().width(), event.size().height())
                self.window_rects = []
                if was_full:
                    self.selection = QRect(self.display_rect)
                    self.position_toolbar()

    def showFullScreen(self):
        # X11 fullscreen requests are constrained to one output by the window manager.
        from PyQt6.QtGui import QGuiApplication

        if len(self.vd.screens) > 1 and QGuiApplication.platformName() == "xcb":
            self.setWindowFlag(Qt.WindowType.X11BypassWindowManagerHint, True)
            self.setGeometry(self.vd.x, self.vd.y, self.vd.width, self.vd.height)
            self.show()
        else:
            super().showFullScreen()

    def showEvent(self, event):
        super().showEvent(event)
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def init_toolbar(self):
        self.toolbar = QWidget(self)
        self.toolbar.setCursor(Qt.CursorShape.ArrowCursor)
        self.toolbar.setStyleSheet("""
            QWidget { background: #141517; border: 1px solid #3d3d3d; border-radius: 6px; }
            QPushButton {
                color: #f0f0f0; background: #232529; border: 1px solid #383a40;
                padding: 5px 8px; border-radius: 4px; font-weight: bold; font-size: 12px;
            }
            QPushButton:hover { background: #34373c; border-color: #00a8fc; }
            QPushButton:checked { background: #0078d7; border-color: #3399ff; }
        """)
        layout = QHBoxLayout(self.toolbar)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self.tool_buttons = {}
        tools = [
            ("rect", "▭ Рамка"),
            ("fill_rect", "◼ Заливка"),
            ("eraser", "🧽 Ластик"),
            ("ellipse", "◯ Круг"),
            ("arrow", "↗ Стрелка"),
            ("pen", "✎ Маркер"),
            ("highlight", "🖍 Хайлайт"),
            ("blur", "▦ Пиксели"),
            ("magnify", "🔎 Линза 2x"),
            ("step", "① Шаг"),
            ("callout", "💬 Выноска"),
            ("text", "T Текст"),
        ]
        for key, label in tools:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, k=key: self.select_tool(k))
            layout.addWidget(btn)
            self.tool_buttons[key] = btn

        btn_color = QPushButton("🎨")
        btn_color.setToolTip("Выбрать цвет")
        btn_color.clicked.connect(self.pick_color)
        layout.addWidget(btn_color)

        btn_undo = QPushButton("↶")
        btn_undo.setToolTip("Отменить (Ctrl+Z)")
        btn_undo.clicked.connect(self.undo_last)
        layout.addWidget(btn_undo)

        if not self.is_edit_mode:
            btn_vid = QPushButton("🎥 MP4")
            btn_vid.setToolTip("Записать видео выделенной области")
            btn_vid.clicked.connect(lambda: self.start_region_recording("mp4"))
            layout.addWidget(btn_vid)

            btn_gif = QPushButton("🎞 GIF")
            btn_gif.setToolTip("Записать GIF выделенной области")
            btn_gif.clicked.connect(lambda: self.start_region_recording("gif"))
            layout.addWidget(btn_gif)

        btn_pin = QPushButton("📌 Pin (P)")
        btn_pin.clicked.connect(self.pin_selection)
        layout.addWidget(btn_pin)

        btn_ocr = QPushButton("🔍 OCR (O)")
        btn_ocr.clicked.connect(self.ocr_selection)
        layout.addWidget(btn_ocr)

        btn_up = QPushButton("☁ Upload (U)")
        btn_up.clicked.connect(self.upload_selection)
        layout.addWidget(btn_up)

        if self.is_edit_mode:
            btn_overwrite = QPushButton("💾 Перезаписать")
            btn_overwrite.setToolTip("Перезаписать исходный файл")
            btn_overwrite.clicked.connect(lambda: self.execute_after_capture_tasks(overwrite=True))
            layout.addWidget(btn_overwrite)

            btn_save = QPushButton("✔ Сохранить (_edit)")
        else:
            btn_save = QPushButton("✔ Готово (Enter)")

        btn_save.setStyleSheet("background: #238636; color: white; border-color: #2ea043;")
        btn_save.clicked.connect(lambda: self.execute_after_capture_tasks(overwrite=False))
        layout.addWidget(btn_save)

        self.toolbar.hide()

    def start_region_recording(self, fmt: str):
        cfg.snapshot()
        if not (cfg.get("task_save_file") or (cfg.get("task_upload") and not cfg.get("private_mode"))):
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, "Share-L", "Для записи включите сохранение или загрузку.")
            return
        target = self.display_rect if self.selection.isNull() else self.selection
        if min(target.width(), target.height()) < 16:
            notify("Share-L", "Выберите область не меньше 16×16.")
            return
        x, y, w, h = logical_rect_to_physical_crop(
            (target.x(), target.y(), target.width(), target.height()),
            (self.width(), self.height()),
            (self.vd.width, self.vd.height),
            display_rect=self._display_rect_tuple,
        )
        global_rect = QRect(x + self.vd.x, y + self.vd.y, w, h)
        from . import cast

        if getattr(self, "portal_recording", None) or (cast.use_cast() and cast.available()):
            px, py, pw, ph = logical_rect_to_physical_crop(
                (target.x(), target.y(), target.width(), target.height()),
                (self.width(), self.height()),
                (self.native_image.width(), self.native_image.height()),
                display_rect=self._display_rect_tuple,
            )
            if min(pw, ph) < 16:
                notify("Share-L", "Выберите область не меньше 16×16.")
                return
            if not getattr(self, "portal_recording", None) and not cast.reopen(self):
                notify("Share-L", "Для записи выберите тот же монитор.")
                return
        self.hide()
        self.recording = True
        self.rec_bar = RecordControlBar(global_rect, fmt=fmt, virtual_desktop=self.vd)
        if getattr(self, "portal_recording", None):
            self.rec_bar.portal_recording = self.portal_recording
            self.rec_bar.portal_rect = (px, py, pw & ~1, ph & ~1)
        self.rec_bar.recording_finished.connect(self.capture_completed.emit)
        self.rec_bar.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.rec_bar.destroyed.connect(lambda: setattr(self, "recording", False))
        self.rec_bar.destroyed.connect(self.close)
        self.rec_bar.show()

    def select_tool(self, key):
        for k, b in self.tool_buttons.items():
            b.setChecked(k == key)
        self.current_tool = key
        self.setCursor(Qt.CursorShape.CrossCursor)

    def pick_color(self):
        c = QColorDialog.getColor(self.draw_color, self, "Цвет инструмента Share-L")
        if c.isValid():
            self.draw_color = c

    def undo_last(self):
        if self.annotations:
            last = self.annotations.pop()
            if last["type"] == "step":
                self.step_counter = max(1, self.step_counter - 1)
            self.update()

    def position_toolbar(self):
        if self.selection.isNull() or self.selection.width() < 15:
            self.toolbar.hide()
            return
        self.toolbar.adjustSize()
        x = max(10, min(self.selection.right() - self.toolbar.width(), self.width() - self.toolbar.width() - 10))
        y = self.selection.bottom() + 8
        if y + self.toolbar.height() > self.height() - 10:
            y = max(10, self.selection.top() - self.toolbar.height() - 8)
        self.toolbar.move(x, y)
        self.toolbar.show()

    def copy_color(self, color):
        ok = copy_text_to_clipboard(color)
        notify("Share-L Пипетка", f"Цвет {color} скопирован" if ok else "Ошибка копирования")

    def sample_native_color(self, logical_pos: QPoint) -> QColor:
        px, py, _, _ = logical_rect_to_physical_crop(
            (logical_pos.x(), logical_pos.y(), 1, 1),
            (self.vd.width, self.vd.height),
            (self.native_image.width(), self.native_image.height()),
            display_rect=self._display_rect_tuple,
        )
        return self.native_image.pixelColor(px, py)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            if not self.selection.isNull() and not self.is_edit_mode:
                self.selection = QRect()
                self.annotations.clear()
                self.current_tool = None
                self.toolbar.hide()
                self.update()
            else:
                self.close()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.pos()
            if self.mode == "color_picker":
                px_c = self.sample_native_color(pos).name().upper()
                self.copy_color(px_c)
                self.close()
                return

            if self.current_tool is None or self.selection.isNull():
                self.selecting = True
                self.start_pt = pos
                self.selection = QRect(pos, pos)
                self.toolbar.hide()
            else:
                if self.current_tool == "step":
                    self.annotations.append(
                        {"type": "step", "pos": pos, "num": self.step_counter, "color": self.draw_color}
                    )
                    self.step_counter += 1
                elif self.current_tool == "text":
                    text, ok = QInputDialog.getText(self, "Share-L Текст", "Введите подпись:")
                    if ok and text:
                        self.annotations.append(
                            {
                                "type": "text",
                                "pos": pos,
                                "text": text,
                                "color": self.draw_color,
                                "size": max(14, self.stroke_width * 4),
                            }
                        )
                elif self.current_tool == "callout":
                    text, ok = QInputDialog.getText(self, "Share-L Выноска", "Текст облачка-выноски:")
                    if ok and text:
                        self.annotations.append({"type": "callout", "pos": pos, "text": text, "color": self.draw_color})
                else:
                    sample_c = self.sample_native_color(pos)
                    self.drawing = True
                    self.current_action = {
                        "type": self.current_tool,
                        "start": pos,
                        "end": pos,
                        "points": [pos],
                        "color": sample_c if self.current_tool == "eraser" else self.draw_color,
                        "width": self.stroke_width,
                    }
            self.update()

    def mouseMoveEvent(self, event):
        self.mouse_pos = event.pos()
        if self.selecting:
            self.selection = QRect(self.start_pt, self.mouse_pos).normalized()
            if self.is_edit_mode:
                self.selection = self.selection.intersected(self.display_rect)
        elif self.drawing and self.current_action:
            self.current_action["end"] = self.mouse_pos
            if self.current_action["type"] in ("pen", "highlight"):
                self.current_action["points"].append(self.mouse_pos)
        elif self.selection.isNull() and self.window_rects:
            self.hovered_window = QRect()
            for r in self.window_rects:
                if r.contains(self.mouse_pos):
                    self.hovered_window = r
                    break
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.selecting:
                self.selecting = False
                if self.selection.width() < 6 and self.selection.height() < 6:
                    if self.is_edit_mode:
                        self.selection = QRect(self.display_rect)
                        self.position_toolbar()
                        self.update()
                        return
                    if not self.hovered_window.isNull():
                        self.selection = self.hovered_window
                    else:
                        self.selection = QRect()
                        self.update()
                        return

                if self.mode == "ruler":
                    return
                if self.mode == "ocr":
                    self.ocr_selection()
                    return
                if self.mode == "qr":
                    self.qr_selection()
                    return
                if self.mode in ("record_mp4", "record_gif"):
                    fmt = "gif" if self.mode == "record_gif" else "mp4"
                    self.start_region_recording(fmt)
                    return

                hold_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                if not self.is_edit_mode and not cfg.get("task_open_editor") and not hold_shift:
                    self.execute_after_capture_tasks()
                    return

                self.position_toolbar()
            elif self.drawing and self.current_action:
                self.drawing = False
                self.annotations.append(self.current_action)
                self.current_action = None
            self.update()

    def mouseDoubleClickEvent(self, event):
        if not self.selection.isNull() and not self.is_edit_mode:
            self.execute_after_capture_tasks()

    def wheelEvent(self, event):
        delta = 1 if event.angleDelta().y() > 0 else -1
        self.stroke_width = max(1, min(25, self.stroke_width + delta))
        self.update()

    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()
        ch = (event.text() or "").lower()
        if key == Qt.Key.Key_Escape:
            self.close()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.execute_after_capture_tasks(overwrite=False)
        elif (key == Qt.Key.Key_Z or ch == "я") and (mods & Qt.KeyboardModifier.ControlModifier):
            self.undo_last()
        elif (key == Qt.Key.Key_C or ch == "с") and not (mods & Qt.KeyboardModifier.ControlModifier):
            if self.selection.isNull() and self.current_tool is None and not self.annotations:
                px_c = self.sample_native_color(self.mouse_pos).name().upper()
                self.copy_color(px_c)
                self.close()
        elif key == Qt.Key.Key_P or ch == "з":
            self.pin_selection()
        elif key == Qt.Key.Key_O or ch == "щ":
            self.ocr_selection()
        elif key == Qt.Key.Key_U or ch == "г":
            self.upload_selection()

    def render_annotations_on_painter(self, p: QPainter, source_pixmap: QPixmap):
        items = self.annotations + ([self.current_action] if self.current_action else [])
        for it in items:
            t = it["type"]
            if t == "blur":
                r = QRect(it["start"], it["end"]).normalized().intersected(source_pixmap.rect())
                if r.width() > 4 and r.height() > 4:
                    sub = source_pixmap.copy(r)
                    sm = sub.scaled(
                        max(1, r.width() // 12),
                        max(1, r.height() // 12),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.FastTransformation,
                    )
                    px = sm.scaled(
                        r.width(),
                        r.height(),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.FastTransformation,
                    )
                    p.drawPixmap(r.topLeft(), px.copy(0, 0, r.width(), r.height()))
            elif t == "magnify":
                r = QRect(it["start"], it["end"]).normalized().intersected(source_pixmap.rect())
                if r.width() > 10 and r.height() > 10:
                    center = r.center()
                    src_w, src_h = max(4, r.width() // 2), max(4, r.height() // 2)
                    src_rect = QRect(center.x() - src_w // 2, center.y() - src_h // 2, src_w, src_h).intersected(
                        source_pixmap.rect()
                    )
                    zoomed = source_pixmap.copy(src_rect).scaled(
                        r.size(),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    p.save()
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    path = QPainterPath()
                    path.addEllipse(QRect(r.topLeft(), r.size()))
                    p.setClipPath(path)
                    p.drawPixmap(r.topLeft(), zoomed.copy(0, 0, r.width(), r.height()))
                    p.restore()
                    p.setPen(QPen(it["color"], 3))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawEllipse(r)
            elif t == "rect":
                p.setPen(QPen(it["color"], it["width"]))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRect(it["start"], it["end"]).normalized())
            elif t in ("fill_rect", "eraser"):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(it["color"])
                p.drawRect(QRect(it["start"], it["end"]).normalized())
            elif t == "ellipse":
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(QPen(it["color"], it["width"]))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRect(it["start"], it["end"]).normalized())
            elif t in ("pen", "highlight"):
                c = QColor(it["color"])
                w = it["width"]
                if t == "highlight":
                    c.setAlpha(110)
                    w = max(14, w * 4)
                pen = QPen(c, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                pts = it["points"]
                for i in range(1, len(pts)):
                    p.drawLine(pts[i - 1], pts[i])
            elif t == "arrow":
                self.draw_arrow(p, it["start"], it["end"], it["color"], it["width"])
            elif t == "step":
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setBrush(it["color"])
                p.setPen(QPen(Qt.GlobalColor.white, 2))
                c = it["pos"]
                p.drawEllipse(c, 14, 14)
                p.setFont(QFont("Sans", 11, QFont.Weight.Bold))
                p.drawText(QRect(c.x() - 14, c.y() - 14, 28, 28), Qt.AlignmentFlag.AlignCenter, str(it["num"]))
            elif t == "callout":
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setFont(QFont("Sans", 11, QFont.Weight.Bold))
                fm = p.fontMetrics()
                tw = fm.horizontalAdvance(it["text"]) + 20
                th = 30
                tip = it["pos"]
                bx = tip.x() - tw // 2
                by = tip.y() - th - 14
                box_rect = QRect(bx, by, tw, th)
                p.setBrush(it["color"])
                p.setPen(QPen(Qt.GlobalColor.white, 2))
                p.drawRoundedRect(box_rect, 6, 6)
                tail = QPolygonF(
                    [QPointF(tip.x() - 6, by + th), QPointF(tip.x() + 6, by + th), QPointF(tip.x(), tip.y())]
                )
                p.drawPolygon(tail)
                p.setPen(Qt.GlobalColor.white)
                p.drawText(box_rect, Qt.AlignmentFlag.AlignCenter, it["text"])
            elif t == "text":
                p.setPen(it["color"])
                p.setFont(QFont("Sans", it["size"], QFont.Weight.Bold))
                p.drawText(it["pos"], it["text"])

    def draw_arrow(self, p, start, end, color, width):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(start, end)
        dx, dy = end.x() - start.x(), end.y() - start.y()
        ln = (dx**2 + dy**2) ** 0.5
        if ln == 0:
            return
        ux, uy = dx / ln, dy / ln
        hl = max(14, width * 3.5)
        hx, hy = end.x() - ux * hl, end.y() - uy * hl
        px, py = -uy * (hl * 0.5), ux * (hl * 0.5)
        poly = QPolygonF([QPointF(end), QPointF(hx + px, hy + py), QPointF(hx - px, hy - py)])
        p.setBrush(color)
        p.drawPolygon(poly)

    def paintEvent(self, event):
        p = QPainter(self)

        if self.annotations or self.current_action:
            canvas = QPixmap(self.bg_pixmap)
            cp = QPainter(canvas)
            self.render_annotations_on_painter(cp, self.bg_pixmap)
            cp.end()
            p.drawPixmap(0, 0, canvas)
            p.fillRect(self.rect(), QColor(0, 0, 0, 140 if self.is_edit_mode else 115))
        else:
            canvas = self.bg_pixmap
            p.drawPixmap(0, 0, self.dim_pixmap)

        if self.selection.isNull() and not self.hovered_window.isNull():
            p.drawPixmap(self.hovered_window.topLeft(), canvas, self.hovered_window)
            p.setPen(QPen(QColor(0, 174, 255), 2, Qt.PenStyle.DashLine))
            p.drawRect(self.hovered_window)

        if not self.selection.isNull():
            p.drawPixmap(self.selection.topLeft(), canvas, self.selection)
            p.setPen(QPen(Qt.GlobalColor.white, 1, Qt.PenStyle.SolidLine))
            p.drawRect(self.selection)
            p.setPen(QPen(Qt.GlobalColor.black, 1, Qt.PenStyle.DashLine))
            p.drawRect(self.selection)

            _, _, phys_w, phys_h = logical_rect_to_physical_crop(
                (self.selection.x(), self.selection.y(), self.selection.width(), self.selection.height()),
                (self.vd.width, self.vd.height),
                (self.native_pixmap.width(), self.native_pixmap.height()),
                display_rect=self._display_rect_tuple,
            )
            txt = f"{phys_w}×{phys_h}"
            p.setFont(QFont("Monospace", 9, QFont.Weight.Bold))
            tw = p.fontMetrics().horizontalAdvance(txt) + 14
            by = max(4, self.selection.top() - 24)
            bx = max(4, self.selection.left())
            p.fillRect(QRect(bx, by, tw, 20), QColor(20, 20, 20, 220))
            p.setPen(Qt.GlobalColor.white)
            p.drawText(QRect(bx, by, tw, 20), Qt.AlignmentFlag.AlignCenter, txt)

        if (self.selecting or self.selection.isNull()) and not self.is_edit_mode:
            mx, my = self.mouse_pos.x(), self.mouse_pos.y()
            if cfg.get("show_crosshair"):
                p.setPen(QPen(QColor(0, 174, 255, 195), 1, Qt.PenStyle.DashLine))
                p.drawLine(0, my, self.width(), my)
                p.drawLine(mx, 0, mx, self.height())

            if cfg.get("show_magnifier"):
                gc = int(cfg.get("magnifier_size") or 15)
                zm = int(cfg.get("magnifier_zoom") or 8)
                ms = gc * zm
                bx = mx + 24 if mx + 24 + ms < self.width() else mx - ms - 24
                by = my + 24 if my + 24 + ms + 48 < self.height() else my - ms - 68

                src = QRect(mx - gc // 2, my - gc // 2, gc, gc)
                sub = self.bg_pixmap.copy(src).scaled(
                    ms, ms, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation
                )
                p.drawPixmap(bx, by, sub)

                p.setPen(QPen(QColor(255, 255, 255, 45), 1))
                for i in range(gc + 1):
                    p.drawLine(bx + i * zm, by, bx + i * zm, by + ms)
                    p.drawLine(bx, by + i * zm, bx + ms, by + i * zm)

                co = (gc // 2) * zm
                p.fillRect(QRect(bx + co, by, zm, ms), QColor(0, 174, 255, 75))
                p.fillRect(QRect(bx, by + co, ms, zm), QColor(0, 174, 255, 75))
                p.setPen(QPen(QColor(255, 50, 50), 1))
                p.drawRect(bx + co, by + co, zm, zm)
                p.setPen(QPen(Qt.GlobalColor.white, 2))
                p.drawRect(bx, by, ms, ms)

                px_c = self.sample_native_color(self.mouse_pos)
                c_str = f"({mx},{my}) {px_c.name().upper()}"
                p.fillRect(QRect(bx, by + ms + 2, ms + 20, 22), QColor(20, 20, 20, 235))
                p.fillRect(QRect(bx + 4, by + ms + 6, 14, 14), px_c)
                p.setPen(Qt.GlobalColor.white)
                p.setFont(QFont("Monospace", 8, QFont.Weight.Bold))
                p.drawText(QRect(bx + 22, by + ms + 2, ms, 22), Qt.AlignmentFlag.AlignVCenter, c_str)

    def render_native_crop(self) -> QPixmap:
        """Render background and annotations in native physical resolution and return cropped QPixmap."""
        if self.selection.isNull() or self.selection.width() < 2 or self.selection.height() < 2:
            self.selection = QRect(self.display_rect)

        px, py, pw, ph = logical_rect_to_physical_crop(
            (self.selection.x(), self.selection.y(), self.selection.width(), self.selection.height()),
            (self.vd.width, self.vd.height),
            (self.native_pixmap.width(), self.native_pixmap.height()),
            display_rect=self._display_rect_tuple,
        )

        if not self.annotations and not self.current_action:
            crop = self.native_pixmap.copy(QRect(px, py, pw, ph))
        else:
            native_canvas = QPixmap(self.native_pixmap)
            scale_x = self.native_pixmap.width() / max(1, self.display_rect.width())
            scale_y = self.native_pixmap.height() / max(1, self.display_rect.height())
            cp = QPainter(native_canvas)
            cp.scale(scale_x, scale_y)
            cp.translate(-self.display_rect.x(), -self.display_rect.y())
            self.render_annotations_on_painter(cp, self.bg_pixmap)
            cp.end()
            crop = native_canvas.copy(QRect(px, py, pw, ph))

        if self.is_edit_mode:
            return crop
        return apply_image_effects(crop)

    def get_cropped_pixmap_and_save(self, overwrite=False):
        crop = self.render_native_crop()
        path = (
            build_edit_save_path(self.source_path, overwrite)
            if self.is_edit_mode
            else pipeline.output_path(cfg.get("image_format"))
        )
        return crop, pipeline.save_image(crop.toImage(), path, overwrite and self.is_edit_mode)

    def execute_after_capture_tasks(self, overwrite=False, action="auto"):
        crop = self.render_native_crop()
        edit_path = (
            build_edit_save_path(self.source_path, overwrite) if self.is_edit_mode and action == "auto" else None
        )
        self.hide()
        try:
            fp, _ = pipeline.process(crop.toImage(), action, edit_path, overwrite and bool(edit_path))
        except (OSError, ValueError) as exc:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, "Share-L", f"Ошибка обработки снимка — {exc}")
            self.showFullScreen()
            return
        if action == "pin" or (action == "auto" and not self.is_edit_mode and cfg.get("task_pin_to_screen")):
            pin = PinnedWindow(crop, self.mapToGlobal(self.selection.topLeft()))
            _pins.add(pin)
            pin.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            pin.destroyed.connect(lambda: _pins.discard(pin))
            pin.show()
        self.capture_completed.emit(fp)
        self.close()

    def pin_selection(self):
        self.execute_after_capture_tasks(action="pin")

    def ocr_selection(self):
        self.execute_after_capture_tasks(action="run_ocr")

    def qr_selection(self):
        self.execute_after_capture_tasks(action="scan_qr")

    def upload_selection(self):
        self.execute_after_capture_tasks(action="upload")
