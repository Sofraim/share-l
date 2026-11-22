"""Tests for T3: multi-monitor virtual desktop geometry and HiDPI native resolution cropping."""

from pathlib import Path
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QColor, QImage

from share_l.config import cfg
from share_l.overlay import ShareLOverlay
from share_l.screens import (
    ScreenInfo,
    compute_virtual_desktop,
    logical_rect_to_physical_crop,
    crop_native_qimage,
)


def test_dual_monitor_3840x1080_virtual_desktop_and_crop():
    screens = [
        ScreenInfo(0, 0, 1920, 1080, dpr=1.0),
        ScreenInfo(1920, 0, 1920, 1080, dpr=1.0),
    ]
    vd = compute_virtual_desktop(screens)
    assert (vd.x, vd.y, vd.width, vd.height) == (0, 0, 3840, 1080)

    # Selection on the second monitor: logical (2100, 150, 400, 300)
    px, py, pw, ph = logical_rect_to_physical_crop(
        (2100, 150, 400, 300),
        (vd.width, vd.height),
        (3840, 1080),
    )
    assert (px, py, pw, ph) == (2100, 150, 400, 300)

    synth_img = QImage(3840, 1080, QImage.Format.Format_RGB32)
    synth_img.fill(QColor(10, 20, 30))
    cropped = crop_native_qimage(synth_img, QRect(2100, 150, 400, 300), (vd.width, vd.height))
    assert (cropped.width(), cropped.height()) == (400, 300)


def test_hidpi_dpr2_3840x2160_crop_100x100_logical_gives_200x200_physical():
    screens = [ScreenInfo(0, 0, 1920, 1080, dpr=2.0)]
    vd = compute_virtual_desktop(screens)
    assert (vd.width, vd.height, vd.max_dpr) == (1920, 1080, 2.0)

    px, py, pw, ph = logical_rect_to_physical_crop(
        (100, 200, 100, 100),
        (vd.width, vd.height),
        (3840, 2160),
    )
    assert (px, py, pw, ph) == (200, 400, 200, 200)

    synth_4k = QImage(3840, 2160, QImage.Format.Format_RGB32)
    synth_4k.fill(QColor(40, 80, 120))
    cropped = crop_native_qimage(synth_4k, QRect(100, 200, 100, 100), (vd.width, vd.height))
    assert (cropped.width(), cropped.height()) == (200, 200)


def test_overlay_saves_native_resolution_and_has_no_ignore_aspect_ratio(tmp_path, qtbot):
    overlay_src = Path(__file__).resolve().parent.parent / "share_l" / "overlay.py"
    assert "IgnoreAspectRatio" not in overlay_src.read_text(encoding="utf-8")

    old_fx = cfg.get("task_add_effects")
    old_dir = cfg.get("save_dir")
    cfg.set("task_add_effects", False)
    cfg.set("save_dir", str(tmp_path))

    try:
        img_path = tmp_path / "hidpi_input.png"
        img = QImage(3840, 2160, QImage.Format.Format_RGB32)
        img.fill(QColor(90, 140, 210))
        img.save(str(img_path), "PNG")

        vd = compute_virtual_desktop([ScreenInfo(0, 0, 1920, 1080, dpr=2.0)])
        ov = ShareLOverlay(str(img_path), virtual_desktop=vd)
        qtbot.addWidget(ov)

        assert (ov.width(), ov.height()) == (1920, 1080)
        ov.selection = QRect(50, 50, 100, 100)
        crop_pix = ov.render_native_crop()
        assert (crop_pix.width(), crop_pix.height()) == (200, 200)
    finally:
        cfg.set("task_add_effects", old_fx)
        cfg.set("save_dir", old_dir)
