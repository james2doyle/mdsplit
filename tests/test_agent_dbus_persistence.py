"""Red-first D-Bus tests for save/export completion and persistence."""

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
    os.path.join(tempfile.gettempdir(), f"md-split-agent-save-{os.getpid()}"),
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


def run_checks():
    assert app_connection is not None
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id
    tmp = Path(tempfile.mkdtemp(prefix="md-split-agent-dbus-save-", dir="/tmp/opencode"))
    source = tmp / "note.md"
    source.write_text("original", encoding="utf-8")
    saved_as = tmp / "saved-as.md"
    html_out = tmp / "note.html"
    pdf_out = tmp / "note.pdf"
    file = Gio.File.new_for_path(str(source))

    def setup():
        app.settings.set_boolean("format-on-save", False)
        app.settings.set_boolean("backup-files", False)
        window.document.load("original", file)
        window.set_text("# Saved\n\nBody")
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
        revision = window.document.revision
        result = call(
            "Save",
            GLib.Variant("(sus)", (window_id, revision, "")),
        )
        assert result["saved"] is True
        assert result["dirty"] is False
        assert result["revision"] >= revision
        assert result["saved_text"] == "# Saved\n\nBody"
        assert source.read_text(encoding="utf-8") == "# Saved\n\nBody"
        assert result["etag"]

        revision = window.document.revision
        save_as = call(
            "SaveAs",
            GLib.Variant(
                "(ssbu)",
                (window_id, saved_as.as_uri(), False, revision),
            ),
        )
        assert save_as["saved"] is True
        assert save_as["output_uri"] == saved_as.as_uri()
        assert saved_as.read_text(encoding="utf-8") == "# Saved\n\nBody"
        assert save_as["document_path"] == str(saved_as)

        no_overwrite = None
        try:
            call(
                "SaveAs",
                GLib.Variant(
                    "(ssbu)",
                    (window_id, saved_as.as_uri(), False, save_as["revision"]),
                ),
            )
        except GLib.Error as error:
            no_overwrite = error.message
        assert no_overwrite is not None and "PathDenied" in no_overwrite

        revision = window.document.revision
        html_result = call(
            "ExportHtml",
            GLib.Variant("(ssb)", (window_id, html_out.as_uri(), False)),
        )
        assert html_result["exported"] is True
        assert html_result["format"] == "html"
        assert html_out.read_text(encoding="utf-8").startswith("<!doctype html>")
        assert html_result["revision"] == revision

        pdf_result = call(
            "ExportPdf",
            GLib.Variant("(ssb)", (window_id, pdf_out.as_uri(), False)),
        )
        assert pdf_result["exported"] is True
        assert pdf_result["format"] == "pdf"
        assert pdf_out.exists() and pdf_out.stat().st_size > 0

        mode = call(
            "SetViewMode",
            GLib.Variant("(ss)", (window_id, "preview")),
        )
        assert mode["view_mode"] == "preview"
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
print("ok: Agent1 save/export completion", flush=True)
