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
