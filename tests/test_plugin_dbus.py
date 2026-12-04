"""Real D-Bus tests for the narrow Plugin1 context-menu surface."""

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
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()
resource = Gio.Resource.load(RESOURCE)
resource._register()
os.environ.setdefault(
    "MD_SPLIT_STATE_DIR",
    os.path.join(tempfile.gettempdir(), f"md-split-plugin-dbus-{os.getpid()}"),
)

from src import APP_ID
from src.main import MdSplitApplication
from src.plugin_dbus import (
    PLUGIN_INTERFACE_NAME,
    PLUGIN_OBJECT_PATH,
)

app = MdSplitApplication("test")
app_connection = None
errors: list[BaseException] = []


def call(method, parameters=None):
    assert app_connection is not None
    return app_connection.call_sync(
        APP_ID,
        PLUGIN_OBJECT_PATH,
        PLUGIN_INTERFACE_NAME,
        method,
        parameters,
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )[0]


def on_main(callback):
    done = threading.Event()
    result = []

    def run():
        result.append(callback())
        done.set()
        return False

    GLib.idle_add(run)
    assert done.wait(timeout=5)
    return result[0]


def run_checks():
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id

    def setup():
        window.set_text("hello world")
        window.set_view_mode("source", persist=False)
        start = window._buffer.get_iter_at_offset(6)
        end = window._buffer.get_iter_at_offset(11)
        window._buffer.select_range(start, end)

    done = threading.Event()

    def run_setup():
        try:
            setup()
        finally:
            done.set()

    GLib.idle_add(run_setup)
    try:
        assert done.wait(timeout=5)
        editor = call("OpenEditor", GLib.Variant("(s)", ("",)))
        assert editor["window_id"] == window_id
        assert editor["created"] is False
        assert editor["view_mode"] == "source"
        assert window.view_mode == "source"

        begun = call(
            "BeginInvocation",
            GLib.Variant("(sss)", (window_id, "selection", "replace-selection")),
        )
        invocation_id = begun["invocation_id"]
        assert begun["target_text"] == "world"
        assert begun["target_start"] == 6
        assert begun["target_end"] == 11
        assert begun["revision"] == window.document.revision
        assert window.view_mode == "source"

        context = call("GetContext", GLib.Variant("(s)", (invocation_id,)))
        assert context["selected_text"] == "world"
        assert context["text"] == "hello world"
        assert context["plugin_id"] == "external"

        result = call(
            "ApplyResult",
            GLib.Variant(
                "(sus)",
                (invocation_id, begun["revision"], "MD Split"),
            ),
        )
        assert result["changed"] is True
        assert result["applied"] is True
        assert on_main(window.get_text) == "hello MD Split"
        assert window.view_mode == "source"
        on_main(window._buffer.undo)
        assert on_main(window.get_text) == "hello world"
        on_main(window._buffer.redo)
        assert on_main(window.get_text) == "hello MD Split"

        # A consumed invocation is one-shot.
        consumed = None
        try:
            call("GetContext", GLib.Variant("(s)", (invocation_id,)))
        except GLib.Error as error:
            consumed = error.message
        assert consumed is not None and "UnknownInvocation" in consumed

        # Stale revisions are rejected without changing text.
        stale = call(
            "BeginInvocation",
            GLib.Variant("(sss)", (window_id, "selection", "replace-selection")),
        )
        stale_id = stale["invocation_id"]
        before = on_main(window.get_text)
        conflict = None
        try:
            call(
                "ApplyResult",
                GLib.Variant("(sus)", (stale_id, stale["revision"] - 1, "nope")),
            )
        except GLib.Error as error:
            conflict = error.message
        assert conflict is not None and "Conflict" in conflict
        assert on_main(window.get_text) == before
        assert window.view_mode == "source"

        # Document input can append a result without changing the view mode.
        document = call(
            "BeginInvocation",
            GLib.Variant(
                "(sss)",
                (window_id, "document", "insert-after-selection"),
            ),
        )
        assert document["target_text"] == "hello MD Split"
        appended = call(
            "ApplyResult",
            GLib.Variant(
                "(sus)",
                (document["invocation_id"], document["revision"], "\n\nSummary"),
            ),
        )
        assert appended["changed"] is True
        assert on_main(window.get_text) == "hello MD Split\n\nSummary"
        assert window.view_mode == "source"

        # new-instance output is for scripts that open the result themselves.
        external = call(
            "BeginInvocation",
            GLib.Variant(
                "(sss)", (window_id, "selection", "new-instance")
            ),
        )
        assert external["output"] == "new-instance"
        before_external = on_main(window.get_text)
        rejected = None
        try:
            call(
                "ApplyResult",
                GLib.Variant(
                    "(sus)",
                    (
                        external["invocation_id"],
                        external["revision"],
                        "should not apply",
                    ),
                ),
            )
        except GLib.Error as error:
            rejected = error.message
        assert rejected is not None and "InvalidArgs" in rejected
        assert on_main(window.get_text) == before_external

        # Read-only mode rejects plugin mutations too.
        read_only = call(
            "BeginInvocation",
            GLib.Variant("(sss)", (window_id, "selection", "replace-selection")),
        )
        agent = app._agent_dbus
        assert agent is not None
        old_read_only = agent._read_only
        agent._read_only = True
        try:
            blocked = None
            try:
                call(
                    "ApplyResult",
                    GLib.Variant(
                        "(sus)",
                        (
                            read_only["invocation_id"],
                            read_only["revision"],
                            "blocked",
                        ),
                    ),
                )
            except GLib.Error as error:
                blocked = error.message
            assert blocked is not None and "ReadOnly" in blocked
        finally:
            agent._read_only = old_read_only

        # Unknown window ids are structured errors.
        missing = None
        try:
            call("OpenEditor", GLib.Variant("(s)", ("no-such-window",)))
        except GLib.Error as error:
            missing = error.message
        assert missing is not None and "UnknownObject" in missing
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
print("ok: Plugin1 D-Bus", flush=True)
os._exit(0)