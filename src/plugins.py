# SPDX-License-Identifier: MIT

"""Discover and validate user-installed context-menu plugins.

Plugins are data-only manifests until the user explicitly enables them.  This
module never imports plugin Python code or executes a command while scanning.
It deliberately depends on Gio/GLib only so manifest handling stays headlessly
testable.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

PLUGIN_API_VERSION = 1
PLUGIN_DIRECTORY = Path("md-split") / "plugins"
MAX_MANIFEST_BYTES = 256 * 1024
MAX_COMMANDS = 64
MAX_ARGV = 32
MAX_ENV = 32
DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 600

INPUT_KINDS = ("selection", "document")
OUTPUT_KINDS = (
    "replace-selection",
    "insert-after-selection",
    "new-instance",
)
WHEN_KINDS = ("selection", "always")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class PluginCommand:
    """One validated command contributed by a plugin manifest."""

    plugin_id: str
    plugin_name: str
    id: str
    title: str
    argv: tuple[str, ...]
    input: str
    output: str
    when: str
    timeout: int
    env: tuple[str, ...]
    plugin_dir: Path

    @property
    def qualified_id(self) -> str:
        return f"{self.plugin_id}/{self.id}"


@dataclass(frozen=True)
class Plugin:
    """A valid plugin manifest and its commands."""

    id: str
    name: str
    version: str
    path: Path
    commands: tuple[PluginCommand, ...]
    enabled: bool = False


@dataclass(frozen=True)
class PluginIssue:
    """A discovery or validation problem shown in Preferences."""

    path: Path
    message: str
    plugin_id: str = ""


def plugin_root() -> Path:
    """Return the per-user plugin directory (created by callers on demand)."""
    return Path(GLib.get_user_data_dir()) / PLUGIN_DIRECTORY


def user_bin_dir() -> Path | None:
    """Return the per-user bin directory searched for plugin executables.

    ``$XDG_BIN_HOME`` if set, otherwise ``~/.local/bin``. Inside Flatpak the
    sandbox ``PATH`` (``/app/bin:/usr/bin``) omits it even though
    ``--filesystem=home`` makes executables there runnable by absolute path
    (issue #4), so plugin lookup appends it; see ``plugin_search_path``.
    """
    xdg_bin = os.environ.get("XDG_BIN_HOME")
    if xdg_bin:
        return Path(xdg_bin).expanduser()
    home = os.environ.get("HOME")
    if not home:
        return None
    return Path(home) / ".local" / "bin"


def plugin_search_path(value: str | None) -> str:
    """Return ``value`` as a ``PATH`` with the user bin directory appended.

    Appending (never prepending) keeps system/runtime executables first. A
    missing user bin directory is not added, and one already present in
    ``value`` is not duplicated.
    """
    entries = [entry for entry in (value or "").split(os.pathsep) if entry]
    candidate = user_bin_dir()
    if candidate is not None and candidate.is_dir():
        entry = str(candidate)
        if entry not in entries:
            entries.append(entry)
    return os.pathsep.join(entries)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _required_string(
    value: Any, field: str, *, maximum: int = 200, allow_empty: bool = False
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    value = value.strip()
    if not allow_empty and not value:
        raise ValueError(f"{field} must not be empty")
    if len(value) > maximum:
        raise ValueError(f"{field} is too long")
    if "\x00" in value:
        raise ValueError(f"{field} contains a NUL byte")
    return value


def _validate_id(value: Any, field: str) -> str:
    value = _required_string(value, field, maximum=64)
    if _ID_RE.fullmatch(value) is None:
        raise ValueError(
            f"{field} must start with a letter or digit and contain only "
            "lowercase letters, digits, dots, underscores, or hyphens"
        )
    return value


def _validate_executable(argv: tuple[str, ...], plugin_dir: Path) -> None:
    executable = argv[0]
    if "/" not in executable:
        # Match the runner's PATH (user bin appended) so a tool that only
        # exists in ~/.local/bin validates here and can spawn later.
        search_path = (
            plugin_search_path(os.environ.get("PATH")) or "/usr/bin:/bin"
        )
        if shutil.which(executable, path=search_path) is None:
            raise ValueError(f"executable not found on PATH: {executable}")
        return

    candidate = Path(executable)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (plugin_dir / candidate).resolve()
        if not resolved.is_relative_to(plugin_dir.resolve()):
            raise ValueError("argv[0] escapes the plugin directory")
    if not resolved.is_file():
        raise ValueError(f"executable is not a file: {executable}")
    if not os.access(resolved, os.X_OK):
        raise ValueError(f"executable is not executable: {executable}")


def _validate_argv(value: Any, plugin_dir: Path) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError("argv must be a non-empty array of strings")
    if len(value) > MAX_ARGV:
        raise ValueError(f"argv may contain at most {MAX_ARGV} entries")
    argv: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, str) or not entry:
            raise ValueError(f"argv[{index}] must be a non-empty string")
        if "\x00" in entry:
            raise ValueError(f"argv[{index}] contains a NUL byte")
        if len(entry) > 4096:
            raise ValueError(f"argv[{index}] is too long")
        argv.append(entry)
    _validate_executable(tuple(argv), plugin_dir)
    return tuple(argv)


def _validate_env(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_ENV:
        raise ValueError(f"env must be an array of at most {MAX_ENV} names")
    names: list[str] = []
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, str) or _ENV_RE.fullmatch(entry) is None:
            raise ValueError(f"invalid environment variable name: {entry!r}")
        if entry not in seen:
            seen.add(entry)
            names.append(entry)
    return tuple(names)


def _validate_command(
    value: Any,
    *,
    plugin_id: str,
    plugin_name: str,
    plugin_dir: Path,
    seen_ids: set[str],
) -> PluginCommand:
    if not isinstance(value, dict):
        raise ValueError("command must be an object")
    command_id = _validate_id(value.get("id"), "command id")
    if command_id in seen_ids:
        raise ValueError(f"duplicate command id: {command_id}")
    seen_ids.add(command_id)

    title = _required_string(value.get("title"), "command title", maximum=120)
    argv = _validate_argv(value.get("argv"), plugin_dir)
    input_kind = value.get("input")
    if input_kind not in INPUT_KINDS:
        raise ValueError(f"input must be one of: {', '.join(INPUT_KINDS)}")
    output = value.get("output")
    if output not in OUTPUT_KINDS:
        raise ValueError(f"output must be one of: {', '.join(OUTPUT_KINDS)}")
    when = value.get("when")
    if when not in WHEN_KINDS:
        raise ValueError(f"when must be one of: {', '.join(WHEN_KINDS)}")
    timeout = value.get("timeout", DEFAULT_TIMEOUT_SECONDS)
    if not _is_int(timeout) or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise ValueError(
            f"timeout must be an integer from 1 to {MAX_TIMEOUT_SECONDS}"
        )
    env = _validate_env(value.get("env"))
    return PluginCommand(
        plugin_id=plugin_id,
        plugin_name=plugin_name,
        id=command_id,
        title=title,
        argv=argv,
        input=input_kind,
        output=output,
        when=when,
        timeout=timeout,
        env=env,
        plugin_dir=plugin_dir,
    )


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate manifest key: {key}")
        result[key] = value
    return result


def load_plugin(plugin_dir: Path, *, root: Path | None = None) -> Plugin:
    """Load one plugin directory, raising ``ValueError`` when invalid."""
    plugin_dir = Path(plugin_dir)
    if plugin_dir.is_symlink() or not plugin_dir.is_dir():
        raise ValueError("plugin path is not a real directory")
    resolved_dir = plugin_dir.resolve()
    if root is not None:
        resolved_root = Path(root).resolve()
        if not resolved_dir.is_relative_to(resolved_root):
            raise ValueError("plugin directory escapes the plugin root")

    manifest_path = plugin_dir / "plugin.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("plugin.json is missing or is not a regular file")
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("plugin.json is too large")
    try:
        data = json.loads(
            manifest_path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"could not read plugin.json: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("plugin.json must contain an object")

    api = data.get("api")
    if not _is_int(api) or api != PLUGIN_API_VERSION:
        raise ValueError(f"api must be {PLUGIN_API_VERSION}")
    plugin_id = _validate_id(data.get("id"), "plugin id")
    name = _required_string(data.get("name"), "plugin name", maximum=100)
    version = _required_string(
        data.get("version"), "plugin version", maximum=40
    )
    raw_commands = data.get("commands")
    if not isinstance(raw_commands, list) or not raw_commands:
        raise ValueError("commands must be a non-empty array")
    if len(raw_commands) > MAX_COMMANDS:
        raise ValueError(f"commands may contain at most {MAX_COMMANDS} entries")

    seen_ids: set[str] = set()
    commands = tuple(
        _validate_command(
            value,
            plugin_id=plugin_id,
            plugin_name=name,
            plugin_dir=resolved_dir,
            seen_ids=seen_ids,
        )
        for value in raw_commands
    )
    return Plugin(
        id=plugin_id,
        name=name,
        version=version,
        path=resolved_dir,
        commands=commands,
    )


def discover_plugins(
    roots: list[Path] | tuple[Path, ...] | None = None,
) -> tuple[tuple[Plugin, ...], tuple[PluginIssue, ...]]:
    """Scan plugin roots without importing or executing plugin content."""
    plugins: list[Plugin] = []
    issues: list[PluginIssue] = []
    seen_plugin_ids: dict[str, Path] = {}
    for root_value in roots if roots is not None else (plugin_root(),):
        root = Path(root_value)
        try:
            entries = sorted(root.iterdir(), key=lambda path: path.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                if entry.is_dir():
                    issues.append(
                        PluginIssue(entry, "plugin directory must not be a symlink")
                    )
                continue
            if not entry.is_dir():
                continue
            try:
                plugin = load_plugin(entry, root=root)
            except (OSError, ValueError) as error:
                issues.append(PluginIssue(entry, str(error)))
                continue
            if plugin.id in seen_plugin_ids:
                issues.append(
                    PluginIssue(
                        entry,
                        f"duplicate plugin id {plugin.id!r}; "
                        f"already loaded from {seen_plugin_ids[plugin.id]}",
                        plugin.id,
                    )
                )
                continue
            seen_plugin_ids[plugin.id] = entry
            plugins.append(plugin)
    plugins.sort(key=lambda plugin: (plugin.name.casefold(), plugin.id))
    return tuple(plugins), tuple(issues)


class PluginRegistry:
    """App-owned plugin catalog with GSettings-backed opt-in enablement."""

    def __init__(
        self,
        settings: Gio.Settings | None = None,
        *,
        roots: list[Path] | tuple[Path, ...] | None = None,
    ) -> None:
        self._settings = settings
        self._roots = tuple(Path(root) for root in roots) if roots is not None else None
        self._plugins: tuple[Plugin, ...] = ()
        self._issues: tuple[PluginIssue, ...] = ()
        self._loaded = False
        self._listeners: list[Callable[[], None]] = []
        self._settings_handlers: list[int] = []
        self._global_enabled = True
        self._enabled_ids: set[str] = set()
        self._sync_settings(notify=False)
        if settings is not None:
            for key in ("plugins-enabled", "enabled-plugins"):
                self._settings_handlers.append(
                    settings.connect(
                        f"changed::{key}", self._on_settings_changed
                    )
                )

    @property
    def roots(self) -> tuple[Path, ...]:
        return self._roots if self._roots is not None else (plugin_root(),)

    @property
    def plugins(self) -> tuple[Plugin, ...]:
        self.ensure_loaded()
        return self._plugins

    @property
    def issues(self) -> tuple[PluginIssue, ...]:
        self.ensure_loaded()
        return self._issues

    @property
    def global_enabled(self) -> bool:
        return self._global_enabled

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload()

    def _sync_settings(self, *, notify: bool = True) -> None:
        if self._settings is None:
            global_enabled = self._global_enabled
            enabled_ids = set(self._enabled_ids)
        else:
            global_enabled = self._settings.get_boolean("plugins-enabled")
            enabled_ids = set(self._settings.get_strv("enabled-plugins"))
        changed = (
            global_enabled != self._global_enabled
            or enabled_ids != self._enabled_ids
        )
        self._global_enabled = global_enabled
        self._enabled_ids = enabled_ids
        self._apply_enablement()
        if notify and changed:
            self._notify()

    def _on_settings_changed(self, *_args) -> None:
        self._sync_settings()

    def _apply_enablement(self) -> None:
        self._plugins = tuple(
            replace(
                plugin,
                enabled=self._global_enabled and plugin.id in self._enabled_ids,
            )
            for plugin in self._plugins
        )

    def reload(self) -> None:
        """Rescan manifests and notify listeners; never executes plugin code."""
        self._loaded = True
        plugins, issues = discover_plugins(self._roots)
        self._plugins = plugins
        self._issues = issues
        self._apply_enablement()
        self._notify()

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return remove

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # pragma: no cover - listener boundary
                log.exception("Plugin registry listener failed")

    def commands(self, *, enabled_only: bool = True) -> tuple[PluginCommand, ...]:
        self.ensure_loaded()
        return tuple(
            command
            for plugin in self._plugins
            if plugin.enabled or not enabled_only
            for command in plugin.commands
        )

    def plugin(self, plugin_id: str) -> Plugin | None:
        self.ensure_loaded()
        for plugin in self._plugins:
            if plugin.id == plugin_id:
                return plugin
        return None

    def set_global_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._settings is not None:
            self._settings.set_boolean("plugins-enabled", enabled)
        else:
            self._global_enabled = enabled
            self._apply_enablement()
            self._notify()
            return
        self._sync_settings()

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> None:
        enabled_ids = set(self._enabled_ids)
        if enabled:
            enabled_ids.add(plugin_id)
        else:
            enabled_ids.discard(plugin_id)
        if self._settings is not None:
            self._settings.set_strv("enabled-plugins", sorted(enabled_ids))
        else:
            self._enabled_ids = enabled_ids
            self._apply_enablement()
            self._notify()
            return
        self._sync_settings()

    def close(self) -> None:
        if self._settings is not None:
            for handler in self._settings_handlers:
                self._settings.disconnect(handler)
        self._settings_handlers.clear()
        self._listeners.clear()