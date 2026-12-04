"""Display tests for plugin entries in the native editor context menu."""

import json
import os
import sys
import tempfile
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
os.environ.setdefault(
    "MD_SPLIT_STATE_DIR",
    os.path.join(tempfile.gettempdir(), f"md-split-plugin-menu-{os.getpid()}"),
)

from src.main import MdSplitApplication
from src.plugins import PluginRegistry
from src.window import MdSplitWindow


def menu_entries(model):
    entries = []
    for index in range(model.get_n_items()):
        label = model.get_item_attribute_value(
            index, Gio.MENU_ATTRIBUTE_LABEL, GLib.VariantType.new("s")
        )
        action = model.get_item_attribute_value(
            index, Gio.MENU_ATTRIBUTE_ACTION, GLib.VariantType.new("s")
        )
        entries.append(
            (
                label.get_string() if label is not None else "",
                action.get_string() if action is not None else "",
            )
        )
        for link in (Gio.MENU_LINK_SECTION, Gio.MENU_LINK_SUBMENU):
            child = model.get_item_link(index, link)
            if child is not None:
                entries.extend(menu_entries(child))
    return entries


class FakeSpell:
    def __init__(self):
        self.model = Gio.Menu()
        self.model.append("Spelling Test", None)

    def get_menu_model(self):
        return self.model


root = Path(tempfile.mkdtemp(prefix="md-split-menu-plugins-", dir="/tmp/opencode"))
plugin_dir = root / "menu-plugin"
plugin_dir.mkdir()
marker = root / "executed"
(plugin_dir / "plugin.py").write_text(
    f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n",
    encoding="utf-8",
)
(plugin_dir / "plugin.json").write_text(
    json.dumps(
        {
            "api": 1,
            "id": "menu.plugin",
            "name": "Menu Plugin",
            "version": "1.0",
            "commands": [
                {
                    "id": "summarize",
                    "title": "Summarize Selection",
                    "argv": [sys.executable, "plugin.py"],
                    "input": "selection",
                    "output": "replace-selection",
                    "when": "selection",
                },
                {
                    "id": "document",
                    "title": "Document Command",
                    "argv": [sys.executable, "plugin.py"],
                    "input": "document",
                    "output": "insert-after-selection",
                    "when": "always",
                },
            ],
        }
    ),
    encoding="utf-8",
)

app = MdSplitApplication("test")
app.register(None)
app.settings.set_boolean("restore-session", False)
app.settings.set_boolean("load-demo-on-startup", False)
app.settings.set_boolean("plugins-enabled", True)
app.settings.set_strv("enabled-plugins", ["menu.plugin"])
window = MdSplitWindow(application=app)
window.present()
while GLib.MainContext.default().iteration(False):
    pass

registry = PluginRegistry(app.settings, roots=[root])
registry.reload()
app._plugin_registry = registry
window.spell_adapter = FakeSpell()
window.refresh_plugins()

model = window.editor_view.get_extra_menu()
assert model is not None
entries = menu_entries(model)
assert ("Spelling Test", "") in entries
assert ("Summarize Selection", "plugins.command-0") in entries
assert ("Document Command", "plugins.command-1") in entries
assert not marker.exists(), "menu construction executed plugin code"

group = window._plugin_action_group
assert group is not None
assert group.has_action("command-0")
assert group.has_action("command-1")

# Selection-only commands follow the live selection.
window.set_text("hello world")
window._buffer.place_cursor(window._buffer.get_start_iter())
window._update_plugin_actions()
assert not group.get_action_enabled("command-0")
assert group.get_action_enabled("command-1")
window._buffer.select_range(
    window._buffer.get_start_iter(),
    window._buffer.get_iter_at_offset(3),
)
window._update_plugin_actions()
assert group.get_action_enabled("command-0")

# Disabling the plugin removes only its section.
registry.set_plugin_enabled("menu.plugin", False)
window.refresh_plugins()
entries = menu_entries(window.editor_view.get_extra_menu())
assert ("Spelling Test", "") in entries
assert not any(label == "Summarize Selection" for label, _action in entries)
assert not any(label == "Document Command" for label, _action in entries)

# Global disable hides plugin commands but preserves spelling.
registry.set_plugin_enabled("menu.plugin", True)
registry.set_global_enabled(False)
window.refresh_plugins()
entries = menu_entries(window.editor_view.get_extra_menu())
assert ("Spelling Test", "") in entries
assert not any(label == "Summarize Selection" for label, _action in entries)

registry.set_global_enabled(True)
registry.close()
window.destroy()
print("ok: plugin context menu")