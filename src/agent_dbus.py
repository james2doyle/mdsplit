# SPDX-License-Identifier: MIT

"""Versioned native D-Bus agent interface for MD Split.

Phase 1 registers a stable canonical D-Bus interface XML on the app-owned
session-bus object. Phase 2 implements read-only Agent1 methods. No GTK work is
performed on a worker thread; `Gio.DBusConnection.register_object` dispatches
methods on the app main context. No screenshots, shell, arbitrary D-Bus, remote
transport, or hidden dialogs are used.
"""

from __future__ import annotations

import gettext
import json
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")

from gi.repository import Gio, GLib

from . import APP_ID, editing, exporting, fileio, formatting
from .document import reading_time_minutes
from .exporting import render_html
from .markdown_parser import create_parser
from .paths import document_root, ensure_file_extension

_ = gettext.gettext

if TYPE_CHECKING:
    from .main import MdSplitApplication
    from .window import MdSplitWindow

AGENT_INTERFACE_NAME = f"{APP_ID}.Agent1"
AGENT_INTERFACE_VERSION = 1
AGENT_OBJECT_PATH = "/io/github/james2doyle/MdSplit/agent"
AGENT_XML_RESOURCE = "/io/github/james2doyle/MdSplit/agent_dbus.xml"
APP_OBJECT_PATH = "/" + APP_ID.replace(".", "/")
ORG_GTK_ACTIONS_IFACE = "org.gtk.Actions"
ORG_GTK_APPLICATION_IFACE = "org.gtk.Application"
ORG_FDO_APPLICATION_IFACE = "org.freedesktop.Application"

CONFLICT_ERROR = f"{AGENT_INTERFACE_NAME}.Error.Conflict"
READ_ONLY_ERROR = f"{AGENT_INTERFACE_NAME}.Error.ReadOnly"
PATH_DENIED_ERROR = f"{AGENT_INTERFACE_NAME}.Error.PathDenied"

READ_ONLY_ENV = "MD_SPLIT_AGENT_READ_ONLY"
_TRUE_VALUES = {"1", "true", "yes", "on"}

ORG_DBUS_INVALID_ARGS = "org.freedesktop.DBus.Error.InvalidArgs"
ORG_DBUS_UNKNOWN_OBJECT = "org.freedesktop.DBus.Error.UnknownObject"
ORG_DBUS_UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"
ORG_DBUS_FAILED = "org.freedesktop.DBus.Error.Failed"
ORG_DBUS_TIMEOUT = "org.freedesktop.DBus.Error.Timeout"

READ_ONLY_METHODS = frozenset(
    {
        "GetStatus",
        "ListWindows",
        "GetDocument",
        "GetSelection",
        "GetRendered",
        "FormatPreview",
    }
)

MUTATION_METHODS = frozenset(
    {
        "ReplaceRange",
        "SetText",
        "ApplyEdit",
        "Undo",
        "Redo",
        "FormatApply",
        "Save",
        "SaveAs",
        "ExportHtml",
        "ExportPdf",
        "SetViewMode",
    }
)

RENDERED_FORMATS = frozenset({"html", "markdown", "tokens"})


def _read_only_from_env() -> bool:
    return os.environ.get(READ_ONLY_ENV, "").strip().lower() in _TRUE_VALUES


def _interface_info() -> Gio.DBusInterfaceInfo:
    data = Gio.resources_lookup_data(
        AGENT_XML_RESOURCE, Gio.ResourceLookupFlags.NONE
    ).get_data()
    xml = bytes(data).decode("utf-8")
    node = Gio.DBusNodeInfo.new_for_xml(xml)
    info = node.lookup_interface(AGENT_INTERFACE_NAME)
    if info is None:  # pragma: no cover - packaged XML invariant
        raise RuntimeError(f"missing D-Bus interface {AGENT_INTERFACE_NAME}")
    return info


def _s(value: Any) -> GLib.Variant:
    return GLib.Variant("s", "" if value is None else str(value))


def _b(value: Any) -> GLib.Variant:
    return GLib.Variant("b", bool(value))


def _u(value: Any) -> GLib.Variant:
    return GLib.Variant("u", max(0, int(value)))


def _asv(value: dict[str, Any]) -> GLib.Variant:
    return GLib.Variant("a{sv}", value)


