"""External tool wrappers and native X11 Qt screen capture for Share-L."""

import tempfile
import re
import ipaddress
import json
import logging
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Tuple
from urllib.parse import urlparse
from . import raster
from .workers import run_process
from .config import cfg, USER_UID, get_secure_temp_file

log = logging.getLogger("share_l.backends")

CAPTURE_TIMEOUT_SEC = 15


def is_x11_session() -> bool:
    sess = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if sess == "x11":
        return True
    if sess == "wayland":
        return False
    if os.environ.get("WAYLAND_DISPLAY"):
        return False
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{USER_UID}"
    for sock in ("wayland-0", "wayland-1"):
        if os.path.exists(os.path.join(runtime_dir, sock)):
            return False
    return bool(os.environ.get("DISPLAY"))


def get_wayland_env():
    env = os.environ.copy()
    env.pop("QT_QPA_PLATFORM", None)

    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{USER_UID}"
    env["XDG_RUNTIME_DIR"] = runtime_dir
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime_dir}/bus")

    if is_x11_session():
        env.pop("WAYLAND_DISPLAY", None)
        env["GDK_BACKEND"] = "x11"
        env.setdefault("DISPLAY", ":0")
        return env

    env["GDK_BACKEND"] = "wayland,x11"
    if not env.get("WAYLAND_DISPLAY"):
        for sock in ("wayland-0", "wayland-1"):
            if os.path.exists(os.path.join(runtime_dir, sock)):
                env["WAYLAND_DISPLAY"] = sock
                break

    return env


def detect_desktop_environment() -> str:
    de = (os.environ.get("XDG_CURRENT_DESKTOP", "") + " " + os.environ.get("DESKTOP_SESSION", "")).lower()
    if "gnome" in de or "ubuntu" in de:
        return "gnome"
    if "kde" in de or "plasma" in de or os.environ.get("KDE_FULL_SESSION"):
        return "kde"
    if "hyprland" in de:
        return "hyprland"
    if "sway" in de:
        return "sway"
    return "generic"


def _is_solid_black_image(filepath: str) -> bool:
    """Return True if the captured image is effectively black."""
    try:
        return raster.mean_lightness(raster.read_image(filepath)) < 1
    except OSError:
        return True


def capture_screen_qt(tmp_path: str, delay_sec: int = 0, *, allow_portal=True) -> bool:
    """Capture virtual desktop natively via Qt on X11, falling back to CLI tools on Wayland."""
    if delay_sec > 0:
        time.sleep(delay_sec)

    if is_x11_session():
        try:
            from PyQt6.QtGui import QGuiApplication
            from .screens import get_virtual_desktop

            if QGuiApplication.instance() is not None:
                screen = QGuiApplication.primaryScreen()
                if screen is not None:
                    vd = get_virtual_desktop()
                    pix = screen.grabWindow(0, vd.x, vd.y, vd.width, vd.height)
                    if not pix.isNull() and pix.width() > 10 and pix.height() > 10:
                        if pix.save(tmp_path, "PNG"):
                            try:
                                os.chmod(tmp_path, 0o600)
                            except OSError as exc:
                                log.warning("Failed to chmod capture file %s: %s", tmp_path, exc)
                            if os.path.getsize(tmp_path) > 500 and not _is_solid_black_image(tmp_path):
                                return True
                            log.warning("Qt X11 grabWindow returned a black image; falling back to CLI tools.")
        except Exception as exc:
            log.warning("Qt native screen grab failed: %s", exc)

    if capture_full_screen(tmp_path, delay_sec=0):
        return True
    if not allow_portal or is_x11_session() or not os.environ.get("WAYLAND_DISPLAY"):
        return False
    options = cfg.snapshot()
    if options["private_mode"] or not options["task_save_file"]:
        return False
    from . import portal

    return portal.offer_capture(tmp_path)


def strip_image_metadata(filepath: str) -> bool:
    """Strip EXIF, ICC profiles, and text chunks from an image file."""
    if not cfg.get("sec_strip_metadata") or not os.path.exists(filepath):
        return False
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        return False
    try:
        data = raster.encode(raster.read_image(filepath), ext[1:], cfg.get("jpeg_quality"))
        with tempfile.TemporaryDirectory(dir=Path(filepath).parent) as folder:
            staged = Path(folder) / "image"
            staged.write_bytes(data)
            staged.chmod(0o600)
            os.replace(staged, filepath)
        return True
    except (OSError, ValueError):
        return False


