# Architectural & Implementation Decisions

## T1 — Infrastructure, Linter, CI, and Single Version Source
- **Version source**: `share_l/__init__.py` defines `__version__ = "1.2.0"`. `pyproject.toml` uses `[tool.setuptools.dynamic]` (`attr = "share_l.__version__"`), and shell scripts read it dynamically.
- **v1.2.0 compatibility (`Pillow` & `recorder.py`)**: Per review alignment with Claude:
  1. `Pillow` stays in `Depends` because `backends.py` actively imports `PIL.Image`, `ImageOps`, and `ImageStat`.
  2. `recorder.py` is kept; `ffmpeg` goes to `Recommends` in T11.
- **GitHub Actions pinning**: Pinned `actions/checkout`, `actions/setup-python`, and `softprops/action-gh-release` by full commit SHA.

## T2 — Logging, Subprocess Resilience, and Zombie Prevention
- **Rotating log location**: `~/.local/state/share-l/share-l.log` (`1 MB x 3`), log level controlled by `SHARE_L_LOG`.
- **Process termination**: `terminate_process_safely()` in `share_l/recorder.py` sends `SIGTERM`, escalates to `SIGKILL` on timeout, and calls `wait()` to prevent zombie `ffmpeg` processes.

## T3 — Multi-Monitor Virtual Desktop and HiDPI Handling
- **Single virtual desktop overlay window**: Chose a single `ShareLOverlay` window spanning the bounding virtual rectangle `(vd.x, vd.y, vd.width, vd.height)` of all `QGuiApplication.screens()` rather than separate per-screen windows, allowing seamless region selection across monitor boundaries.
- **Native resolution preservation**: `ShareLOverlay` retains `self.native_image` / `self.native_pixmap` at full physical resolution, uses `KeepAspectRatio` for display, and maps logical selection rectangles back to physical pixels via `logical_rect_to_physical_crop()` in `share_l/screens.py`.

## T4 — History File Editor Without Aspect Ratio Distortion
- **Fit-to-screen without upscaling**: In `mode="edit"`, `compute_display_rect()` uses `allow_upscale=False` and `padding=80` so small images (e.g., `400x200`) display at crisp 1:1 centered on screen, while oversized images scale down with `KeepAspectRatio` leaving room for the toolbar.
- **No re-applied capture effects on edit**: `render_native_crop()` skips `apply_image_effects()` in `edit` mode so editing an existing image preserves its exact pixel dimensions (`400x200` remains `400x200`).
- **Safe default save**: Default save (`Enter` / `✔ Сохранить (_edit)`) creates a sibling file with `_edit` (or `_edit_N`) suffix; overwriting the original requires clicking `💾 Перезаписать`.
