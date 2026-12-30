import ast
from pathlib import Path
from .workers import background
import logging
import os
import subprocess
import time
from PyQt6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QStackedWidget,
    QListWidget,
    QListWidgetItem,
    QLabel,
    QPushButton,
    QCheckBox,
    QLineEdit,
    QFileDialog,
    QComboBox,
    QSpinBox,
    QGroupBox,
    QMessageBox,
    QFormLayout,
    QSystemTrayIcon,
    QMenu,
    QStyle,
    QSplitter,
)
from PyQt6.QtCore import QFile, Qt, QSize, QTimer, QObject, pyqtSignal
from PyQt6.QtGui import QPixmap, QIcon, QAction, QMovie
from . import __version__
from .config import cfg, get_secure_temp_file, get_secure_runtime_dir
from .backends import (
    bind_kde_shortcuts,
    launcher_path,
    capture_screen_qt,
    copy_image_to_clipboard,
    upload_file,
    run_ocr,
    copy_text_to_clipboard,
    notify,
    detect_desktop_environment,
    is_x11_session,
)
from .overlay import ShareLOverlay
from .tools import QRDialog, HashDialog

log = logging.getLogger("share_l.dashboard")

try:
    from pynput import keyboard as pynput_kb

    HAS_PYNPUT = True
except ImportError:
    HAS_PYNPUT = False


class HotkeyBridge(QObject):
    trigger_region = pyqtSignal()
    trigger_fullscreen = pyqtSignal()


