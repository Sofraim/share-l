"""Logging setup and global exception hook for Share-L."""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, Optional

_LOG_INITIALIZED = False


def get_log_file_path() -> Path:
    """Return the path to the rotating log file in XDG_STATE_HOME or ~/.local/state."""
    state_home = os.environ.get("XDG_STATE_HOME")
    base_dir = Path(state_home) if state_home else (Path.home() / ".local" / "state")
    log_dir = base_dir / "share-l"
    log_dir.mkdir(mode=0o700,parents=True, exist_ok=True)
    log_dir.chmod(0o700)
    return log_dir / "share-l.log"


def setup_logging(notify_callback: Optional[Callable[[str, str], None]] = None) -> logging.Logger:
    """Configure RotatingFileHandler (1 MB x 3) and install sys.excepthook."""
    global _LOG_INITIALIZED
    logger = logging.getLogger("share_l")

    level_name = os.environ.get("SHARE_L_LOG", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(level)

    if not _LOG_INITIALIZED:
        try:
            log_path = get_log_file_path()
            handler = RotatingFileHandler(
                log_path,
                maxBytes=1_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            formatter = logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
            )
            handler.setFormatter(formatter)
            logger.addHandler(handler)
            _LOG_INITIALIZED = True
        except OSError as exc:
            sys.stderr.write(f"Failed to initialize log file handler: {exc}\n")

    def _excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "Unhandled exception caught by global excepthook",
            exc_info=(exc_type, exc_value, exc_tb),
        )
        if notify_callback is not None:
            try:
                notify_callback(
                    "Share-L Ошибка",
                    "Внутренняя ошибка. Подробности в share-l.log",
                )
            except OSError as notify_err:
                logger.warning("Failed to send error notification: %s", notify_err)

    sys.excepthook = _excepthook
    return logger
