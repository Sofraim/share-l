"""Multi-monitor virtual desktop geometry and HiDPI coordinate mapping."""

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QGuiApplication, QImage


@dataclass(frozen=True)
class ScreenInfo:
    """Logical geometry and device pixel ratio of a single display."""

    x: int
    y: int
    width: int
    height: int
    dpr: float = 1.0


@dataclass(frozen=True)
class VirtualDesktop:
    """Bounding logical rectangle across all connected displays."""

    x: int
    y: int
    width: int
    height: int
    max_dpr: float
    screens: Tuple[ScreenInfo, ...]


def compute_virtual_desktop(screens: Sequence[ScreenInfo]) -> VirtualDesktop:
    """Compute the bounding virtual desktop rectangle from a sequence of ScreenInfo."""
    if not screens:
        default_screen = ScreenInfo(0, 0, 1920, 1080, 1.0)
        return VirtualDesktop(0, 0, 1920, 1080, 1.0, (default_screen,))

    min_x = min(s.x for s in screens)
    min_y = min(s.y for s in screens)
    max_right = max(s.x + s.width for s in screens)
    max_bottom = max(s.y + s.height for s in screens)
    max_dpr = max(max(1.0, float(s.dpr)) for s in screens)

    return VirtualDesktop(
        x=min_x,
        y=min_y,
        width=max(1, max_right - min_x),
        height=max(1, max_bottom - min_y),
        max_dpr=max_dpr,
        screens=tuple(screens),
    )


def get_virtual_desktop() -> VirtualDesktop:
    """Query QGuiApplication.screens() and return the current VirtualDesktop."""
    qt_screens = QGuiApplication.screens()
    infos: List[ScreenInfo] = []
    for scr in qt_screens:
        geo = scr.geometry()
        dpr = float(scr.devicePixelRatio() or 1.0)
        infos.append(ScreenInfo(geo.x(), geo.y(), geo.width(), geo.height(), dpr))
    return compute_virtual_desktop(infos)


def compute_display_rect(
    virtual_size: Tuple[int, int],
    image_size: Tuple[int, int],
    allow_upscale: bool = True,
    padding: int = 0,
) -> Tuple[int, int, int, int]:
    """Fit image_size inside virtual_size preserving aspect ratio (KeepAspectRatio), centered."""
    vw, vh = max(1, virtual_size[0]), max(1, virtual_size[1])
    iw, ih = max(1, image_size[0]), max(1, image_size[1])

    avail_w = max(1, vw - padding * 2)
    avail_h = max(1, vh - padding * 2)
    scale = min(avail_w / iw, avail_h / ih)
    if not allow_upscale:
        scale = min(1.0, scale)

    disp_w = max(1, int(round(iw * scale)))
    disp_h = max(1, int(round(ih * scale)))
    disp_x = (vw - disp_w) // 2
    disp_y = (vh - disp_h) // 2
    return disp_x, disp_y, disp_w, disp_h


def logical_rect_to_physical_crop(
    logical_rect: Tuple[int, int, int, int],
    virtual_size: Tuple[int, int],
    image_size: Tuple[int, int],
    display_rect: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[int, int, int, int]:
    """Map a logical selection (x, y, w, h) on the overlay to physical pixels in the native image."""
    lx, ly, lw, lh = logical_rect
    iw, ih = max(1, image_size[0]), max(1, image_size[1])
    if display_rect is None:
        disp_x, disp_y, disp_w, disp_h = compute_display_rect(virtual_size, image_size)
    else:
        disp_x, disp_y, disp_w, disp_h = display_rect
    disp_w = max(1, disp_w)
    disp_h = max(1, disp_h)

    sel_left = max(disp_x, min(lx, disp_x + disp_w))
    sel_top = max(disp_y, min(ly, disp_y + disp_h))
    sel_right = max(sel_left, min(lx + lw, disp_x + disp_w))
    sel_bottom = max(sel_top, min(ly + lh, disp_y + disp_h))

    scale_x = iw / disp_w
    scale_y = ih / disp_h

    px = int(round((sel_left - disp_x) * scale_x))
    py = int(round((sel_top - disp_y) * scale_y))
    pw = int(round((sel_right - sel_left) * scale_x))
    ph = int(round((sel_bottom - sel_top) * scale_y))

    px = max(0, min(px, iw - 1))
    py = max(0, min(py, ih - 1))
    pw = max(1, min(pw, iw - px))
    ph = max(1, min(ph, ih - py))
    return px, py, pw, ph


def crop_native_qimage(
    native_image: QImage,
    logical_rect: QRect,
    virtual_size: Tuple[int, int],
    display_rect: Optional[Tuple[int, int, int, int]] = None,
) -> QImage:
    """Crop a QImage in its native resolution using logical overlay coordinates."""
    px, py, pw, ph = logical_rect_to_physical_crop(
        (logical_rect.x(), logical_rect.y(), logical_rect.width(), logical_rect.height()),
        virtual_size,
        (native_image.width(), native_image.height()),
        display_rect=display_rect,
    )
    return native_image.copy(QRect(px, py, pw, ph))
