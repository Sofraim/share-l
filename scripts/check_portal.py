"""Run python3 -m scripts.check_portal with PyGObject and dbus-run-session installed.

Use a private test bus and generated image only. No active desktop is accessed.
"""

from pathlib import Path
import subprocess
import sys
import tempfile


def serve(uri):
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    xml = """<node><interface name="org.freedesktop.portal.Screenshot">
        <method name="Screenshot">
        <arg type="s" direction="in"/><arg type="a{sv}" direction="in"/>
        <arg type="o" direction="out"/></method></interface></node>"""
    replies = iter([(0, uri), (1, uri), (0, "https://example.invalid/file"), None])

    def handle(conn, sender, path, interface, method, params, invocation):
        _, options = params.unpack()
        assert options["interactive"] is True
        dest = path + "/request/" + sender[1:].replace(".", "_") + "/" + options["handle_token"]
        invocation.return_value(GLib.Variant("(o)", (dest,)))
        reply = next(replies)
        if reply:
            status, location = reply
            data = GLib.Variant("(ua{sv})", (status, {"uri": GLib.Variant("s", location)}))
            conn.emit_signal(sender, dest, "org.freedesktop.portal.Request", "Response", data)
        else:
            # The client should close the unanswered request.
            close_xml = (
                '<node><interface name="org.freedesktop.portal.Request"><method name="Close"/></interface></node>'
            )

            def close(*args):
                print("closed", flush=True)
                args[-1].return_value(None)

            bus.register_object(dest, Gio.DBusNodeInfo.new_for_xml(close_xml).interfaces[0], close, None, None)

    bus.register_object(
        "/org/freedesktop/portal/desktop", Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0], handle, None, None
    )
    Gio.bus_own_name_on_connection(
        bus,
        "org.freedesktop.portal.Desktop",
        Gio.BusNameOwnerFlags.NONE,
        lambda *args: print("ready", flush=True),
        None,
    )
    GLib.MainLoop().run()


def check():
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtGui import QImage
    from share_l import portal

    app = QCoreApplication([])
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / "portal test.png"
        dest = Path(folder) / "out.png"
        image = QImage(32, 32, QImage.Format.Format_RGB32)
        image.fill(0xFF33AA55)
        assert image.save(str(src))
        proc = subprocess.Popen(
            [sys.executable, "-m", "scripts.check_portal", "serve", src.as_uri()], stdout=subprocess.PIPE
        )
        try:
            assert proc.stdout.readline() == b"ready\n"
            assert portal.capture(dest)
            assert src.is_file() and QImage(str(dest)).pixelColor(5, 5).name() == "#33aa55"
            assert not portal.request_screenshot(1000)
            assert not portal.request_screenshot(1000)
            assert not portal.request_screenshot(250)
            app.processEvents()
            assert proc.stdout.readline() == b"closed\n"
        finally:
            proc.terminate()
            proc.wait(timeout=3)
    print("Portal: success, cancellation, URI filtering and timeout passed")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        subprocess.run(
            ["dbus-run-session", "--", sys.executable, "-m", "scripts.check_portal", "check"], check=True, timeout=15
        )
    elif sys.argv[1] == "check":
        check()
    elif sys.argv[1] == "serve":
        serve(sys.argv[2])
