"""Red-first gap tests: WRONG_ETAG, expected_etag, format-on-save, overwrite,
structured errors, atomic replace, and emitted Agent1 signals."""

import os
import sys
import tempfile
import threading
from pathlib import Path

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCE = os.environ.get("APP_RESOURCE")

if not RESOURCE or not os.path.exists(RESOURCE):
    print("SKIP: APP_RESOURCE is not set")
    sys.exit(77)

sys.path.insert(0, SOURCE_ROOT)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("GtkSource", "5")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, GtkSource

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()
resource = Gio.Resource.load(RESOURCE)
resource._register()
os.environ.setdefault(
    "MD_SPLIT_STATE_DIR",
    os.path.join(tempfile.gettempdir(), f"md-split-agent-gaps-{os.getpid()}"),
)

from src import APP_ID
from src.agent_dbus import AGENT_INTERFACE_NAME
from src.main import MdSplitApplication

AGENT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_IFACE = AGENT_INTERFACE_NAME
ORG_DBUS_FAILED = "org.freedesktop.DBus.Error.Failed"
CONFLICT = f"{AGENT_IFACE}.Error.Conflict"

app = MdSplitApplication("test")
app_connection = None
errors: list[BaseException] = []


def call(method, parameters=None):
    assert app_connection is not None
    return app_connection.call_sync(
        APP_ID, AGENT_PATH, AGENT_IFACE, method, parameters,
        None, Gio.DBusCallFlags.NONE, -1, None,
    )[0]


def call_error(method, parameters):
    try:
        call(method, parameters)
    except GLib.Error as error:
        return error.message
    return None


def revision(window_id):
    return call("GetDocument", GLib.Variant("(s)", (window_id,)))["revision"]


