"""Real D-Bus tests for read-only Agent1 APIs."""

import os
import sys
import tempfile
import threading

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
    os.path.join(tempfile.gettempdir(), f"md-split-agent-dbus-{os.getpid()}"),
)

from src import APP_ID
from src.main import MdSplitApplication

AGENT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_IFACE = "io.github.james2doyle.MdSplit.Agent1"
app = MdSplitApplication("test")
app_connection = None


def call(connection, method, parameters=None):
    return connection.call_sync(
        APP_ID,
        AGENT_PATH,
        AGENT_IFACE,
        method,
        parameters,
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )[0]


def run_assertions():
    assert app_connection is not None
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id
    assert isinstance(window_id, str) and window_id

    def setup_window():
        window.set_text("# Title\n\nHello **world**")
        window.set_view_mode("both", persist=False)
        selection = window._buffer.get_iter_at_offset(9)
        selection_end = window._buffer.get_iter_at_offset(14)
        window._buffer.select_range(selection, selection_end)

    setup_done = threading.Event()

    def run_setup_window():
        try:
            setup_window()
        finally:
            setup_done.set()

    GLib.idle_add(run_setup_window)
    try:
        assert setup_done.wait(timeout=5)
        status = call(app_connection, "GetStatus")
        assert status["application_id"] == APP_ID
        assert status["agent_interface"] == AGENT_IFACE
        assert status["window_count"] == len(app.get_windows())
        assert status["read_only"] is False

        windows = call(app_connection, "ListWindows")
        assert len(windows) == len(app.get_windows())
        assert any(entry["window_id"] == window_id for entry in windows)

        doc = call(app_connection, "GetDocument", GLib.Variant("(s)", (window_id,)))
        assert doc["window_id"] == window_id
        assert doc["text"] == "# Title\n\nHello **world**"
        assert doc["saved_text"] == ""
        assert doc["dirty"] is True
        # the first window-scoped agent call switches the window to preview-only
        assert doc["view_mode"] == "preview"
        assert not window.editor_pane.get_visible()
        assert window.preview_container.get_visible()
        assert app.settings.get_string("view-mode") == "both"
        assert doc["word_count"] == 3
        assert doc["character_count"] == len("# Title\n\nHello **world**")

        sel = call(app_connection, "GetSelection", GLib.Variant("(s)", (window_id,)))
        assert sel["has_selection"] is True
        assert sel["selected_text"] == "world"
        assert sel["selection_start"] == 9
        assert sel["selection_end"] == 14
        assert sel["cursor"] == 14

        rendered = call(
            app_connection,
            "GetRendered",
            GLib.Variant("(ss)", (window_id, "html")),
        )
        assert rendered["format"] == "html"
        assert rendered["rendered"].startswith("<!doctype html>")
        assert "<h1" in rendered["rendered"]
        assert rendered["render_status"] in {"content", "empty", "oversized", "paused"}

        unknown = None
        try:
            call(app_connection, "GetDocument", GLib.Variant("(s)", ("no-such-window",)))
        except GLib.Error as error:
            unknown = error.message
        assert unknown is not None
    finally:
        app.quit()


def start_assertions():
    global app_connection
    app_connection = app.get_dbus_connection()
    threading.Thread(target=run_assertions, daemon=True).start()


app.settings.set_boolean("restore-session", False)
app.settings.set_boolean("load-demo-on-startup", False)
app.hold()
GLib.idle_add(start_assertions)
app.run([])
print("ok: Agent1 read-only D-Bus", flush=True)
