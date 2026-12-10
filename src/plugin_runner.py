# SPDX-License-Identifier: MIT

"""Asynchronous, bounded process runner for context-menu plugins.

The runner never uses a shell and never touches GTK.  It launches the manifest
argv directly, pins a Plugin1 invocation, captures bounded stdout/stderr, and
reports completion on the GLib main context.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from gettext import gettext as _
from typing import Callable
from uuid import uuid4
from weakref import ref

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")

from gi.repository import Gio, GLib

from . import APP_ID
from .plugin_dbus import PLUGIN_OBJECT_PATH
from .plugins import PluginCommand, plugin_search_path

log = logging.getLogger(__name__)

MAX_OUTPUT_BYTES = 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024

_BASE_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_CACHE_HOME",
    "XDG_DATA_DIRS",
    "GI_TYPELIB_PATH",
    "LD_LIBRARY_PATH",
    "GSETTINGS_SCHEMA_DIR",
    "FLATPAK_ID",
    "APPDIR",
)


@dataclass(frozen=True)
class PluginRunResult:
    """Outcome delivered to the window after a plugin process exits."""

    job_id: str
    invocation_id: str
    plugin_id: str
    command_id: str
    title: str
    success: bool
    applied: bool
    message: str
    exit_status: int = 0
    stdout: str = ""
    stderr: str = ""
    output: str = ""


@dataclass
class _Job:
    id: str
    invocation_id: str
    command: PluginCommand
    window_ref: ref
    process: Gio.Subprocess
    cancellable: Gio.Cancellable
    callback: Callable[[PluginRunResult], None] | None = None
    timeout_id: int = 0
    stdout: bytearray = field(default_factory=bytearray)
    stderr: bytearray = field(default_factory=bytearray)
    stdout_done: bool = False
    stderr_done: bool = False
    exited: bool = False
    exit_ok: bool = False
    exit_status: int = 0
    timed_out: bool = False
    cancelled: bool = False
    limit_exceeded: bool = False
    read_error: str = ""
    finished: bool = False


class PluginRunner:
    """Owns plugin subprocesses for one application instance."""

    def __init__(self, app) -> None:
        self._app = app
        self._jobs: dict[str, _Job] = {}

    def run(
        self,
        window,
        command: PluginCommand,
        callback: Callable[[PluginRunResult], None] | None = None,
    ) -> str | None:
        """Start ``command`` for ``window`` and return its job id."""
        plugin_dbus = getattr(self._app, "plugin_dbus", None)
        if plugin_dbus is None:
            self._deliver_error(
                command,
                callback,
                _("Plugin D-Bus is not available"),
            )
            return None
        try:
            invocation = plugin_dbus.create_invocation_for_command(
                window, command
            )
        except Exception as error:  # noqa: BLE001 - runner boundary
            self._deliver_error(command, callback, str(error))
            return None

        flags = (
            Gio.SubprocessFlags.STDOUT_PIPE
            | Gio.SubprocessFlags.STDERR_PIPE
            | Gio.SubprocessFlags.SEARCH_PATH_FROM_ENVP
        )
        launcher = Gio.SubprocessLauncher.new(flags)
        launcher.set_cwd(str(command.plugin_dir))
        launcher.set_environ(self._environment(command, invocation))
        try:
            process = launcher.spawnv(list(command.argv))
        except GLib.Error as error:
            plugin_dbus.finish_invocation(invocation.id)
            self._deliver_error(
                command,
                callback,
                _("Could not start plugin: {error}").format(error=error.message),
                invocation_id=invocation.id,
            )
            return None

        job = _Job(
            id=uuid4().hex,
            invocation_id=invocation.id,
            command=command,
            window_ref=ref(window),
            process=process,
            cancellable=Gio.Cancellable(),
            callback=callback,
        )
        self._jobs[job.id] = job
        self._read_stream(job, process.get_stdout_pipe(), "stdout")
        self._read_stream(job, process.get_stderr_pipe(), "stderr")
        process.wait_check_async(
            job.cancellable, self._on_wait_finished, job
        )
        job.timeout_id = GLib.timeout_add_seconds(
            command.timeout, self._on_timeout, job
        )
        return job.id

    def cancel(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None or job.finished:
            return
        job.cancelled = True
        job.cancellable.cancel()
        job.process.force_exit()

    def cancel_for_window(self, window_id: str) -> None:
        for job_id, job in list(self._jobs.items()):
            window = job.window_ref()
            if window is None or getattr(window, "agent_window_id", "") == window_id:
                self.cancel(job_id)

    def shutdown(self) -> None:
        for job_id in list(self._jobs):
            self.cancel(job_id)
        self._jobs.clear()

    # -- environment -----------------------------------------------------

    def _environment(self, command: PluginCommand, invocation) -> list[str]:
        values: dict[str, str] = {}
        for name in _BASE_ENV:
            value = os.environ.get(name)
            if value is not None:
                values[name] = value
        for name in command.env:
            value = os.environ.get(name)
            if value is not None:
                values[name] = value
        values.setdefault("PATH", "/usr/bin:/bin")
        # Append ~/.local/bin ($XDG_BIN_HOME) when it exists: the Flatpak
        # sandbox PATH omits it, hiding per-user installs such as claude
        # even though --filesystem=home makes them runnable (issue #4).
        # Appending keeps runtime/system entries ahead of it.
        values["PATH"] = plugin_search_path(
            values.get("PATH") or "/usr/bin:/bin"
        )
        values.update(
            {
                "MD_SPLIT_BUS_NAME": APP_ID,
                "MD_SPLIT_OBJECT_PATH": PLUGIN_OBJECT_PATH,
                "MD_SPLIT_WINDOW_ID": invocation.window_id,
                "MD_SPLIT_DOCUMENT_ID": invocation.document_id,
                "MD_SPLIT_REVISION": str(invocation.revision),
                "MD_SPLIT_INVOCATION_ID": invocation.id,
                "MD_SPLIT_PLUGIN_ID": command.plugin_id,
                "MD_SPLIT_COMMAND_ID": command.id,
                "MD_SPLIT_PLUGIN_DIR": str(command.plugin_dir),
            }
        )
        return [
            f"{name}={value}"
            for name, value in values.items()
            if "\x00" not in value
        ]

    # -- process streams -------------------------------------------------

    def _read_stream(self, job: _Job, stream, name: str) -> None:
        if stream is None:
            self._mark_stream_done(job, name)
            return
        stream.read_bytes_async(
            READ_CHUNK_BYTES,
            GLib.PRIORITY_DEFAULT,
            job.cancellable,
            self._on_read_bytes,
            (job, name),
        )

    def _on_read_bytes(self, source, result, data) -> None:
        job, name = data
        if job.finished:
            return
        try:
            contents = source.read_bytes_finish(result)
        except GLib.Error as error:
            if not (job.cancelled or job.timed_out or job.limit_exceeded):
                job.read_error = error.message
            self._mark_stream_done(job, name)
            return

        chunk = bytes(contents.get_data() or b"")
        if not chunk:
            self._mark_stream_done(job, name)
            return

        buffer = job.stdout if name == "stdout" else job.stderr
        remaining = MAX_OUTPUT_BYTES - len(buffer)
        if remaining > 0:
            buffer.extend(chunk[:remaining])
        if len(chunk) > remaining:
            job.limit_exceeded = True
            job.process.force_exit()
            self._mark_stream_done(job, name)
            return
        self._read_stream(job, source, name)

    def _mark_stream_done(self, job: _Job, name: str) -> None:
        if name == "stdout":
            job.stdout_done = True
        else:
            job.stderr_done = True
        self._maybe_finish(job)

    def _on_wait_finished(self, process, result, job: _Job) -> None:
        if job.finished:
            return
        try:
            process.wait_check_finish(result)
            job.exit_ok = True
        except GLib.Error as error:
            job.exit_ok = False
            job.read_error = job.read_error or error.message
        job.exit_status = process.get_exit_status()
        job.exited = True
        self._maybe_finish(job)

    def _on_timeout(self, job: _Job) -> bool:
        job.timeout_id = 0
        if job.finished:
            return False
        job.timed_out = True
        job.cancellable.cancel()
        job.process.force_exit()
        return False

    def _maybe_finish(self, job: _Job) -> None:
        if job.finished or not (
            job.exited and job.stdout_done and job.stderr_done
        ):
            return
        job.finished = True
        if job.timeout_id:
            GLib.source_remove(job.timeout_id)
            job.timeout_id = 0
        self._jobs.pop(job.id, None)

        plugin_dbus = getattr(self._app, "plugin_dbus", None)
        applied = (
            plugin_dbus.finish_invocation(job.invocation_id)
            if plugin_dbus is not None
            else False
        )
        success = (
            job.exit_ok
            and not job.timed_out
            and not job.cancelled
            and not job.limit_exceeded
            and not job.read_error
        )
        message = self._message(job, success=success, applied=applied)
        result = PluginRunResult(
            job_id=job.id,
            invocation_id=job.invocation_id,
            plugin_id=job.command.plugin_id,
            command_id=job.command.id,
            title=job.command.title,
            success=success,
            applied=applied,
            message=message,
            exit_status=job.exit_status,
            stdout=bytes(job.stdout).decode("utf-8", errors="replace"),
            stderr=bytes(job.stderr).decode("utf-8", errors="replace"),
            output=job.command.output,
        )
        if job.callback is not None:
            try:
                job.callback(result)
            except Exception:  # pragma: no cover - callback boundary
                log.exception("Plugin completion callback failed")

    def _message(
        self, job: _Job, *, success: bool, applied: bool
    ) -> str:
        if success:
            return ""
        if job.timed_out:
            message = _("Plugin timed out")
        elif job.cancelled:
            message = _("Plugin cancelled")
        elif job.limit_exceeded:
            message = _("Plugin output exceeded the 1 MiB limit")
        elif job.exited and not job.exit_ok and job.exit_status:
            message = _("Plugin exited with status {status}").format(
                status=job.exit_status
            )
        elif job.read_error:
            message = _("Plugin failed: {error}").format(error=job.read_error)
        else:
            message = _("Plugin exited with status {status}").format(
                status=job.exit_status
            )
        stderr = bytes(job.stderr).decode("utf-8", errors="replace").strip()
        if stderr:
            message = f"{message}\n\n{stderr[:2000]}"
        if applied:
            message += "\n\n" + _(
                "The plugin already applied its result; the edit was not "
                "rolled back."
            )
        return message

    def _deliver_error(
        self,
        command: PluginCommand,
        callback: Callable[[PluginRunResult], None] | None,
        message: str,
        *,
        invocation_id: str = "",
    ) -> None:
        if callback is None:
            return
        result = PluginRunResult(
            job_id="",
            invocation_id=invocation_id,
            plugin_id=command.plugin_id,
            command_id=command.id,
            title=command.title,
            success=False,
            applied=False,
            message=message,
            output=command.output,
        )
        GLib.idle_add(callback, result)