class ShareLDashboard(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Share-L v{__version__}")
        self.resize(1080, 680)
        self.active_overlay = None
        self.force_quit = False
        self.current_movie = None
        self._last_trigger_ts = 0.0
        self._capture_pending = False

        QApplication.instance().setQuitOnLastWindowClosed(False)

        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #18191c; color: #e4e6eb;
                font-family: "Cantarell", "Inter", sans-serif; font-size: 13px;
            }
            QGroupBox {
                border: 1px solid #2f3136; border-radius: 6px;
                margin-top: 12px; padding-top: 14px; font-weight: bold;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; color: #00a8fc; }
            QPushButton {
                background-color: #2b2d31; border: 1px solid #3f4147;
                padding: 8px 14px; border-radius: 5px; font-weight: bold; color: #f2f3f5;
            }
            QPushButton:hover { background-color: #35373c; border-color: #00a8fc; }
            QLineEdit, QComboBox, QSpinBox {
                background-color: #111214; border: 1px solid #3f4147;
                padding: 6px 10px; border-radius: 4px; color: #ffffff;
            }
            QListWidget {
                background-color: #111214; border: 1px solid #2b2d31; border-radius: 6px; outline: none;
            }
            QListWidget::item { padding: 8px; border-bottom: 1px solid #1e1f22; }
            QListWidget::item:selected { background-color: #0078d7; color: white; border-radius: 4px; }
            QCheckBox { spacing: 8px; padding: 4px; }
        """)

        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        sidebar = QWidget()
        sidebar.setFixedWidth(245)
        sidebar.setStyleSheet("background-color: #111214; border-right: 1px solid #2b2d31;")
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(10, 14, 10, 14)
        sb_layout.setSpacing(6)

        title_lbl = QLabel(f"⚡ Share-L v{__version__}")
        title_lbl.setStyleSheet("font-size: 20px; font-weight: bold; color: #00a8fc; padding: 6px 4px;")
        sb_layout.addWidget(title_lbl)

        btn_quick_region = QPushButton("📸 Захват области (Print)")
        btn_quick_region.setStyleSheet("background-color: #0078d7; border-color: #0098ff; padding: 10px;")
        btn_quick_region.clicked.connect(lambda: self.trigger_capture("region", 0))
        sb_layout.addWidget(btn_quick_region)

        btn_quick_full = QPushButton("🖥 Весь экран (Alt+Print)")
        btn_quick_full.clicked.connect(lambda: self.trigger_capture("fullscreen", 0))
        sb_layout.addWidget(btn_quick_full)

        btn_rec_mp4 = QPushButton("🎥 Запись видео (MP4)")
        btn_rec_mp4.setStyleSheet("background-color: #9e2a2b; border-color: #e05252;")
        btn_rec_mp4.clicked.connect(lambda: self.trigger_capture("record_mp4", 0))
        sb_layout.addWidget(btn_rec_mp4)

        btn_rec_gif = QPushButton("🎞 Запись анимации (GIF)")
        btn_rec_gif.clicked.connect(lambda: self.trigger_capture("record_gif", 0))
        sb_layout.addWidget(btn_rec_gif)

        sb_layout.addSpacing(6)

        self.nav_list = QListWidget()
        self.nav_list.setStyleSheet("border: none; background: transparent;")
        nav_items = [
            "📋 История (Снимки и Видео)",
            "☑ Задачи и Безопасность",
            "🎥 Запись экрана (MP4 / GIF)",
            "✨ Эффекты (Тень / Рамка)",
            "⚙ Настройки и Хостинги",
            "🛠 Инструменты Share-L",
            "⌨ Горячие клавиши",
        ]
        for ni in nav_items:
            self.nav_list.addItem(ni)
        self.nav_list.setCurrentRow(0)
        self.nav_list.currentRowChanged.connect(self.switch_page)
        sb_layout.addWidget(self.nav_list, 1)

        btn_open_dir = QPushButton("📂 Открыть папку файлов")
        btn_open_dir.clicked.connect(self.open_screenshots_folder)
        sb_layout.addWidget(btn_open_dir)
        quit_button = QPushButton("Выход")
        quit_button.clicked.connect(self.quit_app)
        sb_layout.addWidget(quit_button)

        root_layout.addWidget(sidebar)

        self.pages = QStackedWidget()
        self.pages.addWidget(self.build_history_page())
        self.pages.addWidget(self.build_after_capture_page())
        self.pages.addWidget(self.build_recorder_settings_page())
        self.pages.addWidget(self.build_effects_page())
        self.pages.addWidget(self.build_settings_page())
        self.pages.addWidget(self.build_tools_page())
        self.pages.addWidget(self.build_hotkeys_page())
        root_layout.addWidget(self.pages, 1)

        self.init_tray()
        self.load_history()
        self.init_global_hotkeys()

    def closeEvent(self, event):
        if not self.force_quit:
            event.ignore()
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.hide()
            else:
                self.showMinimized()
        else:
            event.accept()

    def switch_page(self, idx):
        self.pages.setCurrentIndex(idx)
        if idx == 0:
            self.load_history()

    def build_history_page(self):
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(72, 72))
        self.list_widget.currentItemChanged.connect(self.on_select_history)
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self.show_history_context_menu)
        splitter.addWidget(self.list_widget)

        right_panel = QWidget()
        rp_layout = QVBoxLayout(right_panel)
        rp_layout.setContentsMargins(8, 0, 0, 0)

        self.preview_lbl = QLabel("Сделайте первый скриншот или запись экрана")
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setStyleSheet("background: #111214; border: 1px solid #2b2d31; border-radius: 6px;")
        rp_layout.addWidget(self.preview_lbl, 1)

        self.file_info_lbl = QLabel("")
        self.file_info_lbl.setStyleSheet("color: #949ba4; font-size: 12px; padding: 4px;")
        rp_layout.addWidget(self.file_info_lbl)

        act_bar = QHBoxLayout()
        btn_open = QPushButton("▶ Открыть файл")
        btn_open.clicked.connect(self.open_selected_file)
        btn_edit = QPushButton("✏ В редактор")
        btn_edit.clicked.connect(self.edit_selected)
        btn_cp = QPushButton("📋 Копировать")
        btn_cp.clicked.connect(self.copy_current)
        btn_up = QPushButton("☁ Загрузить (URL)")
        btn_up.clicked.connect(self.upload_current)
        btn_del = QPushButton("🗑 Удалить")
        btn_del.setStyleSheet("background-color: #a12828;")
        btn_del.clicked.connect(self.delete_current)

        for b in (btn_open, btn_edit, btn_cp, btn_up, btn_del):
            act_bar.addWidget(b)
        rp_layout.addLayout(act_bar)

        splitter.addWidget(right_panel)
        splitter.setSizes([310, 520])
        layout.addWidget(splitter)
        return page

    def build_after_capture_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)

        grp = QGroupBox("Задачи после захвата (After Capture Tasks)")
        vbox = QVBoxLayout(grp)

        tasks = [
            ("task_open_editor", "Открывать встроенный редактор аннотаций Share-L после выделения области"),
            ("task_add_effects", "Применять эффекты изображения (Тень / Обводка / Водяной знак)"),
            ("task_copy_image", "Копировать изображение в буфер обмена (Wayland / X11)"),
            ("task_save_file", "Сохранять изображение или видео в файл на диске"),
            ("task_pin_to_screen", "Автоматически закреплять скриншот поверх всех окон (Pin to Screen)"),
            ("task_run_ocr", "Автоматически распознавать текст (OCR RU/EN) и копировать в буфер"),
            ("task_scan_qr", "Автоматически сканировать QR-коды на скриншоте"),
            ("task_upload", "Автоматически загружать файл на выбранный хостинг / Telegram"),
            ("task_copy_url", "Копировать прямую ссылку в буфер обмена после загрузки"),
            ("task_show_notification", "Показывать системное всплывающее уведомление с превью"),
        ]

        for key, text in tasks:
            cb = QCheckBox(text)
            cb.setChecked(bool(cfg.get(key)))
            cb.toggled.connect(lambda checked, k=key: cfg.set(k, checked))
            vbox.addWidget(cb)

        layout.addWidget(grp)

        grp_sec = QGroupBox("Защита и Приватность (Security Hardening II)")
        vbox_sec = QVBoxLayout(grp_sec)

        cb_exif = QCheckBox("Очищать метаданные снимков PNG, JPEG и WebP")
        cb_exif.setChecked(bool(cfg.get("sec_strip_metadata")))
        cb_exif.toggled.connect(lambda v: cfg.set("sec_strip_metadata", v))
        vbox_sec.addWidget(cb_exif)

        for key, label in (
            ("private_mode", "Приватный режим — без истории, уведомлений и автозагрузки"),
            ("store_ocr", "Сохранять текст OCR в истории"),
        ):
            checkbox = QCheckBox(label)
            checkbox.setChecked(cfg.get(key))
            checkbox.toggled.connect(lambda checked, k=key: self.change_privacy(k, checked))
            vbox_sec.addWidget(checkbox)
        days = QSpinBox()
        days.setRange(1, 3650)
        days.setPrefix("Хранить историю (дней) — ")
        days.setValue(cfg.get("history_days"))
        days.valueChanged.connect(lambda value: self.change_privacy("history_days", value))
        vbox_sec.addWidget(days)
        clear = QPushButton("Очистить историю без удаления файлов")
        clear.clicked.connect(self.clear_history)
        vbox_sec.addWidget(clear)

        layout.addWidget(grp_sec)
        layout.addStretch(1)
        return page

    def build_recorder_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)

        grp = QGroupBox("Движок записи экрана (Motion Engine: PipeWire / GNOME D-Bus / FFmpeg)")
        form = QFormLayout(grp)

        spin_vfps = QSpinBox()
        spin_vfps.setRange(10, 60)
        spin_vfps.setValue(int(cfg.get("video_fps") or 30))
        spin_vfps.valueChanged.connect(lambda v: cfg.set("video_fps", v))
        form.addRow("Частота кадров видео (MP4 FPS):", spin_vfps)

        spin_gfps = QSpinBox()
        spin_gfps.setRange(5, 30)
        spin_gfps.setValue(int(cfg.get("gif_fps") or 15))
        spin_gfps.valueChanged.connect(lambda v: cfg.set("gif_fps", v))
        form.addRow("Частота кадров анимации (GIF FPS):", spin_gfps)

        cb_aud = QCheckBox("Записывать звук с аудиовыхода / микрофона по умолчанию (PulseAudio / PipeWire)")
        cb_aud.setChecked(bool(cfg.get("record_audio")))
        cb_aud.toggled.connect(lambda v: cfg.set("record_audio", v))
        form.addRow("", cb_aud)
        recovery = QPushButton("Скопировать исходник незавершённой записи…")
        recovery.clicked.connect(self.recover_recording)
        form.addRow("", recovery)

        layout.addWidget(grp)
        layout.addStretch(1)
        return page

    def recover_recording(self):
        from tempfile import TemporaryDirectory
        from .pipeline import publish

        folder = get_secure_runtime_dir()
        source, _ = QFileDialog.getOpenFileName(
            self, "Исходник записи", str(folder), "Записи (rec_*.mp4 rec_*.webm rec_*.aac)"
        )
        if not source:
            return
        src = Path(source)
        if (
            src.is_symlink()
            or src.parent != folder
            or not src.name.startswith("rec_")
            or src.suffix not in (".mp4", ".webm", ".aac")
        ):
            QMessageBox.warning(self, "Share-L", "Выберите исходник из временной папки Share-L.")
            return
        dest = QFileDialog.getExistingDirectory(self, "Куда скопировать исходник?")
        if not dest:
            return

        def recover(cancel):
            with TemporaryDirectory(dir=dest) as staging:
                tmp = Path(staging) / "copy"
                with src.open("rb") as inp, tmp.open("xb") as out:
                    os.fchmod(out.fileno(), 0o600)
                    while chunk := inp.read(1024 * 1024):
                        if cancel.is_set():
                            return ""
                        out.write(chunk)
                return publish(tmp, Path(dest) / src.name)

        try:
            path = background("Копирование исходника…", recover)
            if path:
                QMessageBox.information(
                    self, "Share-L", f"Исходник скопирован. Воспроизведение неполной записи не гарантируется.\n{path}"
                )
        except OSError as exc:
            QMessageBox.warning(self, "Share-L", str(exc))

    def build_effects_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)

        grp = QGroupBox("Пост-обработка скриншотов (Image Effects)")
        form = QFormLayout(grp)

        cb_en = QCheckBox("Включить автоматическое наложение эффектов")
        cb_en.setChecked(bool(cfg.get("task_add_effects")))
        cb_en.toggled.connect(lambda v: cfg.set("task_add_effects", v))
        form.addRow("", cb_en)

        cb_sh = QCheckBox("Добавлять мягкую тень (Drop Shadow) вокруг снимка")
        cb_sh.setChecked(bool(cfg.get("fx_shadow")))
        cb_sh.toggled.connect(lambda v: cfg.set("fx_shadow", v))
        form.addRow("", cb_sh)

        cb_br = QCheckBox("Добавлять цветную рамку вокруг снимка")
        cb_br.setChecked(bool(cfg.get("fx_border")))
        cb_br.toggled.connect(lambda v: cfg.set("fx_border", v))
        form.addRow("", cb_br)

        cb_wm = QCheckBox("Добавлять водяной знак (Watermark) в правом нижнем углу")
        cb_wm.setChecked(bool(cfg.get("fx_watermark")))
        cb_wm.toggled.connect(lambda v: cfg.set("fx_watermark", v))
        form.addRow("", cb_wm)

        wm_edit = QLineEdit(cfg.get("fx_watermark_text"))
        wm_edit.textChanged.connect(lambda v: cfg.set("fx_watermark_text", v))
        form.addRow("Текст водяного знака:", wm_edit)

        layout.addWidget(grp)
        layout.addStretch(1)
        return page

    def build_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)

        grp_paths = QGroupBox("Папка сохранения и именование файлов")
        form_paths = QFormLayout(grp_paths)

        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit(cfg.get("save_dir"))
        self.dir_edit.textChanged.connect(lambda val: cfg.set("save_dir", val))
        btn_browse = QPushButton("Обзор...")
        btn_browse.clicked.connect(self.choose_save_dir)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(btn_browse)
        form_paths.addRow("Папка для файлов:", dir_row)

        self.pattern_edit = QLineEdit(cfg.get("filename_pattern"))
        self.pattern_edit.textChanged.connect(lambda val: cfg.set("filename_pattern", val))
        form_paths.addRow("Шаблон имени файла:", self.pattern_edit)

        cb_sub = QCheckBox("Создавать подпапки по месяцам (ГГГГ-ММ)")
        cb_sub.setChecked(bool(cfg.get("use_month_subfolder")))
        cb_sub.toggled.connect(lambda val: cfg.set("use_month_subfolder", val))
        form_paths.addRow("", cb_sub)

        fmt_combo = QComboBox()
        fmt_combo.addItems(["png", "jpg", "webp"])
        fmt_combo.setCurrentText(cfg.get("image_format"))
        fmt_combo.currentTextChanged.connect(lambda val: cfg.set("image_format", val))
        form_paths.addRow("Формат скриншотов:", fmt_combo)

        layout.addWidget(grp_paths)

        grp_up = QGroupBox("Загрузчик и интеграция с Telegram (токен в системной связке ключей)")
        form_up = QFormLayout(grp_up)
        up_combo = QComboBox()
        up_combo.addItems(["0x0.st", "x0.at", "catbox.moe", "telegram", "custom"])
        up_combo.setCurrentText(cfg.get("uploader"))
        up_combo.currentTextChanged.connect(lambda val: cfg.set("uploader", val))
        form_up.addRow("Куда выгружать (по клавише U):", up_combo)

        tg_tok = QLineEdit(cfg.get("tg_bot_token"))
        tg_tok.setEchoMode(QLineEdit.EchoMode.Password)
        tg_tok.setPlaceholderText("123456789:AAH...")

        def save_token():
            if tg_tok.isModified():
                if not cfg.set("tg_bot_token", tg_tok.text().strip()):
                    QMessageBox.warning(self, "Share-L", "Не удалось записать токен в системную связку ключей.")
                else:
                    tg_tok.setModified(False)

        tg_tok.editingFinished.connect(save_token)
        if cfg.pending_token:
            form_up.addRow(
                QLabel("Старый токен ещё в settings.json. Разблокируйте связку ключей и перезапустите приложение.")
            )
        form_up.addRow("Telegram Bot Token:", tg_tok)

        tg_cid = QLineEdit(cfg.get("tg_chat_id"))
        tg_cid.setPlaceholderText("ID чата или канала (например, 123456789)")
        tg_cid.textChanged.connect(lambda v: cfg.set("tg_chat_id", v))
        form_up.addRow("Telegram Chat ID:", tg_cid)

        sxcu_url = QLineEdit(cfg.get("custom_sxcu_url"))
        sxcu_url.setPlaceholderText("https://your-domain.com/upload")
        sxcu_url.textChanged.connect(lambda v: cfg.set("custom_sxcu_url", v))
        form_up.addRow("Custom HTTPS Upload URL:", sxcu_url)

        layout.addWidget(grp_up)
        layout.addStretch(1)
        return page

    def build_tools_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)

        grp = QGroupBox("Встроенные инструменты Share-L")
        vbox = QVBoxLayout(grp)

        btn_picker = QPushButton("💧 Экранная пипетка (Скопировать HEX-цвет пикселя)")
        btn_picker.clicked.connect(lambda: self.trigger_capture("color_picker", 0))
        vbox.addWidget(btn_picker)

        btn_ruler = QPushButton("📏 Экранная линейка (Измерить размеры, площадь и диагональ)")
        btn_ruler.clicked.connect(lambda: self.trigger_capture("ruler", 0))
        vbox.addWidget(btn_ruler)

        btn_ocr_live = QPushButton("🔍 Распознать текст с экрана (OCR RU + EN)")
        btn_ocr_live.clicked.connect(lambda: self.trigger_capture("ocr", 0))
        vbox.addWidget(btn_ocr_live)

        btn_qr_scan = QPushButton("📷 Сканировать QR-код с экрана")
        btn_qr_scan.clicked.connect(lambda: self.trigger_capture("qr", 0))
        vbox.addWidget(btn_qr_scan)

        btn_qr_gen = QPushButton("🔳 Генератор QR-кодов из текста / ссылок")
        btn_qr_gen.clicked.connect(lambda: QRDialog(self).exec())
        vbox.addWidget(btn_qr_gen)

        btn_hash = QPushButton("🔐 Проверка хэш-сумм файлов (MD5 / SHA256)")
        btn_hash.clicked.connect(lambda: HashDialog(self).exec())
        vbox.addWidget(btn_hash)

        layout.addWidget(grp)
        layout.addStretch(1)
        return page

    def build_hotkeys_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)

        grp = QGroupBox("Глобальные горячие клавиши (KDE Plasma 6 / GNOME)")
        vbox = QVBoxLayout(grp)

        info = QLabel(
            "Сочетания после привязки:\n\n"
            "• Print Screen — Мгновенное выделение области (без меню)\n"
            "• Alt + Print — Мгновенный скриншот всего экрана (с учётом настроек)\n"
            "• Shift + Print — Запись видео области (MP4)\n"
            "• Ctrl + Shift + Print — Открыть главное окно Share-L"
        )
        vbox.addWidget(info)

        btn_bind = QPushButton("⚡ Привязать горячие клавиши Share-L (KDE Plasma 6 / GNOME)")
        btn_bind.setStyleSheet("background-color: #238636; padding: 12px;")
        btn_bind.clicked.connect(lambda: self.bind_desktop_hotkeys(silent=False))
        vbox.addWidget(btn_bind)

        layout.addWidget(grp)
        layout.addStretch(1)
        return page

    def bind_desktop_hotkeys(self, silent=False):
        de = detect_desktop_environment()
        if de == "kde":
            _, msg = bind_kde_shortcuts()
            if not silent:
                notify("Share-L KDE", msg)
        elif de == "gnome":
            self.bind_gnome_hotkey(silent=silent)
        elif not silent:
            notify("Share-L", "Назначьте «share-l --region» на Print и «share-l --fullscreen» на Alt+Print.")

    def bind_gnome_hotkey(self, silent=False):
        try:
            schema = "org.gnome.settings-daemon.plugins.media-keys"
            base = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings"
            bin_path = launcher_path()
            bindings = [
                (f"{base}/share-l-region/", "Share-L Region Capture", f"{bin_path} --region", "Print"),
                (f"{base}/share-l-fullscreen/", "Share-L Fullscreen", f"{bin_path} --fullscreen", "<Alt>Print"),
                (f"{base}/share-l-video/", "Share-L Video Record", f"{bin_path} --video", "<Shift>Print"),
                (f"{base}/share-l-gui/", "Share-L Dashboard", bin_path, "<Ctrl><Shift>Print"),
            ]

            def read_list(target, key):
                raw = subprocess.check_output(["gsettings", "get", target, key], text=True, timeout=5).strip()
                values = [] if raw == "@as []" else ast.literal_eval(raw)
                if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                    raise ValueError("Неизвестный формат списка сочетаний GNOME")
                return values

            cur_list = read_list(schema, "custom-keybindings")
            shell = "org.gnome.shell.keybindings"
            reserved = {key.lower() for _, _, _, key in bindings}
            reserved.update(("<shift><ctrl>print", "<primary><shift>print", "<shift><primary>print"))
            changes = {}
            released = set()
            for action in ("show-screenshot-ui", "screenshot", "screenshot-window", "show-screen-recording-ui"):
                current = read_list(shell, action)
                keep = [key for key in current if key.lower() not in reserved]
                if keep != current:
                    changes[action] = keep
                    released.update(key.lower() for key in current if key not in keep)

            def write(target, key, value):
                subprocess.run(["gsettings", "set", target, key, value], check=True, timeout=5)

            for action, keep in changes.items():
                write(shell, action, str(keep))

            for path, name, cmd, key in bindings:
                target = f"{schema}.custom-keybinding:{path}"
                write(target, "name", name)
                write(target, "command", cmd)
                # Re-register previously shadowed shortcuts even when their value is unchanged.
                if path in cur_list and key.lower() in released:
                    write(target, "binding", "''")
                write(target, "binding", key)
                if path not in cur_list:
                    cur_list.append(path)

            write(schema, "custom-keybindings", str(cur_list))

            if not silent:
                notify("Share-L", "Назначены Print, Alt+Print, Shift+Print и Ctrl+Shift+Print.")
        except (subprocess.SubprocessError, OSError, ValueError, SyntaxError) as exc:
            log.warning("Failed to bind GNOME hotkeys: %s", exc)
            if not silent:
                notify("Share-L", f"Ошибка привязки: {exc}")

    def init_global_hotkeys(self):
        self.hk_bridge = HotkeyBridge(self)
        self.hk_bridge.trigger_region.connect(lambda: self.trigger_capture("region", 0))
        self.hk_bridge.trigger_fullscreen.connect(lambda: self.trigger_capture("fullscreen", 0))
        # On KDE Plasma 6, kglobalaccel handles Print / Alt+Print natively without double-triggers
        if not HAS_PYNPUT or not is_x11_session() or detect_desktop_environment() == "kde":
            return
        try:
            pressed = set()

            def on_press(key):
                pressed.add(key)
                if key == pynput_kb.Key.print_screen:
                    alt_down = (
                        pynput_kb.Key.alt in pressed or pynput_kb.Key.alt_l in pressed or pynput_kb.Key.alt_r in pressed
                    )
                    if alt_down:
                        self.hk_bridge.trigger_fullscreen.emit()
                    else:
                        self.hk_bridge.trigger_region.emit()

            def on_release(key):
                pressed.discard(key)

            self.kb_listener = pynput_kb.Listener(on_press=on_press, on_release=on_release)
            self.kb_listener.daemon = True
            self.kb_listener.start()
        except (OSError, RuntimeError) as exc:
            log.warning("Failed to initialize pynput listener: %s", exc)

    def init_tray(self):
        self.tray = QSystemTrayIcon(self)
        icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray.setIcon(icon)
        self.setWindowIcon(icon)

        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        menu = QMenu(self)
        act_reg = QAction("📸 Захват области (Print)", self)
        act_reg.triggered.connect(lambda: self.trigger_capture("region", 0))
        act_full = QAction("🖥 Весь экран (Alt+Print)", self)
        act_full.triggered.connect(lambda: self.trigger_capture("fullscreen", 0))
        act_vid = QAction("🎥 Запись видео MP4 (Shift+Print)", self)
        act_vid.triggered.connect(lambda: self.trigger_capture("record_mp4", 0))
        act_gif = QAction("🎞 Запись анимации GIF", self)
        act_gif.triggered.connect(lambda: self.trigger_capture("record_gif", 0))
        act_show = QAction("⚡ Открыть окно Share-L", self)
        act_show.triggered.connect(self.show_window)
        act_quit = QAction("❌ Полный выход", self)
        act_quit.triggered.connect(self.quit_app)

        for a in (act_reg, act_full, act_vid, act_gif):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(act_show)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        self.tray.show()

    def show_window(self):
        self.load_history()
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def quit_app(self):
        self.force_quit = True
        QApplication.quit()

    def choose_save_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Выберите папку для сохранения", cfg.get("save_dir"))
        if d:
            self.dir_edit.setText(d)
            cfg.set("save_dir", d)
            self.load_history()

    def open_screenshots_folder(self):
        d = cfg.get("save_dir")
        os.makedirs(d, exist_ok=True)
        subprocess.Popen(["xdg-open", d])

    def trigger_capture(self, mode="region", delay=0):
        now = time.monotonic()
        if self._capture_pending or now - self._last_trigger_ts < 0.8:
            return
        if QApplication.activeModalWidget():
            return
        if self.active_overlay and (
            self.active_overlay.isVisible() or getattr(self.active_overlay, "recording", False)
        ):
            return
        self._last_trigger_ts = now
        was_visible = self.isVisible()
        self.hide()
        self._capture_pending = True

        def capture():
            try:
                self._do_capture(mode, was_visible)
            finally:
                self._capture_pending = False

        QTimer.singleShot(250 + delay * 1000, capture)

    def _track_overlay(self, overlay):
        self.active_overlay = overlay
        overlay.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        generation = object()
        self._overlay_generation = generation

        def release():
            if self._overlay_generation is generation:
                self.active_overlay = None

        overlay.destroyed.connect(release)

    def _do_capture(self, mode, restore_window=False):
        tmp_file = get_secure_temp_file("raw_", "png")
        try:
            from .cast import preview

            ok, stream = preview(tmp_file, mode, capture_screen_qt)
            if not ok:
                notify("Share-L Ошибка", "Не удалось получить снимок экрана.")
                if restore_window:
                    self.show_window()
                return
            self._track_overlay(ShareLOverlay(tmp_file, mode="region" if mode == "fullscreen" else mode))
            if stream:
                stream.attach(self.active_overlay)
        finally:
            Path(tmp_file).unlink(missing_ok=True)
        overlay = self.active_overlay
        if restore_window:
            # Escape closes the overlay without emitting capture_completed.
            def restore_after_cancel():
                if not self.force_quit and self.active_overlay is None and not self.isVisible():
                    self.show_window()

            overlay.destroyed.connect(restore_after_cancel)
        overlay.capture_completed.connect(lambda fp: self.on_capture_done(fp, restore_window))
        if mode == "fullscreen":
            self.active_overlay.selection = self.active_overlay.display_rect
            self.active_overlay.execute_after_capture_tasks()
            return
        self.active_overlay.showFullScreen()
        self.active_overlay.activateWindow()

    def on_capture_done(self, filepath, restore_window=False):
        self.load_history()
        if restore_window:
            self.show_window()

    def change_privacy(self, key, value):
        if not cfg.set(key, value):
            QMessageBox.warning(self, "Share-L", "Не удалось сохранить настройку")
        self.load_history()

    def clear_history(self):
        if (
            QMessageBox.question(self, "Share-L", "Очистить журнал? Файлы останутся на месте.")
            == QMessageBox.StandardButton.Yes
        ):
            if not cfg.load_history(clear=True):
                QMessageBox.warning(self, "Share-L", "Не удалось очистить историю")
            self.load_history()

    def load_history(self):
        self.list_widget.clear()
        self.preview_lbl.clear()
        self.file_info_lbl.clear()
        cfg.load_history()
        if cfg.get("private_mode"):
            return
        files = [row["filepath"] for row in cfg.history if os.path.isfile(row["filepath"])]
        vid_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay)
        for fp in files[:100]:
            icon = vid_icon if fp.lower().endswith(".mp4") else QIcon(fp)
            item = QListWidgetItem(icon, os.path.basename(fp))
            item.setData(Qt.ItemDataRole.UserRole, fp)
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def current_file(self):
        it = self.list_widget.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def on_select_history(self, current, _):
        if self.current_movie:
            self.current_movie.stop()
            self.current_movie = None
        if not current:
            return
        fp = current.data(Qt.ItemDataRole.UserRole)
        if not os.path.exists(fp):
            return
        sz_kb = os.path.getsize(fp) // 1024
        if fp.lower().endswith(".mp4"):
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setText(
                f"🎥 Видеофайл MP4: {os.path.basename(fp)}\n\nНажмите «▶ Открыть файл» для воспроизведения"
            )
            self.file_info_lbl.setText(f"Видео: {fp}  |  {sz_kb} КБ")
        elif fp.lower().endswith(".gif"):
            self.current_movie = QMovie(fp)
            self.preview_lbl.setMovie(self.current_movie)
            self.current_movie.start()
            self.file_info_lbl.setText(f"Анимация GIF: {fp}  |  {sz_kb} КБ")
        else:
            pix = QPixmap(fp)
            self.preview_lbl.setPixmap(
                pix.scaled(540, 450, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
            self.file_info_lbl.setText(f"Файл: {fp}  |  {pix.width()}×{pix.height()} px  |  {sz_kb} КБ")

    def open_selected_file(self):
        fp = self.current_file()
        if fp and os.path.exists(fp):
            subprocess.Popen(["xdg-open", fp])

    def show_history_context_menu(self, pos):
        if not self.current_file():
            return
        menu = QMenu(self)
        menu.addAction("▶ Открыть в системном плеере/просмотрщике", self.open_selected_file)
        menu.addAction("📋 Копировать", self.copy_current)
        menu.addAction("✏ Открыть в редакторе Share-L", self.edit_selected)
        menu.addAction("🔍 Распознать текст (OCR)", self.ocr_current)
        menu.addAction("☁ Загрузить и скопировать ссылку", self.upload_current)
        menu.addSeparator()
        menu.addAction(
            "📂 Показать в проводнике", lambda: subprocess.Popen(["xdg-open", os.path.dirname(self.current_file())])
        )
        menu.addAction("🗑 Удалить файл", self.delete_current)
        menu.exec(self.list_widget.mapToGlobal(pos))

    def edit_selected(self):
        fp = self.current_file()
        if fp and os.path.exists(fp) and fp.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            self._track_overlay(ShareLOverlay(fp, mode="edit"))
            self.active_overlay.capture_completed.connect(lambda f: self.load_history())
            self.active_overlay.showFullScreen()
            self.active_overlay.activateWindow()

    def copy_current(self):
        fp = self.current_file()
        if not fp:
            return
        ok = (
            copy_image_to_clipboard(fp)
            if fp.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
            else copy_text_to_clipboard(fp)
        )
        notify("Share-L", "Скопировано" if ok else "Ошибка копирования")

    def ocr_current(self):
        fp = self.current_file()
        if fp and fp.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            txt = background("Распознавание текста…", lambda cancel: run_ocr(fp) if not cancel.is_set() else "")
            if txt:
                ok = copy_text_to_clipboard(txt)
                notify("Share-L OCR", "Текст скопирован" if ok else "Ошибка копирования")
            else:
                notify("Share-L OCR", "Текст не найден")

    def upload_current(self):
        fp = self.current_file()
        if fp:
            url = background(
                "Загрузка…", lambda cancel: upload_file(fp, cfg.get("uploader")) if not cancel.is_set() else ""
            )
            if url:
                ok = copy_text_to_clipboard(url)
                notify("Share-L", "Ссылка скопирована" if ok else "Ошибка копирования ссылки")
            else:
                notify("Share-L", "Загрузка не удалась")

    def delete_current(self):
        fp = self.current_file()
        if not fp or not os.path.isfile(fp):
            return
        answer = QMessageBox.question(
            self, "Share-L", f"Переместить файл в корзину?\n{fp}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        moved, _ = QFile.moveToTrash(fp)
        if not moved:
            QMessageBox.warning(self, "Share-L", "Корзина недоступна. Файл не удалён.")
            return
        self.load_history()