def run_checks():
    assert app_connection is not None
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id
    tmp = Path(tempfile.mkdtemp(prefix="md-split-agent-gaps-", dir="/tmp/opencode"))
    source = tmp / "note.md"
    source.write_text("original", encoding="utf-8")
    file = Gio.File.new_for_path(str(source))

    def base_setup():
        app.settings.set_boolean("format-on-save", False)
        app.settings.set_boolean("backup-files", False)
        window.document.load("original", file)
        window.set_view_mode("source", persist=False)

    done = threading.Event()

    def run_base_setup():
        try:
            base_setup()
        finally:
            done.set()

    GLib.idle_add(run_base_setup)
    try:
        assert done.wait(timeout=5)

        # ---- WRONG_ETAG -> Conflict, no silent overwrite ----------------
        def setup_stale_etag():
            window.document.load("original", file, etag="definitely-stale-etag")
            window.set_text("# Saved\n\nBody")

        d2 = threading.Event()
        GLib.idle_add(lambda: (setup_stale_etag(), d2.set(), False)[2])
        assert d2.wait(timeout=5)
        rev = revision(window_id)
        message = call_error("Save", GLib.Variant("(sus)", (window_id, rev, "")))
        assert message is not None and CONFLICT in message, message
        assert source.read_text(encoding="utf-8") == "original"
        assert not list(tmp.glob("*.tmp")) and not list(tmp.glob("*~"))

        # ---- Save expected_etag mismatch -> Conflict -------------------
        def reset():
            window.document.load("original", file)
            window.set_text("# Saved\n\nBody")

        d3 = threading.Event()
        GLib.idle_add(lambda: (reset(), d3.set(), False)[2])
        assert d3.wait(timeout=5)
        rev = revision(window_id)
        message = call_error(
            "Save", GLib.Variant("(sus)", (window_id, rev, "not-the-current-etag"))
        )
        assert message is not None and CONFLICT in message, message
        assert source.read_text(encoding="utf-8") == "original"

        # ---- format-on-save applies to agent Save ----------------------
        def reset_format():
            app.settings.set_boolean("format-on-save", True)
            window.document.load("", file)
            window.set_text("# Title\n\n\n\nbody\n")

        d4 = threading.Event()
        GLib.idle_add(lambda: (reset_format(), d4.set(), False)[2])
        assert d4.wait(timeout=5)
        rev = revision(window_id)
        result = call("Save", GLib.Variant("(sus)", (window_id, rev, "")))
        assert result["saved"] is True
        assert result["format_on_save"] is True and result["formatted_on_save"] is True
        assert result["saved_text"] == "# Title\n\nbody\n", result["saved_text"]
        assert source.read_text(encoding="utf-8") == "# Title\n\nbody\n"
        # atomic: no temp artifacts left behind
        assert not list(tmp.glob("*.tmp")) and not list(tmp.glob("*~")) and not list(tmp.glob(".*.tmp"))
        app.settings.set_boolean("format-on-save", False)

        # ---- SaveAs overwrite=true replaces existing output ------------
        out = tmp / "saved-as.md"
        rev = revision(window_id)
        first = call("SaveAs", GLib.Variant("(ssbu)", (window_id, out.as_uri(), False, rev)))
        assert first["saved"] is True
        rev = revision(window_id)
        second = call("SaveAs", GLib.Variant("(ssbu)", (window_id, out.as_uri(), True, rev)))
        assert second["saved"] is True
        assert out.exists()

        # ---- ExportHtml overwrite=true replaces existing output --------
        html_out = tmp / "note.html"
        html_out.write_text("stale", encoding="utf-8")
        e1 = call("ExportHtml", GLib.Variant("(ssb)", (window_id, html_out.as_uri(), True)))
        assert e1["exported"] is True
        assert html_out.read_text(encoding="utf-8").startswith("<!doctype html>")

        # ---- ExportPdf overwrite=true replaces existing output ---------
        pdf_out = tmp / "note.pdf"
        pdf_out.write_bytes(b"stale")
        p1 = call("ExportPdf", GLib.Variant("(ssb)", (window_id, pdf_out.as_uri(), True)))
        assert p1["exported"] is True
        assert pdf_out.stat().st_size > 0

        # ---- structured org.freedesktop.DBus.Error.Failed --------------
        dir_target = tmp / "out.md"
        dir_target.mkdir()
        rev = revision(window_id)
        message = call_error(
            "SaveAs", GLib.Variant("(ssbu)", (window_id, dir_target.as_uri(), True, rev))
        )
        assert message is not None and ORG_DBUS_FAILED in message, message

        # ---- non-local output -> PathDenied ----------------------------
        message = call_error(
            "ExportHtml", GLib.Variant("(ssb)", (window_id, "https://example.com/x.html", True))
        )
        assert message is not None and "PathDenied" in message, message

        # ---- a save dropped by a document change answers, never hangs ----
        def capture_write_file(file, callback, on_failed=None, on_abandoned=None):
            assert on_abandoned is not None
            on_abandoned("the document changed", None)

        original_write_file = window._write_file
        window._write_file = capture_write_file
        try:
            rev = revision(window_id)
            message = call_error("Save", GLib.Variant("(sus)", (window_id, rev, "")))
        finally:
            window._write_file = original_write_file
        assert message is not None and CONFLICT in message, message
        assert "abandoned" in message, message

        # ---- SetViewMode stays in the window, setting untouched ---------
        setting_before = app.settings.get_string("view-mode")
        mode_result = call("SetViewMode", GLib.Variant("(ss)", (window_id, "preview")))
        assert mode_result["view_mode"] == "preview"
        assert app.settings.get_string("view-mode") == setting_before
        # an explicit mode wins and is not flipped back by later agent calls
        source_result = call("SetViewMode", GLib.Variant("(ss)", (window_id, "source")))
        assert source_result["view_mode"] == "source"
        call("GetDocument", GLib.Variant("(s)", (window_id,)))
        assert window.view_mode == "source"
        window.set_view_mode("source", persist=False)

        # ---- a failing read-only method reports Failed -------------------
        import src.agent_dbus as agent_dbus_module

        original_render_html = agent_dbus_module.render_html

        def raise_glib_error(*_args, **_kwargs):
            raise GLib.Error.new_literal(
                Gio.dbus_error_quark(), "boom", Gio.DBusError.FAILED
            )

        def raise_runtime_error(*_args, **_kwargs):
            raise RuntimeError("boom")

        for raiser, label in (
            (raise_glib_error, "glib"),
            (raise_runtime_error, "runtime"),
        ):
            agent_dbus_module.render_html = raiser
            try:
                message = call_error(
                    "GetRendered", GLib.Variant("(ss)", (window_id, "html"))
                )
            finally:
                agent_dbus_module.render_html = original_render_html
            assert message is not None, label
            assert ORG_DBUS_FAILED in message, (label, message)
            assert "NotSupported" not in message, (label, message)
            assert "NotImplemented" not in message, (label, message)

        # ---- emitted Agent1 signals ------------------------------------
        seen: dict[str, dict] = {}
        got = threading.Event()

        def on_signal(_conn, _sender, _path, _iface, name, params):
            seen[name] = params.unpack()[0]
            if {"SaveFinished", "OperationFinished", "DocumentChanged"} <= set(seen):
                got.set()

        sub_id = app_connection.signal_subscribe(
            None, AGENT_IFACE, None, AGENT_PATH, None,
            Gio.DBusSignalFlags.NONE, on_signal,
        )
        try:
            rev = revision(window_id)
            call("SetText", GLib.Variant("(ssu)", (window_id, "# Signal\n", revision(window_id))))
            rev = revision(window_id)
            call("Save", GLib.Variant("(sus)", (window_id, rev, "")))
            assert got.wait(timeout=10), seen.keys()
            assert "SaveFinished" in seen
            assert "OperationFinished" in seen
            assert "DocumentChanged" in seen
            assert seen["SaveFinished"]["saved"] is True
            assert seen["SaveFinished"]["kind"] in {"Save", "SaveAs"}
        finally:
            app_connection.signal_unsubscribe(sub_id)
    except BaseException as error:  # noqa: BLE001 - propagate from app thread
        errors.append(error)
    finally:
        app.quit()


def start():
    global app_connection
    app_connection = app.get_dbus_connection()
    threading.Thread(target=run_checks, daemon=True).start()


app.settings.set_boolean("restore-session", False)
app.settings.set_boolean("load-demo-on-startup", False)
app.hold()
GLib.idle_add(start)
app.run([])
if errors:
    raise errors[0]
print("ok: Agent1 persistence gap coverage", flush=True)
