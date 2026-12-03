"""Two-process real-bus Agent1 test: separate gdbus client process."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCE = os.environ.get("APP_RESOURCE")

if not RESOURCE or not os.path.exists(RESOURCE):
    print("SKIP: APP_RESOURCE is not set")
    sys.exit(77)

if shutil.which("gdbus") is None:
    print("SKIP: gdbus not available")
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
    os.path.join(tempfile.gettempdir(), f"md-split-agent-2p-{os.getpid()}"),
)

from src import APP_ID
from src.agent_dbus import AGENT_INTERFACE_NAME
from src.main import MdSplitApplication

AGENT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_IFACE = AGENT_INTERFACE_NAME
app = MdSplitApplication("test")
errors: list[BaseException] = []


def gdbus_call(method, *args):
    """Invoke Agent1 from a separate `gdbus` client process on the real bus."""
    cmd = [
        "gdbus", "call", "--session",
        "--dest", APP_ID,
        "--object-path", AGENT_PATH,
        "--method", f"{AGENT_IFACE}.{method}",
        *args,
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return completed


def run_checks():
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id

    def setup():
        app.settings.set_boolean("format-on-save", False)
        app.settings.set_boolean("backup-files", False)
        window.document.load("original", None)
        window.set_view_mode("source", persist=False)

    done = threading.Event()

    def run_setup():
        try:
            setup()
        finally:
            done.set()

    GLib.idle_add(run_setup)
    try:
        assert done.wait(timeout=5)

        # main-loop dispatch + read-only methods from a second process
        status = gdbus_call("GetStatus")
        assert status.returncode == 0, status.stderr
        assert AGENT_IFACE in status.stdout
        assert window_id in status.stdout

        windows = gdbus_call("ListWindows")
        assert windows.returncode == 0, windows.stderr

        doc = gdbus_call("GetDocument", window_id)
        assert doc.returncode == 0, doc.stderr
        # revision token from GVariant output
        assert "revision" in doc.stdout

        # mutation from second process on the GTK main loop, revision-checked
        revision = window.document.revision
        set_text = gdbus_call("SetText", window_id, "two-process", str(revision))
        assert set_text.returncode == 0, set_text.stderr
        assert window.get_text() == "two-process"

        # stale revision conflict from second process
        stale = gdbus_call("SetText", window_id, "nope", str(revision))
        assert stale.returncode != 0
        assert "Conflict" in stale.stderr or "Conflict" in stale.stdout
        assert window.get_text() == "two-process"

        # no hidden dialogs: SetViewMode from second process, no focus needed
        mode = gdbus_call("SetViewMode", window_id, "preview")
        assert mode.returncode == 0, mode.stderr
        assert window.view_mode == "preview"
    except BaseException as error:  # noqa: BLE001
        errors.append(error)
    finally:
        app.quit()


def start():
    threading.Thread(target=run_checks, daemon=True).start()


app.settings.set_boolean("restore-session", False)
app.settings.set_boolean("load-demo-on-startup", False)
app.hold()
GLib.idle_add(start)
app.run([])
if errors:
    raise errors[0]
print("ok: Agent1 two-process real-bus", flush=True)
