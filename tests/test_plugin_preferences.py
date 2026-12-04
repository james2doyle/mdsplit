"""Display tests for the Plugins preferences page."""

import json
import os
import sys
import tempfile
import time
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
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()
resource = Gio.Resource.load(RESOURCE)
resource._register()

from src.main import MdSplitApplication
from src.plugins import PluginRegistry
from src.window import MdSplitWindow


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        if predicate():
            return True
        time.sleep(0.01)
    return False


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def find_row(group, title):
    for widget in walk(group):
        if isinstance(widget, Adw.ActionRow) and widget.get_title() == title:
            return widget
    return None


def row_switch(row):
    for widget in walk(row):
        if isinstance(widget, Gtk.Switch):
            return widget
    return None


def write_plugin(root, plugin_id="prefs.plugin", name="Prefs Plugin"):
    directory = root / plugin_id
    directory.mkdir(parents=True)
    (directory / "plugin.py").write_text("# test plugin\n", encoding="utf-8")
    (directory / "plugin.json").write_text(
        json.dumps(
            {
                "api": 1,
                "id": plugin_id,
                "name": name,
                "version": "1.0",
                "commands": [
                    {
                        "id": "run",
                        "title": "Run",
                        "argv": [sys.executable, "plugin.py"],
                        "input": "selection",
                        "output": "replace-selection",
                        "when": "selection",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


root = Path(tempfile.mkdtemp(prefix="md-split-pref-plugins-", dir="/tmp/opencode"))
write_plugin(root)
broken = root / "broken"
broken.mkdir()
(broken / "plugin.json").write_text("{}", encoding="utf-8")

app = MdSplitApplication("test")
app.register(None)
app.settings.set_boolean("restore-session", False)
app.settings.set_boolean("load-demo-on-startup", False)
app.settings.set_boolean("plugins-enabled", True)
app.settings.set_strv("enabled-plugins", [])
window = MdSplitWindow(application=app)
window.present()
while GLib.MainContext.default().iteration(False):
    pass

registry = PluginRegistry(app.settings, roots=[root])
registry.reload()
app._plugin_registry = registry
app.on_preferences_action()
while GLib.MainContext.default().iteration(False):
    pass
dialog = app._preferences_dialog
assert dialog is not None
assert wait_for(dialog.get_mapped)
dialog_group = dialog.plugins_group

row = find_row(dialog_group, "Prefs Plugin")
assert row is not None
switch = row_switch(row)
assert switch is not None
assert not switch.get_active()
assert find_row(dialog_group, "broken") is not None

switch.set_active(True)
assert wait_for(lambda: "prefs.plugin" in app.settings.get_strv("enabled-plugins"))
plugin = registry.plugin("prefs.plugin")
assert plugin is not None and plugin.enabled

# Global disable makes per-plugin switches insensitive.
dialog.switch_plugins_enabled.set_active(False)
assert wait_for(lambda: not registry.global_enabled)
row = find_row(dialog_group, "Prefs Plugin")
switch = row_switch(row)
assert switch is not None and not switch.get_sensitive()
dialog.switch_plugins_enabled.set_active(True)
assert wait_for(lambda: registry.global_enabled)

# Reload picks up a newly installed plugin.
write_plugin(root, "second.plugin", "Second Plugin")
dialog.button_reload_plugins.emit("clicked")
assert wait_for(lambda: find_row(dialog_group, "Second Plugin") is not None)

registry.close()
dialog.close()
window.destroy()
print("ok: plugin preferences")