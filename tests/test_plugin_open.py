"""Plugin1 OpenEditor creates/presents a window in service mode."""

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
    os.path.join(tempfile.gettempdir(), f"md-split-plugin-open-{os.getpid()}"),
)

from src import APP_ID
from src.main import MdSplitApplication
from src.plugin_dbus import PLUGIN_INTERFACE_NAME, PLUGIN_OBJECT_PATH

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


def run_checks():
    try:
        assert app.get_windows() == []
        created = call("OpenEditor", GLib.Variant("(s)", ("",)))
        assert created["created"] is True
        assert created["window_id"]
        assert created["document_id"]
        assert created["view_mode"] in {"both", "source", "preview"}
        assert len(app.get_windows()) == 1

        again = call("OpenEditor", GLib.Variant("(s)", ("",)))
        assert again["created"] is False
        assert again["window_id"] == created["window_id"]

        by_id = call(
            "OpenEditor", GLib.Variant("(s)", (created["window_id"],))
        )
        assert by_id["window_id"] == created["window_id"]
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
app.run(["md_split", "--gapplication-service"])
if errors:
    raise errors[0]
print("ok: Plugin1 OpenEditor", flush=True)
os._exit(0)