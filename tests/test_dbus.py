"""In-process tests for MD Split's existing GApplication D-Bus surface."""

import os
import sys
import tempfile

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
    os.path.join(tempfile.gettempdir(), f"md-split-dbus-state-{os.getpid()}"),
)

from src import APP_ID
from src.main import MdSplitApplication

APP_OBJECT_PATH = "/io/github/james2doyle/MdSplit"
CUSTOM_AGENT_OBJECT_PATH = APP_OBJECT_PATH + "/agent"
ORG_GTK_ACTIONS = "org.gtk.Actions"
ORG_GTK_APPLICATION = "org.gtk.Application"
ORG_FREEDESKTOP_APPLICATION = "org.freedesktop.Application"
CUSTOM_AGENT_INTERFACE = "io.github.james2doyle.MdSplit.Agent1"

REQUIRED_ORG_GTK_ACTIONS_METHODS = {
    "List",
    "Describe",
    "DescribeAll",
    "Activate",
    "SetState",
}
REQUIRED_ORG_GTK_APPLICATION_METHODS = {
    "Activate",
    "Open",
    "CommandLine",
}
REQUIRED_ORG_FREEDESKTOP_APPLICATION_METHODS = {
    "Activate",
    "Open",
    "ActivateAction",
}
REQUIRED_APP_ACTIONS = {
    "new",
    "open",
    "save",
    "save-as",
    "copy-path",
    "find",
    "find-next",
    "find-previous",
    "replace",
    "move-lines-up",
    "move-lines-down",
    "duplicate-line",
    "toggle-task",
    "go-to-line",
    "insert-link",
    "insert-image",
    "paste-image",
    "format-document",
    "export-html",
    "export-pdf",
    "format-bold",
    "format-italic",
    "format-underline",
    "format-blockquote",
    "format-code",
    "view-mode",
    "cycle-view",
    "remote-images",
    "open-recent",
    "clear-recent",
    "preferences",
    "quit",
    "about",
}


def method_names(interface: Gio.DBusInterfaceInfo) -> set[str]:
    return {method.name for method in interface.methods}


app = MdSplitApplication("test")
app_connection = None
try:
    assert app.get_application_id() == APP_ID == "io.github.james2doyle.MdSplit"
    assert app.register(None)
    app.hold()
    app.do_startup()

    app_connection = app.get_dbus_connection()
    assert app_connection is not None
    assert app.get_dbus_object_path() == APP_OBJECT_PATH

    introspection_xml = app_connection.call_sync(
        APP_ID,
        APP_OBJECT_PATH,
        "org.freedesktop.DBus.Introspectable",
        "Introspect",
        None,
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )[0]
    node = Gio.DBusNodeInfo.new_for_xml(introspection_xml)
    interface_names = {interface.name for interface in node.interfaces}

    assert ORG_GTK_ACTIONS in interface_names
    assert ORG_GTK_APPLICATION in interface_names
    assert ORG_FREEDESKTOP_APPLICATION in interface_names
    assert "org.freedesktop.DBus.Introspectable" in interface_names
    assert CUSTOM_AGENT_INTERFACE not in interface_names

    agent_xml = app_connection.call_sync(
        APP_ID,
        CUSTOM_AGENT_OBJECT_PATH,
        "org.freedesktop.DBus.Introspectable",
        "Introspect",
        None,
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )[0]
    agent_node = Gio.DBusNodeInfo.new_for_xml(agent_xml)
    agent_interface_names = {interface.name for interface in agent_node.interfaces}
    assert CUSTOM_AGENT_INTERFACE in agent_interface_names
    agent = agent_node.lookup_interface(CUSTOM_AGENT_INTERFACE)
    assert agent is not None
    assert {"Version", "ReadOnly"} <= {prop.name for prop in agent.properties}
    assert {
        "DocumentChanged",
        "RenderFinished",
        "SaveFinished",
        "ExternalChange",
        "OperationFinished",
    } <= {signal.name for signal in agent.signals}
    assert {
        "GetStatus",
        "ListWindows",
        "GetDocument",
        "GetSelection",
        "GetRendered",
        "ReplaceRange",
        "SetText",
        "ApplyEdit",
        "Undo",
        "Redo",
        "FormatPreview",
        "FormatApply",
        "Save",
        "SaveAs",
        "ExportHtml",
        "ExportPdf",
        "SetViewMode",
    } <= method_names(agent)

    gtk_actions = node.lookup_interface(ORG_GTK_ACTIONS)
    assert gtk_actions is not None
    assert REQUIRED_ORG_GTK_ACTIONS_METHODS <= method_names(gtk_actions)
    assert "Changed" in {signal.name for signal in gtk_actions.signals}

    gtk_application = node.lookup_interface(ORG_GTK_APPLICATION)
    assert gtk_application is not None
    assert REQUIRED_ORG_GTK_APPLICATION_METHODS <= method_names(gtk_application)

    freedesktop_application = node.lookup_interface(ORG_FREEDESKTOP_APPLICATION)
    assert freedesktop_application is not None
    assert (
        REQUIRED_ORG_FREEDESKTOP_APPLICATION_METHODS
        <= method_names(freedesktop_application)
    )

    app_actions = set(app.list_actions())
    assert REQUIRED_APP_ACTIONS <= app_actions
    # No custom agent interface is implied; `app.*` is a GAction scope, not a
    # D-Bus interface or action-name prefix on org.gtk.Actions.
    assert not any(name.startswith("app.") for name in app_actions)

    view_mode = app.lookup_action("view-mode")
    assert view_mode is not None
    assert view_mode.get_state_type().dup_string() == "s"
    assert view_mode.get_state().get_string() == "both"
finally:
    app.quit()
    app.release()
    if app_connection is not None:
        try:
            app_connection.close_sync(None)
        except GLib.Error:
            pass

print("ok: D-Bus surface", flush=True)
# `dbus-run-session` reaps the test bus when this process exits.
os._exit(0)
