"""Configuration and history storage for Share-L."""

import json
import logging
import os
import secrets
import tempfile
import sqlite3
import time
import fcntl
from contextlib import contextmanager, closing
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("share_l.config")


USER_HOME, USER_UID = Path.home(), os.getuid()
CONFIG_DIR = USER_HOME / ".config" / "share-l"
CONFIG_PATH = CONFIG_DIR / "settings.json"
HISTORY_DB_PATH = CONFIG_DIR / "history.sqlite3"


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.geteuid():
        raise PermissionError("Unsafe private directory")
    path.chmod(0o700)
    return path


@lru_cache(maxsize=1)
def get_secure_runtime_dir() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{USER_UID}")
    if base.is_dir() and base.stat().st_uid == USER_UID and not base.stat().st_mode & 0o077:
        return private_dir(base / "share-l")
    return Path(tempfile.mkdtemp(prefix="share-l-"))


def get_secure_temp_file(prefix="cap_", ext="png"):
    return str(get_secure_runtime_dir() / f"{prefix}{secrets.token_hex(16)}.{ext}")


def atomic_secure_write(path, content):
    private_dir(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(content.encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


@contextmanager
def config_lock():
    private_dir(CONFIG_DIR)
    with (CONFIG_DIR / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


DEFAULT_SAVE_DIR = str(USER_HOME / "Pictures" / "Share-L")


DEFAULT_CONFIG = {
    "save_dir": DEFAULT_SAVE_DIR,
    "filename_pattern": "ShareL_%Y-%m-%d_%H-%M-%S",
    "use_month_subfolder": True,
    "image_format": "png",
    "jpeg_quality": 95,
    "task_open_editor": False,
    "task_add_effects": False,
    "task_copy_image": True,
    "task_save_file": True,
    "task_pin_to_screen": False,
    "task_run_ocr": False,
    "task_scan_qr": False,
    "task_upload": False,
    "task_copy_url": True,
    "task_show_notification": True,
    "sec_strip_metadata": True,
    "private_mode": False,
    "store_ocr": False,
    "history_days": 30,
    "schema_version": 2,
    "video_fps": 30,
    "gif_fps": 15,
    "record_audio": False,
    "fx_border": False,
    "fx_border_color": "#00a8fc",
    "fx_border_size": 2,
    "fx_shadow": True,
    "fx_shadow_blur": 14,
    "fx_watermark": False,
    "fx_watermark_text": "Share-L",
    "show_magnifier": True,
    "magnifier_zoom": 8,
    "magnifier_size": 15,
    "show_crosshair": True,
    "smart_window_snap": False,
    "uploader": "0x0.st",
    "tg_bot_token": "",
    "tg_chat_id": "",
    "custom_sxcu_url": "",
    "custom_sxcu_field": "file",
}


def read_settings():
    if not CONFIG_PATH.exists():
        return {}
    CONFIG_PATH.chmod(0o600)
    obj = json.loads(CONFIG_PATH.read_text())
    if not isinstance(obj, dict):
        raise ValueError("Invalid settings")
    if type(obj.get("schema_version", 1)) is not int or obj.get("schema_version", 1) > 2:
        raise ValueError("Unsupported settings version")
    values = {k: v for k, v in obj.items() if k in DEFAULT_CONFIG and type(v) is type(DEFAULT_CONFIG[k])}
    limits = {
        "video_fps": (10, 60),
        "gif_fps": (5, 30),
        "history_days": (1, 3650),
        "jpeg_quality": (1, 100),
        "fx_border_size": (0, 100),
        "fx_shadow_blur": (0, 100),
        "magnifier_size": (1, 100),
        "magnifier_zoom": (1, 40),
    }
    for key, (low, high) in limits.items():
        if key in values:
            values[key] = max(low, min(high, values[key]))
    if "uploader" in obj and "uploader" not in values:
        values["uploader"] = ""
    if values.get("image_format", "png") not in ("png", "jpeg", "jpg", "webp"):
        values["image_format"] = "png"
    if "task_save_file" in obj and "task_save_file" not in values:
        values["task_save_file"] = False
    return values


def token_store(value=None):
    import keyring

    backend = keyring.get_keyring()
    # Never fall back to plaintext or an arbitrary chained backend.
    allowed = ("keyring.backends.SecretService", "keyring.backends.kwallet", "keyring.backends.libsecret")
    if backend.__class__.__module__ == "keyring.backends.chainer":
        backend = next((item for item in backend.backends if item.__class__.__module__ in allowed), None)
    if backend.__class__.__module__ not in allowed:
        from keyring.backends.SecretService import Keyring

        backend = Keyring()
    if value is None:
        return backend.get_password("share-l", "telegram") or ""
    if value:
        backend.set_password("share-l", "telegram", value)
    elif backend.get_password("share-l", "telegram"):
        backend.delete_password("share-l", "telegram")
    return True


class ConfigManager:
    def __init__(self):
        self.data = DEFAULT_CONFIG.copy()
        if (USER_HOME / "Изображения").exists():
            self.data["save_dir"] = str(USER_HOME / "Изображения" / "Share-L")
        self._defaults = self.data.copy()
        self._revision = None
        self.pending_token = False
        try:
            with config_lock():
                loaded = read_settings()
                legacy = loaded.pop("tg_bot_token", "")
                if legacy:
                    try:
                        token_store(legacy)
                    except Exception:
                        self.pending_token = True
                        log.warning("Telegram migration deferred: keyring unavailable")
                    else:
                        atomic_secure_write(CONFIG_PATH, json.dumps(loaded))
                self._revision = self._file_revision()
                self.data.update(loaded)
                self.data["schema_version"] = 2
        except (OSError, ValueError):
            self.data.update(task_save_file=False, private_mode=True)
            log.warning("Cannot load settings")
        self.load_history()

    @staticmethod
    def _file_revision():
        try:
            stat = CONFIG_PATH.stat()
        except FileNotFoundError:
            return None
        return stat.st_ino, stat.st_mtime_ns, stat.st_size

    def snapshot(self):
        """Refresh settings at operation boundaries, including changes by other instances."""
        try:
            with config_lock():
                revision = self._file_revision()
                if revision != self._revision:
                    if revision is None:
                        raise ValueError("Settings removed during operation")
                    loaded = read_settings()
                    self.pending_token = bool(loaded.pop("tg_bot_token", ""))
                    self.data = {**self._defaults, **loaded}
                    self._revision = revision
        except (OSError, ValueError):
            self.data.update(task_upload=False, task_save_file=False, private_mode=True, store_ocr=False)
            log.warning("Settings unavailable, disabling persistent output and automatic uploads")
        return self.data.copy()

    def upload_still_allowed(self, initial):
        latest = self.snapshot()
        destination = ("uploader", "custom_sxcu_url", "custom_sxcu_field", "tg_chat_id", "sec_strip_metadata")
        return (
            initial["task_upload"]
            and not initial["private_mode"]
            and latest["task_upload"]
            and not latest["private_mode"]
            and all(initial[key] == latest[key] for key in destination)
        )

    def get(self, key):
        if key == "tg_bot_token":
            if self.pending_token:
                return ""
            try:
                return token_store()
            except Exception:
                return ""
        return self.data.get(key, DEFAULT_CONFIG.get(key))

    def set(self, key, val):
        if key not in DEFAULT_CONFIG or type(val) is not type(DEFAULT_CONFIG[key]):
            return False
        try:
            with config_lock():
                settings = read_settings()
                if key == "tg_bot_token":
                    try:
                        token_store(val)
                    except Exception:
                        return False
                    settings.pop(key, None)
                    self.pending_token = False
                else:
                    settings[key] = val
                settings["schema_version"] = 2
                atomic_secure_write(CONFIG_PATH, json.dumps(settings, ensure_ascii=False, indent=2))
                self._revision = self._file_revision()
                self.data.update({k: v for k, v in settings.items() if k != "tg_bot_token"})
            return True
        except (ValueError, OSError):
            log.warning("Cannot persist settings")
            return False

    def _history(self, entry=None, clear=False):
        private_dir(CONFIG_DIR)
        legacy = CONFIG_DIR / "history.json"
        with closing(sqlite3.connect(HISTORY_DB_PATH)) as db, db:
            HISTORY_DB_PATH.chmod(0o600)
            db.execute("CREATE TABLE IF NOT EXISTS captures(path TEXT PRIMARY KEY, url TEXT, ocr TEXT, ts REAL)")
            db.execute("BEGIN IMMEDIATE")
            migrate = legacy.exists() and not db.execute("PRAGMA user_version").fetchone()[0]
            if migrate and not clear:
                rows = json.loads(legacy.read_text())
                if not isinstance(rows, list):
                    raise ValueError("Invalid history")
                for row in rows:
                    if isinstance(row, dict) and isinstance(row.get("filepath"), str):
                        db.execute(
                            "INSERT OR IGNORE INTO captures VALUES(?,?,?,?)",
                            (row["filepath"], str(row.get("url", "")), "", float(row.get("timestamp", 0))),
                        )
            db.execute("PRAGMA user_version=1")
            if clear:
                db.execute("DELETE FROM captures")
            if entry:
                db.execute("INSERT OR REPLACE INTO captures VALUES(?,?,?,?)", entry)
            if not self.get("store_ocr"):
                db.execute("UPDATE captures SET ocr='' WHERE ocr<>''")
            days = max(1, min(3650, self.get("history_days")))
            db.execute(
                "DELETE FROM captures WHERE ts<? OR path NOT IN (SELECT path FROM captures ORDER BY ts DESC LIMIT 200)",
                (time.time() - days * 86400,),
            )
            self.history = [
                dict(filepath=p, filename=os.path.basename(p), url=u, ocr=o, timestamp=t)
                for p, u, o, t in db.execute("SELECT * FROM captures ORDER BY ts DESC")
            ]
        if migrate or clear:
            legacy.unlink(missing_ok=True)

    def load_history(self, **kwargs):
        try:
            self._history(**kwargs)
            return True
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            log.warning("History unavailable")
            self.history = []
            return False

    def add_history_entry(self, filepath, url="", ocr_text=""):
        if filepath and not self.get("private_mode"):
            self.load_history(entry=(str(filepath), url, ocr_text if self.get("store_ocr") else "", time.time()))


class LazyConfig:
    _instance = None

    def __getattr__(self, name):
        if self._instance is None:
            self._instance = ConfigManager()
        return getattr(self._instance, name)


cfg = LazyConfig()
