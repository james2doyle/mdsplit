"""Red-first real D-Bus tests for revision-safe Agent1 editing."""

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
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()
resource = Gio.Resource.load(RESOURCE)
resource._register()
os.environ.setdefault(
    "MD_SPLIT_STATE_DIR",
    os.path.join(tempfile.gettempdir(), f"md-split-agent-edit-{os.getpid()}"),
)

from src import APP_ID
from src.main import MdSplitApplication

AGENT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_IFACE = "io.github.james2doyle.MdSplit.Agent1"
app = MdSplitApplication("test")
app_connection = None
errors: list[BaseException] = []


def call(method, parameters=None):
    assert app_connection is not None
    return app_connection.call_sync(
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


def doc(window_id):
    return call("GetDocument", GLib.Variant("(s)", (window_id,)))


def run_checks():
    assert app_connection is not None
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id

    def setup():
        window.set_text("hello world")
        window.set_view_mode("source", persist=False)

    setup_done = threading.Event()

    def run_setup():
        try:
            setup()
        finally:
            setup_done.set()

    GLib.idle_add(run_setup)
    try:
        assert setup_done.wait(timeout=5)
        current = doc(window_id)
        revision = current["revision"]

        replaced = call(
            "ReplaceRange",
            GLib.Variant("(suusu)", (window_id, 6, 11, "MD Split", revision)),
        )
        assert replaced["changed"] is True
        current = doc(window_id)
        assert current["text"] == "hello MD Split"
        assert current["revision"] > revision

        stale = None
        try:
            call("SetText", GLib.Variant("(ssu)", (window_id, "stale", revision)))
        except GLib.Error as error:
            stale = error.message
        assert stale is not None and "Conflict" in stale

        revision = current["revision"]
        set_result = call(
            "SetText",
            GLib.Variant("(ssu)", (window_id, "format me\n", revision)),
        )
        assert set_result["changed"] is True
        current = doc(window_id)
        assert current["text"] == "format me\n"

        revision = current["revision"]
        applied = call(
            "ApplyEdit",
            GLib.Variant(
                "(sa{sv}u)",
                (
                    window_id,
                    {
                        "kind": GLib.Variant("s", "format_inline"),
                        "start": GLib.Variant("u", 0),
                        "end": GLib.Variant("u", 6),
                        "marker_open": GLib.Variant("s", "**"),
                        "marker_close": GLib.Variant("s", "**"),
                    },
                    revision,
                ),
            ),
        )
        assert applied["changed"] is True
        assert doc(window_id)["text"].startswith("**format**")

        undone = call("Undo", GLib.Variant("(s)", (window_id,)))
        assert undone["changed"] is True
        redone = call("Redo", GLib.Variant("(s)", (window_id,)))
        assert redone["changed"] is True

        window_id = window.agent_window_id
        # Use current text without relying on focus.
        current = doc(window_id)
        preview = call(
            "FormatPreview",
            GLib.Variant("(ss)", (window_id, "document")),
        )
        assert "formatted" in preview
        assert "changed_lines" in preview
        assert "diff" in preview

        revision = current["revision"]
        formatted = call(
            "FormatApply",
            GLib.Variant("(ssu)", (window_id, "document", revision)),
        )
        assert formatted["changed"] is True or formatted["changed_lines"] >= 0

        read_only = app._agent_dbus
        assert read_only is not None
        old_read_only = read_only._read_only
        read_only._read_only = True
        try:
            blocked = None
            try:
                revision = doc(window_id)["revision"]
                call("SetText", GLib.Variant("(ssu)", (window_id, "blocked", revision)))
            except GLib.Error as error:
                blocked = error.message
            assert blocked is not None and "ReadOnly" in blocked
        finally:
            read_only._read_only = old_read_only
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
print("ok: Agent1 revision-safe editing", flush=True)
