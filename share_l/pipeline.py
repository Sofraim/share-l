"""Shared capture processing. All QPixmap operations stay in the GUI thread."""

import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from . import raster
from .config import cfg, get_secure_runtime_dir
from . import backends as api
from .workers import background


def output_path(ext):
    now = datetime.now()
    folder = Path(cfg.get("save_dir")).expanduser()
    if not folder.is_absolute():
        raise ValueError("Укажите абсолютный путь сохранения")
    if cfg.get("use_month_subfolder"):
        folder /= now.strftime("%Y-%m")
    name = now.strftime(cfg.get("filename_pattern") or "ShareL_%Y-%m-%d_%H-%M-%S")
    if not name or "/" in name or ext.lower() not in ("png", "jpeg", "jpg", "webp", "gif", "mp4"):
        raise ValueError("Некорректное имя или формат")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder / f"{name}.{ext}"


def publish(stage, target, overwrite=False):
    target = Path(target)
    if overwrite:
        os.replace(stage, target)
        return str(target)
    candidate = target
    for i in range(2, 10002):
        try:
            os.link(stage, candidate)
            return str(candidate)
        except FileExistsError:
            candidate = target.with_name(f"{target.stem}_{i}{target.suffix}")
    raise FileExistsError("Слишком много файлов с одинаковым именем")


def encode(image, ext):
    return raster.encode(image, ext, cfg.get("jpeg_quality"), cfg.get("sec_strip_metadata"))


def save_image(image, path, overwrite=False):
    path = Path(path)
    return save_bytes(encode(image, path.suffix[1:]), path, overwrite)


def save_bytes(data, path, overwrite=False):
    with TemporaryDirectory(dir=path.parent) as folder:
        stage = Path(folder) / "ready"
        with stage.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        return publish(stage, path, overwrite)


def process(image, action="auto", edit_path=None, overwrite=False, interactive=True):
    options = cfg.snapshot()
    if options["private_mode"]:
        options["task_upload"] = False
    auto = action == "auto"
    editing = bool(edit_path)

    def enabled(key):
        return action == key or (auto and not editing and options["task_" + key])

    def run(cancel):
        fp = ""
        encoded = None
        ext = options["image_format"]
        if editing or options["task_save_file"]:
            target = Path(edit_path or output_path(options["image_format"]))
            encoded = encode(image, target.suffix[1:])
            fp = save_bytes(encoded, target, overwrite)
        failures = []
        copied = False
        text = url = ""
        if auto and options["task_copy_image"]:
            copied = api.clipboard(
                encoded if encoded and target.suffix.lower() == ".png" else encode(image, "png"), "image/png"
            )
            if not copied:
                failures.append("буфер обмена")
        if any(enabled(k) for k in ("run_ocr", "scan_qr", "upload")):
            with TemporaryDirectory(dir=get_secure_runtime_dir()) as folder:
                if ext not in ("png", "jpg", "jpeg", "webp"):
                    raise ValueError("Недопустимый формат")
                temp = Path(folder) / f"capture.{ext}"
                temp.write_bytes(encoded or encode(image, ext))
                for key, reader in (("run_ocr", api.run_ocr), ("scan_qr", api.decode_qr)):
                    if enabled(key) and not cancel.is_set():
                        value = reader(str(temp))
                        if key == "run_ocr":
                            text = value
                        if not value:
                            failures.append("OCR" if key == "run_ocr" else "QR")
                        elif not copied:
                            copied = api.copy_text_to_clipboard(value)
                            if not copied:
                                failures.append("буфер обмена")
                if enabled("upload") and not cancel.is_set():
                    if not auto or cfg.upload_still_allowed(options):
                        url = api.upload_file(str(temp), options["uploader"], clean=options["sec_strip_metadata"])
                    if not url:
                        failures.append("загрузка")
                    elif not auto or options["task_copy_url"]:
                        copied = api.copy_text_to_clipboard(url)
                        if not copied:
                            failures.append("копирование ссылки")
        cfg.snapshot()
        if fp:
            cfg.add_history_entry(fp, url, text)
        if cancel.is_set():
            failures.append("обработка отменена")
        if failures:
            api.notify("Share-L", "Не выполнено — " + ", ".join(failures))
        elif options["task_show_notification"] or not auto:
            labels = [
                label for state, label in ((fp, "Сохранено"), (url, "Загружено"), (copied, "Скопировано")) if state
            ]
            if labels:
                api.notify("Share-L", ", ".join(labels), fp)
        return fp, not failures

    if interactive:
        return background("Обработка снимка…", run)
    from threading import Event

    return run(Event())
