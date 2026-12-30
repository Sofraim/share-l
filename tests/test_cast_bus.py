"""Exercise the real portal client on a private D-Bus without desktop access."""

import os
import shutil
import subprocess
import sys

import pytest


def serve():
    from share_l.cast_helper import Gio, GLib, V, SERVICE, ROOT, CAST

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    xml = f'<node><interface name="{CAST}">'
    for name, inputs in {
        "CreateSession": "",
        "SelectSources": "o",
        "Start": "os",
        "OpenPipeWireRemote": "o",
    }.items():
        output = "h" if name == "OpenPipeWireRemote" else "o"
        xml += f'<method name="{name}">'
        xml += "".join(f'<arg type="{t}" direction="in"/>' for t in inputs)
        xml += f'<arg type="a{{sv}}" direction="in"/><arg type="{output}" direction="out"/></method>'
    xml += "</interface></node>"
    attempts = iter([(0, "first"), (0, "second"), (1, None)])
    expected = iter([None, "first", "second"])

    def handle(conn, sender, path, interface, method, params, invocation):
        *args, options = params.unpack()
        result = {}
        status = 0
        if method == "CreateSession":
            result["session_handle"] = V("s", "/test/session")
        elif args[0] != "/test/session":
            status = 2
        elif method == "SelectSources":
            if (
                options["types"] != 1
                or options["multiple"]
                or options.get("persist_mode") != 2
                or options.get("restore_token") != next(expected)
            ):
                status = 2
        elif method == "Start":
            status, token = next(attempts)
            if token:
                result["restore_token"] = V("s", token)
            result["streams"] = V("a(ua{sv})", [(42, {})])
        else:
            fds = Gio.UnixFDList.new()
            with open(os.devnull, "rb") as f:
                idx = fds.append(f.fileno())
            invocation.return_value_with_unix_fd_list(V("(h)", (idx,)), fds)
            return
        dest = path + "/request/" + sender[1:].replace(".", "_") + "/" + options["handle_token"]
        invocation.return_value(V("(o)", (dest,)))
        conn.emit_signal(sender, dest, "org.freedesktop.portal.Request", "Response", V("(ua{sv})", (status, result)))

    xml = xml.replace("</interface>", '<property name="version" type="u" access="read"/></interface>')
    bus.register_object(ROOT, Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0], handle, lambda *_: V("u", 5), None)
    Gio.bus_own_name_on_connection(
        bus, SERVICE, Gio.BusNameOwnerFlags.NONE, lambda *args: print("ready", flush=True), None
    )
    GLib.MainLoop().run()


def check():
    from share_l.cast_helper import Gio, open_monitor, TOKEN

    with subprocess.Popen([sys.executable, __file__, "serve"], stdout=subprocess.PIPE, text=True) as server:
        try:
            assert server.stdout.readline().strip() == "ready"
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            for token in ("first", "second"):
                fd, node = open_monitor(bus)
                os.close(fd)
                assert node == 42
                assert TOKEN.read_text() == token
                assert TOKEN.stat().st_mode & 0o777 == 0o600
            with pytest.raises(RuntimeError, match="denied"):
                open_monitor(bus)
            assert not TOKEN.exists()
        finally:
            server.terminate()


def test_monitor_grant_and_denial(tmp_path):
    pytest.importorskip("gi")
    import gi

    try:
        gi.require_version("Gst", "1.0")
    except ValueError:
        pytest.skip("No GStreamer")
    if not shutil.which("dbus-run-session"):
        pytest.skip("No private D-Bus")
    subprocess.run(
        ["dbus-run-session", "--", sys.executable, __file__, "check"],
        env=dict(os.environ, PYTHONPATH=os.getcwd(), HOME=str(tmp_path)),
        timeout=12,
        check=True,
    )


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve()
    else:
        check()
