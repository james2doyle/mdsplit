"""Agent1 RenderFinished + ExternalChange signal emission."""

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
    os.path.join(tempfile.gettempdir(), f"md-split-agent-sig-{os.getpid()}"),
)

from src import APP_ID
from src.agent_dbus import AGENT_INTERFACE_NAME
from src.main import MdSplitApplication

AGENT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_IFACE = AGENT_INTERFACE_NAME
app = MdSplitApplication("test")
app_connection = None
errors: list[BaseException] = []


def run_checks():
    assert app_connection is not None
    window = app.props.active_window
    assert window is not None
    tmp = Path(tempfile.mkdtemp(prefix="md-split-agent-sig-", dir="/tmp/opencode"))
    source = tmp / "note.md"
    source.write_text("original", encoding="utf-8")
    file = Gio.File.new_for_path(str(source))

    def base_setup():
        app.settings.set_boolean("format-on-save", False)
        app.settings.set_boolean("backup-files", False)
        window.document.load("original", file, etag="orig-etag")
        window.set_view_mode("both", persist=False)

    done = threading.Event()
    GLib.idle_add(lambda: (base_setup(), done.set(), False)[2])
    try:
        assert done.wait(timeout=5)

        rendered = threading.Event()
        external = threading.Event()
        seen: dict[str, dict] = {}

        def on_signal(_conn, _sender, _path, _iface, name, params):
            payload = params.unpack()[0]
            seen[name] = payload
            if name == "RenderFinished":
                rendered.set()
            if name == "ExternalChange":
                external.set()

        sub_id = app_connection.signal_subscribe(
            None, AGENT_IFACE, None, AGENT_PATH, None,
            Gio.DBusSignalFlags.NONE, on_signal,
        )
        try:
            GLib.idle_add(lambda: (window.preview.set_markdown("# RenderFinished\n\nbody\n"), False)[1])
            assert rendered.wait(timeout=10), seen.keys()
            assert "RenderFinished" in seen
            assert seen["RenderFinished"]["render_status"] == "content", seen["RenderFinished"]
            assert seen["RenderFinished"]["window_id"] == window.agent_window_id

            def trigger_external():
                # don't show any dialog in the test; we only assert emission
                window._prompt_external_change = lambda *a, **k: None
                window._prompt_deleted_file = lambda *a, **k: None
                window._ignore_monitor_until = 0.0
                window._handle_file_change(file, "changed", "different-etag")
                return False

            GLib.idle_add(trigger_external)
            assert external.wait(timeout=10), seen.keys()
            assert "ExternalChange" in seen
            assert seen["ExternalChange"]["kind"] == "changed"
            assert seen["ExternalChange"]["action"] in {"prompt", "conflict"}
            assert seen["ExternalChange"]["etag"] == "different-etag"
            assert seen["ExternalChange"]["file_uri"] == file.get_uri()
        finally:
            app_connection.signal_unsubscribe(sub_id)
    except BaseException as error:  # noqa: BLE001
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
print("ok: Agent1 RenderFinished + ExternalChange", flush=True)
