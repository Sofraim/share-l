import shutil
import subprocess
from threading import Event
from types import SimpleNamespace

import pytest
from share_l import recorder
from share_l.config import cfg


@pytest.mark.skipif(not all(map(shutil.which, ["ffmpeg", "ffprobe"])), reason="FFmpeg unavailable")
@pytest.mark.parametrize("audio_seconds", [0, 0.6, 1.0, 1.5])
def test_required_audio(tmp_path, monkeypatch, audio_seconds):
    cfg.data.update(save_dir=str(tmp_path / "exports"), record_audio=True, task_show_notification=False)
    monkeypatch.setattr(recorder, "copy_text_to_clipboard", lambda text: True)
    video = tmp_path / "input.mp4"
    audio = tmp_path / "input.aac"
    for path, source in [(video, "color=blue:size=320x180"), (audio, "anullsrc=r=44100:cl=stereo")]:
        if path == audio and not audio_seconds:
            continue
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                source,
                "-t",
                str(audio_seconds if path == audio else 1),
                str(path),
            ],
            check=True,
            timeout=10,
        )
    bar = SimpleNamespace(
        initial_options=cfg.snapshot(),
        proc=None,
        audio_proc=None,
        fmt="mp4",
        raw_video_path=str(video),
        raw_audio_path=str(audio),
        cleanup_temp=video.unlink,
    )
    if not audio_seconds:
        with pytest.raises(OSError, match="audio"):
            recorder.RecordControlBar._finish(bar, Event())
        assert video.exists() and not cfg.history
        return
    path = recorder.RecordControlBar._finish(bar, Event())
    streams = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", path]
    )
    assert set(streams.splitlines()) == {b"h264", b"aac"}
    durations = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=duration", "-of", "csv=p=0", path], text=True, timeout=5
    )
    assert all(abs(float(value) - 1.0) < 0.12 for value in durations.splitlines())