def public_destination(url):
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or not re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname)
        or any(c.isspace() or ord(c) < 32 or c in '\\"' for c in url)
    ):
        raise ValueError("Invalid HTTPS destination")
    if parsed.port == 0:
        raise ValueError("Invalid port")
    port = parsed.port or 443
    addresses = [
        ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
    ]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise ValueError("Non-public destination")
    ip = addresses[0]
    addr = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"{parsed.hostname}:{port}:{addr}"


def is_safe_public_url(url):
    try:
        public_destination(url)
        return True
    except (ValueError, OSError):
        return False


def capture_tools():
    """Candidate order shared by capture and read-only diagnostics."""
    if is_x11_session():
        return ("scrot", "spectacle", "maim", "gnome-screenshot")
    de = detect_desktop_environment()
    if de == "kde":
        return ("spectacle", "grim")
    if de in ("hyprland", "sway"):
        return ("grim", "spectacle", "gnome-screenshot")
    return ("gnome-screenshot", "spectacle", "grim")


def capture_full_screen(tmp_path: str, delay_sec: int = 0, timeout_sec: float = CAPTURE_TIMEOUT_SEC) -> bool:
    env = get_wayland_env()
    for tool in capture_tools():
        if not shutil.which(tool):
            continue

        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as exc:
                log.warning("Failed to remove existing temp file %s: %s", tmp_path, exc)

        cmd = []
        if tool == "spectacle":
            cmd = ["spectacle", "-b", "-n", "-f", "-o", tmp_path]
            if delay_sec > 0:
                cmd.extend(["-d", str(delay_sec * 1000)])
        elif tool == "scrot":
            cmd = ["scrot", "-o", tmp_path]
            if delay_sec > 0:
                cmd.extend(["-d", str(delay_sec)])
        elif tool == "gnome-screenshot":
            cmd = ["gnome-screenshot", "-f", tmp_path]
            if delay_sec > 0:
                cmd.extend(["-d", str(delay_sec)])
        elif tool == "grim":
            cmd = ["grim", tmp_path]
        elif tool == "maim":
            cmd = ["maim", "-u", tmp_path]

        if cmd:
            try:
                res = subprocess.run(
                    cmd,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout_sec,
                )
                if res.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 500:
                    if _is_solid_black_image(tmp_path):
                        log.warning("Capture tool %s returned a black image; trying next backend.", tool)
                        continue
                    try:
                        os.chmod(tmp_path, 0o600)
                    except OSError as chmod_err:
                        log.warning("Failed to chmod capture file %s: %s", tmp_path, chmod_err)
                    return True
                log.warning("Capture tool %s exited with code %s", tool, res.returncode)
            except subprocess.TimeoutExpired:
                log.warning("Capture tool %s timed out after %ss", tool, timeout_sec)
            except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
                log.warning("Capture tool %s failed: %s", tool, exc)

    log.warning("Native capture helpers failed or returned black images.")
    try:
        Path(tmp_path).unlink(missing_ok=True)
    except OSError:
        log.warning("Cannot remove incomplete screenshot")
    return False


def launcher_path():
    local = Path.home() / ".local/bin/share-l"
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    return shutil.which("share-l") or "/usr/bin/share-l"