class AgentDBusInterface:
    """Canonical `io.github.james2doyle.MdSplit.Agent1` D-Bus registration."""

    def __init__(self, app: MdSplitApplication) -> None:
        self._app = app
        self._info = _interface_info()
        self._read_only = _read_only_from_env()
        self._registration_id = 0
        self._connection: Gio.DBusConnection | None = None
        self._object_path = ""

    @property
    def read_only(self) -> bool:
        return self._read_only

    def register(
        self, connection: Gio.DBusConnection, object_path: str
    ) -> bool:
        """Register object before GApplication acquires its well-known name."""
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
        if method_name in MUTATION_METHODS:
            self._on_mutation(method_name, parameters, invocation)
            return

        try:
            if method_name == "GetStatus":
                invocation.return_value(GLib.Variant("(a{sv})", [self._status()]))
            elif method_name == "ListWindows":
                invocation.return_value(
                    GLib.Variant("(aa{sv})", [self._list_windows()])
                )
            elif method_name == "GetDocument":
                window_id = _required_window_id(parameters)
                window = self._find_window(window_id)
                invocation.return_value(
                    GLib.Variant("(a{sv})", [self._document_snapshot(window)])
                )
            elif method_name == "GetSelection":
                window_id = _required_window_id(parameters)
                window = self._find_window(window_id)
                invocation.return_value(
                    GLib.Variant("(a{sv})", [self._selection_snapshot(window)])
                )
            elif method_name == "GetRendered":
                values = parameters.unpack()
                window_id = _window_id_from(values)
                rendered_format = _rendered_format_from(values)
                window = self._find_window(window_id)
                invocation.return_value(
                    GLib.Variant(
                        "(a{sv})",
                        [self._rendered_snapshot(window, rendered_format)],
                    )
                )
            elif method_name == "FormatPreview":
                values = parameters.unpack()
                window = self._find_window(_window_id_from(values))
                scope = _format_scope(_arg_str(values, 1, "scope", "document"))
                invocation.return_value(
                    GLib.Variant("(a{sv})", [_format_preview_variant(window, scope)])
                )
            else:  # pragma: no cover - READ_ONLY_METHODS invariant
                invocation.return_dbus_error(
                    ORG_DBUS_UNKNOWN_METHOD, method_name
                )
        except _UnknownWindow as error:
            invocation.return_dbus_error(ORG_DBUS_UNKNOWN_OBJECT, str(error))
        except ValueError as error:
            invocation.return_dbus_error(ORG_DBUS_INVALID_ARGS, str(error))
        except GLib.Error as error:
            invocation.return_dbus_error(ORG_DBUS_FAILED, error.message)
        except Exception as error:  # noqa: BLE001 - structured D-Bus boundary
            invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))

    def _on_mutation(
        self,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        """Apply one revision-checked edit on the GTK main loop."""
        if self._read_only:
            invocation.return_dbus_error(
                READ_ONLY_ERROR,
                "Agent1 read-only mode rejects mutation methods",
            )
            return

        try:
            values = parameters.unpack()
            window = self._find_window(
                _window_id_from(values),
                auto_preview=method_name != "SetViewMode",
            )
            if method_name == "ReplaceRange":
                result = self._apply_replace_range(window, values)
            elif method_name == "SetText":
                result = self._apply_set_text(window, values)
            elif method_name == "ApplyEdit":
                result = self._apply_edit_method(window, values)
            elif method_name in {"Undo", "Redo"}:
                result = self._apply_undo_redo(window, redo=method_name == "Redo")
            elif method_name == "FormatApply":
                result = self._apply_format_method(window, values)
            elif method_name in {"Save", "SaveAs"}:
                self._on_save(method_name, window, values, invocation)
                return
            elif method_name in {"ExportHtml", "ExportPdf"}:
                self._on_export(method_name, window, values, invocation)
                return
            elif method_name == "SetViewMode":
                result = self._apply_set_view_mode(window, values)
            else:  # pragma: no cover - MUTATION_METHODS invariant
                invocation.return_dbus_error(ORG_DBUS_UNKNOWN_METHOD, method_name)
                return
            invocation.return_value(GLib.Variant("(a{sv})", [result]))
            if method_name in {"ReplaceRange", "SetText", "ApplyEdit", "Undo", "Redo", "FormatApply"}:
                self._emit_signal("DocumentChanged", result)
            self._emit_signal("OperationFinished", result)
        except _Conflict as error:
            invocation.return_dbus_error(CONFLICT_ERROR, str(error))
        except _UnknownWindow as error:
            invocation.return_dbus_error(ORG_DBUS_UNKNOWN_OBJECT, str(error))
        except ValueError as error:
            invocation.return_dbus_error(ORG_DBUS_INVALID_ARGS, str(error))
        except GLib.Error as error:
            invocation.return_dbus_error(ORG_DBUS_FAILED, error.message)
        except Exception as error:  # noqa: BLE001 - structured D-Bus boundary
            invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))

    def _apply_replace_range(
        self, window: MdSplitWindow, values: tuple[Any, ...] | list[Any] | dict[str, Any]
    ) -> dict[str, GLib.Variant]:
        start = _arg_u(values, 1, "start", 0)
        end = _arg_u(values, 2, "end", start)
        replacement = _arg_str(values, 3, "replacement", "")
        self._check_revision(window, _arg_u(values, 4, "expected_revision", 0))
        text = window.get_text()
        if start > end:
            raise ValueError("start must be <= end")
        if end > len(text):
            raise ValueError("end is past end of document")
        edit = editing.TextEdit(
            start=start,
            end=end,
            replacement=replacement,
            selection_start=start,
            selection_end=start + len(replacement),
        )
        return self._apply_agent_edit(window, edit, kind="replace_range")

    def _apply_set_text(
        self, window: MdSplitWindow, values: tuple[Any, ...] | list[Any] | dict[str, Any]
    ) -> dict[str, GLib.Variant]:
        text = _arg_str(values, 1, "text", "")
        self._check_revision(window, _arg_u(values, 2, "expected_revision", 0))
        old_length = len(window.get_text())
        edit = editing.TextEdit(
            start=0,
            end=old_length,
            replacement=text,
            selection_start=0,
            selection_end=0,
        )
        return self._apply_agent_edit(window, edit, kind="set_text")

    def _apply_edit_method(
        self, window: MdSplitWindow, values: tuple[Any, ...] | list[Any] | dict[str, Any]
    ) -> dict[str, GLib.Variant]:
        edit_values = _arg(values, 1, "edit", {})
        if not isinstance(edit_values, dict):
            raise ValueError("edit must be a{sv}")
        self._check_revision(window, _arg_u(values, 2, "expected_revision", 0))
        kind = str(edit_values.get("kind", "replace_range"))
        text = window.get_text()
        match_count = 0

        if kind in {"replace_range", "replace", "text_edit"}:
            start = _dict_u(edit_values, "start", 0)
            end = _dict_u(edit_values, "end", start)
            if start > end or end > len(text):
                raise ValueError("invalid edit range")
            replacement = _dict_str(edit_values, "replacement", "")
            edit = editing.TextEdit(
                start=start,
                end=end,
                replacement=replacement,
                selection_start=_dict_u(edit_values, "selection_start", start),
                selection_end=_dict_u(edit_values, "selection_end", start + len(replacement)),
            )
        elif kind in {"format_inline", "format-bold", "format-italic", "format-underline"}:
            start = _dict_u(edit_values, "start", 0)
            end = _dict_u(edit_values, "end", start)
            if kind == "format-bold":
                marker_open = marker_close = "**"
            elif kind == "format-italic":
                marker_open = marker_close = "*"
            elif kind == "format-underline":
                marker_open = "<u>"
                marker_close = "</u>"
            else:
                marker_open = _dict_str(edit_values, "marker_open", "**")
                marker_close = _dict_str(edit_values, "marker_close", marker_open)
            edit = editing.format_inline(text, start, end, marker_open, marker_close)
        elif kind in {"format_code", "format-code"}:
            edit = editing.format_code(text, _dict_u(edit_values, "start", 0), _dict_u(edit_values, "end", 0))
        elif kind in {"toggle_blockquote", "format_blockquote", "format-blockquote"}:
            edit = editing.toggle_blockquote(text, _dict_u(edit_values, "start", 0), _dict_u(edit_values, "end", 0))
        elif kind == "insert_link":
            edit = editing.insert_link(
                text,
                _dict_u(edit_values, "start", 0),
                _dict_u(edit_values, "end", 0),
                _dict_str(
                    edit_values,
                    "destination",
                    _dict_str(edit_values, "link", ""),
                ),
            )
        elif kind == "insert_image":
            edit = editing.insert_image(
                text,
                _dict_u(edit_values, "start", 0),
                _dict_u(edit_values, "end", 0),
                _dict_str(edit_values, "destination", _dict_str(edit_values, "source", "")),
            )
        elif kind == "move_lines":
            direction = _dict_int(edit_values, "direction", -1)
            if direction not in {-1, 1}:
                raise ValueError("direction must be -1 or 1")
            edit = editing.move_lines(
                text,
                _dict_u(edit_values, "start", 0),
                _dict_u(edit_values, "end", 0),
                direction,
            )
        elif kind == "toggle_task":
            toggled = editing.toggle_task(text, _dict_u(edit_values, "cursor", _dict_u(edit_values, "start", 0)))
            if toggled is None:
                raise ValueError("toggle_task could not find a task")
            edit = toggled
        elif kind == "replace_all":
            query = editing.SearchQuery(
                text=_dict_str(edit_values, "query", _dict_str(edit_values, "text", "")),
                match_case=_dict_b(edit_values, "match_case", False),
                whole_word=_dict_b(edit_values, "whole_word", False),
                regex=_dict_b(edit_values, "regex", False),
            )
            new_text, match_count = editing.replace_all_text(text, query, _dict_str(edit_values, "replacement", ""))
            edit = editing.TextEdit(0, len(text), new_text, 0, 0)
        else:
            raise ValueError(f"unknown edit kind {kind!r}")

        if edit is None:
            raise ValueError(f"{kind} could not be applied")
        return self._apply_agent_edit(window, edit, kind=kind, match_count=match_count)

    def _apply_undo_redo(self, window: MdSplitWindow, *, redo: bool) -> dict[str, GLib.Variant]:
        buffer = window._buffer
        can_change = buffer.get_can_redo() if redo else buffer.get_can_undo()
        if not can_change:
            return self._agent_result(window, changed=False, kind="redo" if redo else "undo")
        before_revision = window.document.revision
        buffer.redo() if redo else buffer.undo()
        return self._agent_result(
            window,
            changed=window.document.revision != before_revision,
            kind="redo" if redo else "undo",
            before_revision=before_revision,
        )

    def _apply_format_method(
        self, window: MdSplitWindow, values: tuple[Any, ...] | list[Any] | dict[str, Any]
    ) -> dict[str, GLib.Variant]:
        scope = _format_scope(_arg_str(values, 1, "scope", "document"))
        self._check_revision(window, _arg_u(values, 2, "expected_revision", 0))
        preview = _format_preview(window, scope)
        if not preview["changed"]:
            return self._agent_result(window, changed=False, kind="format_apply", changed_lines=preview["changed_lines"])
        before_revision = window.document.revision
        window._apply_format(scope, preview["formatted"], preview["start"], preview["end"], notify=False)
        return self._agent_result(
            window,
            changed=window.document.revision != before_revision,
            kind="format_apply",
            changed_lines=preview["changed_lines"],
            before_revision=before_revision,
        )

    def _apply_set_view_mode(
        self, window: MdSplitWindow, values: tuple[Any, ...] | list[Any] | dict[str, Any]
    ) -> dict[str, GLib.Variant]:
        mode = _arg_str(values, 1, "mode", "both")
        if mode not in {"both", "source", "preview"}:
            raise ValueError("mode must be one of 'both', 'source', 'preview'")
        before_revision = window.document.revision
        # Agent view changes stay in this window; the user's `view-mode`
        # setting is not rewritten.
        window.set_view_mode(mode, persist=False)
        return self._agent_result(
            window,
            changed=True,
            kind="set_view_mode",
            before_revision=before_revision,
        ) | {"view_mode": _s(window.view_mode)}

    def _on_save(
        self,
        method_name: str,
        window: MdSplitWindow,
        values: tuple[Any, ...] | list[Any] | dict[str, Any],
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        """Run existing serialized save queue; return only after completion."""
        try:
            if method_name == "Save":
                self._check_revision(window, _arg_u(values, 1, "expected_revision", 0))
                expected_etag = _arg_str(values, 2, "expected_etag", "")
                actual_etag = window.document.etag or ""
                if expected_etag and expected_etag != actual_etag:
                    raise _Conflict(f"stale etag: expected {expected_etag!r}, current {actual_etag!r}")
                output = window.document.file
                if output is None:
                    raise _PathDenied("Save requires a file-backed document; use SaveAs")
            else:
                self._check_revision(window, _arg_u(values, 3, "expected_revision", 0))
                output = _local_output_file(_arg_str(values, 1, "output_uri", ""), extension="md")
                if not _arg_b(values, 2, "overwrite", False) and output.query_exists(None):
                    raise _PathDenied(f"output exists and overwrite=false: {output.get_uri()}")
                _ensure_parent(output)

            before_revision = window.document.revision
            format_on_save = window.settings.get_boolean("format-on-save")
            answered = False

            def finished() -> None:
                nonlocal answered
                if answered:
                    return
                answered = True
                result = self._agent_persistence_result(
                    window,
                    kind=method_name,
                    saved=True,
                    output=output,
                    before_revision=before_revision,
                    format_on_save=format_on_save,
                )
                invocation.return_value(GLib.Variant("(a{sv})", [result]))
                self._emit_signal("SaveFinished", result)
                self._emit_signal("OperationFinished", result)

            def failed(error: Exception) -> None:
                nonlocal answered
                if answered:
                    return
                answered = True
                conflict = _is_wrong_etag(error)
                invocation.return_dbus_error(
                    CONFLICT_ERROR if conflict else ORG_DBUS_FAILED,
                    str(error),
                )

            def abandoned(reason: str, error: Exception | None = None) -> None:
                """Answer instead of leaving the caller waiting on a dropped save."""
                nonlocal answered
                if answered:
                    return
                answered = True
                if error is not None:
                    invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))
                else:
                    invocation.return_dbus_error(
                        CONFLICT_ERROR, f"save abandoned: {reason}"
                    )

            window._write_file(output, finished, failed, abandoned)
        except _Conflict as error:
            invocation.return_dbus_error(CONFLICT_ERROR, str(error))
        except _PathDenied as error:
            invocation.return_dbus_error(PATH_DENIED_ERROR, str(error))
        except _UnknownWindow as error:
            invocation.return_dbus_error(ORG_DBUS_UNKNOWN_OBJECT, str(error))
        except ValueError as error:
            invocation.return_dbus_error(ORG_DBUS_INVALID_ARGS, str(error))
        except GLib.Error as error:
            invocation.return_dbus_error(ORG_DBUS_FAILED, error.message)
        except Exception as error:  # noqa: BLE001 - structured D-Bus boundary
            invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))

    def _on_export(
        self,
        method_name: str,
        window: MdSplitWindow,
        values: tuple[Any, ...] | list[Any] | dict[str, Any],
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        """No-dialog export; return after render + atomic write completion."""
        try:
            output_uri = _arg_str(values, 1, "output_uri", "")
            overwrite = _arg_b(values, 2, "overwrite", False)
            if method_name == "ExportHtml":
                output = _local_output_file(output_uri, extension="html")
            else:
                output = _local_output_file(output_uri, extension="pdf")
            output_path = output.get_path()
            if output_path is None:
                raise _PathDenied("export output must be a local file")
            if not overwrite and output.query_exists(None):
                raise _PathDenied(f"output exists and overwrite=false: {output.get_uri()}")
            _ensure_parent(output)
            document = window.document
            text = window.get_text()
            title = Path(document.display_name).stem
            base_dir = document.directory
            base_file = document.file
            revision = document.revision
            document_id = window.agent_document_id
            window_id = window.agent_window_id
            kind = method_name
            format_name = "html" if method_name == "ExportHtml" else "pdf"
            base_font_size = float(window.settings.get_int("export-font-size"))

            def succeed() -> None:
                result = {
                    "exported": _b(True),
                    "saved": _b(True),
                    "kind": _s(kind),
                    "format": _s(format_name),
                    "output_uri": _s(output.get_uri()),
                    "output_path": _s(output_path or ""),
                    "document_path": _s(document.path_or_uri or ""),
                    "document_id": _s(document_id),
                    "window_id": _s(window_id),
                    "revision": _u(revision),
                    "document_revision": _u(revision),
                    "saved_text": _s(text),
                    "render_revision": _u(revision),
                }
                invocation.return_value(GLib.Variant("(a{sv})", [result]))
                self._emit_signal("OperationFinished", result)

            def fail(error: Exception) -> None:
                invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))

            if method_name == "ExportHtml":
                def produce_html() -> None:
                    try:
                        content = render_html(text, title=title, base_dir=base_dir, base_file=base_file)
                        # Return to main loop before touching async GIO.
                        GLib.idle_add(_write_html_completion, output, content)
                    except Exception as error:  # noqa: BLE001
                        GLib.idle_add(fail, error)

                def _write_html_completion(file: Gio.File, content: str) -> bool:
                    fileio.save_text_async(file, content, lambda error, _etag: _html_written(error))
                    return False

                def _html_written(error: Exception | None) -> None:
                    if error is not None:
                        fail(error)
                    else:
                        succeed()

                threading.Thread(target=produce_html, daemon=True, name="md-split-agent-export-html").start()
            else:
                def produce_pdf() -> None:
                    try:
                        # `write_pdf` uses Cairo/Pango and atomic os.replace.
                        exporting.write_pdf(
                            text,
                            output_path or "",
                            title=title,
                            base_dir=base_dir,
                            base_file=base_file,
                            base_font_size=base_font_size,
                        )
                    except Exception as error:  # noqa: BLE001
                        GLib.idle_add(fail, error)
                        return
                    GLib.idle_add(succeed)

                threading.Thread(target=produce_pdf, daemon=True, name="md-split-agent-export-pdf").start()
        except _PathDenied as error:
            invocation.return_dbus_error(PATH_DENIED_ERROR, str(error))
        except ValueError as error:
            invocation.return_dbus_error(ORG_DBUS_INVALID_ARGS, str(error))
        except GLib.Error as error:
            invocation.return_dbus_error(ORG_DBUS_FAILED, error.message)
        except Exception as error:  # noqa: BLE001 - structured D-Bus boundary
            invocation.return_dbus_error(ORG_DBUS_FAILED, str(error))

    def _agent_persistence_result(
        self,
        window: MdSplitWindow,
        *,
        kind: str,
        saved: bool,
        output: Gio.File,
        before_revision: int,
        format_on_save: bool = False,
    ) -> dict[str, GLib.Variant]:
        document = window.document
        return {
            "saved": _b(saved),
            "kind": _s(kind),
            "changed": _b(document.revision != before_revision),
            "window_id": _s(window.agent_window_id),
            "document_id": _s(window.agent_document_id),
            "output_uri": _s(output.get_uri()),
            "output_path": _s(output.get_path() or ""),
            "document_path": _s(document.file.get_path() or "" if document.file else ""),
            "document_uri": _s(document.file.get_uri() or "" if document.file else ""),
            "etag": _s(document.etag or ""),
            "revision": _u(document.revision),
            "document_revision": _u(document.revision),
            "before_revision": _u(before_revision),
            "saved_text": _s(document.saved_text),
            "dirty": _b(document.is_dirty),
            "format_on_save": _b(format_on_save),
            "formatted_on_save": _b(format_on_save),
            "file_exists": _b(output.query_exists(None)),
        }

    def _apply_agent_edit(
        self,
        window: MdSplitWindow,
        edit: editing.TextEdit,
        *,
        kind: str,
        match_count: int = 0,
    ) -> dict[str, GLib.Variant]:
        before_revision = window.document.revision
        window._apply_text_edit(edit)
        return self._agent_result(
            window,
            changed=window.document.revision != before_revision,
            kind=kind,
            match_count=match_count,
            before_revision=before_revision,
        )

    # -- plugin bridge ---------------------------------------------------
    # Plugin1 reuses the same snapshot/edit paths but must not trigger the
    # agent-specific "switch to preview-only" behavior.

    def plugin_window(self, window_id: str) -> MdSplitWindow:
        return self._find_window(window_id, auto_preview=False)

    def plugin_context(self, window: MdSplitWindow) -> dict[str, GLib.Variant]:
        return self._document_snapshot(window)

    def plugin_check_revision(
        self, window: MdSplitWindow, expected_revision: int
    ) -> None:
        self._check_revision(window, expected_revision)

    def plugin_apply_edit(
        self,
        window: MdSplitWindow,
        edit: editing.TextEdit,
        *,
        kind: str,
    ) -> dict[str, GLib.Variant]:
        return self._apply_agent_edit(window, edit, kind=kind)

    def _agent_result(
        self,
        window: MdSplitWindow,
        *,
        changed: bool,
        kind: str,
        match_count: int = 0,
        changed_lines: int = 0,
        before_revision: int | None = None,
    ) -> dict[str, GLib.Variant]:
        result = {
            "changed": _b(changed),
            "kind": _s(kind),
            "window_id": _s(window.agent_window_id),
            "document_id": _s(window.agent_document_id),
            "match_count": _u(match_count),
            "changed_lines": _u(changed_lines),
            "revision": _u(window.document.revision),
            "document_revision": _u(window.document.revision),
            "before_revision": _u(before_revision if before_revision is not None else window.document.revision),
            "dirty": _b(window.document.is_dirty),
            **self._selection_variant_fields(window),
        }
        return result

    def _emit_signal(self, name: str, payload: dict[str, GLib.Variant]) -> None:
        """Emit a canonical Agent1 signal; no-op if not registered."""
        if self._connection is None or not self._object_path:
            return
        try:
            self._connection.emit_signal(
                None,
                self._object_path,
                AGENT_INTERFACE_NAME,
                name,
                GLib.Variant("(a{sv})", [payload]),
            )
        except GLib.Error:
            pass

    def _check_revision(self, window: MdSplitWindow, expected_revision: int) -> None:
        actual = window.document.revision
        if expected_revision != actual:
            raise _Conflict(
                f"stale revision: expected {expected_revision}, current {actual}"
            )

    def _on_get_property(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        property_name: str,
    ) -> GLib.Variant | None:
        if property_name == "Version":
            return _u(AGENT_INTERFACE_VERSION)
        if property_name == "ReadOnly":
            return _b(self._read_only)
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

    # -- windows ---------------------------------------------------------

    def _windows(self) -> list[MdSplitWindow]:
        return [
            window
            for window in self._app.get_windows()
            if getattr(window, "agent_window_id", None)
        ]

    def _find_window(
        self, window_id: str, *, auto_preview: bool = True
    ) -> MdSplitWindow:
        for window in self._windows():
            if window.agent_window_id == window_id:
                if auto_preview:
                    self._ensure_preview_only(window)
                return window
        raise _UnknownWindow(window_id)

    def _ensure_preview_only(self, window: MdSplitWindow) -> None:
        """Show only the preview pane the first time an agent drives a window.

        The source pane is not relevant to an agent, so the first window-scoped
        call switches that window to preview-only, once. An explicit
        `SetViewMode` is never overridden, and read-only mode is left alone
        because it promises no view change.
        """
        if self._read_only or getattr(window, "_agent_preview_applied", False):
            return
        window._agent_preview_applied = True
        if window.view_mode != "preview":
            window.set_view_mode("preview", persist=False)

    def _list_windows(self) -> list[dict[str, GLib.Variant]]:
        active = self._app.props.active_window
        return [
            self._window_summary(window, active=window is active)
            for window in self._windows()
        ]

    def _window_summary(
        self, window: MdSplitWindow, *, active: bool
    ) -> dict[str, GLib.Variant]:
        document = window.document
        return {
            "window_id": _s(window.agent_window_id),
            "document_id": _s(window.agent_document_id),
            "title": _s(window.get_title()),
            "display_name": _s(document.display_name),
            "path": _s(document.path_or_uri or ""),
            "dirty": _b(document.is_dirty),
            "revision": _u(document.revision),
            "etag": _s(document.etag or ""),
            "view_mode": _s(window.view_mode),
            "active": _b(active),
            "render_status": _s(window.preview.render_status),
        }

    def _status(self) -> dict[str, GLib.Variant]:
        app = self._app
        active = app.props.active_window
        settings = app.settings
        windows = self._windows()
        active_id = getattr(active, "agent_window_id", "") if active else ""
        return {
            "application_id": _s(app.get_application_id()),
            "application_name": _s("MD Split"),
            "version": _s(getattr(app, "version", "")),
            "agent_interface": _s(AGENT_INTERFACE_NAME),
            "agent_version": _u(AGENT_INTERFACE_VERSION),
            "agent_object_path": _s(AGENT_OBJECT_PATH),
            "session_bus": _b(True),
            "local_file_only": _b(True),
            "read_only": _b(self._read_only),
            "read_only_env": _s(READ_ONLY_ENV),
            "window_count": _u(len(windows)),
            "active_window_id": _s(active_id),
            "view_mode": _s(getattr(active, "view_mode", settings.get_string("view-mode")) if active else settings.get_string("view-mode")),
            "format_on_save": _b(settings.get_boolean("format-on-save")),
            "remote_images": _b(settings.get_boolean("remote-images")),
            "org_gtk_actions": _s("org.gtk.Actions"),
            "org_gtk_application": _s("org.gtk.Application"),
            "org_freedesktop_application": _s("org.freedesktop.Application"),
            "render_status": _s(getattr(active.preview, "render_status", "none") if active else "none"),
        }

    # -- snapshots -------------------------------------------------------

    def _document_snapshot(
        self, window: MdSplitWindow
    ) -> dict[str, GLib.Variant]:
        document = window.document
        file = document.file
        text = window.get_text()
        local_path = file.get_path() if file is not None else None
        file_uri = file.get_uri() if file is not None else None
        file_name = file.get_parse_name() if file is not None else None
        root = document_root(document.directory, file)
        return {
            **self._window_summary(window, active=self._app.props.active_window is window),
            "text": _s(text),
            "saved_text": _s(document.saved_text),
            "dirty": _b(document.is_dirty),
            "revision": _u(document.revision),
            "document_revision": _u(document.revision),
            "document_epoch": _u(getattr(window, "_document_epoch", 0)),
            "etag": _s(document.etag or ""),
            "path": _s(document.path_or_uri or ""),
            "path_or_uri": _s(document.path_or_uri or ""),
            "local_path": _s(local_path or ""),
            "file_uri": _s(file_uri or ""),
            "file_name": _s(file_name or document.display_name),
            "directory": _s(str(document.directory) if document.directory else ""),
            "document_root": _s(str(root) if root else ""),
            "file_exists": _b(file.query_exists(None) if file is not None else False),
            "word_count": _u(document.word_count),
            "character_count": _u(len(text)),
            "reading_time_minutes": _u(reading_time_minutes(text)),
            "view_mode": _s(window.view_mode),
            "render_status": _s(window.preview.render_status),
            "render_revision": _u(document.revision),
            "rendered_text": _s(getattr(window, "_preview_text", None) or ""),
            "save_active": _b(getattr(window, "_save_active", False)),
            "save_queue_length": _u(len(getattr(window, "_save_queue", []))),
            "external_change": GLib.Variant("a{sv}", self._external_change(window)),
            **self._selection_variant_fields(window),
        }

    def _selection_snapshot(
        self, window: MdSplitWindow
    ) -> dict[str, GLib.Variant]:
        return {
            "window_id": _s(window.agent_window_id),
            "document_id": _s(window.agent_document_id),
            "revision": _u(window.document.revision),
            "dirty": _b(window.document.is_dirty),
            **self._selection_variant_fields(window),
        }

    def _selection_variant_fields(
        self, window: MdSplitWindow
    ) -> dict[str, GLib.Variant]:
        buffer = window._buffer
        insert = buffer.get_iter_at_mark(buffer.get_insert())
        selection_bound = buffer.get_iter_at_mark(buffer.get_selection_bound())
        bounds = buffer.get_selection_bounds()
        if len(bounds) == 3:
            has_selection, start, end = bounds
        elif len(bounds) == 2:
            start, end = bounds
            has_selection = start.get_offset() != end.get_offset()
        else:
            has_selection = False
            start = end = insert
        if start.get_offset() > end.get_offset():
            start, end = end, start
        selected_text = buffer.get_text(start, end, True) if has_selection else ""
        return {
            "has_selection": _b(has_selection),
            "selected_text": _s(selected_text),
            "selection_start": _u(start.get_offset()),
            "selection_end": _u(end.get_offset()),
            "cursor": _u(insert.get_offset()),
            "cursor_offset": _u(insert.get_offset()),
            "cursor_line": _u(insert.get_line() + 1),
            "cursor_column": _u(insert.get_line_offset() + 1),
            "selection_bound": _u(selection_bound.get_offset()),
            "selection_start_line": _u(start.get_line() + 1),
            "selection_end_line": _u(end.get_line() + 1),
        }

    def _external_change(self, window: MdSplitWindow) -> dict[str, GLib.Variant]:
        return {
            "pending_kind": _s(getattr(window, "_pending_monitor_kind", "changed")),
            "dirty": _b(window.document.is_dirty),
            "etag": _s(window.document.etag or ""),
            "last_prompted_etag": _s(getattr(window, "_last_prompted_etag", None) or ""),
        }

    def _rendered_snapshot(
        self, window: MdSplitWindow, rendered_format: str
    ) -> dict[str, GLib.Variant]:
        document = window.document
        text = window.get_text()
        title = Path(document.display_name).stem
        if rendered_format == "html":
            rendered = render_html(
                text,
                title=title,
                base_dir=document.directory,
                base_file=document.file,
            )
            content_type = "text/html"
        elif rendered_format == "tokens":
            rendered = json.dumps(
                [token.as_dict() for token in create_parser().parse(text)],
                default=str,
            )
            content_type = "application/json"
        else:
            rendered = text
            content_type = "text/markdown"
        return {
            "window_id": _s(window.agent_window_id),
            "document_id": _s(window.agent_document_id),
            "format": _s(rendered_format),
            "content_type": _s(content_type),
            "rendered": _s(rendered),
            "rendered_text": _s(getattr(window, "_preview_text", None) or text),
            "render_status": _s(window.preview.render_status),
            "render_revision": _u(document.revision),
            "revision": _u(document.revision),
            # The on-screen preview is always a native GTK widget tree; this
            # payload is text, never a screenshot of it.
            "native_widget_tree": _b(True),
            "screenshot": _b(False),
        }


