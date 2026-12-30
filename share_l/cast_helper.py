"""One user-selected monitor via ScreenCast. Runs outside the Qt event loop."""

import os
import select
import signal
import struct
import sys
import time
import tempfile
from pathlib import Path

try:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gio, GLib, Gst
except (ImportError, ValueError):
    if __name__ == "__main__":
        sys.exit(os.EX_CONFIG)
    raise

SERVICE = "org.freedesktop.portal.Desktop"
ROOT = "/org/freedesktop/portal/desktop"
CAST = "org.freedesktop.portal.ScreenCast"
V = GLib.Variant


def request(bus, method, signature, args, options):
    token = "sharel_" + os.urandom(12).hex()
    sender = bus.get_unique_name()[1:].replace(".", "_")
    path = f"{ROOT}/request/{sender}/{token}"
    loop = GLib.MainLoop()
    result = []

    def response(_bus, _sender, _path, _iface, _name, params):
        result.extend(params.unpack())
        loop.quit()

    sub = bus.signal_subscribe(
        SERVICE, "org.freedesktop.portal.Request", "Response", path, None, Gio.DBusSignalFlags.NONE, response
    )
    try:
        options["handle_token"] = V("s", token)
        reply = bus.call_sync(SERVICE, ROOT, CAST, method, V(signature, (*args, options)), None, 0, 5000, None)
        if reply.unpack()[0] != path:
            raise RuntimeError("Unexpected portal handle")
        timer = GLib.timeout_add_seconds(90, loop.quit)
        loop.run()
        if result:
            GLib.source_remove(timer)
        if not result or result[0] != 0:
            raise RuntimeError("Screen sharing cancelled or denied")
        return result[1]
    finally:
        bus.signal_unsubscribe(sub)


TOKEN = Path.home() / ".config" / "share-l" / "monitor.token"


def supports_restore(bus):
    try:
        reply = bus.call_sync(
            SERVICE, ROOT, "org.freedesktop.DBus.Properties", "Get", V("(ss)", (CAST, "version")), None, 0, 2000, None
        )
        return reply.unpack()[0] >= 4
    except GLib.Error:
        return False


