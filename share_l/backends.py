"""External tool wrappers for screen capture, clipboard, OCR, QR, and uploads."""

import ipaddress
import json
import logging
import os
import shutil
import socket
import subprocess
from urllib.parse import urlparse
from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError
from .config import cfg, USER_UID

log = logging.getLogger("share_l.backends")

CAPTURE_TIMEOUT_SEC = 15


def get_wayland_env():
    env = os.environ.copy()
    env.pop("QT_QPA_PLATFORM", None)
    env["GDK_BACKEND"] = "wayland,x11"

    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{USER_UID}"
    env["XDG_RUNTIME_DIR"] = runtime_dir
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime_dir}/bus"

    for sock in ("wayland-0", "wayland-1"):
        if os.path.exists(os.path.join(runtime_dir, sock)):
            env["WAYLAND_DISPLAY"] = sock
            break

    if "DISPLAY" not in env:
        env["DISPLAY"] = ":0"
    return env


def detect_desktop_environment() -> str:
    de = (os.environ.get("XDG_CURRENT_DESKTOP", "") + " " + os.environ.get("DESKTOP_SESSION", "")).lower()
    if "gnome" in de or "ubuntu" in de:
        return "gnome"
    if "kde" in de or "plasma" in de:
        return "kde"
    if "hyprland" in de:
        return "hyprland"
    if "sway" in de:
        return "sway"
    return "generic"


def strip_image_metadata(filepath: str) -> bool:
    """Strip EXIF, ICC profiles, and text chunks from an image file."""
    if not cfg.get("sec_strip_metadata") or not os.path.exists(filepath):
        return False
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        return False
    try:
        with Image.open(filepath) as img:
            clean = Image.frombytes(img.mode, img.size, img.tobytes())
            fmt = "JPEG" if ext in (".jpg", ".jpeg") else ext.lstrip(".").upper()
            clean.save(filepath, format=fmt, quality=int(cfg.get("jpeg_quality") or 95))
        return True
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        log.warning("Failed to strip metadata from %s: %s", filepath, exc)
        return False


def is_safe_public_url(url: str) -> bool:
    """Validate that the URL uses HTTPS and resolves only to public IP addresses."""
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        if not cfg.get("sec_ssrf_protection"):
            return True
        for res in socket.getaddrinfo(parsed.hostname, 443, proto=socket.IPPROTO_TCP):
            ip_str = res[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
            ):
                log.warning("Blocked non-public IP %s for host %s", ip_str, parsed.hostname)
                return False
        return True
    except (OSError, ValueError) as exc:
        log.warning("URL validation failed for %s: %s", url, exc)
        return False


def capture_full_screen(tmp_path: str, delay_sec: int = 0, timeout_sec: float = CAPTURE_TIMEOUT_SEC) -> bool:
    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except OSError as exc:
            log.warning("Failed to remove existing temp file %s: %s", tmp_path, exc)

    env = get_wayland_env()
    de = detect_desktop_environment()

    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
    except OSError as exc:
        log.error("Failed to pre-create capture file %s: %s", tmp_path, exc)
        return False

    if de == "kde":
        backends_order = ["spectacle", "gnome-screenshot", "grim", "maim", "scrot"]
    elif de in ("hyprland", "sway"):
        backends_order = ["grim", "gnome-screenshot", "spectacle", "maim"]
    else:
        backends_order = ["gnome-screenshot", "spectacle", "grim", "maim", "scrot"]

    for tool in backends_order:
        if not shutil.which(tool):
            continue
        cmd = []
        if tool == "gnome-screenshot":
            cmd = ["gnome-screenshot", "-f", tmp_path]
            if delay_sec > 0:
                cmd.extend(["-d", str(delay_sec)])
        elif tool == "spectacle":
            cmd = ["spectacle", "-b", "-n", "-f", "-o", tmp_path]
            if delay_sec > 0:
                cmd.extend(["-d", str(delay_sec * 1000)])
        elif tool == "grim":
            cmd = ["grim", tmp_path]
        elif tool == "maim":
            cmd = ["maim", "-u", tmp_path]
        elif tool == "scrot":
            cmd = ["scrot", "-o", tmp_path]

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

    log.error("All screen capture backends failed or were unavailable.")
    return False


def get_visible_windows_rects() -> list:
    rects = []
    if not shutil.which("xdotool"):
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


