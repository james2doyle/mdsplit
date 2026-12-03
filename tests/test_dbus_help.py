"""Tests for `md_split --dbus-help` printable canonical D-Bus agent API."""

import contextlib
import io
import os
import sys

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

from src.agent_dbus import (
    AGENT_INTERFACE_NAME,
    AGENT_OBJECT_PATH,
    APP_ID,
    MUTATION_METHODS,
    READ_ONLY_METHODS,
    READ_ONLY_ERROR,
    render_dbus_help,
)
from src.main import MdSplitApplication

APP_OBJECT_PATH = "/io/github/james2doyle/MdSplit"

# -- generated canonical output ----------------------------------------
text = render_dbus_help()

assert APP_ID in text
assert AGENT_INTERFACE_NAME in text
assert AGENT_OBJECT_PATH in text
assert APP_OBJECT_PATH in text
assert "org.gtk.Actions" in text
assert "org.gtk.Application" in text
assert "org.freedesktop.Application" in text
assert "org.freedesktop.DBus.Properties" in text

# method signatures generated from canonical XML (no drift)
for method in READ_ONLY_METHODS | MUTATION_METHODS:
    assert method in text, method

# signals
for signal in (
    "DocumentChanged",
    "RenderFinished",
    "SaveFinished",
    "ExternalChange",
    "OperationFinished",
):
    assert signal in text, signal

# properties
assert "Version u" in text
assert "ReadOnly b" in text

# structured errors
for error in (
    "org.freedesktop.DBus.Error.InvalidArgs",
    "org.freedesktop.DBus.Error.UnknownObject",
    "org.freedesktop.DBus.Error.UnknownMethod",
    "org.freedesktop.DBus.Error.NotSupported",
    "org.freedesktop.DBus.Error.AccessDenied",
    "org.freedesktop.DBus.Error.Failed",
    "org.freedesktop.DBus.Error.Timeout",
    f"{AGENT_INTERFACE_NAME}.Error.Conflict",
    READ_ONLY_ERROR,
    f"{AGENT_INTERFACE_NAME}.Error.PathDenied",
):
    assert error in text, error

# unreachable error names are no longer advertised
for removed in (
    f"{AGENT_INTERFACE_NAME}.Error.NotImplemented",
    f"{AGENT_INTERFACE_NAME}.Error.Dirty",
):
    assert removed not in text, removed

# payload keys are generated from the canonical XML annotations
for key in (
    "active_window_id",
    "read_only_env",
    "render_status",
    "changed_lines",
    "requires_confirmation",
    "last_prompted_etag",
    "native_widget_tree",
    "formatted_on_save",
    "render_revision",
):
    assert key in text, key

# revision / ETag / conflict policy + read-only + safety + Flatpak/session bus
for needle in (
    "expected_revision",
    "expected_etag",
    "WRONG_ETAG",
    "Conflict",
    "read-only",
    "MD_SPLIT_AGENT_READ_ONLY",
    "no shell",
    "no arbitrary D-Bus",
    "no secrets",
    "no remote images",
    "no hidden dialogs",
    "overwrite",
    "external link",
    "GUI automation",
    "session bus",
    "Flatpak",
    "--gapplication-service",
    "md_split --help",
    "document portal",
    "no runtime pip",
):
    assert needle.lower() in text.lower(), needle

# required minimal examples
for needle in (
    "org.gtk.Actions.DescribeAll",
    "org.freedesktop.Application.Open",
    "org.gtk.Actions.Activate",
    f"{AGENT_INTERFACE_NAME}.GetDocument",
    f"{AGENT_INTERFACE_NAME}.ReplaceRange",
    f"{AGENT_INTERFACE_NAME}.FormatPreview",
    f"{AGENT_INTERFACE_NAME}.FormatApply",
    f"{AGENT_INTERFACE_NAME}.Save",
    f"{AGENT_INTERFACE_NAME}.ExportPdf",
    "gdbus call --session",
):
    assert needle in text, needle

# canonical XML is embedded and is the single source of truth
assert "<interface name=\"" + AGENT_INTERFACE_NAME + "\"" in text
assert "<method name=\"Save\">" in text

# -- CLI wiring ---------------------------------------------------------
app = MdSplitApplication("test")
app.register(None)

# `--dbus-help` is handled in handle-local-options: prints and returns 0, no activation
options = GLib.VariantDict.new(None)
options.insert_value("dbus-help", GLib.Variant("b", True))
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    rc = app._on_handle_local_options(app, options)
assert rc == 0, rc
assert AGENT_INTERFACE_NAME in buffer.getvalue()
assert not app.props.active_window

print("ok: --dbus-help printable D-Bus API", flush=True)
