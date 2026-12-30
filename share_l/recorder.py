"""Screen recording engine (MP4 and 2-pass GIF) for Wayland and X11."""

import logging
import os
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from .pipeline import output_path, publish
from .workers import background, run_process
from .config import get_secure_runtime_dir
from typing import List, Optional
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QPushButton, QLabel
from PyQt6.QtCore import Qt, QTimer, QRect, QPoint, pyqtSignal
from PyQt6.QtGui import QPainter, QColor, QPen
from .config import cfg, get_secure_temp_file
from .backends import get_wayland_env, notify, upload_file, copy_text_to_clipboard
from .screens import get_virtual_desktop

log = logging.getLogger("share_l.recorder")

GNOME_DBUS_HELPER = """
import sys, signal
from gi.repository import Gio, GLib

x, y, w, h, fps, out_tmpl = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
proxy = Gio.DBusProxy.new_sync(
    bus, Gio.DBusProxyFlags.NONE, None,
    'org.gnome.Shell.Screencast', '/org/gnome/Shell/Screencast', 'org.gnome.Shell.Screencast', None
)
opts = {'draw-cursor': GLib.Variant('b', True), 'framerate': GLib.Variant('i', fps)}
res = proxy.call_sync('ScreencastArea', GLib.Variant('(iiiisa{sv})', (x, y, w, h, out_tmpl, opts)), Gio.DBusCallFlags.NONE, -1, None)
ok, fname = res.unpack()
if not ok:
    sys.exit(1)
print(fname, flush=True)
loop = GLib.MainLoop()
def stop_handler(*args):
    try:
        proxy.call_sync('StopScreencast', None, Gio.DBusCallFlags.NONE, -1, None)
    except Exception:
        pass
    loop.quit()
signal.signal(signal.SIGTERM, stop_handler)
signal.signal(signal.SIGINT, stop_handler)
loop.run()
"""


def build_ffmpeg_x11grab_cmd(
    display: str, x: int, y: int, width: int, height: int, fps: int, out_path: str
) -> List[str]:
    """Construct the FFmpeg X11 region capture command."""
    even_x = max(0, x & ~1)
    even_y = max(0, y & ~1)
    even_w = max(16, width & ~1)
    even_h = max(16, height & ~1)
    return [
        "ffmpeg",
        "-y",
        "-f",
        "x11grab",
        "-video_size",
        f"{even_w}x{even_h}",
        "-framerate",
        str(fps),
        "-i",
        f"{display}+{even_x},{even_y}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        out_path,
    ]


def terminate_process_safely(
    proc: Optional[subprocess.Popen], sig: int = signal.SIGTERM, timeout_sec: float = 5.0
) -> None:
    """Stop a child process gracefully, falling back to SIGKILL and reaping it to prevent zombies."""
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(sig)
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        log.warning("Process PID %s did not exit after signal %s; killing.", proc.pid, sig)
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except (subprocess.TimeoutExpired, OSError, subprocess.SubprocessError) as kill_err:
            log.error("Failed to kill/reap process PID %s: %s", proc.pid, kill_err)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Error while terminating process PID %s: %s", proc.pid, exc)