def take_token():
    # A token can only be used once. Never put it in argv, environment or logs.
    try:
        if TOKEN.parent.is_symlink() or TOKEN.parent.stat().st_uid != os.getuid():
            return None
        with os.fdopen(os.open(TOKEN, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            token = f.read(4097)
        TOKEN.unlink()
        if 0 < len(token) <= 4096 and b"\x00" not in token:
            return token.decode()
    except (OSError, UnicodeError):
        pass
    return None


def save_token(token):
    try:
        TOKEN.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if TOKEN.parent.is_symlink() or TOKEN.parent.stat().st_uid != os.getuid():
            return
        with tempfile.NamedTemporaryFile(dir=TOKEN.parent, delete=False) as f:
            try:
                f.write(token.encode())
                f.flush()
                os.replace(f.name, TOKEN)
            finally:
                Path(f.name).unlink(missing_ok=True)
    except OSError:
        print("Cannot save monitor choice", file=sys.stderr)


def open_monitor(bus):
    session = request(
        bus, "CreateSession", "(a{sv})", (), {"session_handle_token": V("s", "sharel_" + os.urandom(12).hex())}
    )["session_handle"]
    options = {"types": V("u", 1), "multiple": V("b", False)}
    persist = supports_restore(bus)
    if persist:
        options["persist_mode"] = V("u", 2)
        token = take_token()
        if token:
            options["restore_token"] = V("s", token)
    request(bus, "SelectSources", "(oa{sv})", (session,), options)
    result = request(bus, "Start", "(osa{sv})", (session, ""), {})
    streams = result["streams"]
    if len(streams) != 1:
        raise RuntimeError("Expected one monitor")
    if persist and result.get("restore_token"):
        save_token(result["restore_token"])
    reply, fds = bus.call_with_unix_fd_list_sync(
        SERVICE, ROOT, CAST, "OpenPipeWireRemote", V("(oa{sv})", (session, {})), None, 0, 5000, None, None
    )
    return fds.get(reply.unpack()[0]), streams[0][0]


def writer(caps, rect, fps, path):
    info = caps.get_structure(0)
    width, height = info.get_value("width"), info.get_value("height")
    x, y, w, h = rect
    if not (0 <= x < x + w <= width and 0 <= y < y + h <= height and 1 <= fps <= 120):
        raise ValueError("Invalid capture geometry")
    pipeline = Gst.parse_launch(
        "appsrc name=input is-live=true format=time do-timestamp=true block=true ! "
        f"videocrop left={x} top={y} right={width - x - w} bottom={height - y - h} ! "
        f"videorate ! video/x-raw,framerate={fps}/1 ! videoconvert ! video/x-raw,format=I420 ! "
        "vp8enc deadline=1 cpu-used=8 threads=3 target-bitrate=0 ! webmmux ! filesink name=output"
    )
    pipeline.get_by_name("output").set_property("location", path)
    src = pipeline.get_by_name("input")
    src.set_property("caps", caps)
    if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        pipeline.set_state(Gst.State.NULL)
        raise RuntimeError("Cannot start encoder")
    return pipeline, src


def serve(source, preview, video):
    pipeline = Gst.parse_launch(
        source + " ! videoconvert ! video/x-raw,format=BGRx ! appsink name=frames sync=false max-buffers=1 drop=true"
    )
    sink = pipeline.get_by_name("frames")
    encoder = None
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    try:
        pipeline.set_state(Gst.State.PLAYING)
        sample = sink.emit("try-pull-sample", 8 * Gst.SECOND)
        if not sample:
            raise RuntimeError("No preview frame")
        caps = sample.get_caps()
        s = caps.get_structure(0)
        w, h = s.get_value("width"), s.get_value("height")
        buf = sample.get_buffer()
        pixels = buf.extract_dup(0, buf.get_size())
        if len(pixels) != w * h * 4:
            raise RuntimeError("Unexpected pixel stride")
        # A top-down 32-bit BMP stores the BGRx frame verbatim. Only the
        # private preview uses this format, never the user's exported file.
        with open(preview, "xb") as output:
            output.write(struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54))
            output.write(struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, len(pixels), 0, 0, 0, 0))
            output.write(pixels)
        del pixels, buf, sample
        if not video:
            return
        print("preview", flush=True)
        deadline = time.monotonic() + 120
        while not select.select([sys.stdin], [], [], 0.25)[0]:
            if sink.get_property("eos") or time.monotonic() > deadline:
                return
        command = sys.stdin.readline()
        if not command:
            return
        x, y, width, height, fps = map(int, command.split())
        # Discard the pending frame showing the selection overlay.
        sink.emit("try-pull-sample", 0)
        encoder, src = writer(caps, (x, y, width, height), fps, video)
        signal.signal(signal.SIGTERM, stop)
        started = False
        last = time.monotonic()
        while not stopping and not select.select([sys.stdin], [], [], 0)[0]:
            sample = sink.emit("try-pull-sample", Gst.SECOND // 5)
            if not sample:
                if sink.get_property("eos") or time.monotonic() - last > 5:
                    break
                continue
            if not sample.get_caps().is_equal(caps):
                break
            last = time.monotonic()
            frame = sample.get_buffer().copy_deep()
            frame.pts = frame.dts = Gst.CLOCK_TIME_NONE
            if src.emit("push-buffer", frame) != Gst.FlowReturn.OK:
                break
            if not started:
                print("recording", flush=True)
                started = True
        src.emit("end-of-stream")
        msg = encoder.get_bus().timed_pop_filtered(4 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
        if not started or not msg or msg.type != Gst.MessageType.EOS:
            raise RuntimeError("Recording was interrupted")
    finally:
        pipeline.set_state(Gst.State.NULL)
        if encoder:
            encoder.set_state(Gst.State.NULL)


def capture_paths(args):
    if args != ["--prepare"]:
        return args
    import json

    # No portal connection, token access or capture until Qt confirms the request.
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    paths = json.loads(line)
    if not isinstance(paths, list) or len(paths) not in (1, 2) or not all(isinstance(p, str) and p for p in paths):
        raise ValueError("Invalid capture paths")
    return paths


if __name__ == "__main__":
    os.umask(0o077)
    Gst.init(None)
    # Only signal missing dependencies before contacting the portal.
    # A denied request must never cause a second capture attempt.
    plugins = "pipewiresrc videoconvert appsink appsrc videocrop videorate vp8enc webmmux filesink"
    if not all(Gst.ElementFactory.find(name) for name in plugins.split()):
        sys.exit(os.EX_CONFIG)
    try:
        Gst.parse_launch("pipewiresrc always-copy=true keepalive-time=150")
    except GLib.Error:
        sys.exit(os.EX_CONFIG)
    if sys.argv[1] == "--check":
        sys.exit(0)
    sys.argv[1:] = capture_paths(sys.argv[1:])
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    fd, node = open_monitor(bus)
    serve(
        f"pipewiresrc fd={fd} path={node} always-copy=true keepalive-time=150",
        sys.argv[1],
        sys.argv[2] if len(sys.argv) > 2 else None,
    )
