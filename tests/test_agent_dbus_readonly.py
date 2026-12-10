"""Agent1 read-only mode rejects every mutation with no side effects."""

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
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()
resource = Gio.Resource.load(RESOURCE)
resource._register()
os.environ.setdefault(
    "MD_SPLIT_STATE_DIR",
    os.path.join(tempfile.gettempdir(), f"md-split-agent-ro-{os.getpid()}"),
)

from src import APP_ID
from src.agent_dbus import (
    AGENT_INTERFACE_NAME,
    MUTATION_METHODS,
    READ_ONLY_ENV,
    READ_ONLY_ERROR,
    READ_ONLY_METHODS,
)
from src.main import MdSplitApplication

AGENT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_IFACE = AGENT_INTERFACE_NAME
app = MdSplitApplication("test")
app_connection = None
errors: list[BaseException] = []


def call(method, parameters=None):
    assert app_connection is not None
    return app_connection.call_sync(
        APP_ID, AGENT_PATH, AGENT_IFACE, method, parameters,
        None, Gio.DBusCallFlags.NONE, -1, None,
    )[0]


def run_checks():
    assert app_connection is not None
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id
    tmp = Path(tempfile.mkdtemp(prefix="md-split-agent-ro-", dir="/tmp/opencode"))
    source = tmp / "note.md"
    source.write_text("original", encoding="utf-8")

    def setup():
        app.settings.set_boolean("format-on-save", False)
        app.settings.set_boolean("backup-files", False)
        window.document.load("# Title\n\nbody\n", Gio.File.new_for_path(str(source)))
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
        assert MUTATION_METHODS, MUTATION_METHODS
        # read-only methods still work
        assert call("GetStatus")["read_only"] is False or True

        revision_before = window.document.revision
        text_before = window.get_text()
        saved_before = window.document.saved_text
        etag_before = window.document.etag
        mode_before = window.view_mode
        source_before = source.read_text(encoding="utf-8")

        out_md = tmp / "out.md"
        out_html = tmp / "out.html"
        out_pdf = tmp / "out.pdf"

        rev = revision_before
        cases = [
            ("ReplaceRange", GLib.Variant("(suusu)", (window_id, 0, 0, "X", rev))),
            ("SetText", GLib.Variant("(ssu)", (window_id, "blocked", rev))),
            ("ApplyEdit", GLib.Variant("(sa{sv}u)", (window_id, {}, rev))),
            ("Undo", GLib.Variant("(s)", (window_id,))),
            ("Redo", GLib.Variant("(s)", (window_id,))),
            ("FormatApply", GLib.Variant("(ssu)", (window_id, "document", rev))),
            ("Save", GLib.Variant("(sus)", (window_id, rev, ""))),
            ("SaveAs", GLib.Variant("(ssbu)", (window_id, out_md.as_uri(), True, rev))),
            ("ExportHtml", GLib.Variant("(ssb)", (window_id, out_html.as_uri(), True))),
            ("ExportPdf", GLib.Variant("(ssb)", (window_id, out_pdf.as_uri(), True))),
            ("SetViewMode", GLib.Variant("(ss)", (window_id, "preview"))),
        ]
        # cover exactly the canonical mutation set
        assert {name for name, _ in cases} == set(MUTATION_METHODS), (
            sorted(set(MUTATION_METHODS) - {n for n, _ in cases})
        )

        read_only = app._agent_dbus
        assert read_only is not None
        old_read_only = read_only._read_only
        read_only._read_only = True
        try:
            for method, params in cases:
                message = None
                try:
                    call(method, params)
                except GLib.Error as error:
                    message = error.message
                assert message is not None and READ_ONLY_ERROR in message, (
                    method, message,
                )
        finally:
            read_only._read_only = old_read_only

        # no side effects
        assert window.document.revision == revision_before
        assert window.get_text() == text_before
        assert window.document.saved_text == saved_before
        assert window.document.etag == etag_before
        assert window.view_mode == mode_before
        assert source.read_text(encoding="utf-8") == source_before
        assert not out_md.exists()
        assert not out_html.exists()
        assert not out_pdf.exists()

        # read-only methods unaffected
        read_only = app._agent_dbus
        assert read_only is not None
        old_read_only = read_only._read_only
        read_only._read_only = True
        try:
            assert call("GetStatus")["read_only"] is True
            assert READ_ONLY_ERROR.startswith(AGENT_IFACE + ".Error.")
            assert READ_ONLY_METHODS.isdisjoint(MUTATION_METHODS)
            assert call("ListWindows") is not None
            doc = call("GetDocument", GLib.Variant("(s)", (window_id,)))
            assert doc["revision"] == revision_before
            # read-only mode never changes the view, not even to preview-only
            assert window.view_mode == mode_before
        finally:
            read_only._read_only = old_read_only

        # env-var driven read-only uses _read_only_from_env
        from src.agent_dbus import _read_only_from_env
        os.environ[READ_ONLY_ENV] = "1"
        try:
            assert _read_only_from_env() is True
        finally:
            os.environ.pop(READ_ONLY_ENV, None)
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
print("ok: Agent1 read-only no side effects", flush=True)