class RecordingBorderOverlay(QWidget):
    def __init__(self, target_rect: QRect):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(target_rect.adjusted(-3, -3, 3, 3))

    def paintEvent(self, event):
        p = QPainter(self)
        pen = QPen(QColor(255, 55, 55, 230), 2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.drawRect(1, 1, self.width() - 2, self.height() - 2)


class RecordControlBar(QWidget):
    recording_finished = pyqtSignal(str)

    def __init__(self, rect: QRect, fmt: str = "mp4", virtual_desktop=None):
        super().__init__()
        self.vd = virtual_desktop or get_virtual_desktop()
        self.capture_rect = rect
        self.fmt = fmt.lower()
        self.initial_options = cfg.snapshot()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setStyleSheet(
            """
            QWidget { background: #141517; border: 1px solid #ff4444; border-radius: 8px; }
            QLabel { color: #ffffff; font-family: Monospace; font-size: 13px; font-weight: bold; border: none; padding: 0 6px; }
            QPushButton {
                background: #2b2d31; color: #f0f0f0; border: 1px solid #3f4147;
                padding: 5px 10px; border-radius: 5px; font-weight: bold; font-size: 12px;
            }
            QPushButton:hover { background: #383a40; border-color: #00a8fc; }
            """
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)

        badge = "🎞 GIF" if self.fmt == "gif" else "🎥 MP4"
        self.timer_lbl = QLabel(f"🔴 {badge} 00:00")
        layout.addWidget(self.timer_lbl)

        self.btn_stop = QPushButton("⏹ Стоп и сохранить")
        self.btn_stop.setStyleSheet("background: #d93838; color: white; border-color: #ff5555;")
        self.btn_stop.clicked.connect(self.stop_recording)
        layout.addWidget(self.btn_stop)

        self.btn_cancel = QPushButton("✖")
        self.btn_cancel.setToolTip("Отменить запись")
        self.btn_cancel.clicked.connect(self.cancel_recording)
        layout.addWidget(self.btn_cancel)

        self.adjustSize()
        min_x = self.vd.x + 10
        max_bottom = self.vd.y + self.vd.height - 40
        bx = max(min_x, rect.left())
        by = rect.bottom() + 10
        if by + self.height() > max_bottom:
            by = max(self.vd.y + 10, rect.top() - self.height() - 10)
        self.move(bx, by)

        self.border_win = RecordingBorderOverlay(rect)
        self.border_win.show()

        self.proc: Optional[subprocess.Popen] = None
        self.audio_proc: Optional[subprocess.Popen] = None
        self.backend_type: Optional[str] = None
        self.raw_video_path = ""
        self.raw_audio_path = ""
        self.start_time = time.time()
        self.drag_pos = QPoint()

        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self.update_timer_ui)

        self.start_timer = QTimer(self)
        self.start_timer.setSingleShot(True)
        self.start_timer.timeout.connect(self.start_backend)
        self.start_timer.start(200)
        self.btn_stop.setEnabled(False)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_pos)

    def update_timer_ui(self):
        if self.backend_type == "portal" and self.proc.poll() is not None:
            self.stop_recording()
            return
        elapsed = int(time.time() - self.start_time)
        mins, secs = divmod(elapsed, 60)
        badge = "🎞 GIF" if self.fmt == "gif" else "🎥 MP4"
        self.timer_lbl.setText(f"🔴 {badge} {mins:02d}:{secs:02d}")

    def _resolve_screen_dpr(self) -> float:
        cx, cy = self.capture_rect.center().x(), self.capture_rect.center().y()
        for s in self.vd.screens:
            if s.x <= cx < s.x + s.width and s.y <= cy < s.y + s.height:
                return max(1.0, float(s.dpr))
        return max(1.0, float(self.vd.max_dpr))

    def start_backend(self):
        self.btn_stop.setEnabled(True)
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            log.warning("Cannot start recording: ffmpeg is not installed.")
            notify("Share-L Запись", "Для записи видео и GIF установите пакет ffmpeg!")
            self.cancel_recording()
            return

        x = max(0, self.capture_rect.x() & ~1)
        y = max(0, self.capture_rect.y() & ~1)
        w = max(16, self.capture_rect.width() & ~1)
        h = max(16, self.capture_rect.height() & ~1)
        fps = int(cfg.get("gif_fps") or 15) if self.fmt == "gif" else int(cfg.get("video_fps") or 30)
        env = get_wayland_env()
        stream = getattr(self, "portal_recording", None)
        if stream:
            self.proc = stream.proc
            self.raw_video_path = stream.path
            self.backend_type = "portal"
            try:
                stream.start(self.portal_rect, fps)
            except (OSError, ValueError):
                notify("Share-L", "Не удалось запустить запись. Выберите монитор заново.")
                self.cancel_recording()
                return
            self.start_optional_audio(env)
            self.start_time = time.time()
            self.ui_timer.start(500)
            return

        if "WAYLAND_DISPLAY" in env:
            tmp_webm = get_secure_temp_file("rec_gnome_", "webm")
            p = None
            try:
                p = subprocess.Popen(
                    ["python3", "-c", GNOME_DBUS_HELPER, str(x), str(y), str(w), str(h), str(fps), tmp_webm],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                ready, _, _ = select.select([p.stdout], [], [], 3.0)
                if ready:
                    line = p.stdout.readline().strip()
                    if line and p.poll() is None:
                        self.proc = p
                        self.backend_type = "gnome_dbus"
                        self.raw_video_path = line
                        self.start_optional_audio(env)
                        self.start_time = time.time()
                        self.ui_timer.start(500)
                        return
                terminate_process_safely(p, timeout_sec=1.0)
            except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
                log.warning("GNOME D-Bus Screencast backend unavailable: %s", exc)
                terminate_process_safely(p, timeout_sec=1.0)

        if "WAYLAND_DISPLAY" in env and shutil.which("wf-recorder"):
            tmp_mp4 = get_secure_temp_file("rec_wf_", "mp4")
            # Match RGB conversion to the H.264 metadata, including on versions
            # of wf-recorder that otherwise mark limited YUV as full-range.
            cmd = [
                "wf-recorder", "-D", "-c", "libx264",
                "-F", "scale=out_range=tv:out_color_matrix=bt709,format=yuv420p",
                "-p", "x264-params=fullrange=off:colormatrix=bt709",
                "-g", f"{x},{y} {w}x{h}", "-r", str(fps), "-f", tmp_mp4,
            ]
            try:
                self.proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.backend_type = "wf"
                self.raw_video_path = tmp_mp4
                self.start_optional_audio(env)
                self.start_time = time.time()
                self.ui_timer.start(500)
                return
            except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
                log.warning("wf-recorder backend failed to start: %s", exc)

        if "WAYLAND_DISPLAY" in env or not env.get("DISPLAY"):
            notify("Share-L Запись", "Не удалось запустить запись Wayland. Проверьте поддержку записи в окружении.")
            self.cancel_recording()
            return

        dpr = self._resolve_screen_dpr()
        phys_x = int(round(x * dpr)) & ~1
        phys_y = int(round(y * dpr)) & ~1
        phys_w = max(16, int(round(w * dpr)) & ~1)
        phys_h = max(16, int(round(h * dpr)) & ~1)

        tmp_mp4 = get_secure_temp_file("rec_x11_", "mp4")
        display = env["DISPLAY"]
        cmd = build_ffmpeg_x11grab_cmd(display, phys_x, phys_y, phys_w, phys_h, fps, tmp_mp4)
        try:
            self.proc = subprocess.Popen(
                cmd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.backend_type = "ffmpeg"
            self.raw_video_path = tmp_mp4
            self.start_optional_audio(env)
            self.start_time = time.time()
            self.ui_timer.start(500)
        except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
            log.error("Failed to start ffmpeg x11grab backend: %s", exc)
            notify("Share-L Запись", "Не удалось запустить запись экрана.")
            self.cancel_recording()

    def start_optional_audio(self, env):
        if self.fmt != "mp4" or not self.initial_options["record_audio"] or not shutil.which("ffmpeg"):
            return
        try:
            env = dict(env)
            env.setdefault("PULSE_LATENCY_MSEC", "40")
            self.raw_audio_path = get_secure_temp_file("rec_aud_", "aac")
            self.audio_proc = subprocess.Popen(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "pulse",
                    "-fragment_size",
                    "4096",
                    "-i",
                    "default",
                    "-c:a",
                    "aac",
                    self.raw_audio_path,
                ],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
            log.warning("Failed to start audio capture: %s", exc)
            self.raw_audio_path = ""

    def stop_recording(self):
        self.ui_timer.stop()
        self.btn_stop.setEnabled(False)
        self.timer_lbl.setText("⏳ Обработка...")
        self.border_win.close()
        self.hide()

        self.btn_cancel.setEnabled(False)
        try:
            result = background("Завершение записи и проверка видео…", self._finish)
            self.recording_finished.emit(result)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            from PyQt6.QtWidgets import QMessageBox

            paths = "\n".join(p for p in (self.raw_video_path, self.raw_audio_path) if p and os.path.isfile(p))
            QMessageBox.warning(
                self,
                "Share-L",
                f"Обработка прервана — {type(exc).__name__}. Доступные исходники до выхода из сеанса:\n{paths}",
            )
        self.close()

    def _finish(self, cancel):
        stop_signal = signal.SIGINT if getattr(self, "backend_type", None) == "wf" else signal.SIGTERM
        terminate_process_safely(self.proc, sig=stop_signal, timeout_sec=6.0)
        terminate_process_safely(self.audio_proc, sig=signal.SIGINT, timeout_sec=4.0)

        if getattr(self, "backend_type", None) == "portal" and self.proc.returncode != 0:
            raise OSError("ScreenCast interrupted")
        time.sleep(0.3)
        if not self.raw_video_path or os.path.getsize(self.raw_video_path) < 200 or cancel.is_set():
            raise OSError("Missing or incomplete recording")
        latest = cfg.snapshot()
        initial = self.initial_options
        save = initial["task_save_file"] and latest["task_save_file"]
        target = output_path(self.fmt) if save else None
        with TemporaryDirectory(dir=target.parent if save else get_secure_runtime_dir()) as folder:
            final_path = str(Path(folder) / f"recording.{self.fmt}")
            if self.fmt == "gif":
                fps = int(cfg.get("gif_fps") or 15)
                vf = f"fps={fps},scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
                run_process(
                    ["ffmpeg", "-y", "-i", self.raw_video_path, "-vf", vf, "-loop", "0", final_path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=90,
                    check=True,
                )
            elif (
                self.raw_audio_path
                and os.path.exists(self.raw_audio_path)
                and os.path.getsize(self.raw_audio_path) > 200
            ):
                video_args = ["-c:v", "copy"]
                if self.raw_video_path.endswith(".webm"):
                    video_args = [
                        "-vf",
                        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "22",
                        "-pix_fmt",
                        "yuv420p",
                    ]
                # Preserve every video frame and limit the audio track to the video duration.
                run_process(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        self.raw_video_path,
                        "-i",
                        self.raw_audio_path,
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        *video_args,
                        "-af",
                        "apad",
                        "-c:a",
                        "aac",
                        "-shortest",
                        final_path,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=90,
                    check=True,
                )
            elif self.raw_video_path.endswith(".webm"):
                run_process(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        self.raw_video_path,
                        "-vf",
                        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "22",
                        "-pix_fmt",
                        "yuv420p",
                        final_path,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=90,
                    check=True,
                )
            else:
                shutil.copyfile(self.raw_video_path, final_path)
            probe = run_process(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "csv=p=0",
                    final_path,
                ],
                capture_output=True,
                timeout=15,
                check=True,
            )
            streams = probe.stdout.splitlines()
            if self.fmt == "mp4" and initial["record_audio"] and b"audio" not in streams:
                raise OSError("Missing requested audio stream")
            if b"video" not in streams or probe.stderr or cancel.is_set():
                raise OSError("Video validation failed")
            os.chmod(final_path, 0o600)
            save = save and cfg.snapshot()["task_save_file"]
            result = publish(final_path, target) if save else ""
            url = ""
            if cfg.upload_still_allowed(initial):
                url = upload_file(final_path, cfg.get("uploader"))
                if not url:
                    if not save:
                        raise OSError("Upload failed")
                    notify("Share-L", "Запись сохранена, загрузка не удалась")
                elif cfg.get("task_copy_url"):
                    ok = copy_text_to_clipboard(url)
                    notify("Share-L", "Ссылка скопирована" if ok else "Не удалось скопировать ссылку")
            elif save:
                ok = copy_text_to_clipboard(result)
                if cfg.get("task_show_notification"):
                    notify(
                        "Share-L", "Запись сохранена, путь скопирован" if ok else "Запись сохранена, путь не скопирован"
                    )
            else:
                raise OSError("No destination")
            if save:
                cfg.add_history_entry(result, url=url)
            self.cleanup_temp()
            return result

    def cancel_recording(self):
        self.start_timer.stop()
        self.ui_timer.stop()
        self.border_win.close()
        terminate_process_safely(self.proc, sig=signal.SIGKILL, timeout_sec=2.0)
        terminate_process_safely(self.audio_proc, sig=signal.SIGKILL, timeout_sec=2.0)
        self.cleanup_temp()
        self.close()

    def cleanup_temp(self):
        for p in (self.raw_video_path, self.raw_audio_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError as exc:
                    log.debug("Failed to remove temp recording file %s: %s", p, exc)