def _format_preview(window: MdSplitWindow, scope: str) -> dict[str, Any]:
    """Pure preview using existing formatter; no dialogs and no mutation."""
    buffer = window._buffer
    if scope == "selection":
        bounds = buffer.get_selection_bounds()
        if len(bounds) == 3:
            has_selection, start_iter, end_iter = bounds
        elif len(bounds) == 2:
            start_iter, end_iter = bounds
            has_selection = start_iter.get_offset() != end_iter.get_offset()
        else:
            has_selection = False
            start_iter = end_iter = buffer.get_iter_at_mark(buffer.get_insert())
        if not has_selection:
            source = window.get_text()
            start = 0
            end = len(source)
            scope = "document"
        else:
            source = buffer.get_text(start_iter, end_iter, True)
            start = start_iter.get_offset()
            end = end_iter.get_offset()
    else:
        source = window.get_text()
        start = 0
        end = len(source)
        scope = "document"

    formatted = formatting.format_markdown(
        source,
        ensure_final_newline=(scope == "document" or source.endswith("\n")),
    )
    summary = formatting.summarize_changes(source, formatted)
    return {
        "window_id": window.agent_window_id,
        "document_id": window.agent_document_id,
        "scope": scope,
        "source": source,
        "formatted": formatted,
        "changed": formatted != source,
        "changed_lines": summary.changed_lines,
        "diff": summary.preview,
        "start": start,
        "end": end,
        "requires_confirmation": summary.changed_lines > formatting.CONFIRM_CHANGE_LINES,
        "revision": window.document.revision,
    }