def copy_image_to_clipboard(image_path: str) -> bool:
    if not os.path.exists(image_path):
        log.warning("Cannot copy missing image to clipboard: %s", image_path)
        return False
    env = get_wayland_env()
    copied = False
    try:
        if shutil.which("wl-copy") and "WAYLAND_DISPLAY" in env:
            with open(image_path, "rb") as f:
                subprocess.Popen(
                    ["wl-copy", "--type", "image/png"],
                    stdin=f,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
            copied = True
        if shutil.which("xclip"):
            subprocess.Popen(
                ["xclip", "-selection", "clipboard", "-t", "image/png", "-i", image_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            copied = True
    except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("Failed to copy image to clipboard: %s", exc)
        return False
    return copied


def copy_text_to_clipboard(text: str) -> bool:
    env = get_wayland_env()
    try:
        if shutil.which("wl-copy") and "WAYLAND_DISPLAY" in env:
            p = subprocess.Popen(["wl-copy"], stdin=subprocess.PIPE, env=env)
            p.communicate(input=text.encode("utf-8"), timeout=3)
            return True
        if shutil.which("xclip"):
            p = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE, env=env)
            p.communicate(input=text.encode("utf-8"), timeout=3)
            return True
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("Failed to copy text to clipboard: %s", exc)
    return False


def notify(title: str, body: str, icon_path: str = ""):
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
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("Failed to spawn notify-send: %s", exc)


def preprocess_image_for_ocr(image_path: str, out_path: str) -> bool:
    """Convert image to high-contrast black-on-white 3x upscaled PNG for Tesseract."""
    try:
        with Image.open(image_path) as img:
            gray = ImageOps.grayscale(img)
            if ImageStat.Stat(gray).mean[0] < 128:
                gray = ImageOps.invert(gray)
            w, h = gray.size
            upscaled = gray.resize((w * 3, h * 3), Image.Resampling.LANCZOS)
            clean = ImageOps.autocontrast(upscaled, cutoff=2)
            clean.save(out_path, format="PNG")
        return True
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        log.warning("OCR image preprocessing failed for %s: %s", image_path, exc)
        return False


def run_ocr(image_path: str) -> str:
    if not shutil.which("tesseract") or not os.path.exists(image_path):
        return ""
    prep_path = image_path + "_ocr.png"
    try:
        target = prep_path if preprocess_image_for_ocr(image_path, prep_path) else image_path
        res = subprocess.run(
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
        res = subprocess.run(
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
        res = subprocess.run(["qrencode", "-s", "8", "-o", out_path, "--", text], timeout=5)
        return res.returncode == 0 and os.path.exists(out_path)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("qrencode execution failed: %s", exc)
        return False


def upload_file(file_path: str, uploader: str = "0x0.st") -> str:
    if not shutil.which("curl") or not os.path.exists(file_path):
        return ""

    strip_image_metadata(file_path)
    ext = os.path.splitext(file_path)[1].lower() or ".png"

    base_curl = [
        "curl", "-sS",
        "--proto", "=https",
        "--tlsv1.2",
        "--connect-timeout", "7",
        "--max-time", "60",
    ]

    try:
        if uploader == "telegram":
            token = (cfg.get("tg_bot_token") or "").strip()
            chat_id = (cfg.get("tg_chat_id") or "").strip()
            if not token or not chat_id:
                notify("Share-L Telegram", "Заполните Bot Token и Chat ID в настройках!")
                return ""
            if ext == ".mp4":
                method, field = "sendVideo", "video"
            elif ext == ".gif":
                method, field = "sendAnimation", "animation"
            else:
                method, field = "sendPhoto", "photo"

            tg_url = f"https://api.telegram.org/bot{token}/{method}"
            with open(file_path, "rb") as f:
                res = subprocess.run(
                    base_curl + [
                        "-F", f"chat_id={chat_id}",
                        "-F", f"{field}=@-;filename=capture{ext}",
                        tg_url,
                    ],
                    stdin=f,
                    capture_output=True,
                    text=True,
                    timeout=65,
                )
            data = json.loads(res.stdout)
            if data.get("ok"):
                return f"https://t.me/c/{str(chat_id).replace('-100', '')}/{data['result']['message_id']}"
            log.warning("Telegram upload returned non-ok response: %s", res.stdout[:200])
            return ""

        endpoints = {
            "0x0.st": ("https://0x0.st", "file"),
            "x0.at": ("https://x0.at", "file"),
            "catbox.moe": ("https://catbox.moe/user/api.php", "fileToUpload"),
        }

        if uploader == "custom":
            url = (cfg.get("custom_sxcu_url") or "").strip()
            field = (cfg.get("custom_sxcu_field") or "file").strip()
            if not is_safe_public_url(url):
                notify("Share-L Security", "Запрос заблокирован SSRF-фильтром (недопустимый URL или локальный IP)!")
                return ""
        else:
            url, field = endpoints.get(uploader, ("https://0x0.st", "file"))

        cmd = list(base_curl)
        if uploader == "catbox.moe":
            cmd.extend(["-F", "reqtype=fileupload"])
        cmd.extend(["-F", f"{field}=@-;filename=upload{ext}", url])

        with open(file_path, "rb") as f:
            res = subprocess.run(cmd, stdin=f, capture_output=True, text=True, timeout=65)
        out = res.stdout.strip()
        return out if out.startswith("https://") else ""
    except (
        subprocess.TimeoutExpired,
        FileNotFoundError,
        OSError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
        KeyError,
    ) as exc:
        log.warning("File upload via %s failed: %s", uploader, exc)
        return ""