def bind_kde_shortcuts() -> Tuple[bool, str]:
    """Bind Print (region) and Alt+Print (fullscreen) in KDE Plasma 6 and unbind Spectacle."""
    kwrite = shutil.which("kwriteconfig6") or shutil.which("kwriteconfig5")
    if not kwrite:
        return False, "Не найден kwriteconfig6."

    bin_path = launcher_path()
    apps_dir = Path.home() / ".local" / "share" / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)

    entries = [
        ("share-l-region.desktop", "Share-L Region Capture", f"{bin_path} --region", "Print"),
        ("share-l-fullscreen.desktop", "Share-L Fullscreen Capture", f"{bin_path} --fullscreen", "Alt+Print"),
        ("share-l-video.desktop", "Share-L Video Record", f"{bin_path} --video", "Shift+Print"),
        ("share-l-gui.desktop", "Share-L Dashboard", bin_path, "Ctrl+Shift+Print"),
    ]

    try:
        for fname, name, cmd, _ in entries:
            desktop_content = f"[Desktop Entry]\nType=Application\nName={name}\nExec={cmd}\nNoDisplay=true\n"
            (apps_dir / fname).write_text(desktop_content, encoding="utf-8")

        subprocess.run(
            ["systemctl", "--user", "stop", "plasma-kglobalaccel.service"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )

        spec_keys = (
            "_launch",
            "RectangularRegionScreenShot",
            "FullScreenScreenShot",
            "ActiveWindowScreenShot",
            "CurrentMonitorScreenShot",
            "WindowUnderCursorScreenShot",
        )
        # Clear Spectacle shortcuts in Plasma 6 ([services][org.kde.spectacle.desktop]) and Plasma 5
        for spec_key in spec_keys:
            subprocess.run(
                [
                    kwrite,
                    "--file",
                    "kglobalshortcutsrc",
                    "--group",
                    "services",
                    "--group",
                    "org.kde.spectacle.desktop",
                    "--key",
                    spec_key,
                    "none",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            subprocess.run(
                [
                    kwrite,
                    "--file",
                    "kglobalshortcutsrc",
                    "--group",
                    "org.kde.spectacle.desktop",
                    "--key",
                    spec_key,
                    f"none,none,{spec_key}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )

        for fname, _, _, key in entries:
            subprocess.run(
                [
                    kwrite,
                    "--file",
                    "kglobalshortcutsrc",
                    "--group",
                    "services",
                    "--group",
                    fname,
                    "--key",
                    "_launch",
                    key,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )

        kbuild = shutil.which("kbuildsycoca6") or shutil.which("kbuildsycoca5")
        if kbuild:
            subprocess.run([kbuild], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)

        subprocess.run(
            ["systemctl", "--user", "start", "plasma-kglobalaccel.service"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return True, "Print (область) и Alt+Print (весь экран) привязаны в Plasma 6!"
    except (subprocess.SubprocessError, OSError) as exc:
        log.warning("Failed to bind KDE shortcuts: %s", exc)
        subprocess.run(
            ["systemctl", "--user", "start", "plasma-kglobalaccel.service"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return False, str(exc)


def get_visible_windows_rects() -> list:
    rects = []
    if not is_x11_session() or not shutil.which("xdotool"):
        return rects
    try:
        out = subprocess.check_output(
            ["xdotool", "search", "--onlyvisible", "."],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        for wid in out.strip().splitlines()[:30]:
            try:
                geo = subprocess.check_output(
                    ["xdotool", "getwindowgeometry", "--shell", wid],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=1,
                )
            except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
                log.debug("xdotool getwindowgeometry failed for %s: %s", wid, exc)
                continue
            vals = {}
            for line in geo.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    if v.isdigit() or (v.startswith("-") and v[1:].isdigit()):
                        vals[k] = int(v)
            if vals.get("WIDTH", 0) > 40 and vals.get("HEIGHT", 0) > 40:
                rects.append((vals["X"], vals["Y"], vals["WIDTH"], vals["HEIGHT"]))
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("xdotool window enumeration failed: %s", exc)
    return rects


def clipboard(data, mime):
    env = get_wayland_env()
    commands = []
    if env.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        commands.append(["wl-copy", "--type", mime])
    if shutil.which("xclip"):
        commands.append(["xclip", "-selection", "clipboard", "-t", mime if mime == "image/png" else "UTF8_STRING"])
    for cmd in commands:
        try:
            if (
                subprocess.run(
                    cmd,
                    input=data,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    timeout=5,
                    start_new_session=True,
                ).returncode
                == 0
            ):
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def copy_image_to_clipboard(image_path):
    try:
        return clipboard(raster.encode(raster.read_image(image_path), "png"), "image/png")
    except (ValueError, OSError):
        return False


def copy_text_to_clipboard(text):
    return clipboard(text.encode(), "text/plain;charset=utf-8")


def notify(title: str, body: str, icon_path: str = ""):
    if cfg.get("private_mode"):
        return
    if not shutil.which("notify-send"):
        return
    cmd = ["notify-send", "-a", "Share-L", "--", title, body]
    if icon_path and os.path.exists(icon_path) and icon_path.lower().endswith((".png", ".jpg", ".webp")):
        cmd = ["notify-send", "-a", "Share-L", "-i", icon_path, "--", title, body]
    try:
        subprocess.Popen(
            cmd,
            env=get_wayland_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("Failed to spawn notify-send: %s", exc)


def preprocess_image_for_ocr(image_path: str, out_path: str) -> bool:
    """Convert image to high-contrast black-on-white 3x upscaled PNG for Tesseract."""
    try:
        return raster.ocr_image(raster.read_image(image_path)).save(str(out_path), "PNG")
    except (OSError, ValueError):
        return False


def run_ocr(image_path: str) -> str:
    if not shutil.which("tesseract") or not os.path.exists(image_path):
        return ""
    prep_path = get_secure_temp_file("ocr_")
    try:
        target = prep_path if preprocess_image_for_ocr(image_path, prep_path) else image_path
        res = run_process(
            ["tesseract", target, "stdout", "-l", "rus+eng", "--oem", "1", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=25,
        )
        return res.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("Tesseract OCR execution failed: %s", exc)
        return ""
    finally:
        if os.path.exists(prep_path):
            try:
                os.remove(prep_path)
            except OSError as exc:
                log.debug("Failed to remove temporary OCR file %s: %s", prep_path, exc)


def decode_qr(image_path: str) -> str:
    if not shutil.which("zbarimg") or not os.path.exists(image_path):
        return ""
    try:
        res = run_process(
            ["zbarimg", "--quiet", "--raw", "--", image_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("zbarimg QR decode failed: %s", exc)
        return ""


def generate_qr(text: str, out_path: str) -> bool:
    if not shutil.which("qrencode"):
        return False
    try:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
        res = run_process(["qrencode", "-s", "8", "-o", out_path], input=text.encode(), timeout=5)
        return res.returncode == 0 and os.path.exists(out_path)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("qrencode execution failed: %s", exc)
        return False


ENDPOINTS = {
    "0x0.st": ("https://0x0.st", "file"),
    "x0.at": ("https://x0.at", "file"),
    "catbox.moe": ("https://catbox.moe/user/api.php", "fileToUpload"),
}


def upload_file(file_path, uploader="0x0.st", *, clean=False):
    """Pass a read-only source or sanitized copy by descriptor, never a secret in argv."""
    if not shutil.which("curl"):
        return ""
    ext = Path(file_path).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".gif"):
        return ""
    extra = []
    try:
        if uploader == "telegram":
            token = cfg.get("tg_bot_token")
            chat = cfg.get("tg_chat_id").strip()
            if not token or not chat:
                return ""
            method, field = {".mp4": ("sendVideo", "video"), ".gif": ("sendAnimation", "animation")}.get(
                ext, ("sendPhoto", "photo")
            )
            url = f"https://api.telegram.org/bot{token}/{method}"
            extra = ["--form-string", f"chat_id={chat}"]
        elif uploader == "custom":
            url = cfg.get("custom_sxcu_url").strip()
            field = cfg.get("custom_sxcu_field").strip()
        elif uploader in ENDPOINTS:
            url, field = ENDPOINTS[uploader]
            if uploader == "catbox.moe":
                extra = ["--form-string", "reqtype=fileupload"]
        else:
            return ""
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", field):
            return ""
        resolve = public_destination(url)
        with open(file_path, "rb") as source, tempfile.TemporaryFile() as sanitized:
            stream = source
            if not clean and cfg.get("sec_strip_metadata") and ext not in (".gif", ".mp4"):
                image = raster.read_image(f"/proc/self/fd/{source.fileno()}")
                sanitized.write(raster.encode(image, ext[1:], cfg.get("jpeg_quality")))
                sanitized.seek(0)
                stream = sanitized
            fd = stream.fileno()
            cmd = [
                "curl",
                "-q",
                "--silent",
                "--fail",
                "--globoff",
                "--proto",
                "=https",
                "--tlsv1.2",
                "--noproxy",
                "*",
                "--resolve",
                resolve,
                "--connect-timeout",
                "7",
                "--max-time",
                "60",
                "--max-filesize",
                "65536",
                "--write-out",
                "\n%{http_code}",
                *extra,
                "-F",
                f"{field}=@/proc/self/fd/{fd};filename=capture{ext}",
                "--config",
                "-",
            ]
            res = run_process(cmd, input=f'url = "{url}"\n'.encode(), pass_fds=(fd,), capture_output=True, timeout=65)
        body, _, status = res.stdout.rpartition(b"\n")
        if res.returncode or len(body) > 65536 or not status.startswith(b"2"):
            return ""
        if uploader == "telegram":
            data = json.loads(body)
            if data["ok"]:
                return f"https://t.me/c/{chat.removeprefix('-100')}/{int(data['result']['message_id'])}"
            return ""
        result = body.decode().strip()
        parsed = urlparse(result)
        if (
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not any(c.isspace() for c in result)
        ):
            return result
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        log.warning("Upload failed")
    return ""
