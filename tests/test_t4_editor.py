"""Tests for T4: editing an existing image from history without aspect ratio distortion."""

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QColor, QImage

from share_l.overlay import ShareLOverlay, build_edit_save_path
from share_l.screens import ScreenInfo, compute_virtual_desktop


def test_build_edit_save_path_suffix_and_overwrite(tmp_path):
    src = tmp_path / "shot.png"
    src.write_bytes(b"placeholder")

    assert build_edit_save_path(str(src), overwrite=False) == str(tmp_path / "shot_edit.png")
    assert build_edit_save_path(str(src), overwrite=True) == str(src)

    (tmp_path / "shot_edit.png").write_bytes(b"placeholder")
    assert build_edit_save_path(str(src), overwrite=False) == str(tmp_path / "shot_edit_2.png")


def test_edit_400x200_adds_annotation_and_saves_exact_dimensions(tmp_path, qtbot):
    src = tmp_path / "small.png"
    img = QImage(400, 200, QImage.Format.Format_RGB32)
    img.fill(QColor(30, 60, 90))
    assert img.save(str(src), "PNG")

    vd = compute_virtual_desktop([ScreenInfo(0, 0, 1920, 1080, dpr=1.0)])
    ov = ShareLOverlay(str(src), mode="edit", virtual_desktop=vd)
    qtbot.addWidget(ov)

    # Centered 1:1 without stretching to 1920x1080
    assert ov.display_rect == QRect(760, 440, 400, 200)
    assert ov.selection == ov.display_rect

    # Add a red filled rectangle annotation at native (10..60, 10..60)
    ov.annotations.append(
        {
            "type": "fill_rect",
            "start": QPoint(770, 450),
            "end": QPoint(820, 500),
            "points": [QPoint(770, 450)],
            "color": QColor(255, 0, 0),
            "width": 4,
        }
    )

    _, edit_path = ov.get_cropped_pixmap_and_save(overwrite=False)
    assert edit_path == str(tmp_path / "small_edit.png")

    edited = QImage(edit_path)
    assert (edited.width(), edited.height()) == (400, 200)
    annotated_px = edited.pixelColor(25, 25)
    assert annotated_px.red() > 200 and annotated_px.green() < 20 and annotated_px.blue() < 20
    untouched_px = edited.pixelColor(350, 150)
    assert (untouched_px.red(), untouched_px.green(), untouched_px.blue()) == (30, 60, 90)

    # Original file must remain intact until explicit overwrite
    orig_check = QImage(str(src))
    assert orig_check.pixelColor(25, 25) == QColor(30, 60, 90)

    # Explicit overwrite updates the original file with exact 400x200 dimensions
    _, overwrite_path = ov.get_cropped_pixmap_and_save(overwrite=True)
    assert overwrite_path == str(src)
    overwritten = QImage(str(src))
    assert (overwritten.width(), overwritten.height()) == (400, 200)
    assert overwritten.pixelColor(25, 25).red() > 200


def test_edit_large_image_fits_keep_aspect_ratio_and_preserves_native_size(tmp_path, qtbot):
    src = tmp_path / "wide.png"
    img = QImage(3000, 1500, QImage.Format.Format_RGB32)
    img.fill(QColor(20, 40, 80))
    assert img.save(str(src), "PNG")

    vd = compute_virtual_desktop([ScreenInfo(0, 0, 1920, 1080, dpr=1.0)])
    ov = ShareLOverlay(str(src), mode="edit", virtual_desktop=vd)
    qtbot.addWidget(ov)

    assert ov.display_rect.width() <= 1920
    assert ov.display_rect.height() <= 1080
    aspect = ov.display_rect.width() / ov.display_rect.height()
    assert abs(aspect - 2.0) < 0.02

    _, edit_path = ov.get_cropped_pixmap_and_save(overwrite=False)
    out = QImage(edit_path)
    assert (out.width(), out.height()) == (3000, 1500)


def test_one_output_window_preserves_full_desktop(tmp_path, qtbot):
    src = tmp_path / "two-screens.png"
    image = QImage(1920, 640, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    assert image.save(str(src))
    vd = compute_virtual_desktop([ScreenInfo(0, 0, 960, 640), ScreenInfo(960, 0, 960, 640)])
    ov = ShareLOverlay(str(src), virtual_desktop=vd)
    qtbot.addWidget(ov)
    ov.resize(960, 640)
    ov.show()
    assert ov.rect().contains(ov.display_rect)
    assert ov.render_native_crop().size() == image.size()
    ov.selection = QRect(480, 160, 480, 320)
    assert ov.render_native_crop().width() == 960
