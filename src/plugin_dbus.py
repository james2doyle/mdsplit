# SPDX-License-Identifier: MIT

"""Narrow D-Bus surface for explicitly enabled context-menu plugins.

Plugin1 reuses Agent1's snapshot and editing paths but never triggers the
agent-specific preview-only switch.  Invocations pin a document revision and
target range; ApplyResult consumes the invocation after one atomic edit.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")

from gi.repository import Gio, GLib

from . import APP_ID, editing
from .agent_dbus import (
    ORG_DBUS_FAILED,
    ORG_DBUS_INVALID_ARGS,
    ORG_DBUS_UNKNOWN_OBJECT,
    AgentDBusInterface,
    _Conflict,
    _UnknownWindow,
)
from .plugins import INPUT_KINDS, OUTPUT_KINDS, PluginCommand

if TYPE_CHECKING:
    from .main import MdSplitApplication
    from .window import MdSplitWindow

log = logging.getLogger(__name__)

PLUGIN_INTERFACE_NAME = f"{APP_ID}.Plugin1"
PLUGIN_INTERFACE_VERSION = 1
PLUGIN_OBJECT_PATH = "/io/github/james2doyle/MdSplit/plugins"
PLUGIN_XML_RESOURCE = "/io/github/james2doyle/MdSplit/plugin_dbus.xml"

PLUGIN_CONFLICT_ERROR = f"{PLUGIN_INTERFACE_NAME}.Error.Conflict"
PLUGIN_READ_ONLY_ERROR = f"{PLUGIN_INTERFACE_NAME}.Error.ReadOnly"
PLUGIN_UNKNOWN_INVOCATION_ERROR = (
    f"{PLUGIN_INTERFACE_NAME}.Error.UnknownInvocation"
)

MAX_PLUGIN_RESULT_CHARS = 4_000_000


def _s(value: Any) -> GLib.Variant:
    return GLib.Variant("s", "" if value is None else str(value))


def _u(value: Any) -> GLib.Variant:
    return GLib.Variant("u", max(0, int(value)))


def _b(value: Any) -> GLib.Variant:
    return GLib.Variant("b", bool(value))


def _interface_info() -> Gio.DBusInterfaceInfo:
    data = Gio.resources_lookup_data(
        PLUGIN_XML_RESOURCE, Gio.ResourceLookupFlags.NONE
    ).get_data()
    node = Gio.DBusNodeInfo.new_for_xml(bytes(data).decode("utf-8"))
    info = node.lookup_interface(PLUGIN_INTERFACE_NAME)
    if info is None:  # pragma: no cover - packaged XML invariant
        raise RuntimeError(f"missing D-Bus interface {PLUGIN_INTERFACE_NAME}")
    return info


@dataclass(frozen=True)
class PluginInvocation:
    """A consistent snapshot and one-shot edit capability."""

    id: str
    window_id: str
    document_id: str
    revision: int
    path: str
    directory: str
    input: str
    output: str
    target_start: int
    target_end: int
    target_text: str
    text: str
    has_selection: bool
    selection_start: int
    selection_end: int
    selected_text: str
    plugin_id: str = "external"
    command_id: str = "external"

    def context(self) -> dict[str, GLib.Variant]:
        return {
            "invocation_id": _s(self.id),
            "plugin_id": _s(self.plugin_id),
            "command_id": _s(self.command_id),
            "window_id": _s(self.window_id),
            "document_id": _s(self.document_id),
            "revision": _u(self.revision),
            "document_revision": _u(self.revision),
            "path": _s(self.path),
            "directory": _s(self.directory),
            "input": _s(self.input),
            "output": _s(self.output),
            "target_start": _u(self.target_start),
            "target_end": _u(self.target_end),
            "target_text": _s(self.target_text),
            "text": _s(self.text),
            "has_selection": _b(self.has_selection),
            "selection_start": _u(self.selection_start),
            "selection_end": _u(self.selection_end),
            "selected_text": _s(self.selected_text),
        }


class PluginDBusInterface:
    """Canonical ``io.github.james2doyle.MdSplit.Plugin1`` registration."""

    def __init__(
        self, app: MdSplitApplication, agent: AgentDBusInterface
    ) -> None:
        self._app = app
        self._agent = agent
        self._info = _interface_info()
        self._registration_id = 0
        self._connection: Gio.DBusConnection | None = None
        self._object_path = ""
        self._invocations: dict[str, PluginInvocation] = {}
        self._applied: set[str] = set()

    @property
    def read_only(self) -> bool:
        return self._agent.read_only

    def register(
        self, connection: Gio.DBusConnection, object_path: str
    ) -> bool:
        self._connection = connection
        self._object_path = object_path
        self._registration_id = connection.register_object(
            object_path,
            self._info,
            self._on_method_call,
            self._on_get_property,
            self._on_set_property,
        )
        return self._registration_id != 0

    def unregister(self, connection: Gio.DBusConnection) -> None:
        if self._registration_id:
            connection.unregister_object(self._registration_id)
            self._registration_id = 0
        self._connection = None
        self._object_path = ""
        self._invocations.clear()
        self._applied.clear()

    # -- invocation management used by the runner -----------------------

    def create_invocation_for_command(
        self, window: MdSplitWindow, command: PluginCommand
    ) -> PluginInvocation:
        return self._create_invocation(
            window,
            input_kind=command.input,
            output=command.output,
            plugin_id=command.plugin_id,
            command_id=command.id,
        )

    def finish_invocation(self, invocation_id: str) -> bool:
        """Drop an invocation and report whether its result was applied."""
        applied = invocation_id in self._applied
        self._applied.discard(invocation_id)
        self._invocations.pop(invocation_id, None)
        return applied

    def discard_window(self, window_id: str) -> None:
        for invocation_id, invocation in list(self._invocations.items()):
            if invocation.window_id == window_id:
                self._invocations.pop(invocation_id, None)
                self._applied.discard(invocation_id)

    # -- D-Bus dispatch --------------------------------------------------

    def _on_method_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if method_name == "OpenEditor":
                values = parameters.unpack()
                window_id = str(values[0]) if values else ""
                invocation.return_value(
                    GLib.Variant("(a{sv})", [self._open_editor(window_id)])
                )
            elif method_name == "BeginInvocation":
                values = parameters.unpack()
                window_id, input_kind, output = (
                    str(values[0]),
                    str(values[1]),
                    str(values[2]),
                )
                if input_kind not in INPUT_KINDS:
                    raise ValueError(
                        f"input must be one of: {', '.join(INPUT_KINDS)}"
                    )
                if output not in OUTPUT_KINDS:
                    raise ValueError(
                        f"output must be one of: {', '.join(OUTPUT_KINDS)}"
                    )
                window = self._agent.plugin_window(window_id)
                created = self._create_invocation(
                    window, input_kind=input_kind, output=output
                )
                invocation.return_value(
                    GLib.Variant("(a{sv})", [created.context()])
                )
            elif method_name == "GetContext":
                values = parameters.unpack()
                invocation_id = str(values[0]) if values else ""
                context = self._context(invocation_id)
                invocation.return_value(GLib.Variant("(a{sv})", [context]))
            elif method_name == "ApplyResult":
                values = parameters.unpack()
                invocation_id = str(values[0])
                expected_revision = int(values[1])
                replacement = str(values[2])
                result = self._apply_result(
                    invocation_id, expected_revision, replacement
                )
                invocation.return_value(GLib.Variant("(a{sv})", [result]))
            else:  # pragma: no cover - XML/method invariant
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.UnknownMethod", method_name
                )
        except _UnknownWindow as error:
            invocation.return_dbus_error(ORG_DBUS_UNKNOWN_OBJECT, str(error))
        except _Conflict as error:
            invocation.return_dbus_error(PLUGIN_CONFLICT_ERROR, str(error))
        except _UnknownInvocation as error:
            invocation.return_dbus_error(
                PLUGIN_UNKNOWN_INVOCATION_ERROR, str(error)
            )
        except _ReadOnly as error:
            invocation.return_dbus_error(PLUGIN_READ_ONLY_ERROR, str(error))
        except ValueError as error:
            invocation.return_dbus_error(ORG_DBUS_INVALID_ARGS, str(error))
        except GLib.Error as error:
            invocation.return_dbus_error(ORG_DBUS_FAILED, error.message)
        except Exception as error:  # noqa: BLE001 - D-Bus boundary
            invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))

    def _on_get_property(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        property_name: str,
    ) -> GLib.Variant | None:
        if property_name == "Version":
            return _u(PLUGIN_INTERFACE_VERSION)
        if property_name == "ReadOnly":
            return _b(self.read_only)
        return None

    def _on_set_property(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        _property_name: str,
        _value: GLib.Variant,
    ) -> bool:
        return False

    # -- operations ------------------------------------------------------

    def _open_editor(self, window_id: str) -> dict[str, GLib.Variant]:
        window, created = self._app.open_editor_window(window_id)
        if window is None:
            raise _UnknownWindow(window_id)
        document = window.document
        return {
            "window_id": _s(window.agent_window_id),
            "document_id": _s(document.document_id),
            "revision": _u(document.revision),
            "view_mode": _s(window.view_mode),
            "path": _s(document.path_or_uri or ""),
            "created": _b(created),
        }

    def _create_invocation(
        self,
        window: MdSplitWindow,
        *,
        input_kind: str,
        output: str,
        plugin_id: str = "external",
        command_id: str = "external",
    ) -> PluginInvocation:
        if input_kind not in INPUT_KINDS:
            raise ValueError(f"input must be one of: {', '.join(INPUT_KINDS)}")
        if output not in OUTPUT_KINDS:
            raise ValueError(f"output must be one of: {', '.join(OUTPUT_KINDS)}")

        document = window.document
        text = window.get_text()
        bounds = window._buffer.get_selection_bounds()
        if bounds:
            selection_start = bounds[0].get_offset()
            selection_end = bounds[1].get_offset()
            has_selection = selection_start != selection_end
        else:
            insert = window._buffer.get_iter_at_mark(
                window._buffer.get_insert()
            )
            selection_start = selection_end = insert.get_offset()
            has_selection = False
        if selection_start > selection_end:
            selection_start, selection_end = selection_end, selection_start
        selected_text = text[selection_start:selection_end]

        if input_kind == "document":
            target_start, target_end = 0, len(text)
        else:
            target_start, target_end = selection_start, selection_end
        invocation = PluginInvocation(
            id=uuid4().hex,
            window_id=window.agent_window_id,
            document_id=document.document_id,
            revision=document.revision,
            path=document.path_or_uri or "",
            directory=str(document.directory) if document.directory else "",
            input=input_kind,
            output=output,
            target_start=target_start,
            target_end=target_end,
            target_text=text[target_start:target_end],
            text=text,
            has_selection=has_selection,
            selection_start=selection_start,
            selection_end=selection_end,
            selected_text=selected_text,
            plugin_id=plugin_id,
            command_id=command_id,
        )
        self._invocations[invocation.id] = invocation
        return invocation

    def _context(self, invocation_id: str) -> dict[str, GLib.Variant]:
        invocation = self._invocations.get(invocation_id)
        if invocation is None:
            raise _UnknownInvocation(invocation_id)
        return invocation.context()

    def _apply_result(
        self,
        invocation_id: str,
        expected_revision: int,
        replacement: str,
    ) -> dict[str, GLib.Variant]:
        invocation = self._invocations.get(invocation_id)
        if invocation is None:
            raise _UnknownInvocation(invocation_id)
        if invocation.output == "new-instance":
            raise ValueError(
                "new-instance invocations do not accept ApplyResult"
            )
        if self.read_only:
            raise _ReadOnly("plugin results are disabled in read-only mode")
        if "\x00" in replacement:
            raise ValueError("replacement contains a NUL byte")
        if len(replacement) > MAX_PLUGIN_RESULT_CHARS:
            raise ValueError("replacement is too large")
        if expected_revision != invocation.revision:
            raise _Conflict(
                f"stale invocation revision: expected {expected_revision}, "
                f"invocation has {invocation.revision}"
            )

        window = self._agent.plugin_window(invocation.window_id)
        if window.agent_document_id != invocation.document_id:
            raise _Conflict("the invocation document is no longer open")
        self._agent.plugin_check_revision(window, expected_revision)

        if invocation.output == "replace-selection":
            start, end = invocation.target_start, invocation.target_end
            selection_start = start
            selection_end = start + len(replacement)
        else:
            start = end = invocation.target_end
            selection_start = start
            selection_end = start + len(replacement)
        edit = editing.TextEdit(
            start=start,
            end=end,
            replacement=replacement,
            selection_start=selection_start,
            selection_end=selection_end,
        )
        result = self._agent.plugin_apply_edit(
            window, edit, kind=f"plugin_{invocation.output}"
        )
        result.update(
            {
                "invocation_id": _s(invocation.id),
                "plugin_id": _s(invocation.plugin_id),
                "command_id": _s(invocation.command_id),
                "output": _s(invocation.output),
                "applied": _b(True),
            }
        )
        self._invocations.pop(invocation_id, None)
        self._applied.add(invocation_id)
        return result


class _UnknownInvocation(ValueError):
    pass


class _ReadOnly(ValueError):
    pass