def _format_preview_variant(window: MdSplitWindow, scope: str) -> dict[str, GLib.Variant]:
    return _variantize(_format_preview(window, scope))


def _variantize(values: dict[str, Any]) -> dict[str, GLib.Variant]:
    result: dict[str, GLib.Variant] = {}
    for key, value in values.items():
        if isinstance(value, bool):
            result[key] = _b(value)
        elif isinstance(value, int):
            result[key] = _u(value)
        elif value is None:
            result[key] = _s("")
        else:
            result[key] = _s(value)
    return result


def _format_scope(scope: str) -> str:
    if scope not in {"document", "selection"}:
        raise ValueError("scope must be 'document' or 'selection'")
    return scope


def _arg(values: tuple[Any, ...] | list[Any] | dict[str, Any], index: int, key: str, default: Any = None) -> Any:
    if isinstance(values, dict):
        return values.get(key, default)
    if len(values) > index:
        return values[index]
    return default


def _arg_str(values: tuple[Any, ...] | list[Any] | dict[str, Any], index: int, key: str, default: str = "") -> str:
    value = _arg(values, index, key, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _arg_u(values: tuple[Any, ...] | list[Any] | dict[str, Any], index: int, key: str, default: int = 0) -> int:
    value = _arg(values, index, key, default)
    if value is None:
        value = default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an unsigned integer")
    if value < 0:
        raise ValueError(f"{key} must be an unsigned integer")
    return value


def _dict_str(values: dict[str, Any], key: str, default: str = "") -> str:
    value = values.get(key, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _dict_u(values: dict[str, Any], key: str, default: int = 0) -> int:
    value = values.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an unsigned integer")
    if value < 0:
        raise ValueError(f"{key} must be an unsigned integer")
    return value


def _dict_int(values: dict[str, Any], key: str, default: int = 0) -> int:
    value = values.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _dict_b(values: dict[str, Any], key: str, default: bool = False) -> bool:
    value = values.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


class _Conflict(ValueError):
    """Raised when expected_revision/expected_etag does not match."""


class _UnknownWindow(ValueError):
    """Raised when an explicit window_id does not match a live window."""


class _PathDenied(ValueError):
    """Raised when an agent output path is not local or cannot be written."""


def _required_window_id(parameters: GLib.Variant) -> str:
    values = parameters.unpack()
    return _window_id_from(values)


def _window_id_from(values: tuple[Any, ...] | list[Any] | dict[str, Any]) -> str:
    if isinstance(values, dict):
        raw = values.get("window_id", "")
    elif not values:
        raise ValueError("window_id is required")
    else:
        raw = values[0]
    if not isinstance(raw, str) or not raw:
        raise ValueError("window_id must be a non-empty string")
    return raw


def _rendered_format_from(
    values: tuple[Any, ...] | list[Any] | dict[str, Any],
) -> str:
    if isinstance(values, dict):
        raw = values.get("format", "html")
    elif len(values) >= 2:
        raw = values[1]
    else:
        raw = "html"
    if not isinstance(raw, str):
        raise ValueError("format must be a string")
    rendered_format = raw or "html"
    if rendered_format not in RENDERED_FORMATS:
        raise ValueError(
            f"format must be one of {sorted(RENDERED_FORMATS)}, got {rendered_format!r}"
        )
    return rendered_format


def _arg_b(
    values: tuple[Any, ...] | list[Any] | dict[str, Any],
    index: int,
    key: str,
    default: bool = False,
) -> bool:
    value = _arg(values, index, key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _is_wrong_etag(error: Exception) -> bool:
    matches = getattr(error, "matches", None)
    return bool(matches and matches(Gio.io_error_quark(), Gio.IOErrorEnum.WRONG_ETAG))


def _local_output_file(output_uri: str, *, extension: str) -> Gio.File:
    """Resolve a local output URI/path and append the required extension."""
    if not output_uri:
        raise _PathDenied("output_uri is required")
    try:
        if output_uri.startswith("file://"):
            file = Gio.File.new_for_uri(output_uri)
        elif "://" in output_uri:
            raise _PathDenied("agent outputs must be local file:// URIs or paths")
        else:
            file = Gio.File.new_for_path(output_uri)
    except GLib.Error as error:
        raise _PathDenied(str(error)) from error
    path = file.get_path()
    if path is None:
        raise _PathDenied("agent output must be a local file")
    resolved = Path(path).expanduser().resolve()
    target = ensure_file_extension(resolved, extension)
    return Gio.File.new_for_path(str(target))


def _ensure_parent(file: Gio.File) -> None:
    parent = file.get_parent()
    if parent is None:
        return
    try:
        parent.make_directory_with_parents(None)
    except GLib.Error as error:
        if not parent.query_exists(None):
            raise _PathDenied(f"cannot create output directory: {error.message}") from error


def _canonical_agent_xml() -> str:
    """Return the packaged canonical Agent1 D-Bus XML (single source)."""
    data = Gio.resources_lookup_data(
        AGENT_XML_RESOURCE, Gio.ResourceLookupFlags.NONE
    ).get_data()
    return bytes(data).decode("utf-8")


def _signature_line(arg: Gio.DBusArgInfo) -> str:
    return f"{arg.name} {arg.signature}"


PAYLOAD_ANNOTATION = "org.freedesktop.DBus.Description"


def _annotation_value(info: Gio.DBusMethodInfo | Gio.DBusSignalInfo) -> str:
    """Return the packaged payload-key description for a method or signal."""
    for annotation in info.annotations or []:
        if annotation.key == PAYLOAD_ANNOTATION:
            return annotation.value or ""
    return ""


def render_dbus_help() -> str:
    """Printable, translatable D-Bus agent help generated from canonical XML.

    No output is fabricated: method/signal/property data is read live from the
    packaged `agent_dbus.xml`; examples are minimal real `gdbus` invocations.
    """
    info = _interface_info()
    lines: list[str] = []

    lines.append(_("MD Split native D-Bus agent control"))
    lines.append("")
    lines.append(_("MD Split is native GTK 4 + libadwaita; no WebKit, no embedded browser, no web runtime."))
    lines.append(_("Cross-reference: `md_split --help` for ordinary CLI options."))
    lines.append("")

    lines.append(_("Application"))
    lines.append(_("  application id / bus name: %s") % APP_ID)
    lines.append(_("  bus: session bus only (no network D-Bus; no arbitrary D-Bus forwarding)"))
    lines.append(_("  application object path: %s") % APP_OBJECT_PATH)
    lines.append(_("  Agent1 object path: %s") % AGENT_OBJECT_PATH)
    lines.append(_("  Agent1 interface: %s (version %d)") % (AGENT_INTERFACE_NAME, AGENT_INTERFACE_VERSION))
    lines.append(_("  canonical XML resource: %s") % AGENT_XML_RESOURCE)
    lines.append(_("  source XML: src/agent_dbus.xml"))
    lines.append("")

    lines.append(_("Reused GTK/GApplication interfaces (application object path)"))
    lines.append(_("  %s: List, Describe, DescribeAll, Activate, SetState; signal Changed") % ORG_GTK_ACTIONS_IFACE)
    lines.append(_("  %s: Activate, Open, CommandLine; property Busy") % ORG_GTK_APPLICATION_IFACE)
    lines.append(_("  %s: Activate, Open, ActivateAction") % ORG_FDO_APPLICATION_IFACE)
    lines.append(_("  org.freedesktop.DBus.Properties / org.freedesktop.DBus.Introspectable / org.freedesktop.DBus.Peer"))
    lines.append("")

    lines.append(_("Properties"))
    for prop in info.properties:
        lines.append(f"  {prop.name} {prop.signature} ({_('read')})")
    lines.append("")

    lines.append(_("Methods (signature: name type; `u` = uint32, `s` = string, `b` = bool, `a{sv}` = string->variant dict)"))
    observe = _("read-only")
    mutation = _("mutation")
    mutation_methods = MUTATION_METHODS
    for method in info.methods:
        tag = mutation if method.name in mutation_methods else observe
        ins = ", ".join(_signature_line(a) for a in method.in_args) or _("(no in args)")
        outs = ", ".join(_signature_line(a) for a in method.out_args) or _("(no out args)")
        lines.append(f"  {method.name} [{tag}]")
        lines.append(f"    in: {ins}")
        lines.append(f"    out: {outs}")
        payload = _annotation_value(method)
        if payload:
            lines.append(f"    {_('payload')}: {payload}")
    lines.append("")

    lines.append(_("View mode"))
    lines.append(_("  The first window-scoped call switches that window to preview-only; the source pane is not relevant to an agent."))
    lines.append(_("  It happens once per window and does not change the view-mode setting. An explicit SetViewMode is never overridden."))
    lines.append(_("  Read-only mode never changes the view."))
    lines.append("")

    lines.append(_("Signals (no payloads are hidden; `a{sv}` payload keys are in the canonical XML annotations)"))
    for signal in info.signals:
        args = ", ".join(_signature_line(a) for a in signal.args) or _("(no args)")
        lines.append(f"  {signal.name}: {args}")
        payload = _annotation_value(signal)
        if payload:
            lines.append(f"    {_('payload')}: {payload}")
    lines.append("")

    lines.append(_("Structured errors (org.freedesktop.DBus.Error.* plus Agent1.Error.*)"))
    for error in (
        "org.freedesktop.DBus.Error.InvalidArgs",
        "org.freedesktop.DBus.Error.UnknownObject",
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.NotSupported",
        "org.freedesktop.DBus.Error.AccessDenied",
        "org.freedesktop.DBus.Error.Failed",
        "org.freedesktop.DBus.Error.Timeout",
        CONFLICT_ERROR,
        READ_ONLY_ERROR,
        PATH_DENIED_ERROR,
    ):
        lines.append(f"  {error}")
    lines.append("")
    lines.append(_("  Undeclared method names are rejected by GDBus with org.freedesktop.DBus.Error.UnknownMethod."))
    lines.append("")

    lines.append(_("Revision / ETag / conflict policy"))
    lines.append(_("  expected_revision is a uint32 document revision; Conflict on mismatch (no silent reload or overwrite)."))
    lines.append(_("  expected_etag is the current document ETag string (empty string = no caller check); Conflict on mismatch."))
    lines.append(_("  Gio.IOErrorEnum.WRONG_ETAG (file changed on disk) maps to Conflict; no silent overwrite."))
    lines.append(_("  Mutations dispatch on the GTK main loop; no GTK off-thread; saves are serialized; no false 'done'."))
    lines.append(_("  Local file:// output only; explicit `overwrite`; atomic replacement; parent dirs created; output path denial."))
    lines.append("")

    lines.append(_("Read-only mode / safety"))
    lines.append(_("  %(env)s=1 rejects every mutation method with %(error)s; read-only methods still work; no side effects.") % {"env": READ_ONLY_ENV, "error": READ_ONLY_ERROR})
    lines.append(_("  ReadOnly property reflects current mode. No shell. No arbitrary D-Bus. No secrets. No remote images by default."))
    lines.append(_("  No hidden dialogs. No file-dialog automation. No GUI automation / synthetic input. No external link auto-open."))
    lines.append(_("  No quit method on Agent1. Explicit overwrite; no silent overwrite. Per-run user permission via read-only mode."))
    lines.append(_("  Path denial (PathDenied); document-relative paths confined; no path escape; no runtime pip; no WebKit/wasm."))
    lines.append(_("  Per-run permission: read-only mode is opt-in per process; nothing persisted; app secrets are never exposed."))
    lines.append("")

    lines.append(_("Flatpak / session-bus notes"))
    lines.append(_("  Flatpak: session D-Bus name + D-Bus service + DBusActivatable; custom object registered before bus acquisition."))
    lines.append(_("  `md_split --gapplication-service` starts service mode; `flatpak run io.github.james2doyle.MdSplit --dbus-help`."))
    lines.append(_("  Flatpak `--socket=session-bus`; no arbitrary D-Bus forwarding; `--own-name` alone is insufficient; direct fallback `flatpak run --socket=session-bus io.github.james2doyle.MdSplit --gapplication-service`."))
    lines.append(_("  No extra filesystem; document portal preserved; no new runtime pip; no network D-Bus."))
    lines.append("")

    lines.append(_("Copy-paste examples (replace window-id / revision with values from ListWindows / GetDocument)"))
    app = APP_ID
    examples = [
        f"gdbus call --session --dest {app} --object-path {APP_OBJECT_PATH} --method {ORG_GTK_ACTIONS_IFACE}.DescribeAll",
        f"gdbus call --session --dest {app} --object-path {APP_OBJECT_PATH} --method {ORG_FDO_APPLICATION_IFACE}.Open \"['file:///tmp/note.md']\" \"{{}}\"",
        f"gdbus call --session --dest {app} --object-path {APP_OBJECT_PATH} --method {ORG_GTK_ACTIONS_IFACE}.Activate \"save\" \"[]\" \"{{}}\"",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.GetStatus",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.ListWindows",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.GetDocument \"window-id\"",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.ReplaceRange \"window-id\" 0 5 \"hello\" 1",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.SetText \"window-id\" \"new text\" 1",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.FormatPreview \"window-id\" \"document\"",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.FormatApply \"window-id\" \"document\" 1",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.Save \"window-id\" 1 \"\"",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.SaveAs \"window-id\" \"file:///tmp/note.md\" false 1",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.ExportHtml \"window-id\" \"file:///tmp/note.html\" false",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.ExportPdf \"window-id\" \"file:///tmp/note.pdf\" false",
        f"gdbus call --session --dest {app} --object-path {AGENT_OBJECT_PATH} --method {AGENT_INTERFACE_NAME}.SetViewMode \"window-id\" \"preview\"",
        f"gdbus monitor --session --dest {app} --object-path {AGENT_OBJECT_PATH}",
    ]
    for example in examples:
        lines.append(f"  {example}")
    lines.append("")

    lines.append(_("Canonical XML (source of truth; generated output above never drifts)"))
    lines.append(_canonical_agent_xml().strip())

    return "\n".join(lines) + "\n"
