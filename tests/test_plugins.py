"""Headless tests for plugin manifest discovery and enablement."""

import json
import os
import sys
import tempfile
from pathlib import Path

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio

from src import APP_ID
from src.plugins import (
    PluginRegistry,
    discover_plugins,
    load_plugin,
    plugin_root,
)


def write_plugin(root, name="example", **overrides):
    directory = root / name
    directory.mkdir(parents=True)
    manifest = {
        "api": 1,
        "id": name,
        "name": name.replace("-", " ").title(),
        "version": "1.0",
        "commands": [
            {
                "id": "summarize",
                "title": "Summarize Selection",
                "argv": [sys.executable, "plugin.py"],
                "input": "selection",
                "output": "replace-selection",
                "when": "selection",
            }
        ],
    }
    manifest.update(overrides)
    (directory / "plugin.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (directory / "plugin.py").write_text(
        "raise SystemExit('must not run during discovery')\n",
        encoding="utf-8",
    )
    return directory


root = Path(tempfile.mkdtemp(prefix="md-split-plugins-", dir="/tmp/opencode"))
plugin_dir = write_plugin(root)
plugin = load_plugin(plugin_dir, root=root)
assert plugin.id == "example"
assert plugin.commands[0].qualified_id == "example/summarize"
assert plugin.commands[0].timeout == 60
assert plugin.commands[0].env == ()

# Discovery is data-only: the script is never executed.
assert not (plugin_dir / "ran").exists()

# Scripts that open their own result can declare new-instance output.
external_dir = write_plugin(root, "external")
external_manifest = json.loads(
    (external_dir / "plugin.json").read_text(encoding="utf-8")
)
external_manifest["commands"][0]["output"] = "new-instance"
(external_dir / "plugin.json").write_text(
    json.dumps(external_manifest), encoding="utf-8"
)
assert load_plugin(external_dir, root=root).commands[0].output == "new-instance"

# Invalid manifests are reported and skipped.
invalid = write_plugin(root, "bad-api", api=2)
try:
    load_plugin(invalid, root=root)
except ValueError as error:
    assert "api" in str(error)
else:
    raise AssertionError("unsupported api version was accepted")

duplicate = write_plugin(root, "duplicate")
manifest = json.loads((duplicate / "plugin.json").read_text(encoding="utf-8"))
manifest["commands"].append(dict(manifest["commands"][0]))
(duplicate / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
try:
    load_plugin(duplicate, root=root)
except ValueError as error:
    assert "duplicate command" in str(error)
else:
    raise AssertionError("duplicate command id was accepted")

traversal = write_plugin(root, "traversal")
manifest = json.loads((traversal / "plugin.json").read_text(encoding="utf-8"))
manifest["commands"][0]["argv"] = ["../outside"]
(traversal / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
try:
    load_plugin(traversal, root=root)
except ValueError as error:
    assert "escapes" in str(error) or "not found" in str(error)
else:
    raise AssertionError("escaping executable was accepted")

nonexec = write_plugin(root, "nonexec")
script = nonexec / "run.sh"
script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
script.chmod(0o644)
manifest = json.loads((nonexec / "plugin.json").read_text(encoding="utf-8"))
manifest["commands"][0]["argv"] = ["./run.sh"]
(nonexec / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
try:
    load_plugin(nonexec, root=root)
except ValueError as error:
    assert "not executable" in str(error)
else:
    raise AssertionError("non-executable command was accepted")

# Duplicate plugin IDs across roots are rejected deterministically.
other_root = Path(tempfile.mkdtemp(prefix="md-split-plugins-other-", dir="/tmp/opencode"))
write_plugin(other_root, "example")
plugins, issues = discover_plugins([root, other_root])
assert [item.id for item in plugins] == ["example", "external"]
assert any("duplicate plugin id" in issue.message for issue in issues)

# Symlinked plugin directories are not followed.
link_root = Path(tempfile.mkdtemp(prefix="md-split-plugins-link-", dir="/tmp/opencode"))
real = write_plugin(link_root, "real")
(link_root / "linked").symlink_to(real, target_is_directory=True)
plugins, issues = discover_plugins([link_root])
assert [item.id for item in plugins] == ["real"]
assert any("symlink" in issue.message for issue in issues)

# Registry enablement is explicit and GSettings-backed.
settings = Gio.Settings.new(APP_ID)
settings.set_boolean("plugins-enabled", True)
settings.set_strv("enabled-plugins", [])
registry = PluginRegistry(settings, roots=[root])
registry.reload()
assert registry.plugins
assert not registry.plugins[0].enabled
assert registry.commands() == ()
registry.set_plugin_enabled("example", True)
assert registry.plugins[0].enabled
assert [command.id for command in registry.commands()] == ["summarize"]
registry.set_global_enabled(False)
assert not registry.plugins[0].enabled
assert registry.commands() == ()
registry.set_global_enabled(True)
assert registry.plugins[0].enabled

# Reload notices new plugins and notifies listeners.
notifications = []
remove_listener = registry.add_listener(lambda: notifications.append(True))
write_plugin(root, "second")
registry.reload()
assert notifications
assert {plugin.id for plugin in registry.plugins} >= {"example", "second"}
remove_listener()
registry.close()

assert plugin_root().name == "plugins"
print("ok: plugin manifest and registry")